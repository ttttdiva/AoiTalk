"""Persist late Grok Bot replies into the ordinary Chat history.

Called only from the authenticated Chat history read routes after their normal
session ACL/project checks.  It runs only for the Chat owner whose Grok Bot
binding is configured, performs a bounded read-only reconcile through
:class:`~src.services.grok_bot_chat_service.GrokBotChatService` (never a send),
and stores each newly observed correlated reply once as an assistant message
whose id is derived from the operation and fragment digests.  When the
original turn is still the active waiting leaf, the recovered row replaces
that waiting display through the repository's conditional branch switch.

Dead letters (fragments that could not be placed) can be re-recovered into the
same owner's Chat or dismissed with a note through the owner-scoped functions
at the end of this module; neither contacts Grok.

Placement follows the ordinary Chat tree (``parent_message_id`` + active
branch).  While the original turn is still the active leaf the reply simply
continues it.  Once a newer turn exists, the reply is stored as an inactive
answer branch of the original user message (a sibling of its pending row), so
it is never parented under, or shown as the answer to, the newer turn; the
existing branch navigation reaches it.
"""

from __future__ import annotations

from .recovery_diagnostic import RecoveryStage, grok_cycle_counts, mark_stage

import asyncio
import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from .agent_run_service import sanitize_assistant_display_text
from .grok_bot_chat_service import (
    GrokBotChatError,
    GrokBotChatService,
    GrokBotChatSettings,
    GrokBotChatUnavailable,
    GrokBotReceiptStore,
    GrokBotRecoveredReply,
    DEAD_LETTER_NOT_APPLICABLE,
    RECOVERY_WINDOW,
    _record_fragments,
    _sha256,
    is_chat_session_id,
    resolve_grok_bot_chat_settings,
)

logger = logging.getLogger(__name__)
_PENDING_SERVICE_CLOSES: set[asyncio.Future[Any]] = set()

# The history request waits at most this long for the read-only reconcile; a
# slower native call finishes in its thread and is persisted on the next read.
RECOVERY_REQUEST_TIMEOUT_SECONDS = 8.0
# Public alias for callers/tests that need to build the same owner-scoped
# recovery cutoff as the durable receipt service.
RECOVERY_WINDOW_SECONDS = RECOVERY_WINDOW.total_seconds()

ServiceFactory = Callable[[GrokBotChatSettings, GrokBotReceiptStore], GrokBotChatService]


def _default_service(settings: GrokBotChatSettings, store: GrokBotReceiptStore) -> GrokBotChatService:
    return GrokBotChatService(settings, store=store)


class _RecoveryServiceLease:
    """Close exactly once after both the thread and its async consumer finish.

    The worker thread owns its half even if its asyncio Future is cancelled or
    the event loop shuts down. The consumer may still use the transport for
    acknowledgement after the worker finishes, so neither half closes early.
    """

    def __init__(self, service: Any) -> None:
        self.service = service
        self._lock = threading.Lock()
        self._worker_done = False
        self._consumer_done = False
        self._closed = False

    def _finish(self, *, worker: bool) -> Callable[[], Any] | None:
        with self._lock:
            if worker:
                self._worker_done = True
            else:
                self._consumer_done = True
            if not (self._worker_done and self._consumer_done) or self._closed:
                return None
            self._closed = True
        close = getattr(self.service, "close", None)
        return close if callable(close) else None

    def run(self, owner_id: str, chat_id: str) -> Any:
        try:
            return self.service.recover_history(owner_id, chat_id)
        finally:
            close = self._finish(worker=True)
            if close is not None:
                _close_service(close)

    def consumer_finished(self) -> Callable[[], Any] | None:
        return self._finish(worker=False)


def _close_service(close: Callable[[], Any]) -> None:
    try:
        close()
    except Exception as error:
        logger.warning(
            "Grok Bot recovery service close failed: exception_type=%s",
            type(error).__name__,
        )


