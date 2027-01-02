"""AoiDots の窓口。会話内で作業し、長い仕事や並行する仕事は仕事のチャットを開く。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import logging
import re
import time
from typing import Any
import uuid

from src.jobs.types import RouteEntry
from src.services import aoidots_files, aoidots_speed

logger = logging.getLogger(__name__)

_CONTINUE_HEAD = (
    "【引き継ぎ（本人の発言ではありません）】\n"
    "前のモデルが途中で止まったため、あなたがこの会話の続きを引き継ぎます。\n"
    "- 終わった手順は繰り返さず、本人の最後の依頼を最後まで進めて答えてください。\n"
    "- 終わったかどうか分からない書き込みや変更は、今の状態を確かめてから続けてください。"
)
_RECOVERY_WINDOW = timedelta(hours=2)


def continuation_prompt(handover: str = "") -> str:
    """KT 以外の会話と行き来する時だけ、そこまでの作業を伝える。"""
    return "\n\n".join(filter(None, (_CONTINUE_HEAD, handover.strip())))


def _combine_requests(initial: str, added: list[str]) -> str:
    extra = "\n".join(f"- {item.strip()}" for item in added if item.strip())
    if not extra:
        return initial
    return f"{initial}\n\n[作業中に届いた追加の発言]\n{extra}"


#: What a tool does, in the words of the screen. The first that fits.
_DOING = tuple((re.compile(pattern), words) for pattern, words in (
    (r"web_?search|google", "Webを検索中"), (r"web_?fetch|web_extract|browser|navigate", "ページを確認中"),
    (r"^chats$", "チャットを確認中"), (r"calendar", "予定を確認中"), (r"chat_session|session_search|memory", "過去の会話を確認中"),
    (r"docs", "Docsを確認中"), (r"delegate|subagent|^agent$|^task$", "子作業を実行中"), (r"task", "タスクを確認中"),
    (r"terminal|bash|shell|command|process|execute", "コマンドを実行中"), (r"image_gen", "画像を作成中"),
    (r"write|edit|patch|replace", "ファイルを編集中"), (r"read|grep|glob|search_files|list_dir|view|find", "ファイルを確認中")))


def doing(name: str) -> str:
    return next((words for pattern, words in _DOING if pattern.search(name.lower())), "作業中")


def _handover_note(route: dict[str, Any], exc: Any) -> str | None:
    from . import aoidots_handover

    name = "/".join(part for part in (str(route.get("provider") or ""), str(route.get("model") or "")) if part) or "前のモデル"
    ended = str(exc.__cause__ or exc).strip()[:200]
    return aoidots_handover.note(name, ended, str(getattr(exc, "said", "") or ""), list(getattr(exc, "used", ()) or ()))

_GUIDE = """【この会話での進め方】
- 頼まれたことは、質問も、調査も、開発や成果物の作成も、この会話の中であなた自身が最後まで進める。計画を立てるのも、作業するのも、確かめるのもあなた。
- 既存のリポジトリのファイルを変える時は、そのリポジトリの一番上にある AGENTS.md か CLAUDE.md を直接開いて読み、その規約に従う。探し回らない。
- 分けた方が速い部分だけ、group_status の models={tag} で難しさに合うモデル（light・standard・hard）を選び、group_add_node の llm で指定して group_send で連絡し、結果を自分で確かめてまとめる。
- chats の start は、本人が頼んだ時、会話をふさぐ長い仕事、並べて進めたい仕事だけ。重ねて頼まない。
- 依頼は本人の原文と条件だけ。短い題名、条件のある前の発言のID、関連する参照やフォルダ、本人の指名だけを渡す。手順や計画は決めない。
- 進み具合は chats の list / read で確かめる。say はあなたの発言として届く。結果はこの会話に届く。
- URLの内容を読むだけなら web_fetch を先に使う。クリック・入力・ログイン・既存タブの操作が必要な場合は browser_agent を使う。
- Docs は docs_search / docs_read で必要な時だけ読む。Docs、タスク、予定への保存は本人が明示的に頼んだ時だけ行い、作業の途中経過やメモは保存しない。
- 聞かれたことの答えだけを短く返し、頼まれていない補足や内訳は付けない。"""


def available(owner: str, session_id: str | None) -> bool:
    from src.features import Features

    if not session_id or not Features.autonomous_agent_runtime():
        return False
    try:
        uuid.UUID(str(owner))
    except ValueError:
        return False
    return True


def desk_route(route: dict[str, Any]) -> RouteEntry | None:
    """本人の順で選んだ経路を KT に渡す。"""
    from .aoidots_relay import on_kt, runnable
    from src.jobs.harness_routes import executor_id_for_provider

    provider = str(route.get("provider") or "")
    executor = executor_id_for_provider(provider)
    if not on_kt(executor, "desk") or not route.get("model"):
        return None
    if route.get("billing") not in ("free", "subscription"):
        return None
    ledger = dict(route.get("ledger") or {})
    if route.get("ledger_id"):
        ledger["id"] = route["ledger_id"]
    options = {key: route[key] for key in ("billing", "campaign", "billing_scope", "quota_scope", "thinking") if route.get(key)}
    entry = RouteEntry(executor, provider, route["model"], route.get("effort"), pool=route.get("pool"),
                       options={**options, "role": "desk", **({"ledger": ledger} if ledger else {})})
    return entry if executor == "codex" else runnable(entry)


async def desk_turn(desk: Any, owner: str, text: str, *, history: list[dict], session_id: str, message_id: str,
                    session_context: dict | None, extra: str = "", active_turn: Any = None,
                    continuing: bool = False, files: list[dict] | None = None) -> tuple[str, dict] | None:
    """The desk's answer and the route that gave it. None leaves the message to the text-only desk."""
    from src import special_routes
    from src.aoidots import control_plane, role_prompts
    from src.aoidots.desk import LOCAL_MODEL_KEY, _record_desk_failure, route_allowed
    from src.jobs.aoidots_preferences import desk_order
    from .agent_route_fallback_policy import RoutePreflightFailure
    from .terrarium import RuntimeTurnError, RuntimeUnavailable, desk as kt
    from .turn_context import get_turn_context

    config = desk.config
    input_id = get_turn_context().message_id or message_id or uuid.uuid4().hex
    pending = kt.pending(owner, session_id, input_id) if continuing else None
    preferred = desk.preferred_model(session_context)
    policy = control_plane.settings(config)
    if not pending and (special_routes.current().enabled(config) or preferred == LOCAL_MODEL_KEY or (
            not preferred and policy.mode == "local" and "desk" in policy.roles)):
        return None
    chosen = pending
    if preferred and chosen is None:
        chosen = await desk._preferred_route(owner, desk.routes, preferred)
    from . import aoidots_cli_desk as cli

    if chosen is not None and desk_route(chosen) is None and not cli.covers(chosen):
        if pending:
            raise RuntimeUnavailable("実行中の会話の経路を開けません。")
        return None

    from src.services.work_rule_service import load_active_work_rules_prompt_async

    # 最初の選出と独立した読み込みを並行する。次の選出には直前の失敗と利用枠を反映する。
    routes = desk._routes_to_try(owner, desk.routes, desk_order.get(), chosen, local_after=False)
    from .aoidots_kanban import find_kanban
    from .aoidots_recall import for_message

    board = find_kanban()
    rules = asyncio.gather(load_active_work_rules_prompt_async(str(owner)), kanban_state(owner),
                           for_message(board, owner, text) if board is not None else asyncio.sleep(0, result=""))
    try:
        first = await anext(routes, None)
        if first is None:
            logger.warning("No API route could answer the desk on the runtime")
            return None
        work_rules_prompt, chats, memory = await rules
    finally:
        if not rules.done():
            rules.cancel()
        await asyncio.gather(rules, return_exceptions=True)

    async def candidates():
        yield first
        async for candidate in routes:
            yield candidate

    files = files or []
    pictures = aoidots_files.images(files)
    in_words: str | None = None

    live = "\n\n".join(filter(None, (work_rules_prompt, cli.clock(), "【開いているチャット】\n" + chats,
                                     memory, extra.strip())))
    guide = _GUIDE.format(tag=session_id.replace("-", "")[:12])
    prompt = "\n\n".join(filter(None, (role_prompts.text(config, "desk"), guide)))
    said = [{"role": item["role"], "content": str(item["content"])} for item in history
            if item.get("role") in ("user", "assistant") and item.get("content")]
    if said and said[-1] == {"role": "user", "content": text}:
        said.pop()

    async def show(kind: str, data: dict[str, Any]) -> None:
        if kind == "tool.start":
            await desk.show_doing(active_turn, doing(str(data.get("name") or "")))
        elif kind == "tool.complete":
            await desk.show_doing(active_turn, "")
        elif kind == "message.delta":
            await desk.show_doing(active_turn, "")
            await desk._emit_stream(str(data.get("text") or ""), session_id=session_id, message_id=message_id,
                                    owner_user_id=owner)

    consumed_steers = active_turn.consumed_steers if active_turn else []
    handed_over = False
    handover_notes: list[str] = []
    last_progress_error: RuntimeTurnError | None = None
    last_was_native: bool | None = None

    async for route in (aoidots_files.seeing_first(candidates()) if pictures and not pending else candidates()):
        if active_turn is not None and active_turn.stop_requested:
            raise asyncio.CancelledError()
        entry = desk_route(route)
        # A CLI with a lasting session of its own takes its place in the order. The others answer only by name.
        native = entry is None and cli.covers(route)
        if (entry is None and not native) or (route is not pending and not route_allowed(config, route)):
            continue
        if pictures and in_words is None and not aoidots_files.sees(route):
            in_words = await aoidots_files.described(config, text, files)
            live = "\n\n".join((live, in_words))
        try:
            if native:
                from .aoidots_kanban import get_kanban

                async def stream(piece: str) -> None:
                    await show("message.delta", {"text": piece})

                began, steps = time.monotonic(), 1

                async def tool(item: dict[str, Any]) -> None:
                    nonlocal steps
                    steps += item["kind"] == "tool_start"
                    await show("tool.start" if item["kind"] == "tool_start" else "tool.complete",
                               {"name": item.get("tool"), "args": item.get("args")})

                cli_handover = (
                    continuation_prompt("\n\n---\n\n".join(handover_notes)) if handed_over
                    else (continuation_prompt() if continuing else "")
                )
                standing = role_prompts.text(config, "desk")
                while True:
                    if active_turn is not None and active_turn.stop_requested:
                        raise asyncio.CancelledError()
                    while active_turn and active_turn.pending_steers:
                        active_turn.accept_steer()
                    current_text = _combine_requests(text, consumed_steers)
                    cli_coro = cli.turn(
                        get_kanban(), owner, session_id, current_text, route, history=said, now=live,
                        on_text=stream, on_tool=tool, standing=standing, handover=cli_handover, files=files,
                    )
                    if active_turn is None:
                        answer = await cli_coro
                        aoidots_speed.record(route.get("provider"), route.get("model"), (time.monotonic() - began) / steps)
                        return answer, route
                    cli_task = asyncio.create_task(cli_coro)
                    active_turn.cli_task = cli_task
                    steer_wait = asyncio.create_task(active_turn.steer_event.wait())
                    try:
                        done, _ = await asyncio.wait({cli_task, steer_wait}, return_when=asyncio.FIRST_COMPLETED)
                        if steer_wait in done and not cli_task.done():
                            cli_task.cancel()
                            await asyncio.gather(cli_task, return_exceptions=True)
                            if active_turn.stop_requested:
                                raise asyncio.CancelledError()
                            continue
                        answer = await cli_task
                        # One step of a CLI is what one request is to the others.
                        aoidots_speed.record(route.get("provider"), route.get("model"), (time.monotonic() - began) / steps)
                        return answer, route
                    finally:
                        if not steer_wait.done():
                            steer_wait.cancel()
                            await asyncio.gather(steer_wait, return_exceptions=True)
                        if not cli_task.done():
                            cli_task.cancel()
                            await asyncio.gather(cli_task, return_exceptions=True)
                        if active_turn.cli_task is cli_task:
                            active_turn.cli_task = None

            notes = live
            if handed_over and last_was_native:
                notes += "\n\n" + continuation_prompt("\n\n---\n\n".join(handover_notes))
            reply = await kt.turn(
                owner, session_id, _combine_requests(text, consumed_steers), entry,
                input_id=input_id, selected=route, prompt=prompt, notes=notes, history=said, on_event=show,
                active=active_turn,
                retry=last_was_native is False, images=pictures if aoidots_files.sees(route) else ())
        except RoutePreflightFailure:
            if pending:
                raise
            continue
        except RuntimeUnavailable:
            if pending:
                raise
            if last_progress_error is not None:
                raise last_progress_error
            return None
        except RuntimeTurnError as exc:
            from .terrarium.models import record_codex_limit

            if not entry or not record_codex_limit(entry, exc):
                _record_desk_failure(route, exc.__cause__ or exc)
            logger.info("the runtime desk route failed provider=%s model=%s error=%s", route.get("provider"),
                        route.get("model"), type(exc.__cause__ or exc).__name__)
            if not native:
                last_was_native = False
            if exc.visible or exc.acted:
                last_progress_error = exc
                handed_over = True
                last_was_native = native
                note = _handover_note(route, exc)
                if note:
                    handover_notes.append(note)
            continue
        if reply.text.strip():
            return reply.text.strip(), route
    if last_progress_error is not None:
        raise last_progress_error
    logger.warning("No API route could answer the desk on the runtime")
    return None


