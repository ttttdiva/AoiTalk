"""The lasting conversation can open a work chat, read it and speak there as AoiDots."""
from __future__ import annotations

from hashlib import sha256
from typing import Any
import uuid

from sqlalchemy import or_, select

from src.aoidots import state
from src.api.schemas import chats as shapes
from src.memory.models import ChatMember, ConversationMessage, ConversationSession
from src.services import aoidots_owner_words as words

from . import owner, people, rules, shape, store
from .engine import engine


def link(chat: shapes.ChatRow) -> dict:
    return {"type": "chat", "id": chat.id, "title": "このPCだけの仕事" if chat.local else chat.title}


async def addressed(server: Any, text: str) -> dict | None:
    """Only an address in the owner's own words. Names in a linked document are not addresses."""
    from src.aoidots.desk import _DESK_MENTION_RE

    plain = _DESK_MENTION_RE.sub(" ", text)
    if "@" not in plain and "＠" not in plain:
        return None
    choices = await people.choices(server)
    names = {item.handle: {"model": item.id} for item in choices.models if not item.disabled_by}
    names.update({item.handle: {"assignee": item.id} for item in choices.members if not item.disabled_by})
    found, _ = rules.mentions(plain, [*names, "AoiDots"])
    if not found or found[0].casefold() == "aoidots" or names[found[0]].get("assignee") == "aoidots":
        return None
    return names[found[0]]


async def direct(server: Any, user: str, message: dict) -> dict:
    """The same persisted owner message names both the start and its single reply, also after a restart."""
    text, conversation = message["content"], message["_session_id"]
    wish = shapes.ChatStart(text=text, folder=words.folder(text), client_message_id=f"desk:{message['id']}",
                            refs=message.get("refs") or [], attachments=message.get("attachments") or [], **message["_named"])
    chat = await owner.start(server, uuid.UUID(user), wish, source="desk_mention", origin=conversation)
    request = message["client_message_id"]
    return await state.post_assistant_message(
        server, user, "チャットを始めました。", cards=[link(chat)], target_session_id=conversation,
        client_message_id=state.response_message_key("reply", request), reply_to_client_message_id=request)


async def _sources(board: Any, user: uuid.UUID, conversation: str, chosen: list[str], current: str | None) -> list[dict]:
    """Copy only the selected user's own messages, in order, including what they pointed to."""
    ids = {uuid.UUID(value) for value in chosen}
    if current:
        ids.add(uuid.UUID(current))
    query = select(ConversationMessage).join(ConversationSession, ConversationMessage.session_id == ConversationSession.id).where(
        ConversationSession.id == uuid.UUID(conversation), ConversationSession.user_id == str(user),
        ConversationSession.context["surface"].as_string() == state.SURFACE,
        ConversationSession.deleted_at.is_(None), ConversationMessage.role == "user",
        ConversationMessage.deleted_at.is_(None), ConversationMessage.is_active_branch.is_(True))
    wanted = ConversationMessage.id.in_(ids)
    if not current:
        # A CLI tool runs outside bind_turn. A later direct mention belongs to a different chat.
        latest = query.with_only_columns(ConversationMessage.id).where(
            ConversationMessage.message_metadata["named"].as_string().is_(None)
        ).order_by(ConversationMessage.created_at.desc(), ConversationMessage.id.desc()).limit(1).correlate(None)
        wanted = or_(wanted, ConversationMessage.id == latest.scalar_subquery())
    query = query.where(wanted).order_by(ConversationMessage.created_at, ConversationMessage.id)
    async with board.session() as db:
        found = [state._message_dict(row) for row in (await db.scalars(query)).all()]
    if not found or ids - {uuid.UUID(item["id"]) for item in found}:
        raise LookupError("この会話で本人が書いた発言を指定してください。")
    return found


async def _say(runtime: Any, user: uuid.UUID, ident: uuid.UUID, wish: shapes.ChatSay) -> dict:
    """A desk is an outside speaker. It never consumes a worker slot or impersonates the owner."""
    async with runtime.board.session() as db:
        chat = await store.load(db, user, ident, lock=True)
        previous = await chat.previous(db, wish.client_message_id)
        if previous is not None:
            message, = await shape.messages(db, chat, [previous])
            return message.model_dump(exclude_none=True)
        speaker = next((m for m in chat.members if m.kind == "aoidots" or (m.options or {}).get("desk")), None)
        if speaker is None:
            speaker = ChatMember(id=uuid.uuid4(), chat_id=chat.id, kind="window", writes=False, options={"desk": True},
                                 handle=rules.handle_for("AoiDots", (m.handle for m in chat.members)))
            db.add(speaker)
            await db.flush()
            chat.members.append(speaker)
        row = await store.write(db, chat, speaker, wish.text, client_message_id=wish.client_message_id,
                                refs=[ref.model_dump(exclude_none=True) for ref in wish.refs])
        message, = await shape.messages(db, chat, [row])
        summary, = await shape.rows(db, [chat])
        await db.commit()
    runtime.wake()
    await store.publish(runtime.server, user, shapes.event("chat.message", chat_id=summary.id, message=message),
                        shapes.event("chat.changed", chat_id=summary.id, chat=summary))
    return message.model_dump(exclude_none=True)