def _submit_service_close(close: Callable[[], Any]) -> None:
    # Submit synchronously: cancellation must not discard an unstarted coroutine.
    future = asyncio.get_running_loop().run_in_executor(None, _close_service, close)
    _PENDING_SERVICE_CLOSES.add(future)
    def finished(result: asyncio.Future[Any]) -> None:
        _PENDING_SERVICE_CLOSES.discard(result)
        if not result.cancelled():
            error = result.exception()
            if error is not None:
                logger.warning(
                    "Grok Bot recovery close task failed: exception_type=%s",
                    type(error).__name__,
                )
    future.add_done_callback(finished)


async def _message_or_none(repository: Any, message_id: str) -> Any:
    try:
        return await repository.get_message_by_id(message_id)
    except ValueError:
        return None


async def _turn_row_from_chat(repository: Any, chat_id: str, turn_key: str) -> tuple[Any, bool]:
    """Find the user turn of this Chat whose Grok turn key is ``turn_key``.

    The Grok client derives the key deterministically as
    ``uuid5(GROK_NAMESPACE, f"{chat_id}:{user_message_id}")``.  Only this Chat's
    own user rows are considered, so a reply is never moved to another session.
    Returns ``(row, ambiguous)``.
    """

    from ..llm.grok_bot_client import _GROK_CHAT_TURN_NAMESPACE

    try:
        rows = await repository.get_session_messages(chat_id)
    except Exception:
        return None, False
    matches = [
        row for row in rows or ()
        if str(getattr(row, "role", "")) == "user"
        and str(getattr(row, "session_id", chat_id) or chat_id) == chat_id
        and getattr(row, "deleted_at", None) is None
        and str(uuid.uuid5(_GROK_CHAT_TURN_NAMESPACE, f"{chat_id}:{getattr(row, 'id', '')}")) == turn_key
    ]
    if len(matches) == 1:
        return matches[0], False
    return None, len(matches) > 1


async def _turn_row(repository: Any, chat_id: str, turn_key: str) -> tuple[Any, str | None]:
    """Return the Chat row a recovered reply belongs to, or ``(None, reason)``."""

    row = await _message_or_none(repository, turn_key)
    if row is not None and str(getattr(row, "session_id", "")) == chat_id:
        return row, None
    resolved, ambiguous = await _turn_row_from_chat(repository, chat_id, turn_key)
    if resolved is not None:
        return resolved, None
    if ambiguous:
        return None, "turn_mapping_ambiguous"
    return None, "turn_row_other_session" if row is not None else "turn_row_missing"


DeadLetter = Callable[[str], Awaitable[None]]


def _late_operation_id(row: Any) -> str | None:
    metadata = getattr(row, "message_metadata", None)
    grok = metadata.get("grok_bot") if isinstance(metadata, dict) else None
    if isinstance(grok, dict) and grok.get("late_reply"):
        return str(grok.get("operation_id") or "") or None
    return None


async def _late_reply_placement(
    repository: Any, chat_id: str, pending_row: Any, operation_id: str
) -> tuple[str | None, bool, str | None]:
    """Return ``(parent_id, replace_waiting, expected_leaf_id)``.

    A recovered fragment is always attached to the original user turn.  When
    no newer turn has been written, the new row is first stored inactive and
    then conditionally switched into the active branch, replacing the waiting
    display.  Later fragments chain below the previous fragment while keeping
    the same race-safe active-leaf check.
    """

    if pending_row is None:
        return None, False, None
    if str(getattr(pending_row, "role", "")) == "user":
        original_parent = getattr(pending_row, "id", None)
    else:
        original_parent = getattr(pending_row, "parent_message_id", None)
    if not original_parent:
        return None, False, None

    later = await repository.get_session_messages(
        chat_id, since=getattr(pending_row, "created_at", None)
    )
    own = [row for row in later if _late_operation_id(row) == operation_id]
    tail = own[-1] if own else pending_row
    active = await repository.get_active_branch_messages(chat_id)
    replace_waiting = bool(active) and str(active[-1].id) == str(tail.id)
    parent_id = str(tail.id) if own else str(original_parent)
    return parent_id, replace_waiting, str(tail.id)