async def kanban_state(owner: str) -> str:
    """Only the open chats. Read the rest with chats."""
    from .chats import owner as chats
    from .chats.engine import engine

    try:
        page = await chats.rows(engine().server, uuid.UUID(owner), status="running,queued,blocked", limit=8)
    except (RuntimeError, ValueError, LookupError):
        return "今は確認できません"
    status = {"running": "進行中", "queued": "待機中", "blocked": "返事がいる"}
    lines = [{"題名": row.title[:50], "状態": status[row.status], "担当": [m.handle for m in row.members[:4]],
              "状況": row.line[:80]} for row in page.chats if not row.local and row.status in status][:8]
    return json.dumps(lines, ensure_ascii=False) if lines else "開いているチャットはありません"


async def added_cards(owner: str, conversation: str, since: datetime) -> list[dict]:
    """The work chats this conversation opened during the turn. Direct mentions have their own reply."""
    from .aoidots_kanban import find_kanban

    if (board := find_kanban()) is None:
        return []
    from sqlalchemy import select
    from src.memory.models import KanbanCard

    async with board.session() as db:
        rows = await db.execute(select(KanbanCard.chat_id, KanbanCard.title).where(
            KanbanCard.owner_id == uuid.UUID(str(owner)), KanbanCard.conversation_id == uuid.UUID(str(conversation)),
            KanbanCard.chat_id.is_not(None), KanbanCard.folded_into.is_(None), KanbanCard.source == "desk",
            KanbanCard.created_at >= since).order_by(KanbanCard.created_at))
        return [{"type": "chat", "id": str(row.chat_id), "title": row.title} for row in rows]


