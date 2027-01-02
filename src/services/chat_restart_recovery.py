"""Unified restart recovery for interrupted chat turns.

Covers ordinary chat, group chat, and character chat through a single rule:
- AoiDots card workers (`work_item_id` or `chat_member_id` set) already recover
  via `board.reconnect()`.
- AoiDots desk sessions (`context.surface == aoidots_state.SURFACE`) already
  recover via `aoidots_desk.resume_unanswered_desk_messages()`.
- All other `chat_turn` AgentRuns reconciled after a process restart are
  evaluated here:
  - Skip if user stopped/cancelled it.
  - Skip if the user sent a newer message or an assistant reply already exists.
  - Skip if already resumed or outside the recovery window.
  - If KohakuTerrarium (KT) still holds the pending turn for this conversation,
    reconnect to the same KT session and model without re-running tools.
  - Otherwise (non-KT), refuse auto-resume when an external side-effect tool
    call is uncertain (`aoidots_handover.uncertain`); if safe, re-queue via the
    existing conversation dispatch outbox with completed tool results carried
    over as a handover note. The original request keeps its model choice.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any, Callable, Sequence
import uuid

from sqlalchemy import and_, asc, or_, select

from src.memory.models.agent_runs import AgentRun, AgentRunEvent, AgentRunToolCall
from src.memory.models.conversations import ConversationMessage, ConversationSession
from . import aoidots_handover

logger = logging.getLogger(__name__)

_RECOVERY_WINDOW = timedelta(hours=2)
_RESUME_PREFIX = "restart-resume:"


def _as_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


def _is_user_stopped(run: AgentRun) -> bool:
    status = str(getattr(run, "status", "") or "").casefold()
    failure_class = str(getattr(run, "failure_class", "") or "").casefold()
    meta = run.run_metadata if isinstance(run.run_metadata, dict) else {}
    return (
        status == "cancelled"
        or failure_class == "cancelled"
        or meta.get("explicit_stop") is True
        or meta.get("cancelled_by_user") is True
    )


def _is_desk_session(session_row: ConversationSession) -> bool:
    try:
        from src.aoidots import state as aoidots_state

        surface = aoidots_state.SURFACE
    except Exception:
        surface = "aoidots_desk"
    ctx = session_row.context if isinstance(session_row.context, dict) else {}
    return ctx.get("surface") == surface


def _tool_call_to_handover_record(call: AgentRunToolCall) -> dict[str, Any]:
    meta = call.result_metadata if isinstance(call.result_metadata, dict) else {}
    completed = bool(call.success or call.ended_at is not None)
    executed = meta.get("executed", True if completed else None)
    return {
        "tool": str(call.tool_name or ""),
        "what": str(call.arguments or ""),
        "ok": bool(call.success),
        "result": aoidots_handover.result_text(call.result),
        "executed": executed,
        "side_effects": meta.get("side_effects"),
    }


def resumed_run(client_message_id: str | None) -> str | None:
    """The run whose interrupted answer this turn continues."""
    text = str(client_message_id or "")
    return text.split(":")[1] if text.startswith(_RESUME_PREFIX) else None


def _default_kt_pending(owner_id: str, session_id: str, run_id: str) -> Any:
    try:
        from .terrarium import desk as kt

        return kt.interrupted(owner_id, session_id, run_id)
    except Exception:
        logger.debug("KT link could not be read", exc_info=True)
        return None


async def _find_trigger_message(
    db: Any, run: AgentRun
) -> ConversationMessage | None:
    if run.trigger_message_id is not None:
        msg = await db.get(ConversationMessage, run.trigger_message_id)
        if msg is not None and msg.deleted_at is None and msg.role == "user":
            return msg
    # Fallback: match by client_message_id if present.
    cid = str(getattr(run, "client_message_id", None) or "").strip()
    if cid and run.session_id is not None:
        stmt = (
            select(ConversationMessage)
            .where(
                ConversationMessage.session_id == run.session_id,
                ConversationMessage.client_message_id == cid,
                ConversationMessage.deleted_at.is_(None),
                ConversationMessage.role == "user",
            )
            .order_by(asc(ConversationMessage.created_at), asc(ConversationMessage.id))
            .limit(1)
        )
        found = (await db.execute(stmt)).scalar_one_or_none()
        if found is not None:
            return found
    return None


async def _has_later_activity(
    db: Any,
    session_id: uuid.UUID,
    trigger: ConversationMessage,
) -> tuple[bool, bool]:
    """Return (already_answered, user_sent_newer)."""
    after_filter = or_(
        ConversationMessage.created_at > trigger.created_at,
        and_(
            ConversationMessage.created_at == trigger.created_at,
            ConversationMessage.id > trigger.id,
        ),
    )
    stmt = (
        select(ConversationMessage)
        .where(
            ConversationMessage.session_id == session_id,
            ConversationMessage.deleted_at.is_(None),
            after_filter,
        )
        .order_by(asc(ConversationMessage.created_at), asc(ConversationMessage.id))
    )
    later_rows = (await db.execute(stmt)).scalars().all()
    trigger_cid = str(getattr(trigger, "client_message_id", None) or "").strip()
    already_answered = False
    user_sent_newer = False
    for row in later_rows:
        if getattr(row, "is_active_branch", True) is False:
            continue
        if row.role == "assistant":
            meta = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            reply_to = str(meta.get("reply_to_client_message_id") or "").strip()
            if not reply_to or (trigger_cid and reply_to == trigger_cid):
                already_answered = True
        elif row.role == "user":
            user_sent_newer = True
    return already_answered, user_sent_newer


async def _already_has_newer_run(
    db: Any,
    run: AgentRun,
    trigger_id: uuid.UUID,
) -> bool:
    stmt = (
        select(AgentRun.id)
        .where(
            AgentRun.session_id == run.session_id,
            AgentRun.trigger_message_id == trigger_id,
            AgentRun.run_type == "chat_turn",
            AgentRun.id != run.id,
            AgentRun.created_at >= run.created_at,
        )
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def schedule_chat_restart_recovery(
    db_manager: Any,
    run_ids: Sequence[str],
    *,
    kt_pending_fn: Callable[[str, str, str], Any] | None = None,
    now: datetime | None = None,
    recovery_window: timedelta = _RECOVERY_WINDOW,
) -> dict[str, Any]:
    """Queue interrupted chat turns back into the conversation dispatch outbox."""
    if db_manager is None or not run_ids:
        return {"resumed": 0, "resumed_run_ids": [], "skipped": {}}

    current_time = now or datetime.utcnow()
    cutoff = current_time - recovery_window
    check_kt_pending = kt_pending_fn or _default_kt_pending

    resumed_run_ids: list[str] = []
    skipped: dict[str, str] = {}

    db = await db_manager.get_session()
    try:
        for raw_id in run_ids:
            run_uuid = _as_uuid(raw_id)
            if run_uuid is None:
                continue
            run = await db.get(AgentRun, run_uuid)
            if run is None:
                skipped[str(raw_id)] = "missing_run"
                continue
            if run.work_item_id is not None or run.chat_member_id is not None:
                skipped[str(run.id)] = "owned_by_kanban"
                continue
            if run.run_type != "chat_turn" or run.session_id is None:
                skipped[str(run.id)] = "not_chat_turn"
                continue
            meta = dict(run.run_metadata) if isinstance(run.run_metadata, dict) else {}
            if not meta.get("reconciled_after_restart"):
                skipped[str(run.id)] = "not_reconciled"
                continue
            if meta.get("restart_resume_dispatched"):
                skipped[str(run.id)] = "already_dispatched"
                continue
            if _is_user_stopped(run):
                skipped[str(run.id)] = "user_stopped"
                continue
            if run.created_at is not None and run.created_at.replace(tzinfo=None) < cutoff:
                skipped[str(run.id)] = "outside_window"
                continue

            session_row = await db.get(ConversationSession, run.session_id)
            if session_row is None or session_row.deleted_at is not None:
                skipped[str(run.id)] = "session_missing"
                continue
            if _is_desk_session(session_row):
                skipped[str(run.id)] = "owned_by_desk"
                continue

            trigger = await _find_trigger_message(db, run)
            if trigger is None:
                skipped[str(run.id)] = "trigger_missing"
                continue

            if await _already_has_newer_run(db, run, trigger.id):
                skipped[str(run.id)] = "newer_run_exists"
                continue

            already_answered, user_sent_newer = await _has_later_activity(
                db, run.session_id, trigger
            )
            if already_answered:
                skipped[str(run.id)] = "already_answered"
                continue
            if user_sent_newer:
                skipped[str(run.id)] = "user_sent_newer"
                continue

            owner_id = str(run.user_id or getattr(session_row, "user_id", "") or "").strip()
            origin = resumed_run(run.client_message_id) or str(run.id)
            in_kt = bool(owner_id and check_kt_pending(owner_id, str(run.session_id), origin))

            handover_note: str | None = None
            resume_mode = "kt" if in_kt else "replay"
            if resume_mode == "replay":
                tool_rows = (
                    await db.execute(
                        select(AgentRunToolCall)
                        .where(AgentRunToolCall.run_id == run.id)
                        .order_by(asc(AgentRunToolCall.created_at), asc(AgentRunToolCall.id))
                    )
                ).scalars().all()
                records = [_tool_call_to_handover_record(call) for call in tool_rows]
                if aoidots_handover.uncertain(records):
                    meta["restart_resume_skipped_reason"] = "uncertain_external_tool"
                    run.run_metadata = meta
                    skipped[str(run.id)] = "uncertain_external_tool"
                    continue
                model_label = "/".join(
                    part for part in (str(run.provider or ""), str(run.model or "")) if part
                ) or "前のモデル"
                progress = run.progress_json if isinstance(run.progress_json, dict) else {}
                partial_said = str(progress.get("partial_text") or progress.get("said") or "")
                handover_note = aoidots_handover.note(
                    model_label,
                    "プロセスの再起動で中断",
                    partial_said,
                    records,
                )

            new_run_id = uuid.uuid4()
            new_cid = f"{_RESUME_PREFIX}{origin}:{new_run_id.hex[:8]}"
            base_payload: dict[str, Any] = (
                dict(run.dispatch_payload) if isinstance(run.dispatch_payload, dict) else {}
            )
            payload: dict[str, Any] = {
                **base_payload,
                "message": str(trigger.content or base_payload.get("message") or ""),
                "session_id": str(run.session_id),
                "client_message_id": new_cid,
                "skip_user_persistence": True,
                "persisted_user_message_id": str(trigger.id),
                "agent_run_id": str(new_run_id),
                "_sender_user_id": owner_id or "default_user",
                "_restart_resume_from_run_id": str(run.id),
                "_restart_resume_mode": resume_mode,
            }
            payload.pop("_restart_resume_handover_note", None)
            if handover_note:
                payload["_restart_resume_handover_note"] = handover_note

            new_run_meta = {
                "restart_resume_from_run_id": str(run.id),
                "restart_resume_mode": resume_mode,
            }
            new_run = AgentRun(
                id=new_run_id,
                root_run_id=new_run_id,
                previous_attempt_run_id=run.id,
                session_id=run.session_id,
                trigger_message_id=trigger.id,
                project_id=run.project_id,
                app_id=run.app_id,
                app_target_id=run.app_target_id,
                agent_id=run.agent_id,
                agent_revision_id=run.agent_revision_id,
                user_id=run.user_id,
                client_message_id=new_cid,
                run_type="chat_turn",
                status="queued",
                title=str(run.title or ""),
                objective=str(run.objective or trigger.content or ""),
                generation_profile=run.generation_profile,
                provider=run.provider,
                model=run.model,
                result={},
                validation={},
                run_metadata=new_run_meta,
                dispatch_payload=payload,
                dispatch_status="pending",
                dispatch_attempts=0,
                dispatch_updated_at=current_time,
                created_at=current_time,
                updated_at=current_time,
                last_event_at=current_time,
            )
            db.add(new_run)
            db.add(
                AgentRunEvent(
                    run_id=new_run_id,
                    sequence=1,
                    event_type="run.queued",
                    status="queued",
                    message="Queued to resume interrupted chat turn after restart",
                    payload={
                        "restart_resume_from_run_id": str(run.id),
                        "restart_resume_mode": resume_mode,
                    },
                    created_at=current_time,
                )
            )
            meta["restart_resume_dispatched"] = True
            meta["restart_resume_new_run_id"] = str(new_run_id)
            meta["restart_resume_mode"] = resume_mode
            run.run_metadata = meta
            run.dispatch_payload = {}
            resumed_run_ids.append(str(new_run_id))

        await db.commit()
    except Exception:
        await db.rollback()
        logger.warning("Chat restart recovery failed", exc_info=True)
        return {"resumed": 0, "resumed_run_ids": [], "skipped": skipped}
    finally:
        await db.close()

    if resumed_run_ids:
        logger.info("Scheduled %d interrupted chat turn(s) for restart recovery", len(resumed_run_ids))
    return {
        "resumed": len(resumed_run_ids),
        "resumed_run_ids": resumed_run_ids,
        "skipped": skipped,
    }