async def _retry_active_reply_switch(
    repository: Any,
    chat_id: str,
    reply_row: Any,
    pending_row: Any,
) -> None:
    """Retry an interrupted conditional switch when the original path is active."""

    switch = getattr(repository, "switch_active_branch", None)
    if not callable(switch):
        return
    active = await repository.get_active_branch_messages(chat_id)
    if not active:
        return
    leaf_id = str(active[-1].id)
    reply_id = str(getattr(reply_row, "id", ""))
    if leaf_id == reply_id:
        return
    pending_id = str(getattr(pending_row, "id", ""))
    reply_parent_id = str(getattr(reply_row, "parent_message_id", "") or "")
    if leaf_id not in {pending_id, reply_parent_id}:
        # A newer user turn owns the active path. The saved reply remains an
        # inactive sibling reachable from its original turn.
        return
    switched = await switch(
        chat_id,
        reply_id,
        expected_active_leaf_id=leaf_id,
    )
    if switched is False:
        active_after = await repository.get_active_branch_messages(chat_id)
        if active_after and str(active_after[-1].id) == leaf_id:
            # Leave the receipt unacknowledged so a later recovery pass retries
            # instead of treating an invisible reply as delivered.
            raise RuntimeError("Grok Bot late reply branch switch did not complete")


async def _persist_reply(
    repository: Any,
    chat_id: str,
    reply: GrokBotRecoveredReply,
    *,
    dead_letter: DeadLetter | None = None,
) -> bool:
    """Persist one recovered fragment and replace an active waiting display.

    A fragment that cannot be placed safely is handed to ``dead_letter`` with a
    fixed reason instead of being guessed into another row or session.
    """

    async def undeliverable(reason: str) -> bool:
        if dead_letter is not None:
            await dead_letter(reason)
        return False

    message_id = reply.message_id
    existing = await _message_or_none(repository, message_id)
    if existing is not None:
        if _late_operation_id(existing) == reply.operation_id:
            pending_row, _reason = await _turn_row(repository, chat_id, reply.turn_key)
            if pending_row is not None:
                await _retry_active_reply_switch(
                    repository, chat_id, existing, pending_row
                )
        return False
    pending_row, reason = await _turn_row(repository, chat_id, reply.turn_key)
    if pending_row is None:
        # Without the original Chat row there is no safe parent or branch to
        # replace.  Do not guess the latest active row or another session.
        return await undeliverable(reason or "turn_row_missing")
    content = sanitize_assistant_display_text(reply.text)
    if not content:
        return await undeliverable("reply_content_empty")
    if (
        str(getattr(pending_row, "role", "")) == "assistant"
        and str(getattr(pending_row, "content", "") or "") == content
    ):
        # The normal foreground path already persisted this exact response.
        return False
    pending_message_id = str(pending_row.id)
    parent = getattr(pending_row, "parent_message_id", None)
    reply_to_message_id = str(parent) if parent else None
    parent_id, replace_waiting, expected_leaf_id = await _late_reply_placement(
        repository, chat_id, pending_row, reply.operation_id
    )
    if parent_id is None:
        return await undeliverable("turn_parent_missing")
    metadata = {
        "client_message_id": f"grok-bot-reply:{reply.operation_id}:{reply.delivery_key[:32]}",
        "grok_bot": {
            "operation_id": reply.operation_id,
            "late_reply": True,
            "pending_message_id": pending_message_id,
            "reply_to_message_id": reply_to_message_id,
            "fragment_count": len(reply.fragments),
            "response_truncated": reply.response_truncated,
            "completion_status": reply.completion_status,
            "remote_terminal": reply.remote_terminal,
            "remote_terminal_supported": reply.remote_terminal_supported,
            "remote_cancel": "unsupported",
            "remote_cancel_supported": False,
        },
    }
    try:
        saved = await repository.add_message(
            session_id=chat_id,
            role="assistant",
            content=content,
            metadata=metadata,
            message_id=message_id,
            # Store inactive first so a newer user turn can never be
            # displaced by a late provider reply.
            explicit_parent_message_id=parent_id,
            is_active_branch=False,
        )
    except Exception:
        # A concurrent history read may have inserted the same deterministic
        # id/client_message_id first; that is a delivered reply, not an error.
        existing = await _message_or_none(repository, message_id)
        if existing is not None:
            if _late_operation_id(existing) == reply.operation_id:
                await _retry_active_reply_switch(
                    repository, chat_id, existing, pending_row
                )
            return False
        raise
    if getattr(saved, "_idempotency_replayed", False):
        await _retry_active_reply_switch(repository, chat_id, saved, pending_row)
        return False
    if replace_waiting and expected_leaf_id is not None:
        switch = getattr(repository, "switch_active_branch", None)
        if callable(switch):
            # The repository re-checks the active leaf while holding the
            # session lock.  If a newer turn raced this call, the reply stays
            # an inactive branch under the original user turn.
            switched = await switch(
                chat_id, message_id, expected_active_leaf_id=expected_leaf_id
            )
            if switched is False:
                active = await repository.get_active_branch_messages(chat_id)
                if active and str(active[-1].id) == expected_leaf_id:
                    raise RuntimeError(
                        "Grok Bot late reply branch switch did not complete"
                    )
    return True


