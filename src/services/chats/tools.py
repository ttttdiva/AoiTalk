"""The chat as seen by a member of one active turn."""
from __future__ import annotations

import asyncio
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.api.schemas import chats as shapes
from src.memory.models import AgentRun, ChatDecision, ChatDelivery, ChatTurn
from src.tools.core import ToolDefinition, ToolParam
from .. import aoidots_choice
from ..card_worktree import _git
from ..turn_context import get_turn_context
from . import asks, folders, made, names, owner as actions, people, shape, store, turns
from .engine import engine, publish


def _target(chat: store.Chat, who: str):
    member = chat.member(who) or next((m for m in chat.members if m.handle == who.lstrip("@＠")), None)
    if not member:
        raise LookupError("このチャットにその担当はいません。members で名前を確認してください")
    return member


async def _active(db: Any, chat: store.Chat, attempt_id: Any):
    member_id = await db.scalar(select(ChatTurn.member_id).join(AgentRun, AgentRun.id == ChatTurn.run_id).where(
        ChatTurn.chat_id == chat.id, ChatTurn.run_id == UUID(str(attempt_id)), ChatTurn.stop_at.is_(None),
        ChatTurn.state.in_(("starting", "running")), AgentRun.status == "running", AgentRun.session_id == chat.id,
        AgentRun.chat_member_id == ChatTurn.member_id, AgentRun.job_id == chat.card.id))
    member = chat.member(member_id)
    if not member or member.state == "stopped" or chat.card.status == "cancelled":
        raise ValueError("この回は終了しています")
    return member