async def deliver_result(server: Any, owner: str, conversation: str, text: str = "", *, chat_id: Any = None, key: str | None = None) -> None:
    """The last thing a participant said is itself the report. Its id also identifies a retry."""
    from sqlalchemy import select

    from src.aoidots import state
    from src.memory.conversation_repository import ConversationRepository
    from src.memory.models.conversations import ConversationSession

    links = None
    if chat_id:
        from .chats import owner as chats
        from .chats.desk_tool import link

        user, ident = uuid.UUID(str(owner)), uuid.UUID(str(chat_id))
        detail = await chats.detail(server, user, ident)
        if str(detail.origin_id) != str(conversation) or detail.status != "done":
            return
        before = None
        while True:
            page = await chats.messages(server, user, ident, before=before)
            last = next((m for m in reversed(page.messages) if m.kind == "say" and m.by not in ("note", "owner")), None)
            if last:
                text = "このPCだけの仕事が終わりました。結果はチャットで確認できます。" if detail.local else last.text
                links, key = [link(detail)], f"aoidots:report:{last.id}"
                break
            if not page.more_before or not page.messages:
                return
            before = page.messages[0].id

    session = await state._open_session(server)
    try:
        row = await session.scalar(select(ConversationSession).where(
            ConversationSession.id == uuid.UUID(conversation), ConversationSession.user_id == str(owner),
            ConversationSession.deleted_at.is_(None)))
        if row is None:
            return
        desk = (row.context or {}).get("surface") == state.SURFACE
        saved = None if desk else await ConversationRepository(session).add_message(
            conversation, "assistant", text, metadata={"aoidots_background_result": True, "cards": links, "client_message_id": key})
        if saved is not None and getattr(saved, "_idempotency_replayed", False):
            return
        message_id = str(saved.id) if saved is not None else None
    finally:
        await state._close_session(session)
    if desk:
        await state.post_assistant_message(server, owner, text, kind="report", target_session_id=conversation,
                                           cards=links, client_message_id=key)
        return
    await server._broadcast_new_message({
        "type": "assistant", "message": text, "cards": links, "session_id": conversation, "message_id": message_id,
        "character": getattr(server, "character_name", None), "timestamp": datetime.now().strftime("%H:%M:%S")})