async def _deliver_replies(
    replies: Any,
    *,
    store: Any,
    service: Any,
    repository: Any,
    owner_id: str,
    chat_id: str,
    outcomes: dict[str, str] | None = None,
) -> int:
    """Persist each recovered reply once and acknowledge it; returns inserts.

    ``outcomes`` receives one entry per operation: ``saved`` (stored now or already
    in the Chat), ``dead_letter`` (kept as a dead letter) or ``error`` (not saved;
    left for the next attempt).
    """

    inserted = 0
    for reply in replies:
        counts = grok_cycle_counts.get()
        fragment_count = len(reply.fragment_shas)
        if counts is not None:
            counts["fragments"] += fragment_count
        dead_lettered = False

        async def dead_letter(reason: str, reply: GrokBotRecoveredReply = reply,
                              counts: dict[str, int] | None = counts) -> None:
            nonlocal dead_lettered
            created = await asyncio.to_thread(
                store.record_undeliverable,
                owner_id=owner_id, chat_id=chat_id, operation_id=reply.operation_id,
                turn_key=reply.turn_key, fragment_shas=reply.fragment_shas, reason=reason,
            )
            dead_lettered = True
            if counts is not None:
                counts["dead_letters"] = counts.get("dead_letters", 0) + len(reply.fragment_shas)
            logger.info(
                "Grok Bot late reply kept as dead letter: reason=%s fragments=%d newly_recorded=%d",
                reason, len(reply.fragment_shas), created,
            )

        try:
            mark_stage(RecoveryStage.PERSIST_REPLY)
            persisted = await _persist_reply(repository, chat_id, reply, dead_letter=dead_letter)
            if persisted:
                inserted += 1
                if counts is not None:
                    counts["saved"] += 1
            mark_stage(RecoveryStage.LOOKUP_SAVED)
            already_saved = persisted or (
                await _message_or_none(repository, reply.message_id) is not None
            )
            mark_stage(RecoveryStage.LOOKUP_TURN)
            pending_row, _reason = await _turn_row(repository, chat_id, reply.turn_key)
            delivered_in_turn = (
                pending_row is not None
                and str(getattr(pending_row, "role", "")) == "assistant"
                and str(getattr(pending_row, "content", "") or "")
                == sanitize_assistant_display_text(reply.text)
            )
            if counts is not None and not persisted and (already_saved or delivered_in_turn):
                counts["duplicates"] += fragment_count
            if outcomes is not None:
                outcomes[reply.operation_id] = (
                    "saved" if already_saved or delivered_in_turn
                    else "dead_letter" if dead_lettered else "error"
                )
            if not already_saved and not delivered_in_turn:
                continue
            acknowledge = getattr(
                getattr(service, "transport", None), "acknowledge_delivery", None
            )
            if not callable(acknowledge):
                continue
            mark_stage(RecoveryStage.ACKNOWLEDGE)
            acknowledged = await asyncio.to_thread(
                acknowledge, reply.operation_id
            )
            if acknowledged:
                mark_stage(RecoveryStage.MARK_DELIVERED)
                await asyncio.to_thread(
                    service.mark_delivered,
                    owner_id,
                    chat_id,
                    reply.operation_id,
                    reply.fragment_shas,
                )
                resolve = getattr(store, "resolve_undeliverable", None)
                if callable(resolve):
                    await asyncio.to_thread(
                        resolve, reply.operation_id, reply.fragment_shas, "delivered"
                    )
        except Exception:
            # A history read must remain available even if one recovered
            # fragment cannot be committed.  Do not log provider text or
            # exception details.
            if outcomes is not None:
                outcomes.setdefault(reply.operation_id, "error")
            logger.info(
                "Grok Bot Chat history recovery skipped: reply_persistence_unavailable"
            )
    return inserted