def chats_tool(host: Any) -> Any:
    from src.tools.core import ToolDefinition, ToolParam
    from src.services.aoidots_external import ASSIGNEES, LABELS, UNMEASURED
    from src.services.turn_context import get_turn_context

    async def run(action: str, chat_id: str = "", title: str = "", message_ids: list[str] | None = None,
                  task_id: str = "", project_id: str = "", folder: str = "", assignee: str = "", limited: bool = False,
                  text: str = "", refs: list[dict] | None = None, before: str = "", query: str = "") -> dict:
        turn = get_turn_context()
        conversation = getattr(host, "conversation", None) or turn.session_id
        if not conversation or turn.card_id:
            raise ValueError("本人との会話の中でだけ使えます。")
        runtime, user = engine(), uuid.UUID(str(host.owner))
        server = runtime.server
        if action == "list":
            rows = await owner.rows(server, user, words=query, before=before or None)
            if not getattr(host, "local", False):
                rows.chats = [row for row in rows.chats if not row.local]
            return rows.model_dump(exclude_none=True)
        if action == "start":
            current = turn.message_id if turn.session_id == conversation else None
            found = await _sources(runtime.board, user, conversation, message_ids or [], current)
            original = "\n\n".join(item["content"] for item in found)
            named = words.nominated(original, assignee) if assignee else ""
            if limited and named in UNMEASURED:
                raise ValueError(f"{LABELS[named]} は使用量を測れないため、上限のある依頼を渡せません。")
            key = ":".join([*(item["id"] for item in found), task_id, project_id, title.strip()])
            pointed = [r for item in found for r in item.get("refs") or []]
            for ref in refs or []:
                if ref not in pointed:
                    pointed.append(ref)
            wish = shapes.ChatStart(
                text=original, title=title or None, client_message_id="desk:" + sha256(key.encode()).hexdigest(),
                folder=folder or words.folder(original), task_id=task_id or None, project_id=project_id or None,
                assignee=named if named in ASSIGNEES else None, model=named if named and named not in ASSIGNEES else None,
                refs=pointed,
                attachments=[a for item in found for a in item.get("attachments") or []])
            return link(await owner.start(server, user, wish, source="desk", origin=conversation))
        if action not in ("stop", "read", "say") or not chat_id:
            raise ValueError("操作とチャットのIDを指定してください。")
        ident = uuid.UUID(chat_id)
        if action == "stop":
            stopped = await owner.stop(server, user, ident)
            if stopped.local and not getattr(host, "local", False):
                return {"id": stopped.id, "status": stopped.status}
            return stopped.model_dump(exclude_none=True)
        if action == "read":
            detail = await owner.detail(server, user, ident)
            if detail.local and not getattr(host, "local", False):
                raise ValueError("このチャットはこのPCの中でだけ読めます。")
            page = await owner.messages(server, user, ident, before=before or None)
            return {"chat": detail.model_dump(exclude_none=True), **page.model_dump(exclude_none=True)}
        key = f"{conversation}:{turn.message_id or turn.attempt_id or turn.tool_call_id}:{text}:{refs}"
        return await _say(runtime, user, ident, shapes.ChatSay(
            text=text, refs=refs or [], client_message_id="desk:" + sha256(key.encode()).hexdigest()))

    return ToolDefinition(
        name="chats", function=run, is_async=True, side_effect="writes", owner="aoidots",
        description="普段は会話の中で作業する。本人が頼んだ時、長い仕事、並べたい仕事だけチャットを始める。本人の発言をそのまま写す。結果は会話に届く。",
        parameters=[
            ToolParam("action", "string", "start=始める、list=一覧、read=読む、say=AoiDotsとして話す、stop=止める",
                      enum=["start", "list", "read", "say", "stop"]),
            ToolParam("chat_id", "string", "read・say・stopのチャットID", required=False),
            ToolParam("title", "string", "startの短い題名", required=False),
            ToolParam("message_ids", "array", "startで今回の依頼に添える条件を本人が書いた発言のID", required=False,
                      schema={"type": "array", "items": {"type": "string"}}),
            ToolParam("task_id", "string", "既存のタスクを進める時のID", required=False),
            ToolParam("project_id", "string", "プロジェクトのID", required=False),
            ToolParam("folder", "string", "作業フォルダの絶対パス", required=False),
            ToolParam("assignee", "string", "本人が指名した担当やモデルだけ。このPCだけならlocal_llm", required=False),
            ToolParam("limited", "boolean", "使用量や金額の上限がある時", required=False),
            ToolParam("text", "string", "sayの発言。すぐ読んでほしい担当には@名前を付ける", required=False),
            ToolParam("refs", "array", "start・sayで関連する参照だけ", required=False,
                      schema={"type": "array", "items": {
                          "type": "object", "required": ["kind", "label"], "properties": {
                              "kind": {"type": "string", "enum": ["file", "diff", "image", "screen", "doc", "task", "message", "link"]},
                              "label": {"type": "string", "description": "画面に出す短い名前"},
                              "path": {"type": "string", "description": "file・diff・imageの場所"},
                              "line": {"type": "integer", "description": "file・diffの行"},
                              "made_id": {"type": "string", "description": "diff・image・screenの作った物のID"},
                              "node_id": {"type": "string", "description": "docのID"},
                              "task_id": {"type": "string", "description": "taskのID"},
                              "chat_id": {"type": "string", "description": "messageのチャットID"},
                              "message_id": {"type": "string", "description": "messageの発言ID"},
                              "url": {"type": "string", "description": "linkのURL"}}}}),
            ToolParam("query", "string", "listで探す言葉", required=False),
            ToolParam("before", "string", "list・readでこれより前を読むID", required=False),
        ])


def talk_tool(user: Any, conversation: str) -> Any:
    from types import SimpleNamespace

    return chats_tool(SimpleNamespace(owner=user, conversation=conversation))
