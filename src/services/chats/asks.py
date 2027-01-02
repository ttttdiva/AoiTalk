"""Questions that only the owner can settle."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
import uuid

from pydantic import TypeAdapter
from sqlalchemy import String, and_, cast, or_, select
from starlette.exceptions import HTTPException

from src.aoidots import state
from src.api.schemas import chats as shapes
from src.memory.models import (
    ChatAsk, ChatDelivery, ChatMember, ChatTurn, ConversationMessage, ConversationSession,
    EngagementOpportunity, ExternalAction, ExternalConnection, KanbanCard, NotificationDelivery,
)
from src.services import aoidots_files, notification_chat

from . import engine, folders, rules, shape, store

_refs = TypeAdapter(list[shapes.Ref])


_COMPLETED = {"screen": "画面を開きました", "file": "ファイルを用意しました", "other": "やりました"}


def _choices(kind, choices, url, completed=""):
    if kind not in ("text", "choice", "login", "permission"):
        raise ValueError("質問の種類を指定してください")
    if completed and (kind != "text" or completed not in _COMPLETED or choices):
        raise ValueError("操作済みの返事は選択肢のない text だけに指定できます")
    if kind == "login" or url:
        address = urlsplit(url or "")
        if address.scheme not in ("https", "http") or not address.hostname or address.username is not None:
            raise ValueError("ログインするページのURLを指定してください")
    if kind == "permission" and not choices:
        choices = [{"id": "once", "label": "今回だけ許可"}, {"id": "deny", "label": "許可しない"}]
    if kind in ("choice", "permission"):
        if not 2 <= len(choices) <= 4:
            raise ValueError("選択肢は2〜4個にしてください")
    elif choices:
        raise ValueError("選択肢を付けられない質問です")
    elif kind == "login" or completed:
        label = "ログインしました" if kind == "login" else _COMPLETED[completed]
        choices = [{"id": "completed", "label": label}]
    rows = [shapes.AskChoice.model_validate(item) for item in choices]
    if len({item.id for item in rows}) != len(rows) or any(
        not item.label.strip() or not item.id.strip() or len(item.id) > 64 for item in rows
    ):
        raise ValueError("選択肢には重複しない番号と表示名が必要です")
    if sum(item.recommended for item in rows) > 1:
        raise ValueError("おすすめは1つまでにしてください")
    return [item.model_dump() for item in rows]


async def _open(db, thread, member_id, key, kind, question, about, choices, target, refs, *, completed=""):
    if not key.strip() or len(key) > 255 or not question.strip():
        raise ValueError("質問と識別子が必要です")
    if len(refs) > shapes.MAX_REFS:
        raise ValueError("参照が多すぎます")
    values = dict(member_id=member_id, kind=kind, question=question, about=about,
                  choices=_choices(kind, choices, target.get("url"), completed), target=target,
                  refs=[item.model_dump(exclude_none=True) for item in _refs.validate_python(refs)])
    # Lock the parent even for the first insert, when there is no question to lock yet.
    await db.scalar(select(ConversationSession.id).where(ConversationSession.id == thread.id).with_for_update())
    row = await db.scalar(select(ChatAsk).where(ChatAsk.chat_id == thread.id, ChatAsk.key == key)
                          .with_for_update().execution_options(populate_existing=True))
    if row is None:
        row = ChatAsk(owner_id=uuid.UUID(str(thread.user_id)), chat_id=thread.id, key=key, **values)
        db.add(row)
    else:
        # The link to the question message is assigned after the message has been written.
        if question_id := (row.target or {}).get("question_id"):
            values["target"] = {**target, "question_id": question_id}
        if row.state != "open" or all(getattr(row, name) == value for name, value in values.items()):
            return row, False
        for name, value in values.items():
            setattr(row, name, value)
        row.version += 1
    await db.flush()
    return row, True


async def ask(db: Any, chat: store.Chat, member: ChatMember | None, *, key: str, kind: str, question: str, about: str = "",
              choices: Sequence[dict[str, Any]] = (), url: str | None = None, refs: Sequence[dict[str, Any]] = (),
              completed: str = "") -> ChatAsk:
    if member and not chat.member(member.id):
        raise ValueError("このチャットの担当ではありません")
    row, changed = await _open(db, chat.session, member.id if member else None, key, kind, question, about,
                               choices, {"url": url} if url else {}, refs, completed=completed)
    if changed:
        message = await store.write(db, chat, member or store.NOTE, question, kind="ask",
                                    refs=row.refs, ask_id=row.id, wake=False)
        await db.flush()
        row.target = {**row.target, "question_id": str(message.id)}
        await db.flush()
    return row


async def withdraw(db: Any, chat_id: Any, *, member_id: Any = None, key: str | None = None) -> list[ChatAsk]:
    query = select(ChatAsk).where(ChatAsk.chat_id == chat_id, ChatAsk.state == "open")
    if member_id is not None:
        query = query.where(ChatAsk.member_id == member_id)
    if key is not None:
        query = query.where(ChatAsk.key == key)
    rows = list(await db.scalars(query.with_for_update().execution_options(populate_existing=True)))
    for row in rows:
        row.state = "withdrawn"
        row.version += 1
    await db.flush()
    return rows


def _owned(owner):
    surface = ConversationSession.context["surface"].as_string()
    return select(ChatAsk).join(ConversationSession, ConversationSession.id == ChatAsk.chat_id).outerjoin(
        KanbanCard, KanbanCard.chat_id == ChatAsk.chat_id
    ).where(ChatAsk.owner_id == owner, ConversationSession.user_id == str(owner),
            or_(surface == state.SURFACE, and_(surface == store.SURFACE, KanbanCard.owner_id == owner)),
            ConversationSession.deleted_at.is_(None), KanbanCard.folded_into.is_(None))


_ACTIONS = {
    "engagement.submit_application": "案件への応募",
    "media.publish_content": "SNSの公開",
    "media.update_content": "投稿の変更",
    "media.delete_content": "投稿の削除",
    "media.release_product": "商品の公開",
}


async def _external(db, owner, ident=None):
    # These actions require the original version, attachments and evidence on the operations screen.
    action, connection = ExternalAction, ExternalConnection
    actions = select(action.id, action.version, action.action_type, action.status, action.created_at,
                     action.opportunity_id, connection.display_name).join(connection, connection.id == action.connection_id).where(
        action.owner_user_id == owner, connection.owner_user_id == owner,
        action.status.in_(("proposed", "uncertain", "failed")), action.legacy_evidence_incomplete.is_(False))
    alert = NotificationDelivery
    login_alert = select(alert.id).where(
        alert.user_id == owner, alert.notification_type == "system_alert", alert.status == "delivered",
        alert.read_at.is_(None), alert.payload["kind"].as_string() == "crowdworks_scan_alert",
        alert.payload["reason_code"].as_string().in_(("skipped_browser_login_required", "browser_login_required")),
        alert.dedupe_key.like("crowdworks_scan:" + cast(connection.id, String) + ":%"),
    ).exists()
    logins = select(connection.id, connection.version, connection.display_name, connection.updated_at).where(
        connection.owner_user_id == owner, or_(login_alert, connection.auth_status.in_(
            ("expired", "invalid", "login_required", "reauth_required"))))
    if ident:
        actions, logins = actions.where(action.id == ident), logins.where(connection.id == ident)
    result = []
    rows = (await db.execute(actions)).all()
    pending = {row.id: row.opportunity_id for row in rows if row.opportunity_id and row.status == "proposed"
               and row.action_type == "engagement.submit_application"}
    expired = set()
    if pending:
        from src.services.operations_service import OperationsService

        service = OperationsService()
        works = await db.scalars(select(EngagementOpportunity).where(EngagementOpportunity.id.in_(pending.values())))
        expired = {work.id for work in works if service._listed_terms(work)["deadline_passed"]}
    for row in rows:
        if pending.get(row.id) in expired:
            continue
        name = _ACTIONS.get(row.action_type, "外部操作")
        question = {"proposed": f"{name}を進めますか？", "uncertain": f"{name}の結果を照合してください",
                    "failed": f"{name}に失敗しました。内容を確認してください"}[row.status]
        result.append(shapes.Ask(id=str(row.id), chat_id=str(row.id), chat_title=name, place="desk",
                                 kind="permission", question=question, about=row.display_name,
                                 url=f"/#/operations/actions/{row.id}", state="open", version=row.version,
                                 at=row.created_at.isoformat() + "Z"))
    for row in await db.execute(logins):
        result.append(shapes.Ask(id=str(row.id), chat_id=str(row.id), chat_title="連携設定", place="desk",
                                 kind="login", question=f"{row.display_name} にもう一度ログインしてください",
                                 url=f"/#/operations?tab=connections&connection_id={row.id}",
                                 state="open", version=row.version, at=row.updated_at.isoformat() + "Z"))
    return result


async def waiting(server: Any, owner: uuid.UUID) -> list[shapes.Ask]:
    async with store.session(server) as db:
        rows = list(await db.scalars(_owned(owner).where(ChatAsk.state == "open")))
        items = await shape.asks(db, rows) if rows else []
        items.extend(await _external(db, owner))
        return sorted(items, key=lambda item: (datetime.fromisoformat(item.at), item.id))


async def show(server: Any, owner: uuid.UUID, ask_id: uuid.UUID) -> shapes.Ask:
    async with store.session(server) as db:
        row = await db.scalar(_owned(owner).where(ChatAsk.id == ask_id))
        if row:
            return (await shape.asks(db, [row]))[0]
        external = await _external(db, owner, ask_id)
        if external:
            return external[0]
        raise LookupError("質問が見つかりません")


def _conflict(message: str, current: shapes.Ask) -> HTTPException:
    # The operation registry serializes detail as JSON, including the state the other screen saved.
    detail: Any = {"message": message, "ask": current.model_dump(mode="json")}
    return HTTPException(409, detail)


async def _locked(db, owner, ask_id):
    identity = (await db.execute(_owned(owner).where(ChatAsk.id == ask_id).with_only_columns(
        ChatAsk.chat_id, ConversationSession.context))).first()
    if not identity:
        external = await _external(db, owner, ask_id)
        if external:
            raise _conflict("元の画面で確認してください", external[0])
        raise LookupError("質問が見つかりません")
    if (identity.context or {}).get("surface") == state.SURFACE:
        thread = await state._check_thread(db, str(identity.chat_id), str(owner), lock=True)
        chat = None
    else:
        chat = await store.load(db, owner, identity.chat_id, lock=True)
        thread = chat.session
    row = await db.scalar(select(ChatAsk).where(ChatAsk.id == ask_id, ChatAsk.chat_id == thread.id,
                                               ChatAsk.owner_id == owner).with_for_update())
    if not row:
        raise LookupError("質問が見つかりません")
    return row, chat, thread


async def answer(server: Any, owner: uuid.UUID, ask_id: uuid.UUID, wish: shapes.AskAnswer) -> shapes.Ask:
    async with store.session(server) as db:
        row, chat, thread = await _locked(db, owner, ask_id)
        if row.state != "open" or row.version != wish.version:
            current = (await shape.asks(db, [row]))[0]
            reason = "もう答えが決まっています" if row.state == "answered" else "質問が変わりました"
            raise _conflict(reason, current)
        choices = {item["id"]: item["label"] for item in row.choices or []}
        if wish.choice is not None and wish.choice not in choices:
            raise ValueError("この質問の選択肢を選んでください")
        if row.kind == "permission" and wish.choice is None:
            raise ValueError("許可するかどうかを選んでください")
        files = await asyncio.to_thread(aoidots_files.checked, server._resolve_workspace_root(), str(owner),
                                        [item.model_dump() for item in wish.attachments]) if wish.attachments else []
        attachments = [{k: v for k, v in item.items() if k != "place"} for item in files]
        words = "\n".join(filter(None, (choices.get(wish.choice), wish.text)))
        if chat:
            member = chat.recipient(row.member_id) if row.member_id else chat.lead
            if previous := (row.target or {}).get("folder"):
                db.info["chat_config"] = server.config
                await folders.require_owner(db, owner)
                if len(words) > 1000:
                    raise ValueError("作業フォルダは1000文字以内で指定してください")
                words = await asyncio.to_thread(folders.check, words)
                if chat.card.folder != previous or chat.card.worktree:
                    raise ValueError("作業先が変わりました。チャットを開き直してください")
                if await db.scalar(select(ChatTurn.id).where(ChatTurn.chat_id == chat.id, ChatTurn.state != "settled")):
                    raise ValueError("ほかの担当が作業を終えてからフォルダを選び直してください")
                chat.card.folder = words
                chat.card.error = member.error = None
            message = await store.write(db, chat, rules.OWNER, words, kind="answer", to=[member.id],
                                        ask_id=row.id, attachments=attachments)
        else:
            message = state.confirmation_answer(db, thread, row, words, attachments)
        await db.flush()
        row.answer, row.choice, row.message_id = words, wish.choice, message.id
        row.state, row.answered_at = "answered", datetime.now(UTC).replace(tzinfo=None)
        row.version += 1
        await db.flush()
        result = (await shape.asks(db, [row]))[0]
        await db.commit()
    try:
        if chat:
            engine.engine(server).wake()
        else:
            await state.resume_confirmation(server, row, message, files)
    finally:
        await told(server, row)
    return result


def _message(chat_id, message_id):
    return select(ConversationMessage).where(
        ConversationMessage.session_id == chat_id, ConversationMessage.id == message_id,
        ConversationMessage.deleted_at.is_(None))


async def reopen(server: Any, owner: uuid.UUID, ask_id: uuid.UUID) -> shapes.Ask:
    async with store.session(server) as db:
        row, chat, thread = await _locked(db, owner, ask_id)
        if not chat or row.state != "answered" or not row.message_id:
            raise ValueError("この返事は取り消せません")
        if (row.target or {}).get("folder"):
            raise ValueError("作業フォルダの変更はすでに反映されています")
        deliveries = list(await db.scalars(select(ChatDelivery).where(
            ChatDelivery.chat_id == thread.id, ChatDelivery.message_id == row.message_id).with_for_update()))
        # A window can already have the answer while its receipt is still in flight.
        sent = str(row.message_id) in shape.in_windows(chat.members)
        if sent or not deliveries or any(item.state != "pending" for item in deliveries):
            raise ValueError("すでに担当に渡した返事です")
        message = await db.scalar(_message(thread.id, row.message_id).with_for_update())
        if message is None:
            raise LookupError("このチャットに返事が見つかりません")
        gone = shapes.event("chat.gone", chat_id=str(thread.id), message_id=str(message.id))
        for item in deliveries:
            await db.delete(item)
        message.deleted_at = datetime.now(UTC).replace(tzinfo=None)
        thread.message_count = max(0, (thread.message_count or 0) - 1)
        row.state, row.message_id, row.answer, row.choice, row.answered_at = "open", None, None, None, None
        row.version += 1
        await db.flush()
        for item in deliveries:
            member = chat.member(item.member_id)
            if member and member.state == "ready" and item.now and not await db.scalar(
                select(ChatDelivery.id).where(ChatDelivery.member_id == member.id, ChatDelivery.now.is_(True),
                                              ChatDelivery.state == "pending", ChatDelivery.held.is_(False)).limit(1)
            ):
                member.state = "resting"
        if chat.card.status == "queued" and all(m.state in ("stopped", "resting") for m in chat.members):
            chat.card.status = "blocked"
        result = (await shape.asks(db, [row]))[0]
        await db.commit()
    await store.publish(server, owner, gone)
    await told(server, row)
    return result


async def told(server: Any, found: ChatAsk) -> None:
    async with store.session(server) as db:
        row = await db.scalar(_owned(found.owner_id).where(ChatAsk.id == found.id, ChatAsk.version == found.version)
                              .with_for_update(of=ChatAsk))
        if not row:
            return
        item = (await shape.asks(db, [row]))[0]
        events = [shapes.event("chat.ask", chat_id=item.chat_id, ask=item)]
        if item.place == "chat":
            chat = await store.load(db, row.owner_id, row.chat_id)
            ident = row.message_id or (row.target or {}).get("question_id")
            if ident and row.state != "withdrawn":
                message = await db.scalar(_message(row.chat_id, uuid.UUID(str(ident))))
                if message:
                    shown = (await shape.messages(db, chat, [message]))[0]
                    events.append(shapes.event("chat.message", chat_id=item.chat_id, message=shown))
            events.append(shapes.event("chat.changed", chat_id=item.chat_id, chat=(await shape.rows(db, [chat]))[0]))
        push = await notification_chat.record(db, row)
        await db.commit()
    await store.publish(server, found.owner_id, *events)
    if push:
        await notification_chat.send(server, found.owner_id, push)