async def _release_terminal_grok_operations(config, runtime, store, owner_id, chat_id, settings):
    """Release only the original lease backed by a matching terminal receipt."""
    from sqlalchemy import select
    from src.memory.models.shared_resources import ResourceRequest
    from src.services.shared_resources.boundary import ResourceSection
    from src.services.shared_resources.targets import held_target
    from src.services.grok_bot_chat_service import build_operation_id
    from src.llm.grok_bot_client import _ACTIVE_SENDS

    binding = settings.binding_for(owner_id)
    if binding is None:
        return
    async with runtime._session() as db:
        rows = (await db.scalars(select(ResourceRequest).where(
            ResourceRequest.owner == "user:" + owner_id,
            ResourceRequest.state.in_(["held", "confirming"]),
        ))).all()
        candidates = [(row.id, dict(row.evidence or {}), list(row.needs or [])) for row in rows]
    for request_id, evidence, needs in candidates:
        target = held_target(needs, "grok_bot", config)
        if not target:
            continue
        entry = evidence.get("operations", {}).get(target, {})
        operation_id = (entry.get("identity") or {}).get("execution")
        if (entry.get("adapter") != "grok_bot" or not operation_id
                or operation_id in _ACTIVE_SENDS
                or not any(need.get("resource_id") == target for need in needs)):
            continue
        record = await asyncio.to_thread(store.get_operation, operation_id)
        if not record or (record.get("owner_id"), record.get("chat_id"), record.get("generation"), record.get("target_identity")) != (
            owner_id, chat_id, binding.generation, settings.target_identity
        ):
            continue
        if (build_operation_id(owner_id, chat_id, binding.generation, record.get("turn_key")) != operation_id
                or record.get("state") in {"pending", "sent", "uncertain", "reply_observed", "cancelled_local"}
                or not record.get("remote_terminal_supported")
                or record.get("remote_terminal_status") not in {"completed", "cancelled", "error"}):
            continue
        section = ResourceSection(runtime, request_id, "user:" + owner_id, target)
        await section.finish_operation(adapter="grok_bot", identity={"execution": operation_id}, confirmed=True)
        await runtime.release(request_id, section.owner)