def start_kanban(server: Any) -> None:
    """The board of this server. Who does a card is chosen from every route of the ledger."""
    from src.jobs.executors.context import ExecutorContext
    from src.jobs.executors.registry import build_default_registry
    from src.services import aoidots_choice
    from src.services.aoidots_external import Assignees
    from src.services.aoidots_kanban import Kanban, set_kanban

    if server._db_manager is None:
        return
    config = server.config
    registry = build_default_registry(ExecutorContext(config=config, session_factory=server._db_manager.get_session))

    async def routes(owner: str, *what: str, **conditions: Any) -> Any:
        return await aoidots_choice.choose(board, config, owner, *what, **conditions)
    board = Kanban(server._db_manager, lambda: server.config, server=server, routes=routes, assignees=Assignees(registry), rate=aoidots_choice.rate)

    async def character(card: Any) -> None:
        from src.persona_slot import current as persona

        if card.status in ("done", "failed", "cancelled"):
            await persona().settle_delegation(uuid.UUID(card.source_ref), card_id=str(card.id), owner=str(card.owner_id),
                                              config=server.config, broadcast=server._broadcast_new_message)
    board.handlers["character"] = character

    async def cli_session(card: Any) -> None:
        from .cli_session_cards import settle

        await settle(board, card)
    board.handlers["cli_session"] = cli_session
    from src import feature_modules
    board.runners.update(feature_modules.card_runners())
    # edition:personal begin media
    from .aoidots_own_tools import MEDIA, run_media
    board.runners[MEDIA] = run_media
    # edition:personal end media
    runtime = getattr(server, "_automation_runtime", None)
    if runtime is not None:
        runtime.register_day(server, board)
    set_kanban(board)
    board.start()


