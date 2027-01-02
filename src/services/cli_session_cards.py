"""Each send in a CLI development session starts a chat with a pinned executor."""
from __future__ import annotations

import hashlib
import ntpath
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import load_only

from ..memory.models import Agent, AgentRun, ConversationSession, KanbanCard

SOURCE = "cli_session"
_EXECUTORS = {
    "codex-cli": "codex", "codex": "codex",
    "claude-code": "claude_code", "claude-cli": "claude_code", "claude": "claude_code",
    "antigravity": "antigravity", "antigravity-cli": "antigravity",
    # edition:personal begin personal-ai
    "muse-remote": "muse", "muse-chat": "muse", "muse": "muse",
    # edition:personal end personal-ai
    "grok-cli": "grok", "grok": "grok",
}
_STATUS = {"done": "completed", "blocked": "failed"}


class CLISessionConflict(ValueError):
    """The turn conflicts with the session's present state."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def session_status(card_status: str) -> str:
    return _STATUS.get(card_status, card_status)


async def _session_row(db: Any, session_id: str, owner_id: str, *, lock: bool = False) -> tuple[Any, Mapping[str, Any]]:
    from .cli_development_sessions import (
        CLIDevelopmentSessionConflict, CLIDevelopmentSessionForbidden, CLIDevelopmentSessionNotFound,
    )

    row = await db.get(ConversationSession, uuid.UUID(session_id), with_for_update=lock, populate_existing=lock)
    if row is None or row.deleted_at is not None:
        raise CLIDevelopmentSessionNotFound()
    if str(row.user_id) != owner_id:
        raise CLIDevelopmentSessionForbidden("session owner mismatch", code="session_owner_mismatch")
    context = (row.context if isinstance(row.context, Mapping) else {}).get("cli_development")
    if not isinstance(context, Mapping):
        raise CLIDevelopmentSessionConflict("CLI session context is invalid", code="cli_session_context_invalid")
    return row, context


async def _check_restoration(db: Any, row: Any, context: Mapping[str, Any]) -> None:
    from .agent_revision_v2 import latest_restoration

    if agent := context.get("agent_id") or row.agent_id:
        boundary = await latest_restoration(db, uuid.UUID(str(agent)))
        if boundary and (not row.session_start or row.session_start < boundary.created_at):
            raise CLISessionConflict("agent_session_retired", "Start a new CLI session after Agent restoration")


def turns(owner_id: str, session_id: str | None = None) -> Any:
    query = select(KanbanCard).where(KanbanCard.source == SOURCE, KanbanCard.folded_into.is_(None),
                                     KanbanCard.owner_id == uuid.UUID(owner_id))
    return query.where(KanbanCard.source_ref == session_id) if session_id is not None else query


async def _native_session(db: Any, session_id: str, owner_id: str, executor: str, folder: str) -> dict[str, Any] | None:
    """The native CLI session of the newest turn that reported one for this directory."""
    def place(path: str) -> str:
        return ntpath.normcase(ntpath.normpath(path))

    runs = select(AgentRun.resume_handle_json).where(
        AgentRun.job_id.in_(turns(owner_id, session_id).with_only_columns(KanbanCard.id)),
        AgentRun.executor_id == executor).order_by(AgentRun.created_at.desc())
    for handle in await db.scalars(runs):
        if (isinstance(handle, Mapping) and isinstance(handle.get("native_session_id"), str) and handle["native_session_id"]
                and isinstance(handle.get("cwd"), str) and place(handle["cwd"]) == place(folder)):
            return {**handle, "cwd": folder}
    return None


async def submit(board: Any, *, session_id: str, owner_id: str, content: str, send_key: str) -> KanbanCard:
    key = "cli:" + hashlib.sha256((session_id + "\0" + send_key).encode()).hexdigest()
    async with board.session() as db:
        # The locked session lets one turn in at a time.
        row, context = await _session_row(db, session_id, owner_id, lock=True)
        query = turns(owner_id, session_id)
        if known := await db.scalar(query.where(KanbanCard.key == key)):
            if known.body != content:
                raise CLISessionConflict("send_idempotency_conflict", "CLI session send key is already in use")
            return known
        if await db.scalar(query.where(KanbanCard.status.in_(("queued", "running"))).exists().select()):
            raise CLISessionConflict("session_turn_in_flight", "CLI session already has a turn in progress")
        await _check_restoration(db, row, context)
        executor = _EXECUTORS.get(str(context.get("provider") or "").casefold())
        agent = await db.get(Agent, uuid.UUID(str(context.get("agent_id") or row.agent_id))) if (
            context.get("agent_id") or row.agent_id) else None
        if agent is None or not executor:
            raise ValueError("CLI session has no supported Agent executor")
        folder = str(context.get("working_directory") or "") or None
        # edition:personal begin personal-ai
        if executor == "muse":
            folder = None
        # edition:personal end personal-ai
        options: dict[str, Any] = {
            "route": {"executor": executor, "provider": context.get("provider"), "model": context.get("model"),
                      "effort": context.get("effort")},
            "agent": [str(agent.id), str(context.get("agent_revision_id") or agent.current_revision_id)],
            "metadata": {"conversation_session_id": session_id},
            "in_place": True, "quiet": True, "instructions": False}
        # edition:personal begin personal-ai
        if context.get("model") == "muse-chat":
            options["chat"] = True  # A conversation, not work: it takes no place on the board.
        # edition:personal end personal-ai
        if folder:
            options["resume"] = await _native_session(db, session_id, owner_id, executor, folder)
        card = await board.add(owner_id, content[:120], content, key=key, source=SOURCE, source_ref=session_id, session=db,
                               project_id=row.project_id, assignee=executor, folder=folder, options=options)
        row.last_activity = datetime.utcnow()
        await db.commit()
        await db.refresh(card)
    board.wake()
    return card


async def latest(board: Any, *, session_id: str, owner_id: str) -> KanbanCard | None:
    async with board.session() as db:
        await _session_row(db, session_id, owner_id)
        return await db.scalar(turns(owner_id, session_id).order_by(KanbanCard.created_at.desc(), KanbanCard.id.desc()).limit(1))


async def events(board: Any, *, session_id: str, owner_id: str, after: str | None, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    """What happened to the turns, oldest first. The last event of a turn carries its answer."""
    async with board.session() as db:
        await _session_row(db, session_id, owner_id)
        query = turns(owner_id, session_id).options(load_only(
            KanbanCard.id, KanbanCard.status, KanbanCard.run_id, KanbanCard.attempts, KanbanCard.summary, KanbanCard.error))
        cards = (await db.scalars(query.order_by(KanbanCard.created_at, KanbanCard.id))).all()
        live = None
        if cards and cards[-1].status == "running" and cards[-1].run_id:
            run = await db.get(AgentRun, uuid.UUID(cards[-1].run_id))
            if run is not None:
                live = (run.progress_json or {}).get("partial_output") or None
    position = (-1, 0, 0)
    if after:
        try:
            ident, raw_attempt, raw_stage = after.split(":")
            position = (next(i for i, card in enumerate(cards) if str(card.id) == ident), int(raw_attempt), int(raw_stage))
        except (StopIteration, ValueError):
            raise ValueError("invalid event cursor") from None
    found = []
    for index, card in enumerate(cards):
        states: list[tuple[int, int, str, str, dict[str, Any]]] = [(0, 0, "turn_queued", "queued", {})]
        if card.attempts:
            states.append((card.attempts, 1, "turn_started", "running", {}))
        if card.status not in ("queued", "running"):
            answer = {"output_text": card.summary, "error": card.error}
            states.append((card.attempts, 2, "turn_finished", session_status(card.status),
                           {name: text for name, text in answer.items() if text}))
        for attempt, stage, kind, status, payload in states:
            if (index, attempt, stage) > position:
                cursor = f"{card.id}:{attempt}:{stage}"
                found.append({"event_id": cursor, "source": "kanban", "event_type": kind, "status": status, "payload": payload,
                              "card_id": str(card.id), "run_id": card.run_id if stage else None})
                if len(found) >= limit:
                    return found, live
    return found, live


async def cancel(board: Any, *, session_id: str, owner_id: str, card_id: str) -> tuple[KanbanCard, bool]:
    async with board.session() as db:
        await _session_row(db, session_id, owner_id)
        card = await db.scalar(turns(owner_id, session_id).where(KanbanCard.id == uuid.UUID(card_id)))
    if card is None:
        raise LookupError("CLI session turn not found")
    result = await board.cancel(owner_id, card_id)
    return result, result.status == "cancelled" and card.status != "cancelled"


# edition:personal begin personal-ai
def _muse_binding(row: Any) -> Mapping[str, Any]:
    binding = ((row.context or {}).get("muse_remote") or {}).get("binding")
    return binding if isinstance(binding, Mapping) else {}


async def reconnect_muse(board: Any, *, session_id: str, owner_id: str) -> tuple[KanbanCard, bool]:
    """Read the answer of a lost Muse turn from its history. The message is never sent again."""
    from .chats import owner, store
    from .chats.engine import publish
    from .muse_reconcile_receipt import make_receipt

    async with board.session() as db:
        row, context = await _session_row(db, session_id, owner_id, lock=True)
        await _check_restoration(db, row, context)
        card = await db.scalar(turns(owner_id, session_id).order_by(
            KanbanCard.created_at.desc(), KanbanCard.id.desc()).limit(1).with_for_update())
        if card is None or card.assignee != "muse":
            raise CLISessionConflict("reconnect_not_supported", "Only Muse reconciliation is supported")
        if card.status in ("done", "queued", "running"):
            return card, False
        refused = CLISessionConflict("reconnect_not_allowed", "Muse reconciliation is not available")
        if card.status not in ("failed", "blocked") or not card.chat_id:
            raise refused
        binding = _muse_binding(row)
        if (binding.get("state") != "unsafe" or binding.get("safe_to_send") is not False
                or binding.get("unsafe_reason") == "send_cancelled_local"
                or str(binding.get("thread_id") or "pending-thread:").startswith("pending-thread:")):
            raise refused
        try:
            marker = make_receipt(binding)
        except ValueError:
            raise refused from None
        agent, revision = card.options["agent"]
        run = await db.get(AgentRun, uuid.UUID(marker["original_run_id"]))
        known = (card.options.get("metadata") or {}).get("muse_reconcile_only")
        if (known not in (None, marker) or binding.get("last_acknowledged_nonce_hash") == marker["nonce_sha256"]
                or (marker["session_id"], marker["owner_id"], marker["agent_id"], marker["revision_id"])
                != (session_id, owner_id, agent, revision)
                or run is None or run.job_id != card.id or run.status != "failed"
                or (run.resume_handle_json or {}).get("attempt_id") != str(run.id)
                or run.resume_handle_json.get("muse_scoped_gateway")):
            raise refused
        card.options = {**card.options, "resume": dict(run.resume_handle_json),
                        "metadata": {**card.options.get("metadata", {}), "muse_reconcile_only": marker}}
        # Keep the proof and its single delivery in the same transaction as the session lock.
        chat = await store.load(db, card.owner_id, card.chat_id, lock=True)
        owner._resume(card)
        note = await store.write(db, chat, store.NOTE, "Muse の履歴から返事を確認します。", kind="note", to=[chat.lead.id])
        await publish(board.engine.server, db, chat, note)
    board.wake()
    return card, True


async def settle(board: Any, card: KanbanCard) -> None:
    """A confirmed answer from the history makes the Muse conversation safe to send to again."""
    from .muse_reconcile_receipt import make_receipt

    marker = (card.options.get("metadata") or {}).get("muse_reconcile_only")
    if card.status != "done" or not marker or (card.result or {}).get("muse_reconcile_receipt") != marker:
        return
    async with board.session() as db:
        row = await db.get(ConversationSession, uuid.UUID(card.source_ref), with_for_update=True)
        binding = _muse_binding(row) if row is not None else {}
        try:
            if binding.get("state") != "unsafe" or make_receipt(binding) != marker:
                return
        except ValueError:
            return
        row.context = {**row.context, "muse_remote": {**row.context["muse_remote"], "binding": {
            **binding, "safe_to_send": True, "state": "bound", "current_turn_nonce": None, "current_run_id": None,
            "previous_turn_nonces": [], "turn_count": int(binding.get("turn_count", 0)) + 1,
            "last_acknowledged_nonce_hash": marker["nonce_sha256"], "last_acknowledged_run_id": marker["original_run_id"],
            "unsafe_reason": None, "unsafe_cause": None}}}
        await db.commit()
# edition:personal end personal-ai