async def recover_grok_bot_chat_history(
    config: Any,
    *,
    session: Any,
    requester_id: str,
    repository: Any,
    service_factory: ServiceFactory | None = None,
    timeout: float | None = None,
    resource_runtime: Any = None,
    outcomes: dict[str, str] | None = None,
) -> int:
    """Reconcile and persist late replies for the Chat owner; returns inserts.

    ``outcomes`` (optional) receives the per-operation result of this pass, so the
    window-expiry sweep can tell a saved reply from one that must be dead-lettered.
    """

    if config is None or session is None:
        return 0
    owner_id = str(getattr(session, "user_id", "") or "")
    if not owner_id or str(requester_id or "") != owner_id:
        return 0
    settings, _problem = resolve_grok_bot_chat_settings(config)
    if settings is None or settings.binding_for(owner_id) is None:
        return 0
    if not Path(settings.receipt_store_path).exists():
        return 0
    chat_id = str(getattr(session, "id", "") or "")
    store = GrokBotReceiptStore(settings.receipt_store_path)
    mark_stage(RecoveryStage.REPOSITORY_LOAD)
    if await asyncio.to_thread(store.get_chat, chat_id) is None:
        return 0
    # The native transport opens the agent-link journal (SQLite) when it is
    # built, so construct the service off the event loop as well.
    service = await asyncio.to_thread(service_factory or _default_service, settings, store)
    lease = _RecoveryServiceLease(service)
    worker = asyncio.get_running_loop().run_in_executor(
        None, lease.run, owner_id, chat_id
    )
    # Retrieve a late exception even if the request times out or is cancelled.
    def observe_worker(future: asyncio.Future[Any]) -> None:
        if not future.cancelled():
            error = future.exception()
            if error is not None:
                logger.warning(
                    "Grok Bot recovery thread failed: exception_type=%s",
                    type(error).__name__,
                )

    worker.add_done_callback(observe_worker)
    try:
        try:
            wait_timeout = (
                RECOVERY_REQUEST_TIMEOUT_SECONDS if timeout is None else timeout
            )
            mark_stage(RecoveryStage.OBSERVATION)
            replies = await asyncio.wait_for(asyncio.shield(worker), wait_timeout)
        except asyncio.TimeoutError:
            mark_stage(RecoveryStage.FALLBACK)
            replies = await asyncio.to_thread(service.pending_deliveries, owner_id, chat_id)
        try:
            if resource_runtime is None:
                from src.memory.database import get_database_manager
                from src.services.shared_resources.runtime import SharedResourceRuntime
                resource_runtime = SharedResourceRuntime(get_database_manager().get_session)
            await _release_terminal_grok_operations(config, resource_runtime, store, owner_id, chat_id, settings)
        except Exception:
            logger.info("Grok Bot shared resource recovery unavailable")
        inserted = await _deliver_replies(
            replies, store=store, service=service, repository=repository,
            owner_id=owner_id, chat_id=chat_id, outcomes=outcomes,
        )
        return inserted
    except (GrokBotChatError, GrokBotChatUnavailable) as error:
        logger.info("Grok Bot Chat history recovery skipped: %s", error.code)
        return 0
    finally:
        # Mark the consumer finished even on cancellation. If the native call
        # is still running, its thread performs the eventual close itself.
        close = lease.consumer_finished()
        if close is not None:
            _submit_service_close(close)


# --- dead letters --------------------------------------------------------------
#
# A dead letter is a reply fragment that the recovery could not place in its
# owner's Chat.  The fragment text stays in the receipt store, so a dead letter
# can be re-recovered (placed again, idempotently, into the same owner's Chat
# without contacting Grok) or dismissed by its owner with a recorded note.
# Every operation below is confined to one owner and never moves a fragment to
# another Chat; all receipt-store I/O runs on a worker thread.


def _dead_letter_store(config: Any) -> GrokBotReceiptStore | None:
    settings, problem = resolve_grok_bot_chat_settings(config)
    if settings is None:
        code = problem.code if problem is not None else "BINDING_NOT_CONFIGURED"
        raise GrokBotChatUnavailable(code, "Grok Bot Chat が設定されていません。")
    if not Path(settings.receipt_store_path).exists():
        return None
    return GrokBotReceiptStore(settings.receipt_store_path)


def _public_dead_letter(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "operation_id": row["operation_id"],
        "fragment_sha256": row["fragment_sha256"],
        "chat_id": row["chat_id"],
        "turn_key": row["turn_key"],
        "reason": row["reason"],
        "attempts": int(row.get("attempts") or 0),
        "first_seen_at": row.get("first_seen_at"),
        "last_seen_at": row.get("last_seen_at"),
        "resolved_at": row.get("resolved_at"),
        "resolution": row.get("resolution"),
        "resolution_note": row.get("resolution_note"),
    }


async def _open_count(store: GrokBotReceiptStore, owner_id: str) -> int:
    return len(await asyncio.to_thread(store.list_undeliverable, owner_id=owner_id))


