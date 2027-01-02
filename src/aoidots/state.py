"""The AoiDots desk's conversations.

The resident thread is an ordinary ConversationSession whose
context["surface"] == "aoidots".  No DB migration is required.
All access is duck-typed against ``server`` so unit tests can use fakes.
"""
from __future__ import annotations

import logging
import asyncio
import uuid
from weakref import WeakValueDictionary
from datetime import datetime, timezone
from typing import Any

from src.features import Features

logger = logging.getLogger(__name__)

SURFACE = "aoidots"
CHARACTER_NAME = "AoiDots"

# A resident thread is owner-scoped, so two WebUI requests which arrive before
# the first thread has been committed must share the same creation critical
# section.  The loop id is part of the key because FastAPI's test transport
# and some deployment adapters can execute requests on different event loops.
# Locks are short-lived and are pruned after the last waiter releases them.
_THREAD_LOCKS: WeakValueDictionary[tuple[int, str, int], asyncio.Lock] = WeakValueDictionary()


def _thread_lock(server: Any, owner_user_id: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = (id(server), str(owner_user_id), id(loop))
    lock = _THREAD_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _THREAD_LOCKS[key] = lock
    return lock


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        v = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


async def _open_session(server: Any):
    """Return a DB session trying server db manager then global manager."""
    manager = getattr(server, "_db_manager", None) or getattr(server, "db_manager", None)
    if manager is not None and hasattr(manager, "get_session"):
        session = manager.get_session()
        if hasattr(session, "__await__"):
            session = await session
        return session
    from src.memory.database import get_db_session

    ctx = await get_db_session()
    # get_db_session returns an async context manager in this codebase.
    if hasattr(ctx, "__aenter__"):
        session = await ctx.__aenter__()
        session._aoidots_ctx = ctx  # type: ignore[attr-defined]
        return session
    return ctx


async def _close_session(session: Any) -> None:
    ctx = getattr(session, "_aoidots_ctx", None)
    try:
        if ctx is not None:
            await ctx.__aexit__(None, None, None)
        elif hasattr(session, "close"):
            result = session.close()
            if hasattr(result, "__await__"):
                await result
    except Exception:
        logger.debug("aoidots session close failed", exc_info=True)


def _is_aoidots_session(row: Any) -> bool:
    ctx = getattr(row, "context", None) or {}
    return isinstance(ctx, dict) and ctx.get("surface") == SURFACE


def _message_dict(row: Any) -> dict:
    meta = getattr(row, "message_metadata", None) or {}
    if not isinstance(meta, dict):
        meta = {}
    reply_ids = meta.get("reply_to_client_message_ids")
    content, files = getattr(row, "content", "") or "", meta.get("attachments") or None
    if files:
        from src.services.aoidots_files import words

    return {
        "id": str(getattr(row, "id")),
        "role": getattr(row, "role", ""),
        "content": (words(content) + meta.get("trailing", "")) if files else content,
        "refs": meta.get("refs"),
        "_named": meta.get("named"),
        "attachments": files,
        "kind": meta.get("kind", "message"),
        "client_message_id": getattr(row, "client_message_id", None) or meta.get("client_message_id"),
        "created_at": _iso(getattr(row, "created_at", None)),
        "reply_to_client_message_id": meta.get("reply_to_client_message_id"),
        "reply_to_client_message_ids": list(reply_ids) if isinstance(reply_ids, list) and reply_ids else None,
        "cards": meta.get("cards"),
        "model": meta.get("model"),
        "_session_id": str(row.session_id) if getattr(row, "session_id", None) else None,
        "_told": content,
    }


class AoiDotsThreadNotFound(LookupError):
    pass


async def _check_thread(session: Any, session_id: str, owner_user_id: str, *, lock: bool = False) -> Any:
    from src.memory.models.conversations import ConversationSession

    thread = await session.get(ConversationSession, uuid.UUID(session_id), with_for_update=lock)
    if (not _is_aoidots_session(thread) or thread.user_id != str(owner_user_id)
            or getattr(thread, "deleted_at", None) is not None):
        raise AoiDotsThreadNotFound("AoiDots の会話が見つかりません。")
    return thread


async def thread_context(server: Any, owner_user_id: str, session_id: str) -> dict:
    session = await _open_session(server)
    try:
        thread = await _check_thread(session, session_id, owner_user_id)
        return dict(thread.context or {})
    finally:
        await _close_session(session)


async def set_thread_setting(server: Any, owner_user_id: str, session_id: str, key: str, value: Any) -> None:
    """Store (or with ``None`` remove) one setting of one resident conversation."""
    session = await _open_session(server)
    try:
        thread = await _check_thread(session, session_id, owner_user_id, lock=True)
        context = dict(thread.context or {})
        if value is None:
            context.pop(key, None)
        else:
            context[key] = value
        thread.context = context
        await session.commit()
    finally:
        await _close_session(session)


async def request_thread(server: Any, owner_user_id: str, request_key: str) -> str | None:
    """Find the original send for legacy clients that omit session_id on retry."""
    from sqlalchemy import select
    from src.memory.models.conversations import ConversationMessage, ConversationSession

    session = await _open_session(server)
    try:
        found = await session.scalar(select(ConversationSession.id).join(
            ConversationMessage, ConversationMessage.session_id == ConversationSession.id,
        ).where(
            ConversationSession.user_id == str(owner_user_id), ConversationSession.deleted_at.is_(None),
            ConversationSession.context["surface"].as_string() == SURFACE,
            ConversationMessage.role == "user", ConversationMessage.client_message_id == request_key,
        ).order_by(ConversationMessage.created_at.desc()).limit(1))
        return str(found) if found else None
    finally:
        await _close_session(session)


class AoiDotsThread:
    """Owner-scoped resident conversation thread."""

    @staticmethod
    async def create_thread(server: Any, owner_user_id: str) -> str:
        async with _thread_lock(server, owner_user_id):
            return await _create_thread_unlocked(server, owner_user_id)

    @staticmethod
    async def list_messages(server: Any, owner_user_id: str, *, limit: int = 100,
                            session_id: str | None = None,
                            through_message_id: str | None = None,
                            include_reactions: bool = False,
                            separate_reports: bool = False) -> tuple[str, list[dict]]:
        """The screen keeps room for the conversation even when many results arrive at once."""
        selected_id = session_id or await get_or_create_thread(server, owner_user_id)
        session = await _open_session(server)
        try:
            from sqlalchemy import desc, select, tuple_

            from src.memory.models.conversations import ConversationMessage

            sid = uuid.UUID(selected_id)
            if session_id:
                await _check_thread(session, selected_id, owner_user_id)
            stmt = (select(ConversationMessage)
                .where(
                    ConversationMessage.session_id == sid,
                    ConversationMessage.deleted_at.is_(None),
                    ConversationMessage.is_active_branch.is_(True),
                )
                .order_by(desc(ConversationMessage.created_at), desc(ConversationMessage.id))
                .limit(limit)
            )
            if through_message_id:
                anchor = await session.get(ConversationMessage, uuid.UUID(through_message_id))
                if anchor is None or anchor.session_id != sid:
                    return selected_id, []
                stmt = stmt.where(tuple_(ConversationMessage.created_at, ConversationMessage.id)
                                  <= tuple_(anchor.created_at, anchor.id))
            if separate_reports:
                kind = ConversationMessage.message_metadata["kind"].as_string()
                ids = stmt.with_only_columns(ConversationMessage.id).correlate(None)
                replies = ids.where(kind.is_distinct_from("report"))
                reports = ids.where(kind == "report")
                stmt = stmt.limit(None).where(
                    ConversationMessage.id.in_(replies) | ConversationMessage.id.in_(reports))
            rows = list(reversed((await session.execute(stmt)).scalars().all()))
            messages = [_message_dict(r) for r in rows]
            if include_reactions:
                for row, message in zip(rows, messages):
                    meta = row.message_metadata
                    if isinstance(meta, dict) and "reactions" in meta:
                        message["metadata"] = {"reactions": meta["reactions"]}
            return selected_id, await _enrich(session, owner_user_id, messages)
        finally:
            await _close_session(session)


async def _create_thread_unlocked(server: Any, owner_user_id: str) -> str:
    from sqlalchemy import select

    from src.memory.models.conversations import ConversationSession

    session = await _open_session(server)
    try:
        # Deactivate previous active AoiDots threads for this owner before creating a new one.
        existing = (await session.execute(
            select(ConversationSession).where(
                ConversationSession.user_id == str(owner_user_id),
                ConversationSession.is_active.is_(True),
                ConversationSession.deleted_at.is_(None),
            )
        )).scalars().all()
        for prev in existing:
            if getattr(prev, "user_id", None) == str(owner_user_id) and _is_aoidots_session(prev):
                prev.is_active = False

        row = ConversationSession(
            user_id=str(owner_user_id),
            character_name=CHARACTER_NAME,
            title="AoiDots",
            context={"surface": SURFACE},
            is_active=True,
        )
        session.add(row)
        await session.commit()
        return str(row.id)
    finally:
        await _close_session(session)


async def get_or_create_thread(server: Any, owner_user_id: str) -> str:
    from sqlalchemy import desc, select

    from src.memory.models.conversations import ConversationSession

    lock = _thread_lock(server, owner_user_id)
    async with lock:
        session = await _open_session(server)
        try:
            rows = (await session.execute(
                select(ConversationSession)
                .where(ConversationSession.user_id == str(owner_user_id),
                       ConversationSession.is_active.is_(True),
                       ConversationSession.deleted_at.is_(None))
                .order_by(desc(ConversationSession.last_activity))
                .limit(50)
            )).scalars().all()
            for row in rows:
                if (
                    getattr(row, "user_id", None) == str(owner_user_id)
                    and getattr(row, "is_active", True) is True
                    and getattr(row, "deleted_at", None) is None
                    and _is_aoidots_session(row)
                ):
                    return str(row.id)
        finally:
            await _close_session(session)
        return await _create_thread_unlocked(server, owner_user_id)


async def append_message_with_status(
    server: Any,
    owner_user_id: str,
    *,
    role: str,
    content: str,
    kind: str = "message",
    client_message_id: str | None = None,
    message_id: str | None = None,
    target_session_id: str | None = None,
    reply_to_client_message_id: str | None = None,
    reply_to_client_message_ids: list[str] | None = None,
    cards: list[dict] | None = None,
    model: str | None = None,
    attachments: list[dict] | None = None,
    refs: list[dict] | None = None,
    named: dict | None = None,
    trailing: str = "",
) -> tuple[dict, bool]:
    """Persist a message via ConversationRepository (with idempotency replay flag)."""
    from src.memory.conversation_repository import ConversationRepository

    session_id = target_session_id or await get_or_create_thread(server, owner_user_id)
    session = await _open_session(server)
    unique_reply_ids = list(dict.fromkeys(
        item for item in (reply_to_client_message_ids or ()) if isinstance(item, str) and item
    ))
    if reply_to_client_message_id and unique_reply_ids and reply_to_client_message_id not in unique_reply_ids:
        unique_reply_ids.insert(0, reply_to_client_message_id)
    meta = {"kind": kind, "surface": SURFACE, "reply_to_client_message_id": reply_to_client_message_id,
            **({"reply_to_client_message_ids": unique_reply_ids} if len(unique_reply_ids) > 1 else {}),
            **({"cards": cards} if cards else {}), **({"model": model} if model else {}),
            **({"refs": refs} if refs else {}), **({"named": named} if named else {}),
            **({"trailing": trailing} if trailing else {}),
            **({"attachments": attachments} if attachments else {})}
    try:
        async def active_thread(tx_session):
            thread = await _check_thread(tx_session, session_id, owner_user_id, lock=True)
            return thread.is_active

        if role != "user":
            await _check_thread(session, session_id, owner_user_id)
        repo = ConversationRepository(session)
        if client_message_id:
            meta["client_message_id"] = client_message_id
        row = await repo.add_message(
            session_id,
            role,
            content,
            message_id=message_id,
            metadata=meta,
            sender_type="aoidots" if role == "assistant" else "user",
            authorize_in_transaction=active_thread if role == "user" else None,
        )
        replayed = bool(getattr(row, "_idempotency_replayed", False))
        return _message_dict(row), replayed
    finally:
        await _close_session(session)


async def post_assistant_message(
    server: Any,
    owner_user_id: str,
    text: str,
    *,
    kind: str = "message",
    client_message_id: str | None = None,
    message_id: str | None = None,
    target_session_id: str | None = None,
    reply_to_client_message_id: str | None = None,
    reply_to_client_message_ids: list[str] | None = None,
    cards: list[dict] | None = None,
    model: str | None = None,
) -> dict:
    """Persist an AoiDots utterance and push it over WebSocket (contract shape)."""
    if kind not in ("message", "report"):
        kind = "message"
    message, replayed = await append_message_with_status(
        server,
        owner_user_id,
        role="assistant",
        content=text,
        kind=kind,
        client_message_id=client_message_id,
        message_id=message_id,
        target_session_id=target_session_id,
        reply_to_client_message_id=reply_to_client_message_id,
        reply_to_client_message_ids=reply_to_client_message_ids,
        cards=cards,
        model=model,
    )
    if replayed:
        return message
    session_id = message["_session_id"]
    shown = await _with_live_cards(server, str(owner_user_id), message)
    await publish(server, owner_user_id, {
        "type": "aoidots.message",
        "session_id": session_id,
        "message": {**{key: value for key, value in shown.items() if not key.startswith("_")},
                    "created_at": shown.get("created_at") or _now_iso()},
    })
    return message


async def publish(server: Any, owner: str, event: dict) -> None:
    """The standalone desk also streams in editions without work chats."""
    # edition:personal begin free-team
    if Features.autonomous_agent_runtime():
        from src.services.chats import store
        await store.publish(server, owner, event)
        return
    # edition:personal end free-team
    try:
        await server.manager.broadcast(event, user_id=str(owner))
    except (ConnectionError, RuntimeError):
        logger.debug("Desk disconnected", exc_info=True)


async def _enrich(session: Any, owner: str, messages: list[dict]) -> list[dict]:
    """Chat links keep only a title. Resolve older work ids, including folded ones, before showing them."""
    from .cards import enrich

    other = [{**msg, "cards": [ref for ref in msg.get("cards") or [] if isinstance(ref, dict) and ref.get("type") not in ("card", "chat")]}
             for msg in messages]
    shown = await enrich(session, owner, other)
    # edition:personal begin free-team
    if not Features.autonomous_agent_runtime():
        return shown
    from src.services.chats import store

    for msg, item in zip(messages, shown, strict=True):
        links = {}
        for ref in msg.get("cards") or []:
            if not isinstance(ref, dict) or not ref.get("id"):
                continue
            if ref.get("type") == "card":
                try:
                    chat = await store.load(session, owner, ref["id"])
                except (LookupError, ValueError):
                    continue
                ref = {"type": "chat", "id": str(chat.id), "title": chat.card.title}
            if ref.get("type") == "chat":
                links[ref["id"]] = {"type": "chat", "id": ref["id"], "title": ref.get("title") or ""}
        if links:
            item["cards"] = [*links.values(), *item.get("cards", [])]
    # edition:personal end free-team
    return shown


async def _with_live_cards(server: Any, owner_user_id: str, message: dict) -> dict:
    """Titles and states for the pushed copy of one message. The stored message is already safe."""
    if not message.get("cards"):
        return message
    try:
        session = await _open_session(server)
        try:
            return (await _enrich(session, owner_user_id, [message]))[0]
        finally:
            await _close_session(session)
    except Exception:
        logger.debug("aoidots card titles unavailable", exc_info=True)
    return message


def response_message_key(kind: str, request_key: str | None) -> str | None:
    """Use a separate persisted message key for each response to a request."""
    if not request_key:
        return None
    from hashlib import sha256

    return f"aoidots:{kind}:{sha256(request_key.encode('utf-8')).hexdigest()}"


# edition:personal begin free-team
async def save_permission(server, request, scopes):
    from src.memory.models import ConversationMessage
    from src.services.chats import asks, store

    labels = {"once": "今回だけ許可", "session": "この会話で許可", "always": "常に許可", "deny": "許可しない"}
    choices = [{"id": scope, "label": labels.get(scope, scope)} for scope in (*scopes, "deny")]
    target = {"kind": "permission", "prompt": request.request_id}
    async with store.session(server) as db:
        thread = await _check_thread(db, request.session_id, request.user_id, lock=True)
        row, changed = await asks._open(db, thread, None, f"desk:permission:{request.request_id}",
                                        kind="permission", question=request.description or "この操作を許可しますか？",
                                        about=request.tool_name, choices=choices, target=target, refs=[])
        if changed:
            question = ConversationMessage(id=uuid.uuid4(), session_id=thread.id, role="assistant", content=row.question,
                                           message_metadata={"kind": "ask", "ask_id": str(row.id)})
            db.add(question)
            thread.message_count = (thread.message_count or 0) + 1
            thread.last_activity = datetime.now(timezone.utc).replace(tzinfo=None)
            row.target = {**target, "question_id": str(question.id)}
        await db.commit()
    if changed:
        await asks.told(server, row)


def confirmation_answer(db, thread, row, words, attachments):
    from src.memory.models import ConversationMessage

    message = ConversationMessage(session_id=thread.id, role="user", content=words,
                                  client_message_id=f"aoidots:answer:{row.id}:{row.version}",
                                  message_metadata={"kind": "answer", "ask_id": str(row.id), "attachments": attachments})
    db.add(message)
    thread.message_count = (thread.message_count or 0) + 1
    thread.last_activity = datetime.now(timezone.utc).replace(tzinfo=None)
    return message


async def resume_confirmation(server, row, message, files):
    from src.api.routes.aoidots_routes import _desk
    from src.services import aoidots_files

    owner, session_id = str(row.owner_id), str(row.chat_id)
    target = row.target
    content = aoidots_files.told(row.answer, files)
    if target["kind"] == "permission":
        manager = getattr(server, "_external_llm_permission_manager", None)
        pending = manager._pending_requests.get(target["prompt"]) if manager else None
        if (manager and pending and pending.user_id == owner and pending.session_id == session_id
                and pending.future and not pending.future.done()):
            manager.handle_permission_response(target["prompt"], row.choice != "deny",
                                               scope="session" if row.choice == "session" else "once",
                                               requester_user_id=owner, requester_session_id=session_id)
            return
    desk = _desk(server)
    text = f"前の確認への答え\n{row.question}\n{content}"
    args: dict[str, Any] = dict(client_message_id=message.client_message_id, user_message_id=str(message.id), files=files)
    if not desk.steer_active_turn(session_id, text, **args):
        desk.start_turn(owner, text, session_id=session_id, **args)
# edition:personal end free-team