def chat_tool(owner: Any, card_id: Any = None, attempt_id: Any = None) -> ToolDefinition:
    user = UUID(str(owner))

    async def run(action: str, text: str = "", member: str = "", assignee: str = "", model: str = "",
                  purpose: str = "", role: str = "work", difficulty: str = "standard", shared: bool = False,
                  independent: bool = False, writes: bool | None = None, kind: str = "text", key: str = "",
                  about: str = "", choices: list[dict] | None = None, url: str = "", path: str = "",
                  node_id: str = "", unsure: str = "", before: str = "", replaces: str = "", reply_to: str = "",
                  completed: str = ""):
        context = get_turn_context()
        ident, attempt = card_id or context.card_id, attempt_id or context.attempt_id
        if not ident or not attempt:
            raise ValueError("仕事のチャットで担当が作業中の時だけ使えます")
        runtime = engine()
        server = runtime.server
        written, withdrawn = [], []
        question = stopped = None
        result: dict[str, Any] = {"ok": True}
        if action == "ask":
            if completed and kind != "text":
                raise ValueError("completed は text だけに指定できます。ログインは kind=login のみ指定してください")
            text, about = text if text.strip() else about, about if text.strip() else ""
            options = [{**(item if isinstance(item, dict) else {"label": item}), "id": str(at)}
                       for at, item in enumerate([choices] if isinstance(choices, str) else choices or (), 1)]
            if not all(str(item.get("label") or "").strip() for item in options):
                raise ValueError('choices の各項目に label を書いてください。例: [{"label": "赤", "recommended": true}, {"label": "青"}]')
        async with runtime.board.session() as db:
            chat = await store.load(db, user, ident, lock=True)
            actor = await _active(db, chat, attempt)
            if not actor.writes and action in ("invite", "land", "folder"):
                raise ValueError("読み取り専用の担当は招待や取り込みを行えません")
            if action in ("stop", "title", "land", "folder") and not actor.lead:
                raise ValueError("責任者だけができます。@" + chat.lead.handle + " に依頼してください")
            if action in ("say", "decide", "title", "ask", "invite", "show") and not text.strip():
                raise ValueError("text に内容を書いてください")
            call = f"tool:{attempt}:{context.tool_call_id}" if context.tool_call_id else None
            if call and action in ("invite", "say", "decide"):
                prior = await chat.previous(db, call)
                if prior:
                    if prior.content != text:
                        raise ValueError("同じ操作番号で発言の内容を変更できません")
                    return {"ok": True, "message_id": str(prior.id)}
            if action == "members":
                labels = names.labels(chat.members)
                return {"members": [shape.member(m, labels).model_dump(exclude_none=True) for m in chat.members]}
            if action in ("read", "did") and actor.options.get("independent"):
                raise ValueError("独立した確認なので、最初の発言のあとに読めます")
            if action in ("read", "did"):
                target_id = _target(chat, member).id if action == "did" and member else None
                chat_id = chat.id
                await db.rollback()
                if action == "read":
                    page = await actions.messages(server, user, chat_id, before=before or None)
                    return page.model_dump(exclude_none=True)
                history = await people.did(server, user, chat_id, member_id=target_id, before=before or None, for_member=True)
                return history.model_dump(include={"turns", "more"}, exclude_none=True)
            if action == "say":
                targets = [_target(chat, member).id] if member else []
                message = await store.write(db, chat, actor, text, to=targets, reply_to=reply_to or None, client_message_id=call)
                await turns.spoke(db, actor)
                await db.flush()
                written.extend([message, await turns.exchange(db, chat)])
                result["message_id"] = str(message.id)
            elif action == "invite":
                role = {"implement": "build", "verify": "check"}.get(role, role)
                if role not in aoidots_choice.PURPOSES or difficulty not in aoidots_choice.DIFFICULTIES:
                    raise ValueError("role と difficulty を候補から選んでください")
                if not purpose.strip() or len(purpose) > 1000 or len(model) > 200:
                    raise ValueError("受け持ちは1〜1000文字、モデルは200文字以内で指定してください")
                if assignee and await runtime.board.local(chat.card) and assignee != "local_llm":
                    raise ValueError("このPCの中だけで進める仕事に外部の担当は呼べません")
                writes = writes if writes is not None else role not in ("check", "research")
                if writes and not shared and chat.card.worktree and (
                        left := await asyncio.to_thread(_git, chat.card.worktree["path"], "status", "--porcelain", check=False)):
                    raise ValueError("作業ツリーにコミットしていない変更があり、呼ぶ担当に渡りません。先にコミットしてください。"
                                     f"途中の作業をそのまま続けてもらう時は shared を true にします。\n{left[:800]}")
                target = await people.add(db, chat, assignee or None, model or None, purpose, role=role,
                                          difficulty=difficulty, shared=shared, independent=independent, writes=writes)
                target.options = {**target.options, "invited": True, "parent_member_id": str(actor.id)}
                message = await store.write(db, chat, actor, text, to=[target.id], client_message_id=call)
                written.append(message)
                await turns.spoke(db, actor)
                await db.flush()
                if independent:
                    delivery = await db.scalar(select(ChatDelivery).where(ChatDelivery.member_id == target.id,
                                                                         ChatDelivery.message_id == message.id))
                    delivery.held, delivery.now = True, False
                    written.append(await store.write(db, chat, store.NOTE, "実物を独立して確認してください。",
                                                     kind="note", to=[target.id]))
                else:
                    written.append(await turns.exchange(db, chat))
                result.update(member_id=str(target.id), handle=target.handle)
            elif action == "decide":
                wish = shapes.DecisionIn(text=text, replaces=replaces or None)
                previous = None
                if wish.replaces:
                    previous = await db.get(ChatDecision, UUID(wish.replaces))
                    if not previous or previous.chat_id != chat.id or previous.replaced_by or previous.withdrawn_at:
                        raise ValueError("置き換える決定が見つかりません")
                decision = ChatDecision(chat_id=chat.id, member_id=actor.id, text=text)
                db.add(decision)
                await db.flush()
                if previous:
                    previous.replaced_by = decision.id
                written.append(await store.write(db, chat, actor, text, kind="decision", first=True,
                                                 decision_id=decision.id, client_message_id=call))
                result["decision_id"] = str(decision.id)
            elif action == "ask" and kind == "choice" and (best := next((c for c in options if c.get("recommended")), None)):
                # Whoever knows the best answer needs none. The owner reads the decision and can take it back.
                decision = ChatDecision(chat_id=chat.id, member_id=actor.id, text=f"{text.strip()}\n→ {best['label']}")
                db.add(decision)
                await db.flush()
                written.append(await store.write(db, chat, actor, decision.text, kind="decision", first=True, decision_id=decision.id))
                result.update(decision_id=str(decision.id), decided=best["label"],
                              message="おすすめの案に決めました。本人の返事を待たずに、その案で続けてください。"
                                      "依頼に書かれていない支払い、外部への送信や公開、元に戻せない削除まで許可されたわけではありません。"
                                      "その案にそれが要る時は、ほかを先に終え、その操作だけを permission で聞いてください。")
            elif action == "folder":
                await folders.require_owner(db, user)
                place = await asyncio.to_thread(folders.beside, path)
                if chat.card.folder:
                    raise ValueError("この仕事の作業フォルダはもう決まっています　" + chat.card.folder)
                chat.card.folder = place
                actor.options = {**actor.options, "moves": place}  # Told when this turn is over: it would only hear it in the old place.
                result.update(folder=place, message="今回の返事を終えると、この場所の専用の作業ツリーで続きが始まります。")
            elif action == "ask":
                digest = sha256((key or text).encode()).hexdigest()
                question = await asks.ask(db, chat, actor, key=f"{actor.id}:{digest}", kind=kind, question=text,
                                          about=about, choices=options, url=url or None, completed=completed)
                result["ask_id"] = str(question.id)
            elif action == "title":
                chat.card.title = text.strip()[:255]
                chat.session.title = chat.card.title[:200]
            elif action == "rest":
                if text.strip():
                    actor.options = {**actor.options, "fresh": text.strip()}
                result["message"] = "今回の返事を終えると休みます。次の呼びかけで再開します。"
            elif action == "stop":
                target = _target(chat, member)
                if target.lead or target.kind == "window":
                    raise ValueError("ほかの担当を指定してください。自分が休む時は rest を使います")
                stopped = await people.stop(db, target)
                withdrawn = await asks.withdraw(db, chat.id, member_id=target.id)
                written.append(await store.write(db, chat, store.NOTE, f"{target.handle} を止めました。", kind="note", wake=False))
            elif action in ("land", "show"):
                # made owns a separate transaction and takes the same chat lock.
                db.expunge_all()
                await db.rollback()
                if action == "land":
                    landed = await made.land(server, chat, actor)
                    if landed.get("error") or landed.get("landed") is None:
                        return landed
                    repository = chat.card.worktree["repository"]
                    behind = f"元のリポジトリ {repository} はまだ前のままなので、今回の commit がそこに入ってから、" if landed.get("checkout") else ""
                    return {**landed, "next": f"配布や公開も依頼か AGENTS.md の完了条件なら、{behind}続けて {repository} で済ませてください。"}
                item = await made.show_owner(server, chat, actor, title=text, path=path or None, url=url or None,
                                             node_id=node_id or None, unsure=unsure)
                return {"made_id": str(item.id), "title": item.title}
            else:
                raise ValueError("操作を action の候補から選んでください")
            await publish(server, db, chat, *written)
        if stopped:
            await runtime.stop_member(target.id, turn_id=stopped)
        runtime.wake()
        for row in ([question] if question else withdrawn):
            await asks.told(server, row)
        return result

    strings = {
        "text": "発言・依頼・決定・質問文・題名。say・invite・decide・ask・show・title では必ず書く。rest では新しい会話への引き継ぎ（任意）",
        "member": "say・did・stop の担当名またはID", "assignee": "invite の指名。省略すると自動選択",
        "model": "invite のモデルの指名。特別な理由がある時だけ。省くと difficulty に合うものを自動で選び、使えない時は次に替える",
        "purpose": "invite の受け持ち。分けるのは互いに独立した部分だけにし、終わりの条件と確認の頼み先まで決めて同時に渡す。"
                   "つながった作業は1人に任せる", "role": "invite の役割。build、check、research、work、plan。要る道具が決まる",
        "difficulty": "invite の難しさ。担当のモデルはこれで決まる。light は手順がはっきりした小さい作業、standard は方針を少し考える作業、"
                      "hard は設計の良し悪しが結果を左右する作業",
        "kind": "ask の種類。login、permission（依頼に無い支払い、外部への送信や公開、元に戻せない削除）、text、choice",
        "key": "ask の同じ質問を識別する名前", "about": "質問の背景", "url": "ログイン先または見せるページ",
        "path": "show のファイル、folder のリポジトリの場所", "node_id": "show のDocs項目", "unsure": "show で未確認のこと",
        "before": "read・did の前のページ", "replaces": "置き換える決定のID", "reply_to": "返信先の発言ID",
    }
    return ToolDefinition(
        name="chat", function=run, is_async=True, side_effect="writes", owner="aoidots",
        description="仕事のチャットで話し、担当を呼び、本人への質問や決定、作った物を共有します。最後の返事もそのまま届きます。",
        parameters=[
            ToolParam("action", "string", "責任者だけが取り込み（land）、他の担当の停止（stop）、題名変更（title）、作業フォルダの指定（folder）を行えます。",
                      enum=["say", "invite", "members", "read", "did", "decide", "ask", "show", "land", "folder", "rest", "stop", "title"]),
            *(ToolParam(key, "string", label, required=False) for key, label in strings.items()),
            ToolParam("completed", "string", "ask の text で本人の操作済み通知だけを待つ時。画面を開くなら screen、"
                      "ファイルの用意は file、その他は other。ログインは kind=login、許可や支払い・削除の確認には使わない",
                      enum=["screen", "file", "other"], required=False),
            ToolParam("shared", "boolean", "invite で、途中の作業を同じ作業フォルダのまま続けてもらう。普通は省く（それぞれの作業ツリーで同時に進み、"
                      "コミットした分が自動で合わさる）", required=False),
            ToolParam("independent", "boolean", "作った人の説明を先に読まずに確認する", required=False),
            ToolParam("writes", "boolean", "作業フォルダを変更する", required=False),
            ToolParam("choices", "array", "質問の選択肢。choice でおすすめがあれば、聞かずにその案に決まる", required=False,
                      schema={"type": "array", "items": {
                          "type": "object", "required": ["label"], "properties": {
                              "label": {"type": "string", "description": "選択肢の名前"},
                              "detail": {"type": "string", "description": "補足。無ければ省く"},
                              "recommended": {"type": "boolean", "description": "おすすめの1つだけ true"}}}}),
        ])