async def list_grok_dead_letters(
    config: Any,
    *,
    owner_id: str,
    chat_id: str | None = None,
    include_resolved: bool = False,
    operation_id: str | None = None,
    reason: str | None = None,
) -> list[dict[str, Any]]:
    """This owner's dead letters (open ones unless ``include_resolved``).

    The optional filters are the same ones a dismissal accepts, so a listing
    previews exactly the dead letters that call would resolve.
    """

    store = _dead_letter_store(config)
    if store is None or not owner_id:
        return []
    rows = await asyncio.to_thread(
        store.list_undeliverable,
        owner_id=owner_id, chat_id=chat_id, include_resolved=include_resolved,
        operation_id=operation_id, reason=reason,
    )
    return [_public_dead_letter(row) for row in rows]


async def _owned_chat_session(repository: Any, owner_id: str, chat_id: str) -> Any:
    try:
        uuid.UUID(chat_id)
    except (TypeError, ValueError, AttributeError):
        return None
    try:
        session = await repository.get_session_by_id(chat_id)
    except ValueError:
        return None
    if (
        session is None
        or str(getattr(session, "user_id", "")) != owner_id
        or getattr(session, "deleted_at", None) is not None
    ):
        return None
    return session


async def _retry_dead_letter_operation(
    store: GrokBotReceiptStore,
    repository: Any,
    *,
    owner_id: str,
    chat_id: str,
    operation_id: str,
    turn_key: str,
    digests: list[str],
) -> dict[str, Any]:
    """Place one operation's dead-lettered fragments again; returns its outcome."""

    async def keep(shas: list[str], reason: str) -> None:
        if shas:
            await asyncio.to_thread(
                store.record_undeliverable,
                owner_id=owner_id, chat_id=chat_id, operation_id=operation_id,
                turn_key=turn_key, fragment_shas=shas, reason=reason,
            )

    outcome: dict[str, Any] = {
        "operation_id": operation_id, "chat_id": chat_id,
        "redelivered": 0, "retained": 0, "not_applicable": 0, "reason": None,
    }
    if not is_chat_session_id(chat_id):
        # An external, non-Chat receipt never had a Chat to place it in.
        closed = await asyncio.to_thread(
            store.close_external_dead_letters, owner_id=owner_id, operation_id=operation_id
        )
        outcome.update(not_applicable=int(closed), reason=DEAD_LETTER_NOT_APPLICABLE)
        return outcome
    record = await asyncio.to_thread(store.get_operation, operation_id)
    if record is None or record.get("owner_id") != owner_id or record.get("chat_id") != chat_id:
        await keep(digests, "operation_missing")
        outcome.update(retained=len(digests), reason="operation_missing")
        return outcome
    texts = {_sha256(item): item for item in _record_fragments(record)}
    present = [digest for digest in digests if digest in texts]
    missing = [digest for digest in digests if digest not in texts]
    await keep(missing, "fragment_missing")
    outcome["retained"] = len(missing)
    if missing:
        outcome["reason"] = "fragment_missing"
    if not present:
        return outcome
    if await _owned_chat_session(repository, owner_id, chat_id) is None:
        await keep(present, "chat_not_session")
        outcome.update(retained=outcome["retained"] + len(present), reason="chat_not_session")
        return outcome
    reply = GrokBotRecoveredReply(
        operation_id=operation_id,
        turn_key=str(record.get("turn_key") or turn_key),
        fragments=tuple(texts[digest] for digest in present),
        fragment_shas=tuple(present),
        response_truncated=bool(record.get("response_truncated")),
        remote_terminal=record.get("remote_terminal_status") or "unsupported",
        remote_terminal_supported=bool(record.get("remote_terminal_supported")),
        completion_status=record.get("completion_status") or "unknown",
    )
    placement_failure: list[str] = []

    async def dead_letter(reason: str) -> None:
        placement_failure.append(reason)

    persisted = await _persist_reply(repository, chat_id, reply, dead_letter=dead_letter)
    already_saved = persisted or (
        await _message_or_none(repository, reply.message_id) is not None
    )
    if not already_saved:
        pending_row, _reason = await _turn_row(repository, chat_id, reply.turn_key)
        already_saved = (
            pending_row is not None
            and str(getattr(pending_row, "role", "")) == "assistant"
            and str(getattr(pending_row, "content", "") or "")
            == sanitize_assistant_display_text(reply.text)
        )
    if not already_saved:
        reason = placement_failure[-1] if placement_failure else "turn_row_missing"
        await keep(present, reason)
        outcome.update(retained=outcome["retained"] + len(present), reason=reason)
        return outcome
    await asyncio.to_thread(
        store.record_delivered,
        operation_id, owner_id=owner_id, chat_id=chat_id, fragment_shas=present,
    )
    resolved = await asyncio.to_thread(
        store.resolve_undeliverable, operation_id, present, "redelivered"
    )
    outcome["redelivered"] = int(resolved)
    return outcome