async def close_kanban() -> None:
    from src.services import aoidots_kanban

    board, aoidots_kanban._BOARD = aoidots_kanban._BOARD, None
    if board is not None:
        await board.close()


async def resume_unanswered_desk_messages(server: Any) -> int:
    """Resume unanswered desk messages from the last 2 hours once on startup."""
    from sqlalchemy import asc, select

    from src.aoidots import state as aoidots_state
    from src.api.routes.aoidots_routes import _desk
    from src.memory.models.conversations import ConversationMessage, ConversationSession

    if getattr(server, "_db_manager", None) is None and getattr(server, "db_manager", None) is None:
        return 0
    cutoff = datetime.utcnow() - _RECOVERY_WINDOW
    direct_requests = []
    pending_runs: list[tuple[str, str, list[tuple[str, str, str, list[dict]]]]] = []

    session = await aoidots_state._open_session(server)
    try:
        sessions = (await session.execute(
            select(ConversationSession).where(
                ConversationSession.is_active.is_(True),
                ConversationSession.deleted_at.is_(None),
                ConversationSession.last_activity >= cutoff,
            )
        )).scalars().all()
        desk_sessions = [row for row in sessions if (row.context or {}).get("surface") == aoidots_state.SURFACE]
        if not desk_sessions:
            return 0

        for thread in desk_sessions:
            messages = (await session.execute(
                select(ConversationMessage).where(
                    ConversationMessage.session_id == thread.id,
                    ConversationMessage.deleted_at.is_(None),
                    ConversationMessage.is_active_branch.is_(True),
                ).order_by(asc(ConversationMessage.created_at), asc(ConversationMessage.id))
            )).scalars().all()
            answered: set[str] = set()
            for msg in messages:
                if msg.role != "assistant":
                    continue
                meta = msg.message_metadata or {}
                if meta.get("kind") == "report":
                    continue
                reply_to = meta.get("reply_to_client_message_id")
                if isinstance(reply_to, str) and reply_to:
                    answered.add(reply_to)
                reply_tos = meta.get("reply_to_client_message_ids")
                if isinstance(reply_tos, list):
                    for item in reply_tos:
                        if isinstance(item, str) and item:
                            answered.add(item)

            unanswered: list[ConversationMessage] = []
            for msg in messages:
                if msg.role != "user":
                    continue
                if msg.created_at is None or msg.created_at.replace(tzinfo=None) < cutoff:
                    continue
                cid = str(msg.client_message_id or "").strip()
                if not cid or cid.startswith(("task-dispatch:", "dola-basic:", "aoidots:")):
                    continue
                if cid in answered:
                    continue
                unanswered.append(msg)

            if not unanswered:
                continue

            claimed: list[tuple[str, str, str, list[dict]]] = []
            for msg in unanswered:
                if (msg.message_metadata or {}).get("named"):
                    direct_requests.append((str(thread.user_id), aoidots_state._message_dict(msg)))
                    continue
                saved = (msg.message_metadata or {}).get("attachments")
                try:
                    files = aoidots_files.checked(server._resolve_workspace_root(), str(thread.user_id), saved
                                                  ) if saved else []
                except LookupError:
                    files = []
                claimed.append((str(msg.id), str(msg.client_message_id), str(msg.content or ""), files))
            if claimed:
                pending_runs.append((str(thread.user_id), str(thread.id), claimed))

    finally:
        await aoidots_state._close_session(session)

    from .chats.desk_tool import direct

    resumed = 0
    for user, message in direct_requests:
        try:
            await direct(server, user, message)
            resumed += 1
        except Exception:
            logger.warning("Could not resume addressed desk message %s", message["id"], exc_info=True)
    if not pending_runs:
        return resumed

    desk = _desk(server)
    for owner, session_id, claimed in pending_runs:
        if desk.answering(session_id):
            continue  # It came in after the start.
        primary_id, primary_cid, primary_content, primary_files = claimed[0]
        desk.start_turn(
            owner,
            primary_content,
            client_message_id=primary_cid,
            session_id=session_id,
            user_message_id=primary_id,
            continuing=True,
            files=primary_files,
        )
        for extra_id, extra_cid, extra_content, extra_files in claimed[1:]:
            desk.steer_active_turn(session_id, extra_content, client_message_id=extra_cid, user_message_id=extra_id, files=extra_files)
        resumed += len(claimed)
    logger.info("Resumed %d unanswered AoiDots desk message(s) across %d conversation(s)", resumed, len(pending_runs))
    return resumed


async def start_hosts(server: Any) -> None:
    """未回答の会話と仕事の配達を再開する。"""
    start_kanban(server)
    from .aoidots_kanban import find_kanban

    async def report(card: Any) -> None:
        if card.chat_id and card.conversation_id and not card.folded_into:
            card.options = {**(card.options or {}), "quiet": True}
            if card.status == "done":
                await deliver_result(server, str(card.owner_id), str(card.conversation_id), chat_id=card.chat_id)

    board = find_kanban()
    if board is not None:
        board.handlers["desk"] = board.handlers["desk_mention"] = report
        await board.reconnect()

    aoidots_speed.start_seed(getattr(server, "_db_manager", None))
    try:
        await resume_unanswered_desk_messages(server)
    except Exception:
        logger.warning("unanswered AoiDots desk message recovery failed", exc_info=True)