async def retry_grok_dead_letters(
    config: Any,
    *,
    owner_id: str,
    repository: Any,
    chat_id: str | None = None,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Re-recover this owner's open dead letters into their own Chats.

    Idempotent: a fragment already in the Chat is resolved without a second
    row, and a resolved dead letter is not touched again.  A fragment that
    still cannot be placed stays open with its current reason (and one more
    attempt).  Grok is never contacted; only stored receipt text is placed.
    """

    store = _dead_letter_store(config)
    result: dict[str, Any] = {
        "redelivered": 0, "retained": 0, "not_applicable": 0, "operations": [], "open_remaining": 0,
    }
    if store is None or not owner_id:
        return result
    rows = await asyncio.to_thread(
        store.list_undeliverable, owner_id=owner_id, chat_id=chat_id, operation_id=operation_id,
    )
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault((str(row["chat_id"]), str(row["operation_id"])), []).append(row)
    for (letter_chat, letter_operation), letters in sorted(groups.items()):
        digests = [str(row["fragment_sha256"]) for row in letters]
        try:
            outcome = await _retry_dead_letter_operation(
                store, repository, owner_id=owner_id, chat_id=letter_chat,
                operation_id=letter_operation, turn_key=str(letters[0]["turn_key"]), digests=digests,
            )
        except Exception as error:
            # The dead letter stays open and unchanged; nothing was resolved.
            logger.warning(
                "Grok Bot dead letter re-recovery skipped: exception_type=%s",
                type(error).__name__,
            )
            outcome = {"operation_id": letter_operation, "chat_id": letter_chat,
                       "redelivered": 0, "retained": len(digests), "not_applicable": 0,
                       "reason": "error"}
        result["operations"].append(outcome)
        result["redelivered"] += outcome["redelivered"]
        result["retained"] += outcome["retained"]
        result["not_applicable"] += outcome["not_applicable"]
    result["open_remaining"] = await _open_count(store, owner_id)
    logger.info(
        "Grok Bot dead letter re-recovery: operations=%d redelivered=%d retained=%d not_applicable=%d open_remaining=%d",
        len(groups), result["redelivered"], result["retained"], result["not_applicable"],
        result["open_remaining"],
    )
    return result


async def dismiss_grok_dead_letters(
    config: Any,
    *,
    owner_id: str,
    note: str,
    chat_id: str | None = None,
    operation_id: str | None = None,
    fragment_sha256: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Resolve this owner's open dead letters as dismissed, keeping the note.

    The receipt text is not deleted.  The worker's ``dead_letters_open`` total
    drops by the number resolved here.
    """

    store = _dead_letter_store(config)
    if store is None or not owner_id:
        return {"dismissed": 0, "open_remaining": 0}
    dismissed = await asyncio.to_thread(
        store.dismiss_undeliverable,
        owner_id=owner_id, note=note, chat_id=chat_id, operation_id=operation_id,
        fragment_shas=[fragment_sha256] if fragment_sha256 is not None else None,
        reason=reason,
    )
    remaining = await _open_count(store, owner_id)
    logger.info(
        "Grok Bot dead letters dismissed: dismissed=%d open_remaining=%d", dismissed, remaining,
    )
    return {"dismissed": int(dismissed), "open_remaining": remaining}
