"""One scheduler per server. The chat lock serializes dispatch, mail and settlement."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from pathlib import Path
import subprocess
from typing import Any
import uuid

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import IntegrityError

from src.api.schemas.chats import event
from src.jobs.executors.result_submission import LENT_TOOLS
from src.jobs.types import FailureClass, WorkspaceSpec
from src.memory.models import (AgentRun, ChatAsk, ChatDelivery, ChatInput, ChatMember, ChatTurn, ConversationMessage,
                               ConversationSession, KanbanCard)
from .. import aoidots_choice as choice, aoidots_external as external, aoidots_files, aoidots_handover
from .. import aoidots_local, aoidots_recall, aoidots_skills, aoidots_verdict, card_worktree
from ..aoidots_kanban import CHAT, LEFT, OPEN, SUBTASKS, _back, _entry, finished_numbers, limit, paused as is_paused
from ..aoidots_relay import ON_RUNTIME, RELAYED, on_kt, route_key
from . import asks, diffs, made, names, recovery, rules, shape, store, turns

logger = logging.getLogger(__name__)


class _FolderProblem(Exception):
    """The shared work folder needs the owner's attention before dispatch."""


def _summary(member, run, outcome, segment):
    progress = run.progress_json or {} if run else {}
    previous = member.options.get("progress_summary", "")
    text = (outcome.get("summary") if segment else progress.get("said") or outcome.get("summary")) or ""
    if not text.strip():
        tools = [str(item["tool"]) for item in progress.get("used_tools", ()) if item.get("ok") and item.get("tool")]
        text = "実行済みの操作　" + "、".join(tools[-10:]) if tools else ""
    if not text and previous:
        return previous
    return "途中までの記録です。作業先で結果を確認し、済んだ操作は繰り返さず続けてください。\n" + text.strip()[:1600]


def _polling(member):
    return (member.options.get("poll_messages") and member.native_session and not member.native_session.get("over")
            and (member.route or {}).get("executor") in external.REJOINS)


def _recovery(member, status, outcome, *, round_number, restarting):
    """One failed call retries in place. Only consecutive failures of this member and model count."""
    facts = outcome.get("result") or {}
    stop = facts.get("card_stop")
    if outcome.get("uncertain") or facts.get(external.SWITCHED_OFF) or facts.get("dispatch_block_reason"):
        return None
    if stop in ("checkpoint", "step_limit"):
        return "continue"
    if restarting:
        return None
    if not stop and (status != "failed" or facts.get("failure_class") not in (
            None, FailureClass.UNAVAILABLE, FailureClass.TIMEOUT, FailureClass.TIMEOUT_PRE_EFFECT,
            FailureClass.INVALID_OUTPUT, FailureClass.PERMANENT)):
        return None
    key = [round_number, member.route.get("model") or member.route["executor"]]
    return "switch" if member.options.get("retry_model") == key else "retry"


def _needs_answer(chat_id, member_id):
    # Changing the shared folder affects every member, even one who did not ask.
    return select(ChatAsk.id).where(ChatAsk.chat_id == chat_id, ChatAsk.state == "open",
        (ChatAsk.member_id == member_id) | ChatAsk.target["folder"].as_string().is_not(None)).exists()


def engine(server: Any = None) -> Engine:
    from ..aoidots_kanban import get_kanban

    current = getattr(server, "_chat_engine", None) or get_kanban().engine
    if current.board.closing or server is not None and current.server is not server:
        raise RuntimeError("チャットは起動していません")
    return current


def name(assignee: str | None, model: str | None = None) -> str:
    if not assignee or assignee in ON_RUNTIME:
        return (model or external.LABELS.get(assignee or "", "担当")).split("/")[-1].split(" (")[0]
    label = external.LABELS.get(assignee, "HiAPI" if assignee == "hiapi" else assignee)
    return "Claude" if assignee == "claude_code" else label.removesuffix(" CLI").split(" (")[0]


def eligible(member: ChatMember) -> bool:
    return member.kind != "window" and member.state != "stopped" and not member.options.get("replaced_by")


def _auto_land(chat):
    lead = chat.lead
    return (chat.card.worktree and eligible(lead) and lead.writes
            and (lead.route or {}).get("executor") in external.NO_CHAT)


def _set_status(card, state, turn):
    card.status = state
    if state in ("done", "failed"):
        card.finished_at = turn.ended_at


def _outstanding(chat: store.Chat):
    running = select(ChatTurn.id).where(ChatTurn.chat_id == chat.id, ChatTurn.stop_at.is_(None),
                                        ChatTurn.state != "settled")
    pending = select(ChatDelivery.id).where(ChatDelivery.chat_id == chat.id, ChatDelivery.state == "pending",
        ChatDelivery.now, ~ChatDelivery.held, ChatDelivery.member_id.in_([m.id for m in chat.members if eligible(m)]),
        ~_needs_answer(chat.id, ChatDelivery.member_id))
    asks_open = select(ChatAsk.id).where(ChatAsk.chat_id == chat.id, ChatAsk.state == "open")
    return running, pending, asks_open


async def after_cancel(db: Any, chat: store.Chat) -> None:
    """No settlement will run for a withdrawn delivery or a stopped turn."""
    card = chat.card
    if card.status not in OPEN:
        return
    await db.flush()
    active, mail, asked = (await db.execute(select(*(q.exists() for q in _outstanding(chat))))).one()
    if not active:
        card.status = "queued" if mail else "blocked" if asked else "cancelled"
        if card.status == "cancelled":
            card.finished_at, card.error = datetime.utcnow(), None


async def publish(server: Any, db: Any, chat: store.Chat, *written: Any) -> None:
    """Build snapshots in the writing transaction; send only after the commit."""
    await db.flush()
    if chat.card.options.get(CHAT):
        await db.commit()
        return
    messages = await shape.messages(db, chat, [m for m in written if m is not None])
    events = [event("chat.message", chat_id=str(chat.id), message=m) for m in messages]
    opened = await shape.opened(db, [chat.id])
    labels = names.labels(chat.members)
    events += [event("chat.member", chat_id=str(chat.id), member=shape.member(m, labels, turn=opened.get(m.id))) for m in chat.members]
    events.append(event("chat.changed", chat_id=str(chat.id), chat=(await shape.rows(db, [chat], turns=opened))[0]))
    owner = chat.card.owner_id
    await db.commit()
    await store.publish(server, owner, *events)


class Engine:
    def __init__(self, server: Any, board: Any):
        self.server, self.board = server, board
        if server is not None:
            server._chat_engine = self
        self.tasks: dict[Any, asyncio.Task] = {}
        self.live: dict[Any, tuple[Any, Any]] = {}
        self.dispatch: dict[Any, asyncio.Task] = {}
        self.revisit: set[Any] = set()
        self.updating = False
        self.deadline: datetime | None = None
        self.steering: dict[Any, asyncio.Task] = {}
        self.dropped: set[Any] = set()  # Turns of deleted chats that are being stopped.
        self.again_at: dict[Any, datetime] = {}  # A turn that failed to close is not tried again at once.

    def wake(self) -> None:
        self.board.wake()

    async def open(self, db: Any, card: KanbanCard, *, start: bool) -> None:
        """All sources, including app runners, use the transaction creating the card."""
        options = card.options
        local = await self.board.local(card)
        if local:
            card.options = {**options, "local": True}
        dots = card.source in self.board.runners or local
        member = ChatMember(kind="aoidots" if dots else "worker",
                            handle="AoiDots" if dots else name(card.assignee, options.get("model")),
                            purpose=card.title, assignee=card.assignee, wanted_model=options.get("model"),
                            role=options.get("purpose"), difficulty=options.get("difficulty"),
                            writes=not options.get("read_only"), state="ready" if start else "resting", options={})
        chat = await store.create(db, card, member)
        await store.write(db, chat, rules.OWNER, card.body or card.title,
                          refs=options.get("refs", ()), attachments=options.get("attachments", ()),
                          client_message_id=options.get("client_message_id"), wake=start, mentions=card.source not in self.board.runners)

    async def again(self, owner: Any, ident: Any, text: str) -> KanbanCard:
        async with self.board.session() as db:
            chat = await store.load(db, owner, ident, lock=True)
            card = chat.card
            if card.status not in ("failed", "blocked"):
                raise ValueError("このチャットは返事や再実行を待っていません")
            card.round += 1
            card.told_status = None
            card.options = {**card.options, "retried": True}
            card.status, card.finished_at, card.error = "queued", None, None
            chat.lead.state = "ready"
            chat.lead.waits_until = None
            chat.lead.options = {**chat.lead.options, "tried": []}
            message = await store.write(db, chat, rules.OWNER if text else store.NOTE, text or "続きをお願いします。",
                                        kind="say" if text else "note", to=[chat.lead.id])
            await publish(self.server, db, chat, message)
        self.wake()
        return card

    def current_turn(self):
        return next(key for key, task in self.tasks.items() if task is asyncio.current_task())

    async def stop_member(self, member_id: Any, *, turn_id: Any) -> None:
        async with self.board.session() as db:
            query = select(ChatTurn).where(ChatTurn.member_id == uuid.UUID(str(member_id)), ChatTurn.ended_at.is_(None))
            query = query.where(ChatTurn.id == turn_id)
            turn = await db.scalar(query.with_for_update())
            if not turn:
                return
            ident = turn.id
            turn.stop_at = turn.stop_at or datetime.utcnow()
            await db.commit()
        task = self.tasks.get(ident)
        if task and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.wake()

    async def running(self, ident, handle):
        async with self.board.session() as db:
            turn = await db.get(ChatTurn, ident, with_for_update=True)
            if turn.stop_at or turn.ended_at:
                raise asyncio.CancelledError
            turn.state, turn.started_at = "running", turn.started_at or datetime.utcnow()
            if handle and handle.state:
                run = await db.get(AgentRun, turn.run_id)
                run.resume_handle_json = dict(handle.state)
            await db.commit()

    async def signal(self, ident, executor, notice, *, run_id=None):
        if notice["type"] == "live":
            async with self.board.session() as db:
                member = await db.scalar(select(ChatMember).join(ChatTurn, ChatTurn.member_id == ChatMember.id)
                                         .where(ChatTurn.id == ident).with_for_update(of=ChatMember))
                turn = await db.get(ChatTurn, ident, with_for_update=True)
                if turn.stop_at or turn.ended_at or run_id and turn.run_id != run_id:
                    return
                member.options = {**member.options, "hears": "now"}
                run = await db.get(AgentRun, turn.run_id, with_for_update=True)
                if run.status != "running" or run.ended_at:
                    return False
                if native := notice.get("native_session"):
                    run.resume_handle_json = native
                change = event("chat.member", chat_id=str(turn.chat_id),
                               member=shape.member(member, await shape.labels(db, turn.chat_id), turn=turn))
                owner = run.user_id
                await db.commit()
            self.live[ident] = executor, notice["handle"]
            self.wake()
            await store.publish(self.server, owner, change)
        elif notice["type"] == "read":
            async with self.board.session() as db:
                item = await db.get(ChatInput, uuid.UUID(str(notice["input_id"])), with_for_update=True)
                if not item or item.turn_id != ident or run_id and item.run_id != run_id:
                    return False
                if not item.settled_at:
                    turn = await db.get(ChatTurn, ident)
                    run = await db.get(AgentRun, item.run_id)
                    await turns.confirm(db, item, "read")
                    await self._heard(db, run.user_id, turn.chat_id, item.id)

    async def _heard(self, db, owner, chat_id, input_id):
        chat = await store.load(db, owner, chat_id)
        rows = list(await db.scalars(select(ChatDelivery).where(ChatDelivery.input_id == input_id)))
        updated = await turns.messages(db, chat, rows)
        await db.commit()
        await store.publish(self.server, owner, *(event("chat.message", chat_id=str(chat_id), message=msg)
                                                  for msg in updated))

    async def _deliver(self, owner, chat_id, ident):
        try:
            await self._send_pending(owner, chat_id, ident)
        except Exception:
            logger.exception("Could not deliver pending messages for %s", ident)
        finally:
            self.steering.pop(ident, None)

    async def _send_pending(self, owner, chat_id, ident):
        async with self.board.session() as db:
            chat = await store.load(db, owner, chat_id, lock=True)
            turn = await db.get(ChatTurn, ident, with_for_update=True)
            if turn.stop_at or turn.state != "running" or ident not in self.live or chat.card.status == "cancelled":
                return
            member = chat.member(turn.member_id)
            if not member or not eligible(member):
                return
            rows = await turns.deliveries(db, member, live=True)
            if not rows or await db.scalar(select(ChatAsk.id).where(
                    ChatAsk.member_id == member.id, ChatAsk.state == "open")):
                return
            text = "\n\n".join(map(turns.line, await turns.messages(db, chat, rows)))
            item = await turns.claim(db, turn, rows, "steer")
            live = self.live.get(ident)
            if live is None:
                return
            executor, handle = live
            key = item.id
            if on_kt((member.route or {}).get("executor"), chat.card.source):
                from ..terrarium import content

                text = content(text, await turns.images(db, self.server, chat.card, key))
            await db.commit()
        try:
            state = await executor.deliver(handle, str(key), text)
            async with self.board.session() as db:
                item = await db.get(ChatInput, key, with_for_update=True)
                await turns.confirm(db, item, state)
                if state == "read":
                    await self._heard(db, owner, chat_id, key)
                else:
                    await db.commit()
            if state == "unread":
                self.live.pop(ident, None)
        except Exception:
            logger.warning("Could not confirm delivery %s", key, exc_info=True)
        finally:
            self.wake()

    async def tabs(self):
        async with self.board.session() as db:
            members = await db.scalars(select(ChatMember.native_session).where(ChatMember.state != "stopped"))
            # What a restart broke off stands in its run until the turn has been taken in.
            runs = await db.scalars(select(AgentRun.resume_handle_json).join(ChatTurn, ChatTurn.run_id == AgentRun.id).where(
                ChatTurn.state != "settled"))
            return list({s["marker"] for s in (*members, *runs) if s and not s.get("over") and s.get("marker")})

    def _launch(self, ident, coroutine):
        def ended(task):
            self.tasks.pop(ident, None)
            self.live.pop(ident, None)
            self.again_at.pop(ident, None)
            if not task.cancelled() and (error := task.exception()):
                logger.error("Turn failed for %s", ident, exc_info=error)
                self.again_at[ident] = datetime.utcnow() + timedelta(minutes=1)
            self.wake()

        self.tasks[ident] = task = asyncio.create_task(coroutine, name=f"chat:{ident}")
        task.add_done_callback(ended)

    async def tick(self, *, paused=False, updating=False):
        self.updating = updating
        now = datetime.utcnow()
        pending = select(ChatDelivery.member_id).where(ChatDelivery.state == "pending", ChatDelivery.now, ~ChatDelivery.held)
        async with self.board.session() as db:
            opened = (await db.execute(select(KanbanCard.owner_id, ChatTurn.chat_id, ChatTurn.id, ChatTurn.state,
                ChatTurn.member_id.in_(pending), ConversationSession.deleted_at.is_not(None)).join(
                KanbanCard, KanbanCard.chat_id == ChatTurn.chat_id).join(
                ConversationSession, ConversationSession.id == ChatTurn.chat_id).where(
                KanbanCard.folded_into.is_(None), ChatTurn.state != "settled").order_by(ChatTurn.created_at, ChatTurn.id))).all()
            due = select(KanbanCard.owner_id, ChatMember.chat_id, ChatMember.id, ChatMember.waits_until).join(
                ChatMember, ChatMember.chat_id == KanbanCard.chat_id).join(
                ConversationSession, ConversationSession.id == KanbanCard.chat_id).where(ConversationSession.deleted_at.is_(None),
                KanbanCard.folded_into.is_(None), KanbanCard.status.in_(OPEN),
                ChatMember.state.in_(("resting", "ready", "waiting")), ChatMember.kind != "window",
                ChatMember.id.in_(pending),
                ~_needs_answer(ChatMember.chat_id, ChatMember.id))
            if paused or updating:
                due = due.where(KanbanCard.options[CHAT].as_boolean().is_(True))
            waiting = (await db.execute(due.order_by(KanbanCard.priority.desc(), ChatMember.updated_at, ChatMember.id))).all()
        self.again_at = {ident: until for ident, until in self.again_at.items() if until > now}
        self.deadline = min((*(r.waits_until for r in waiting if r.waits_until and r.waits_until > now), *self.again_at.values()),
                            default=None)
        batches = {}
        for owner, chat_id, ident, state, mail, gone in opened:
            if ident in self.again_at:
                continue
            if gone and ident in self.tasks:
                # Its chat was deleted. The next round closes the turn.
                if ident not in self.dropped:
                    self.dropped.add(ident)
                    self.tasks[ident].cancel()
            elif gone and chat_id not in self.dispatch:
                self.dropped.add(ident)
                self._launch(ident, self._drop(ident) if state == "ended" else self._finish(owner, chat_id, ident))
            elif state == "ended":
                batches.setdefault((owner, chat_id), ([], []))[0].append(ident)
            elif ident not in self.tasks:
                # Dispatch may still be publishing a committed turn before launching its task.
                if chat_id in self.dispatch:
                    self.revisit.add(chat_id)
                else:
                    self._launch(ident, self._finish(owner, chat_id, ident))
            elif mail and ident in self.live and ident not in self.steering:
                self.steering[ident] = asyncio.create_task(self._deliver(owner, chat_id, ident), name=f"chat-send:{ident}")
        free = sum(row.state != "ended" for row in opened) < limit(self.board.config)
        for owner, chat_id, ident, until in waiting:
            if free and (not until or until <= now):
                batches.setdefault((owner, chat_id), ([], []))[1].append(ident)
        scheduled = []
        for (owner, chat_id), (finished, ready) in batches.items():
            if chat_id in self.dispatch:
                self.revisit.add(chat_id)
                continue
            task = asyncio.create_task(self._advance(owner, chat_id, finished, ready), name=f"chat-dispatch:{chat_id}")
            self.dispatch[chat_id] = task
            scheduled.append(task)
        return scheduled

    async def _advance(self, owner, chat_id, finished, ready):
        try:
            for ident in finished:
                await self._settle(owner, chat_id, ident)
                self.wake()
            for ident in ready:
                if await self._try_start(owner, chat_id, ident):
                    break
        except Exception:
            logger.exception("Could not advance chat %s", chat_id)
        finally:
            self.dispatch.pop(chat_id, None)
            if chat_id in self.revisit:
                self.revisit.remove(chat_id)
                self.wake()

    async def _try_start(self, owner, card_id, ident):
        try:
            return await self._start(owner, card_id, ident)
        except IntegrityError as exc:
            if "uq_chat_turns_" not in str(exc.orig):
                raise
        except (_FolderProblem, PermissionError) as exc:
            async with self.board.session() as db:
                chat = await store.load(db, owner, card_id, lock=True)
                member = chat.member(ident)
                if not member or not await self._ready(db, chat, member):
                    return
                card = chat.card
                reason = str(exc) if isinstance(exc, _FolderProblem) else "作業を始める権限がありません。"
                folder = card.folder if isinstance(exc, _FolderProblem) and not card.worktree and card.source != "cli_session" else None
                action = "作業フォルダを選び直してください。" if folder else "作業先と権限を確認してから返事をください。"
                question = await asks.ask(db, chat, member, key=f"start:{uuid.uuid4()}", kind="text",
                                          question=reason + action, about=card.folder or "")
                if folder:
                    question.target = {**question.target, "folder": folder}
                member.state, member.error, member.waits_until = "resting", reason, None
                if not any(m.state == "running" for m in chat.members):
                    card.status, card.error = "blocked", reason
                await publish(self.server, db, chat)
                await asks.told(self.server, question)
        except Exception as exc:
            logger.exception("Could not start member %s", ident)
            async with self.board.session() as db:
                chat = await store.load(db, owner, card_id, lock=True)
                member = chat.member(ident)
                if member and eligible(member) and member.state != "running":
                    await self._wait(db, chat, member, f"開始できませんでした。{exc}"[:1000])

    async def _wait(self, db, chat, m, error):
        now = datetime.utcnow()
        m.state, m.error = "waiting", error
        back = _back((m.choice or {}).get("back_at"))
        # A capacity release can wake us before a known quota reset. Do not forget an earlier deadline.
        m.waits_until = min(back, now + timedelta(minutes=1)) if back and back > now else now + timedelta(minutes=1)
        m.choice = {**(m.choice or {}), "waits": True}
        # No untried candidate. Start a new pass when a route recovers, including the last model.
        m.options = {**m.options, "tried": [], "skip_model": None}
        if not any(other.state == "running" for other in chat.members):
            chat.card.status, chat.card.error = "queued", error
        await publish(self.server, db, chat)
        self.wake()

    async def _choose(self, chat, member):
        from types import SimpleNamespace

        card, team = chat.card, self.board._assignees
        if _polling(member):
            return _entry(member.route), member.choice  # It still works on the request there. Nobody else gets it too.
        left = 0
        recovering = member.options.get("retry_model") or member.options.get("skip_model") or member.options.get("tried")
        if not recovering and not member.options.get("handoff") and (member.native_session or {}).get("over") and (member.route or {}).get("executor") == "gemini_web":
            from ..gemini_web_transport import keeps, limited_seconds

            # Google refuses new pages for some minutes. Another model would begin again without this conversation.
            left = 0 if keeps(member.native_session.get("conversation_url")) else limited_seconds()
            if 0 < left <= 900:
                back = datetime.utcnow() + timedelta(seconds=left + 5)
                return None, {**(member.choice or {}), "back_at": back.isoformat(timespec="seconds") + "Z"}
        local = await self.board.local(card)
        # A Gemini page has room for one more message, also where no new work would get a place there.
        goes_on = member.options.get("broke") or (
            not member.options.get("fresh") and not member.options.get("handoff") and not member.assignee and not member.wanted_model
            and (member.native_session or {}).get("over") and (member.route or {}).get("executor") == "gemini_web")
        if (member.route and not left and not local and not member.options.get("skip_model")
                and (member.options.get("retry_model") or
                     goes_on and member.native_session and member.options.get("interruptions", 0) < 3)):
            from src.jobs.model_ledger import disabled_for_new_dispatch

            # The work so far is in that conversation. Whoever else took it would do everything again.
            entry = _entry(member.route)
            if route_key(entry) not in member.options.get("tried", []) and not disabled_for_new_dispatch(self.board.config, entry):
                return entry, member.choice
        if card.source == "cli_session" and member.lead:
            return await self.board._route(card)
        if member.assignee and not local:
            route = await asyncio.to_thread(team.route, self.board.config, team.registry, member.assignee,
                                            member.wanted_model or "", owner_named=not member.options.get("invited"))
            if route.executor in RELAYED:
                from ..aoidots_relay import under_policy
                from ..outbound_privacy_service import effective_privacy_mode

                route = under_policy(route, effective_privacy_mode(self.board.config, **await self.board.privacy(card)))
            return route, {"reason": "名前で指定"}
        options = {**card.options, **member.options, "model": member.wanted_model,
                   "purpose": member.role or ("plan" if member.kind == "aoidots" else "work"),
                   "difficulty": member.difficulty, "participant": not member.lead, "choice": member.choice, "read_only": not member.writes}
        if member.options.get("independent"):
            options["not_from"] = [choice.maker(m.route.get("model")) for m in chat.members if m.route and m.writes]
        if not member.lead or options.get("skip_model") or options.get("handoff"):
            options.pop("route", None)
        entry, how = await self.board._route(SimpleNamespace(**{**vars(card), "options": options, "route": member.route}))
        if entry is None and not options.get("handoff") and member.native_session and member.route and (how or {}).get("busy"):
            own = _entry(member.route)
            if route_key(own) not in member.options.get("tried", []) and (
                    {"name": own.options.get("label"), "reason": choice._BUSY} in how["passed"]):
                # Somebody better has no place now. That is no reason to leave work half done in a conversation of its own.
                return own, {**{k: v for k, v in how.items() if k not in ("waits", "busy")}, "reason": choice.LAST_RESORT}
        return entry, how

    async def _folder(self, chat, m, route):
        card = chat.card
        if card.folder:
            if not (card.options.get("in_place") or card.options.get("read_only")) and not (card.worktree and Path(card.worktree["path"]).is_dir()):
                card.worktree = await asyncio.to_thread(card_worktree.create, card.folder, card.id.hex[:12])
            m.folder = (card.worktree or {}).get("folder") or card.folder
            if not m.writes:
                key = m.options.get("tree_key") or m.id.hex
                continuing = bool(route and ((_polling(m) and m.route["executor"] == route.executor)
                                             or route.executor in ON_RUNTIME and m.options.get("kt_retry")))
                try:
                    copy = await asyncio.to_thread(diffs.review, m.folder, key, continuing=continuing)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    raise _FolderProblem("確認用の写しを準備できませんでした。") from exc
                if copy:
                    if not copy.get("review") or card_worktree.same_path(copy["folder"]) == card_worktree.same_path(m.folder):
                        raise _FolderProblem("確認用の写しを元の作業フォルダから分離できませんでした。")
                    m.options = {**m.options, "tree_key": key}
                    m.worktree, m.folder = copy, copy["folder"]
                elif card.worktree or m.worktree:
                    raise _FolderProblem("確認用の写しの元になる作業ツリーが見つかりません。")
            elif m.options.get("own_folder") and card.worktree and (m.worktree or not m.lead):
                key = m.options.get("tree_key") or f"{card.id.hex[:12]}-{m.id.hex[:6]}"
                m.options = {**m.options, "tree_key": key}
                if not m.worktree or not Path(m.worktree["path"]).is_dir():
                    m.worktree = await asyncio.to_thread(card_worktree.create, m.folder, key)
                elif not (m.options.get("poll_messages") or m.options.get("kt_retry")):
                    m.worktree = await asyncio.to_thread(card_worktree.refresh, m.worktree, card.worktree)
                if not m.worktree:
                    raise ValueError("専用の作業フォルダを作れませんでした")
                m.folder = m.worktree["folder"]
        elif route and (
            card.source == "cli_session" and route.executor in RELAYED
            or route.executor not in external.DIRECTORYLESS and not on_kt(route.executor, card.source)
        ):
            m.folder = str(external._own_folder(card))
        return card_worktree.same_path(m.folder) if m.folder and (m.writes or m.worktree) else None

    async def _ready(self, db, chat, m):
        card = chat.card
        if m.state == "running" or not eligible(m) or card.folded_into or card.status not in OPEN:
            return False
        if self.board.closing or (self.updating or is_paused(self.board.config)) and not card.options.get(CHAT):
            return False
        if m.waits_until and m.waits_until > datetime.utcnow():
            return False
        busy = select(ChatTurn.id).where(ChatTurn.member_id == m.id, ChatTurn.state != "settled").exists()
        if not m.writes and (makers := [other for other in chat.members if eligible(other) and made.apart(chat, other)]):
            # What is to be looked at is not in the shared checkout yet, or who asks for the look has not finished.
            asking = select(ChatTurn.id).join(ConversationMessage, ConversationMessage.sender_id == cast(ChatTurn.member_id, String)).join(
                ChatDelivery, ChatDelivery.message_id == ConversationMessage.id).where(
                ChatTurn.member_id.in_([other.id for other in makers]), ChatTurn.state != "settled",
                ConversationMessage.session_id == chat.id, ChatDelivery.member_id == m.id, ChatDelivery.state == "pending")
            if any(other.options.get("apart") for other in makers) or await db.scalar(select(asking.exists())):
                return False
        mail = turns.pending(m).where(ChatDelivery.now).exists()
        return await db.scalar(select(mail & ~busy & ~_needs_answer(chat.id, m.id)))

    async def full(self, db):
        active = await db.scalar(select(func.count()).select_from(ChatTurn).where(ChatTurn.ended_at.is_(None)))
        return active >= limit(self.board.config)

    async def _taken(self, db, route):
        """Whether cards that chose at the same time took the last places. Asked behind the gate that every start passes."""
        from src.jobs import model_ledger
        from src.jobs.routing import LEDGER_OPTION

        if route.executor not in model_ledger.PHYSICAL_CAP_EXECUTORS - {"local_llm"}:
            return False
        meta = route.options.get(LEDGER_OPTION) or {}
        places = model_ledger.routing_concurrency(str(meta.get("id") or ""), route.executor, int(
            meta.get("concurrency") or model_ledger.concurrency_of(self.board.config, route.executor)))
        busy = await db.scalar(select(func.count()).select_from(ChatTurn).join(ChatMember, ChatMember.id == ChatTurn.member_id).where(
            ChatTurn.ended_at.is_(None), ChatMember.route["executor"].as_string() == route.executor))
        return not model_ledger.route_capacity_available(busy, places)

    async def _prepare(self, chat, m, runner):
        card = chat.card
        if card.folder:
            try:
                if not await asyncio.to_thread(Path(card.folder).is_dir):
                    raise _FolderProblem("作業フォルダが見つかりません。")
            except PermissionError as exc:
                raise _FolderProblem("作業フォルダを開く権限がありません。") from exc
        route = None
        if not runner:
            if not card.attempts and m.lead:
                if self.board._rate and m.kind != "aoidots" and choice.unrated(card) and not card.options.get("rated"):
                    card.options = {**card.options, **await self.board._rated(card), "rated": True}
                if await self.board.local(card) or not card.options.get("solo") and not (
                        m.assignee or m.wanted_model or card.options.get("purpose") or not self.board._rate):
                    m.kind, m.handle = "aoidots", "AoiDots"
                m.role, m.difficulty = card.options.get("purpose"), card.options.get("difficulty")
            try:
                route, m.choice = await self._choose(chat, m)
            except choice.ReadGuardError as exc:
                raise _FolderProblem(str(exc)) from exc
            except LookupError as exc:
                return None, None, {}, str(exc)
            if not route:
                local = (m.choice or {}).get("local")
                if local and m.choice.get("waits") and aoidots_local.enabled(self.board.config):
                    if did := await aoidots_local.make_room(self.board.config):
                        async with self.board.session() as db:
                            current = await store.load(db, card.owner_id, card.id, lock=True)
                            record = await store.write(db, current, store.NOTE, did, kind="record")
                            await publish(self.server, db, current, record)
                return None, None, {}, self.board._local_waits(m.choice) if local else "担当の空きを待っています。"
        try:
            place = await self._folder(chat, m, route)
        except PermissionError as exc:
            raise _FolderProblem("作業フォルダを使う権限がありません。") from exc
        if place:
            async with self.board.session() as db:
                if await db.scalar(select(ChatTurn.id).where(ChatTurn.place == place, ChatTurn.state != "settled")):
                    return route, place, None, None
        if (not runner and not card.attempts and m.lead and aoidots_skills.takes_part(self.board, card)
                and aoidots_recall.MEMORIES not in card.options):
            _, lent = external.member_tools(card, m, route.executor)
            before, recall = await asyncio.gather(made.before_turn(chat, m),
                                                  aoidots_recall.choose(self.board, card, executor=route.executor, lent=lent))
            card.options = {**card.options, **recall}
            return route, place, before, None
        return route, place, await made.before_turn(chat, m), None

    async def _start(self, owner, card_id, ident):
        from src.jobs.routing import note_route_assignment
        from .people import handover

        async with self.board.session() as db:
            if await self.full(db):
                return True
            draft = await store.load(db, owner, card_id)
            prepared = draft.member(ident)
            if prepared is None or not await self._ready(db, draft, prepared):
                return
        # Check before route selection, workspace preparation or a model call. Recheck
        # eligibility under the lock on both paths (a stop can race the probe).
        outage = prepared.options.get("outage")
        if outage and not await asyncio.to_thread(recovery.ready, *outage):
            async with self.board.session() as db:
                current = await store.load(db, owner, card_id, lock=True)
                m = current.member(ident)
                if m and m.options.get("outage") == outage and await self._ready(db, current, m):
                    recovery.postpone(m, *outage)
                    await publish(self.server, db, current)
            return
        card = draft.card
        runner = self.board.runners.get(card.source) if prepared.lead and not card.options.get("runner_done") else None
        original, tree, own = card.options, card.worktree, prepared.worktree
        try:
            prepared_at = datetime.utcnow()
            route, place, before, error = await self._prepare(draft, prepared, runner)
        finally:
            # Keep expensive results even if a stop, another writer or an error prevents dispatch.
            changes = {k: v for k, v in card.options.items() if k not in original or original[k] != v}
            if changes or tree != card.worktree or own != prepared.worktree:
                async with self.board.session() as db:
                    saved = await store.load(db, owner, card_id, lock=True)
                    saved.card.options = {**saved.card.options, **changes}
                    if tree != card.worktree:
                        saved.card.worktree = card.worktree
                    if (worker := saved.member(ident)) and prepared.worktree and own != prepared.worktree:
                        worker.worktree = prepared.worktree
                        worker.options = {**worker.options, "tree_key": prepared.options["tree_key"]}
                    await db.commit()
        if before is None:
            return
        async with self.board.session() as db:
            chat = await store.load(db, owner, card_id, lock=True)
            card, m = chat.card, chat.member(ident)
            if m is None or m.options.get("outage") != outage or not await self._ready(db, chat, m):
                return
            if (m.assignee, m.wanted_model, m.lead, m.writes, card.round, card.folder) != (
                    prepared.assignee, prepared.wanted_model, prepared.lead, prepared.writes, draft.card.round, draft.card.folder):
                self.wake()
                return
            m.choice = prepared.choice
            if error:
                return await self._wait(db, chat, m, error)
            # Serialize only the last count and insert. The transaction releases the gate at commit.
            await db.execute(select(func.pg_advisory_xact_lock(func.hashtext("aoitalk.chat.capacity"))))
            if await self.full(db):
                return True
            if place:
                if await db.scalar(select(ChatTurn.id).where(ChatTurn.place == place, ChatTurn.state != "settled")):
                    return
                # A writer may even have started and settled while we were taking the snapshot.
                if await db.scalar(select(ChatTurn.id).where(ChatTurn.place == place, ChatTurn.settled_at >= prepared_at)):
                    self.wake()
                    return
            unopened = bool(route and on_kt(route.executor, card.source) and m.native_session and not m.native_session.get("kt"))
            goes_on = (m.native_session and not unopened and not m.options.get("fresh") and m.folder == prepared.folder
                       and m.route and route and route_key(_entry(m.route)) == route_key(route))
            if route and not m.assignee and not goes_on and await self._taken(db, route):
                return await self._wait(db, chat, m, "担当の空きを待っています。")
            if unopened:
                # 移行前の会話は開けない。新しい会話の最初の入力に記録を含める。
                m.native_session = None
            elif m.folder != prepared.folder and not (m.native_session or {}).get("over") and not (m.native_session or {}).get("kt"):
                m.native_session = None
            m.folder = prepared.folder
            note = None
            if route:
                m.kind, m.handle = prepared.kind, prepared.handle
                m.role, m.difficulty = prepared.role, prepared.difficulty
                m, note = await handover(db, chat, m, route.executor, route.model)
                m.route = external._route_json(route)
                m.options = {**m.options, "hears": "after", "skip_model": None}
                if m.options.get("progress_summary") and not m.native_session:
                    m.options = {**m.options, "handover": m.options["progress_summary"]}
                if m.lead:
                    card.route = m.route
                    card.options = {**card.options, "choice": m.choice}
            rows = await turns.deliveries(db, m)
            if poll := m.options.get("poll_messages"):
                if route and _polling(m):
                    # The poll can only acknowledge the original batch and its retry notice.
                    original = set(poll)
                    rows = [r for r in rows if str(r.message_id) in original]
                m.options = {k: v for k, v in m.options.items() if k != "poll_messages"}
            retry = False
            if notice := m.options.get("kt_retry"):
                if not runner:
                    m.options = {k: v for k, v in m.options.items() if k != "kt_retry"}
                if (route or runner) and (m.native_session or {}).get("kt") and not m.options.get("fresh"):
                    # この通知だけでモデルを替える。同時に届いた発言は通常の途中入力で渡す。
                    if notices := [r for r in rows if str(r.message_id) == notice]:
                        rows, retry = notices, True
            if not rows:
                return
            turn = ChatTurn(id=uuid.uuid4(), chat_id=chat.id, member_id=m.id, place=place, before=before)
            db.add(turn)
            await db.flush()
            await turns.claim(db, turn, rows, "start")
            if outage:
                m.options = {k: v for k, v in m.options.items() if k != "outage"}
            m.state, m.error, m.waits_until, turn.doing = "running", None, None, "作業を始めています"
            card.status, card.started_at, card.finished_at, card.error = "running", card.started_at or datetime.utcnow(), None, None
            card.attempts += 1
            if fresh := m.options.get("fresh"):
                m.native_session = None
                m.options = {**m.options, "fresh": None, "handover": fresh}
            if card.source == "cli_session" and m.lead:
                # Only a receipt lookup needs the original text again. A follow-up uses the pending mail.
                receipt = (card.options.get("metadata") or {}).get("muse_reconcile_only")
                resume = m.native_session or card.options.get("resume")
                text = card.body if receipt else "\n\n".join(
                    msg.text if msg.by == rules.OWNER and not msg.refs and not msg.attachments else turns.line(msg)
                    for msg in await turns.messages(db, chat, rows))
            else:
                resume = m.native_session if route else None
                text = await turns.instruction(db, chat, m, rows, continuing=bool(resume), include_record=unopened) if route and not retry else ""
            if self.board.closing or (self.updating or is_paused(self.board.config)) and not card.options.get(CHAT):
                return
            await publish(self.server, db, chat, note)
            if route:
                note_route_assignment(str(m.id), route)
            self._launch(turn.id, self._run(chat, m, turn.id, runner, route, text, resume, retry=retry))

    async def produce(self, card, folder, body):
        """An app's production step uses its existing turn and slot, even at concurrency one."""
        async with self.board.session() as db:
            chat = await store.load(db, card.owner_id, card.id, lock=True)
            member = chat.lead
            member.role, member.folder = "build", str(folder)
            turn = await db.get(ChatTurn, self.current_turn())
            run = await db.get(AgentRun, turn.run_id) if turn.run_id else None
            if run and run.status == "running" and (run.resume_handle_json or {}).get("kt"):
                route = _entry(run.route_json)
            else:
                run = None
                route, member.choice = await self._choose(chat, member)
            if not route:
                return {"status": "queued", "error": "制作担当の空きを待っています。"}
            retry = bool(member.options.get("kt_retry") and route.executor in ON_RUNTIME
                         and (member.native_session or {}).get("kt"))
            member.options = {k: v for k, v in member.options.items() if k != "kt_retry"}
            member.route = external._route_json(route)
            await db.commit()
        card.options = {**card.options, "agent": card.options["producer"]}
        workspace = WorkspaceSpec(str(folder), True, (str(folder),), commands=True)
        result, last = await external.attempt(self.board, card, route, body, workspace=workspace, rejoin=run,
            retry=retry, resume=member.native_session if retry else None,
            tool_ids=("chat",) if route.executor in ON_RUNTIME else (*external._tools(), "chat"),
            metadata={LENT_TOOLS: ("chat",), "owner_delegated": True,
                "workspace_mode": "in_place", "aoidots_native_host": True})
        return external._outcome(route, result, last)

    async def _run(self, chat, m, ident, runner, route, text, resume, *, rejoin=None, retry=False):
        from ..outbound_privacy_service import set_privacy_policy_context
        from src.jobs.routing import clear_route_assignment
        from ..terrarium import ReceiptPending

        card = chat.card
        async def progress(item):
            delta = "".join(x.get("text", "") for x in item.transcript if x.get("kind") == "message")
            events = []
            async with self.board.session() as db:
                turn = await db.get(ChatTurn, ident)
                if turn.stop_at or turn.ended_at:
                    return
                member = await db.get(ChatMember, m.id)
                turn.doing = item.summary[:300]
                if not on_kt(route.executor, card.source) and item.usage and item.usage.requests == 1 and item.usage.input_known:
                    member.options = {**member.options, "large_context": item.usage.input_tokens >= 90_000}
                events.append(event("chat.member", chat_id=str(chat.id),
                                    member=shape.member(member, await shape.labels(db, chat.id), turn=turn)))
                if delta:
                    events.append(event("chat.stream", chat_id=str(chat.id), member_id=str(m.id), run_id=str(turn.run_id), delta=delta))
                await db.commit()
            await store.publish(self.server, card.owner_id, *events)

        try:
            set_privacy_policy_context(**await self.board.privacy(card))
            if runner:
                outcome = await runner(self.board, card)
            else:
                worker = route.executor
                tools, lent = external.member_tools(card, m, worker)
                if card.options.get("instructions", True) and not resume:
                    from ..work_rule_service import load_active_work_rules_prompt_async
                    first = m.lead and not retry and not rejoin and (not m.role or m.role == choice.purpose(card))
                    extra, recalled = await asyncio.gather(
                        load_active_work_rules_prompt_async(str(card.owner_id),
                            project_id=str(card.project_id) if card.project_id else None, include_guidance=False),
                        aoidots_recall.told(self.board, card, executor=worker if first else "", lent=lent))
                    text = "\n\n".join(filter(None, (text, extra, recalled)))
                restricted = external.read_only(card, m)
                workspace = WorkspaceSpec(m.folder, not restricted, (m.folder,), commands=not restricted) if m.folder else None
                policy = dict(card.options.get("metadata") or {})
                policy.pop('workspace_actions', None)
                if m.lead and m.writes and m.kind == 'aoidots' and 'chat' in lent:
                    from ..shared_resources import workspaces
                    if workspaces.PROVIDERS['cloudflare']():
                        allowed = await workspaces.selection(self.server.get_shared_resource_runtime(),
                            workspaces.WorkspaceReference(card.owner_id, card.id), m.id)
                        if allowed:
                            tools, lent = (*tools, workspaces.TOOL), (*lent, workspaces.TOOL)
                            policy['workspace_actions'] = list(allowed)
                result, last = await external.attempt(self.board, card, route, text, workspace=workspace, tool_ids=tools,
                    documents=aoidots_files.documents(aoidots_files.named(card.body)) if worker == "gemini_web" and not resume else (),
                    resume=resume, on_event=progress, turn_id=ident, rejoin=rejoin, retry=retry,
                    # A conversation answers this turn to its end, and only the next one goes to another model.
                    gives_way=card.source != "cli_session" and not card.options.get(CHAT), metadata={**policy,
                        "workspace_mode": "worktree" if m.worktree or card.worktree else "in_place", "owner_delegated": True,
                        "aoidots_native_host": True, "owner_named": bool(m.assignee), LENT_TOOLS: lent})
                outcome = external._outcome(route, result, last)
                outcome["run_id"] = last["run_id"]
                outcome["summary"] = result.output_text if result.final_message_text is None else result.final_message_text
                if card.source != "cli_session" and resume and not result.succeeded and external._unopened(result, worker):
                    outcome["fresh"] = True
                if result.evidence.get("interrupted"):
                    outcome["status"] = "interrupted"
                if not on_kt(worker, card.source) and aoidots_handover.uncertain(result.evidence.get("tool_calls", ())):
                    outcome["uncertain"] = True
        except ReceiptPending as exc:
            # Leave the run and inputs open. tick rejoins this exact run, not a fresh attempt.
            async with self.board.session() as db:
                turn = await db.get(ChatTurn, ident, with_for_update=True)
                if turn and not turn.ended_at and not turn.stop_at:
                    turn.doing = f"結果の照合待ち：{exc}"
                    await db.commit()
            raise
        except Exception as exc:
            logger.exception("Attempt failed for %s", ident)
            outcome = {"status": "failed", "error": str(exc)}
        finally:
            clear_route_assignment(str(m.id))
        await self._finish(card.owner_id, chat.id, ident, outcome)

    async def _finish(self, owner, chat_id, ident, outcome: dict[str, Any] | None = None):
        """Reconcile outstanding input IDs before releasing this turn's capacity."""
        self.live.pop(ident, None)
        if in_flight := self.steering.get(ident):
            # The provider has closed this turn. Resolve a missing receipt from its durable record.
            in_flight.cancel()
            await asyncio.gather(in_flight, return_exceptions=True)
            self.steering.pop(ident, None)
        async with self.board.session() as db:
            turn, m, run = (await db.execute(select(ChatTurn, ChatMember, AgentRun)
                .join(ChatMember, ChatMember.id == ChatTurn.member_id)
                .outerjoin(AgentRun, AgentRun.id == ChatTurn.run_id).where(ChatTurn.id == ident))).one()
            if turn.ended_at or turn.chat_id != chat_id or m.chat_id != chat_id:
                return
            if outcome and outcome.get("run_id") and str(turn.run_id) != outcome["run_id"]:
                return

            gone = await db.scalar(select(ConversationSession.deleted_at).where(ConversationSession.id == chat_id))
            handle = (run and run.resume_handle_json) or m.native_session
            pending = [str(key) for key in await db.scalars(select(ChatInput.id).where(
                ChatInput.turn_id == ident, ChatInput.settled_at.is_(None)))]
            recovered = outcome is None
            kt = run and run.executor_id in ON_RUNTIME and (handle or {}).get("kt")
            if kt and (run.user_id != str(owner) or run.session_id != chat_id or run.chat_member_id != m.id):
                return
            rejoin = recovered and kt and run.status == "running" and not (gone or turn.stop_at)
            if rejoin:
                chat = await store.load(db, owner, chat_id)
            elif outcome is None:
                card = await db.get(KanbanCard, run.job_id) if run else None
                if run and (run.result or {}).get("card_stop") in ("step_limit", "checkpoint"):
                    outcome = {"status": "interrupted", "summary": run.result.get("text"), "result": run.result}
                elif run and run.status == "succeeded" and (not card or card.options.get("runner_done") or card.source not in self.board.runners):
                    outcome = {"status": "done", "summary": (run.result or {}).get("text"), "result": run.result}
                elif run and run.status == "failed":
                    evidence = run.result or {}
                    interrupted = evidence.get("interrupted") or run.failure_class == "interrupted"
                    outcome = {"status": "interrupted" if interrupted else "failed", "error": run.error,
                               "summary": evidence.get("text"), "uncertain": evidence.get("uncertain"),
                               "result": {**evidence, "failure_class": run.failure_class}}
                else:
                    outcome = {"status": "interrupted", "error": "作業が中断しました。途中の操作の結果を確かめてから続けてください。"}
            if recovered and run and run.status != "succeeded" and m.route and not kt:
                turn.state = "unsure"
                await db.commit()
        if rejoin:
            # 回も入力も精算しない。同じ実行に戻し、切断中の結果も KT から受け取る。
            runner = self.board.runners.get(chat.card.source) if m.lead and not chat.card.options.get("runner_done") else None
            return await self._run(chat, m, ident, runner, _entry(run.route_json), run.objective, handle, rejoin=run)
        seen = {}
        if kt and (gone or turn.stop_at or pending):
            host = self.board.host(owner)
            if gone or turn.stop_at:
                await host.cancel_conversation(handle["conversation"])
            if pending and not gone:
                seen = await host.seen(_entry(m.route), handle, m.folder, pending)
        if run and m.route and not kt and m.route["executor"] not in RELAYED:
            executor = self.board.executors.get(m.route["executor"])
            if recovered and run.status != "succeeded" and executor:
                from src.jobs.types import AttemptHandle
                # A request that would be joined again after a restart is still open, whatever its run says.
                if gone or run.status == "running" and (turn.stop_at or m.route["executor"] not in external.REJOINS):
                    await executor.cancel(AttemptHandle(str(run.id), run.executor_id, handle or {}))
                if child := (run.progress_json or {}).get("child"):
                    await asyncio.to_thread(external.stop_child, child)
            if pending and hasattr(executor, "seen"):
                try:
                    route = _entry(m.route)
                    if run.status != "succeeded" or executor.capabilities(route).live_input:
                        seen = await executor.seen(route, handle or {}, m.folder, pending)
                except Exception:
                    logger.warning("Could not reconcile input for %s", ident, exc_info=True)
        if gone:
            return await self._drop(ident)
        async with self.board.session() as db:
            chat = await store.load(db, owner, chat_id, lock=True)
            turn = await db.get(ChatTurn, ident, with_for_update=True)
            if turn.ended_at or turn.chat_id != chat_id or turn.run_id != (run.id if run else None):
                return
            card, m = chat.card, chat.member(turn.member_id)
            if m is None:
                raise LookupError("作業中の担当が見つかりません")
            status = "stopped" if turn.stop_at or card.status == "cancelled" else outcome["status"]
            if kt and (run.user_id != str(owner) or run.session_id != chat_id or run.job_id != card.id
                       or run.chat_member_id != turn.member_id):
                return
            if status != "stopped" and kt and (run.result or {}).get("card_stop") == "missing_reply":
                status = "blocked"
                outcome["error"] = run.error
            # A pre-upgrade run may have persisted an empty successful reply before settlement.
            if (recovered and status == "done" and run and m.route and card.source != "cli_session"
                    and card.source not in self.board.runners
                    and not (outcome.get("summary") or "").strip() and not (outcome.get("result") or {}).get("artifacts")
                    and (outcome.get("result") or {}).get("output") is None):
                status = "failed"
                outcome = {**outcome, "error": "モデルの返事が空でした。", "result": {"card_stop": "empty"}}
            if card.source == "cli_session" and status == "interrupted" and run:
                # A lost CLI response must be reconciled by that session, never sent again.
                status = "failed"
            if run and run.status == "running":
                stale = await db.get(AgentRun, run.id, with_for_update=True)
                if stale.status != "running" or stale.ended_at or kt and status != "stopped":
                    return
                stale.status, stale.failure_class, stale.ended_at = "failed", "interrupted", datetime.utcnow()
            notes = []
            if status != "stopped" and run and (run.progress_json or {}).get("used_tools"):
                from .people import tool_record

                if record := tool_record(run.progress_json["used_tools"]):
                    notes.append(await store.write(db, chat, store.NOTE, record, kind="record",
                        client_message_id=f"record:{ident}", run={"run_id": str(run.id)}))
            question = None
            uncertain = False
            rejoins = m.route and m.route["executor"] in external.REJOINS
            over = (handle or {}).get("over")
            unsent = rejoins and (handle or {}).get("phase") == "new"
            if (rejoins and handle and not over and not unsent and status == "failed"
                    and (outcome.get("result") or {}).get("remote_turn_unresolved")):
                # Reconcile the original submission. A new start could post the same request twice.
                status = "interrupted"
                outcome = {**outcome, "result": {**(outcome.get("result") or {}), "card_stop": None}}
            stop = (outcome.get("result") or {}).get("card_stop")
            segment = stop in ("checkpoint", "step_limit")
            polling = rejoins and not segment and status == "interrupted" and handle and not over and not unsent
            original = []
            for item in await db.scalars(select(ChatInput).where(
                    ChatInput.turn_id == ident, ChatInput.settled_at.is_(None)).with_for_update()):
                state = seen.get(str(item.id), "unsure" if run else "unread") if not unsent else "unread"
                if item.kind == "start" and kt and ((run.run_metadata or {}).get("kt_retry") or (run.result or {}).get("kt_refused")):
                    state = "read"  # 拒否を受けた依頼は KT にある。モデル変更の通知も送らない。
                if (item.kind == "start" and over and status == "interrupted" and run and run.resume_handle_json
                        and "lost" in handle and not handle.get("unsent")):
                    state = "read"  # It broke off after this. Its own conversation still holds the request.
                if item.kind == "start" and str(item.id) not in seen and (
                        segment or status in ("done", "blocked") or status == "failed" and card.source in self.board.runners):
                    state = "read"
                uncertain |= state == "unsure"
                if polling and item.kind == "start":
                    original = [str(mid) for mid in await db.scalars(select(ChatDelivery.message_id).where(
                        ChatDelivery.input_id == item.id))]
                await turns.confirm(db, item, state, final=True)
            facts = outcome.get("result") or {}
            if rejoins:
                # An open request is polled after interruption. A closed one takes new mail, also when the next one never went out.
                kept = unsent and (m.native_session or {}).get("over")
                m.native_session = handle if polling or over else m.native_session if kept else None
            elif handle and m.route and (over or handle.get("native_session_id") or handle.get("conversation")):
                m.native_session = handle
            if status != "stopped" and run and run.result:
                # A durable run is the receipt even if the server died before writing the reply.
                facts = {**facts, "usage": run.result.get("usage")}
            if status == "stopped" and m.state == "running":
                m.state = "stopped"
            if uncertain and not kt:
                m.options = {**m.options, "handover": "前の回に届いたか確かめられない。済んだ操作は繰り返さない。"}
            if status != "stopped":
                m.state = "resting"
                if m.lead and card.source in self.board.runners and not card.options.get("runner_done"):
                    card.options = {**card.options, **outcome.get("options", {}), "runner_done": status == "done"}
                action = None
                if m.route and card.source != "cli_session" and status in ("failed", "interrupted"):
                    action = _recovery(m, status, outcome, round_number=card.round,
                                       restarting=self.board.closing or self.updating)
                if action is None and status != "interrupted":
                    m.options = {k: v for k, v in m.options.items() if k != "retry_model"}
                if status == "done":
                    m.turns += 1
                    m.options = {k: v for k, v in m.options.items() if k not in ("tried", "interruptions", "broke", "skip_model", "progress_summary", "handoff")
                                 and (k != "handover" or uncertain)}
                    reports = m.lead or chat.lead.state == "stopped"
                    if reports:
                        card.result = facts
                    if text := outcome.get("summary"):
                        message = await store.write(db, chat, m, text, client_message_id=f"turn:{ident}",
                            run={"run_id": str(turn.run_id), "model": (m.route or {}).get("model")})
                        await db.flush()
                        turn.message_id = message.id
                        await turns.spoke(db, m)
                        notes.extend([message, await turns.exchange(db, chat)])
                        if reports:
                            card.summary = text
                elif run and (run.result or {}).get("code") == "provider_screened":
                    # A content refusal belongs to this input. Do not resend it on another route.
                    status = "blocked"
                    card.error = outcome.get("error")
                elif (m.route and card.source != "cli_session" and card.source not in self.board.runners
                      and status in ("failed", "blocked") and not (polling or uncertain or outcome.get("uncertain")
                          or facts.get("dispatch_block_reason") or facts.get(external.SWITCHED_OFF)
                          or facts.get("side_effects") or facts.get("remote_turn_unresolved"))
                      and stop in (None, FailureClass.UNAVAILABLE, FailureClass.TIMEOUT_PRE_EFFECT, "timeout")
                      and facts.get("failure_class") in (None, FailureClass.UNAVAILABLE, FailureClass.TIMEOUT_PRE_EFFECT)
                      and aoidots_verdict.outage(outcome.get("error") or "")):
                    status = "queued"
                    m.options = {**m.options, "progress_summary": _summary(m, run, outcome, segment)}
                    notes.append(await recovery.defer(db, chat, m, ident, outcome["error"]))
                elif action:
                    status = "interrupted"
                    m.error = card.error = None
                    model = m.route.get("model") or m.route["executor"]
                    summary = _summary(m, run, outcome, segment)
                    if outcome.get("fresh"):
                        m.native_session = None
                    m.options = {**m.options, "broke": False, "kt_retry": None, "skip_model": None,
                                 "progress_summary": summary, "handover": summary, "retry_model": None}
                    if action == "switch":
                        m.assignee = m.wanted_model = None
                        if m.lead:
                            card.assignee = None
                            card.options = {k: v for k, v in card.options.items() if k not in ("route", "model")}
                        m.options = {**m.options, "skip_model": model, "handoff": True,
                                     "tried": [*m.options.get("tried", []), route_key(_entry(m.route))]}
                        reason = "別のモデルが続きから進めます。"
                    elif action == "retry":
                        m.options = {**m.options, "retry_model": [card.round, model]}
                        reason = "応答が途切れたため、同じモデルで続きから進めます。"
                    else:
                        m.options = {**m.options, "broke": True}
                        reason = "ここまでの作業を引き継いで続けます。"
                    notes.append(await store.write(db, chat, store.NOTE, reason, kind="note", to=[m.id],
                                                   client_message_id=f"retry:{ident}"))
                elif status in ("blocked", "queued"):
                    card.error = outcome.get("error")
                    if status == "queued":
                        m.state, m.waits_until = "waiting", datetime.utcnow() + timedelta(minutes=1)
                        notes.append(await store.write(db, chat, store.NOTE, "作業を続けます。", kind="note", to=[m.id]))
                elif (m.assignee or m.wanted_model) and not m.options.get("invited") and facts.get("failure_class") in (
                        FailureClass.TOOL_DENIED, FailureClass.AUTHENTICATION):
                    status = "blocked"
                    card.error = outcome.get("error")
                    action = ("もう一度ログイン" if facts["failure_class"] == FailureClass.AUTHENTICATION
                              else "必要な操作の権限を確認")
                    question = await asks.ask(db, chat, m, key=f"access:{ident}", kind="text",
                                              question=f"{names.labels(chat.members)[m.id]} が続けられません。{action}してから返事をください。",
                                              about=card.error or "")
                elif card.source != "cli_session" and not outcome.get("uncertain") and m.route and (
                        card.source not in self.board.runners or card.options.get("runner_done")
                        or kt and (run.result or {}).get("kt_refused")):
                    interrupted = status == "interrupted"
                    retry = interrupted or outcome.get("fresh")
                    if outcome.get("fresh"):
                        m.native_session = None
                        outcome["error"] = "続きの会話を開けなかったため、記録を渡して始め直します。"
                    off = facts.get(external.SWITCHED_OFF)
                    if not retry and (off or m.options.get("invited")):
                        # Another worker picked it, or the owner switched it off. Only the owner's own pick is waited for.
                        m.assignee = m.wanted_model = None
                    if not retry and (m.assignee or m.wanted_model):
                        from src.jobs.quota_status import _extract_run_reset_at

                        status, m.state = "limited", "waiting"
                        reset = _extract_run_reset_at(run)
                        now = datetime.utcnow()
                        back = reset.replace(tzinfo=None) if reset else None
                        m.waits_until = back if back and back > now else now + timedelta(minutes=1)
                    else:
                        status = "interrupted" if interrupted else "limited"
                        tried = m.options.get("tried", [])
                        # Whoever refused before a cut may work again after it. Who does not is left out by its own state.
                        m.options = {**m.options, "tried": [] if interrupted else tried if retry else [*tried, route_key(_entry(m.route))],
                                     "handoff": bool(m.options.get("handoff") or not retry),
                                     "broke": interrupted and bool(m.native_session)}
                    m.error = outcome.get("error")
                    if m.state == "waiting":
                        card.error = m.error
                    switching = kt and (run.result or {}).get("kt_refused")
                    reason = (f"{m.handle} が途中で止まりました。途中の操作の結果を確かめてから続けてください。" if interrupted
                              else outcome["error"] if outcome.get("fresh") else
                              f"{m.handle} が途中で止まりました。再開できるまで待ちます。" if m.state == "waiting" else
                              f"{m.handle} のモデルを切り替えます。" if switching else
                              f"{m.handle} は設定で無効になりました。別の担当に替えます。" if off else
                              f"{m.handle} が途中で止まりました。別の担当に替えます。")
                    if (interrupted and not over and not recovered and not self.board.closing and not self.updating
                            and (polling or facts.get("failure_class") != FailureClass.INTERRUPTED)):
                        card.error = self._interrupted(m)
                        reason = f"{m.handle} の{card.error}"
                    notes.append(await store.write(db, chat, store.NOTE, reason, run={"run_id": turn.run_id},
                        kind="note", to=[m.id], client_message_id=f"retry:{ident}"))
                    if polling:
                        m.options = {**m.options, "poll_messages": [*original, str(notes[-1].id)]}
                    elif switching:
                        m.options = {**m.options, "kt_retry": str(notes[-1].id)}
            if run and status in ("failed", "stopped", "blocked"):
                reason = f"{m.handle} の作業を止めました。" if status == "stopped" else f"{m.handle} が途中で止まりました。"
                notes.append(await store.write(db, chat, store.NOTE, reason, run={"run_id": turn.run_id},
                    kind="note", wake=False, client_message_id=f"end:{ident}"))
            turn.state, turn.outcome, turn.error, turn.ended_at = "ended", status, outcome.get("error"), datetime.utcnow()
            turn.doing = None
            if place := m.options.get("moves"):
                m.options = {key: value for key, value in m.options.items() if key != "moves"}
                if status not in ("failed", "stopped", "blocked"):
                    notes.append(await store.write(db, chat, store.NOTE, f"作業フォルダを {place} にしました。ここで続けてください。",
                        kind="note", to=[m.id], client_message_id=f"folder:{ident}"))
            if status == "done" and turn.message_id:
                # Publish the reply and completion together. An ended turn still
                # reserves its place until the durable diff has been collected.
                await db.flush()
                state, *_ = await self._standing(db, chat, turn, latest=True)
                # With a checkout of its own it is over once its changes are in the repository, with subtasks once they are through.
                if state == "done" and not (card.worktree and chat.lead.writes or card.options.get(SUBTASKS) or self._judges(card)):
                    _set_status(card, state, turn)
            await publish(self.server, db, chat, *notes)
            self.wake()
            if question:
                await asks.told(self.server, question)

    async def _drop(self, ident):
        """The chat of this turn was deleted. Nobody is left to tell, so the turn only closes and gives its place back."""
        from src.jobs.routing import clear_route_assignment

        async with self.board.session() as db:
            turn = await db.get(ChatTurn, ident, with_for_update=True)
            member = await db.get(ChatMember, turn.member_id)
            card = await db.scalar(select(KanbanCard).where(KanbanCard.chat_id == turn.chat_id, KanbanCard.folded_into.is_(None)))
            now = datetime.utcnow()
            for item in await db.scalars(select(ChatInput).where(ChatInput.turn_id == ident, ChatInput.settled_at.is_(None))):
                await turns.confirm(db, item, "unread", final=True)
            run = await db.get(AgentRun, turn.run_id) if turn.run_id else None
            if run and run.status == "running":
                run.status, run.failure_class, run.ended_at = "failed", "interrupted", now
            turn.state, turn.outcome, turn.doing = "settled", turn.outcome or "stopped", None
            turn.stop_at, turn.ended_at, turn.settled_at = turn.stop_at or now, turn.ended_at or now, now
            if member:
                member.state, member.waits_until = "stopped", None
            if card and card.status in OPEN:
                card.status, card.finished_at = "cancelled", now
            await db.commit()
        clear_route_assignment(str(turn.member_id))
        self.dropped.discard(ident)
        self.wake()

    @staticmethod
    def _interrupted(member) -> str:
        count = member.options.get("interruptions", 0) + 1
        minutes = (1, 5, 15, 30)[min(count - 1, 3)]
        member.options = {**member.options, "interruptions": count}
        member.state = "waiting"
        member.waits_until = datetime.utcnow() + timedelta(minutes=minutes)
        member.error = f"作業が中断しました。{minutes}分後に途中の結果を確認して続けます。"
        return member.error

    async def _settle(self, owner, chat_id, ident):
        async with self.board.session() as db:
            chat = await store.load(db, owner, chat_id)
            turn = await db.get(ChatTurn, ident)
            if turn.state != "ended":
                return
            m = chat.member(turn.member_id)
            if m is None:
                raise LookupError("作業を終えた担当が見つかりません")
            message = await db.get(ConversationMessage, turn.message_id) if turn.message_id else None
            run = await db.get(AgentRun, turn.run_id) if turn.run_id else None
            artifacts = (run.result or {}).get("artifacts", ()) if run else ()
            missing = _auto_land(chat) and not (Path(chat.card.worktree["path"]) / ".git").exists()
            lost = missing and not await made.landed(db, chat)
        if m.lead and turn.outcome == "done" and message and finished_numbers(message.content, len(chat.card.options.get(SUBTASKS) or ())):
            await self._end_helpers(owner, chat_id, turn)
        if not missing:
            await made.after_turn(self.server, chat, m, message, turn.before or {}, artifacts)
            await self._gather(owner, chat, m, message)
        checkout = await self._settlement(owner, chat_id, ident, lost=lost)
        if checkout:
            # Judge a possible outage before landing or asking for dirty changes again.
            # Other reports can still use evidence of automatic landing as before.
            kind = None
            if self._judges(checkout.card) and aoidots_verdict.transport(checkout.card.summary):
                kind = await aoidots_verdict.judge(self.board, checkout.card)
                if kind == aoidots_verdict.RECOVERY:
                    return await self._settlement(owner, chat_id, ident, outage=True)
                if kind == aoidots_verdict.OWNER:
                    return await self._settlement(owner, chat_id, ident, results={},
                        left=aoidots_verdict.line(kind, checkout.card.summary))
            # Keep the turn ended (and its place reserved) until Git has finished.
            if not missing and _auto_land(checkout):
                try:
                    result = await made.land(self.server, checkout, checkout.lead, automatic=True)
                    # With "checkout" the change is in; only the owner's own open files keep this PC's folder behind.
                    problem = result.get("error")
                except (ValueError, OSError, RuntimeError) as exc:
                    problem = str(exc) or type(exc).__name__
                if problem:
                    return await self._settlement(owner, chat_id, ident, problem=problem)
                if result and kind != aoidots_verdict.FINISHED:
                    kind = None  # What was open before this landing may be done with it. Judge again with that evidence.
            elif not missing and (rest := await self._left_out(checkout)):
                return await self._settlement(owner, chat_id, ident, rest=rest)
            if kind is None and self._judges(checkout.card):
                kind = await aoidots_verdict.judge(self.board, checkout.card)
                if kind == aoidots_verdict.RECOVERY:
                    return await self._settlement(owner, chat_id, ident, outage=True)
            rest, left = await self._unfinished(checkout, kind or aoidots_verdict.FINISHED)
            if rest:
                return await self._settlement(owner, chat_id, ident, rest=rest)
            report = checkout.card.summary
            results = {}
            for item in [*checkout.members, checkout.card]:
                if item.worktree:
                    kept, report = await self.board._finish_checkout(item, report)
                    results[item.id] = kept
            await self._settlement(owner, chat_id, ident, results, report, left=left)

    async def _end_helpers(self, owner, chat_id, turn):
        """The lead reported every subtask as finished. Nobody goes on with what is no longer needed."""
        from .people import stop

        async with self.board.session() as db:
            chat = await store.load(db, owner, chat_id, lock=True)
            if (await self.board.subtasks(db, chat.card))[1]:
                return
            # Whom the owner asked, or whom this very report asks for more, has work that the report does not speak of.
            asked = select(ChatDelivery.member_id).join(ConversationMessage, ConversationMessage.id == ChatDelivery.message_id)
            kept = set(await db.scalars(asked.where(ChatDelivery.chat_id == chat.id, ChatDelivery.now, or_(
                ChatDelivery.message_id == turn.message_id, (ConversationMessage.role == "user") & ~ChatDelivery.first))))
            stopped, withdrawn = [], []
            for m in chat.members:
                if not m.lead and eligible(m) and m.id not in kept:
                    stopped.append((m.id, await stop(db, m)))
                    withdrawn += await asks.withdraw(db, chat.id, member_id=m.id)
            await publish(self.server, db, chat)
        for member_id, turn_id in stopped:
            if turn_id:
                await self.stop_member(member_id, turn_id=turn_id)
        for question in withdrawn:
            await asks.told(self.server, question)

    def _judges(self, card) -> bool:
        """Whether a report is read against its request. A talk, a borrowed session and an app's own procedure have no such end."""
        return (bool(card.summary) and not card.options.get(CHAT) and card.source != "cli_session"
                and card.source not in self.board.runners)

    @staticmethod
    async def _return_notice(db, chat, kind=aoidots_verdict.MORE, *, amended_only=False):
        # A new instruction can arrive mid-turn without advancing card.round.
        msg, number = ConversationMessage, chat.card.round
        latest = await db.scalar(select(msg).where(msg.session_id == chat.id, msg.sender_id == rules.OWNER,
            msg.role == "user", msg.deleted_at.is_(None)).order_by(msg.created_at.desc(), msg.id.desc()).limit(1))
        # Waiting for a word already given is another reason than unfinished work. Each is told once for the same request.
        given = kind == aoidots_verdict.AUTHORIZED
        key = f"authorized:{number}" if given else f"left:{number}"
        told = [msg.client_message_id == key, msg.client_message_id.like(key + ":%")]
        if not given:
            told.append(msg.client_message_id == f"left-other:{number}")
        if amended_only:  # After a restart, a correction that went out with either notice is not sent again.
            told += [msg.client_message_id == f"authorized:{number}", msg.client_message_id.like(f"authorized:{number}:%")]
        previous = await db.scalar(select(func.max(msg.created_at)).where(
            msg.session_id == chat.id, msg.sender_id == store.NOTE, or_(*told)))
        if previous is not None:
            if not latest or latest.created_at <= previous:
                return None
            key += f":{latest.id}"
        elif amended_only:
            return None
        text = ("依頼原文と直近の報告を照合し、依頼のうち未実施の項目だけを今ここで最後まで済ませてください。"
                "済んだ操作は繰り返さず、依頼外の作業や本人の事後確認だけなら完了としてください。")
        if given:
            text = ("本人の発言に、今回の一時的なサービス停止・再起動または通常の APK 公開への明示許可の候補があります。"
                    "対象・操作・範囲が残作業と完全に一致し、撤回がなく、実行ツールの許可もある場合だけ、同じ本人確認を重ねずに進めて実結果を報告してください。"
                    "単なる作業依頼を許可と推測せず、対象・範囲が不明なら本人に確認してください。済んだ操作は繰り返さないでください。"
                    "AoiTalk 自身の再起動は取り込みの後に自動で行われるので、自分では行わないでください。"
                    "この知らせは新しい許可ではありません。課金、外部への連絡や他の公開、削除、認証や権限の変更への許可にはなりません。"
                    "ツールや自動審査が断った操作は別の方法で通さずに、断られた内容を報告してください。")
        if latest and latest.content != chat.card.body:
            text += "\n本人の最新の指示\n" + latest.content
        return key, text

    async def resume_amendments(self):
        """Recover a correction previously blocked by a notice for the older request."""
        async with self.board.session() as db:
            rows = (await db.execute(select(KanbanCard.owner_id, KanbanCard.chat_id).join(
                ConversationSession, ConversationSession.id == KanbanCard.chat_id).where(
                ConversationSession.deleted_at.is_(None), KanbanCard.folded_into.is_(None),
                KanbanCard.status == "blocked", KanbanCard.options[LEFT].as_string().is_not(None)))).all()
        for owner, chat_id in rows:
            async with self.board.session() as db:
                chat = await store.load(db, owner, chat_id, lock=True)
                card, lead = chat.card, chat.lead
                if (card.status != "blocked" or not self._judges(card) or not eligible(lead) or lead.state != "resting"
                        or await db.scalar(select(or_(*(q.exists() for q in _outstanding(chat)))))):
                    continue
                # Only migrate the old synthetic report-view wait, never an actual question.
                if (card.options.get(LEFT) == card.error == "本人に頼むこと：報告を見てください"
                        and aoidots_verdict.transport(card.summary) == "home-mcp" and aoidots_verdict.outage(card.summary)):
                    note = await recovery.defer(db, chat, lead, f"legacy:{card.round}", card.summary)
                    card.status, card.finished_at, card.told_status = "queued", None, None
                    card.options = {k: v for k, v in card.options.items() if k != LEFT}
                    await publish(self.server, db, chat, note)
                    continue
                if card.options.get(LEFT) != aoidots_verdict.line(aoidots_verdict.MORE, card.summary):
                    continue
                if notice := await self._return_notice(db, chat, amended_only=True):
                    note = await store.write(db, chat, store.NOTE, notice[1], kind="note", to=[lead.id],
                                             client_message_id=notice[0])
                    card.status, card.error, card.finished_at = "queued", None, None
                    card.options = {k: v for k, v in card.options.items() if k != LEFT}
                    lead.options = {**lead.options, "handoff": True, "tried": []}
                    await publish(self.server, db, chat, note)

    async def _unfinished(self, chat, kind) -> tuple[tuple[str, str] | None, str]:
        """The notice for a lead who ends while something of the request is open, and else what the card shows as left."""
        left = aoidots_verdict.line(kind, chat.card.summary)
        if kind == aoidots_verdict.OWNER or not eligible(chat.lead):
            return None, left
        async with self.board.session() as db:
            numbers = ", ".join(map(str, (await self.board.subtasks(db, chat.card))[1]))
            if not numbers and kind in (aoidots_verdict.MORE, aoidots_verdict.AUTHORIZED):
                return await self._return_notice(db, chat, kind), left
            if not numbers or await chat.previous(db, key := f"unfinished:{numbers}"):
                return None, left
        return (key, f"サブタスク {numbers} が終わっていません。裏で動かしている処理があれば終わりを待ち、残りを済ませてください。"
                     "済んだ番号は報告の「完了したサブタスク: 」の行に書き、続けられない物はその理由を書いて終えてください。"), left

    async def _left_out(self, chat) -> tuple[str, str] | None:
        """The notice for a lead who ends with changes that are not in the repository.

        Told once for each state of the checkout: who gets further each time goes on, who leaves it on purpose is done.
        """
        lead, tree = chat.lead, chat.card.worktree
        if not (tree and lead.writes and eligible(lead)):
            return None
        try:
            state = await asyncio.to_thread(made.left_out, tree)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None  # What happens to the checkout is told when it is put away.
        async with self.board.session() as db:
            if not state or await chat.previous(db, key := f"left-out:{state}"):
                return None
        return key, (f"変更がまだ {tree['from']} に入っていません。"
                     "依頼の残りを済ませ、依頼で止められていなければ chat の land で取り込んでから、"
                     "最後の報告を全部書いてください。取り込まない時は、その理由を報告に書いて終えてください。")

    async def _gather(self, owner, chat, last, message):
        """Bring together what members did in checkouts of their own, once nobody works in the shared one."""
        apart = [m for m in chat.members if made.apart(chat, m)]
        if not apart:
            return
        async with self.board.session() as db:
            places = dict((await db.execute(select(ChatTurn.member_id, ChatTurn.place).where(
                ChatTurn.chat_id == chat.id, ChatTurn.state != "settled", ChatTurn.member_id != last.id))).all())
        busy = card_worktree.same_path(chat.card.worktree["folder"]) in places.values()
        found = {}
        for m in apart:
            if m.id in places or not Path(m.worktree["path"]).is_dir():
                continue
            try:
                found[m.id] = ("busy", "") if busy else await made.join(
                    self.server, chat, m, message if m.id == last.id else None)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                found[m.id] = "lead", f"{m.worktree['branch']} を合わせられません。\n{exc}"
        async with self.board.session() as db:
            chat = await store.load(db, owner, chat.id, lock=True)
            notes = []
            for ident, (who, problem) in found.items():
                m, key = chat.member(ident), f"join:{uuid.uuid5(ident, problem)}"
                if who == "member" and (not eligible(m) or await chat.previous(db, key)):
                    who, key, problem = "lead", key + ":lead", f"@{m.handle} の変更をまだ合わせられません。\n{problem}"
                # The lead decides what becomes of it. Until then it is still missing in the shared checkout.
                if bool(m.options.get("apart")) != (who in ("busy", "member")):
                    m.options = {**m.options, "apart": who in ("busy", "member")}
                if not problem:
                    continue
                if eligible(chat.lead) and not await chat.previous(db, key):
                    notes.append(await store.write(db, chat, store.NOTE, problem, kind="note", client_message_id=key,
                                                   to=[m.id if who == "member" else chat.lead.id]))
            await publish(self.server, db, chat, *notes)

    async def _standing(self, db, chat, turn, *, latest=False):
        chat_id = chat.id
        turns_open, mail, questions = _outstanding(chat)
        others = turns_open.where(ChatTurn.id != turn.id)
        if latest:
            message, speaker = turn.message_id, str(turn.member_id)
        else:
            last = next(iter(await turns.utterances(db, chat)), None)
            message, speaker = (last.id, last.by) if last else (chat_id, None)
        key = f"nudge:{message}"
        notice = select(ConversationMessage.id).where(ConversationMessage.session_id == chat_id,
            ConversationMessage.client_message_id == key)
        unread, asked, running, nudged = (await db.execute(select(
            mail.exists(), questions.exists(), others.exists(), notice.exists()))).one()
        state = rules.standing(rules.Standing(str(chat.lead.id), speaker, running,
            unread, any(m.state == "waiting" and eligible(m) for m in chat.members), asked, nudged))
        # Only the owner can restart a stopped lead. The worker called back in its place closes the work.
        if state == "nudge" and chat.lead.state == "stopped" and chat.card.summary:
            state = "done"
        return state, key, running, unread

    async def _settlement(self, owner, chat_id, ident, results=None, report=None, *, problem=None, lost=False, rest=None, left="", outage=False):
        async with self.board.session() as db:
            chat = await store.load(db, owner, chat_id, lock=True)
            turn = await db.get(ChatTurn, ident, with_for_update=True)
            if turn.state != "ended":
                return
            turn.state, turn.settled_at = "settled", datetime.utcnow()
            card = chat.card
            if results:
                for item in [*chat.members, card]:
                    if item.id in results and not results[item.id]:
                        item.worktree = None
            if turn.stop_at or turn.outcome == "stopped" or card.status == "cancelled":
                await db.commit()
                return
            await db.flush()
            state, key, running, unread = await self._standing(db, chat, turn)
            note = None
            if lost:
                state, card.error = "failed", "取り込みを確認できないまま作業ツリーが無くなりました。"
            elif problem:
                again = f"land:{uuid.uuid5(chat_id, problem)}"
                if await chat.previous(db, again):
                    again += ":2"
                if not await chat.previous(db, again):
                    note = await store.write(db, chat, store.NOTE, problem, kind="note", to=[chat.lead.id], client_message_id=again)
                    state = "queued"
                else:  # Told twice, and it is still the same.
                    state, card.error = "failed", problem
            elif outage and state == "done":
                if not eligible(chat.lead):
                    await db.commit()
                    return
                note = await recovery.defer(db, chat, chat.lead, ident, card.summary)
                state = "queued"
            elif rest and state == "done":
                note = await store.write(db, chat, store.NOTE, rest[1], kind="note", to=[chat.lead.id], client_message_id=rest[0])
                state = "queued"
            elif not running and (turn.outcome == "failed" or turn.outcome == "blocked" and not unread):
                state, card.error = turn.outcome, turn.error
            elif state == "nudge":
                if eligible(chat.lead):
                    note = await store.write(db, chat, store.NOTE, "全員が休んでいます。結果を確認してください。",
                                             kind="note", to=[chat.lead.id], client_message_id=key)
                    state = "queued"
                else:
                    state = "blocked"
            if results is not None and state == "done":
                for member in chat.members:
                    if "outage_delay" in member.options:
                        member.options = {k: v for k, v in member.options.items() if k != "outage_delay"}
                if left:  # Not done, whatever the report calls it. The owner's next word goes on with it.
                    state, card.error = "blocked", left
                card.options = {**card.options, LEFT: left}
            _set_status(card, state, turn)
            if state == "done" or left and state == "blocked":
                if results is None and (card.options.get(SUBTASKS) or self._judges(card) or any(item.worktree for item in [*chat.members, card])):
                    # Closing without a commit rolls back the provisional settlement. Recheck mail after cleanup.
                    return chat
                card.summary = report or card.summary
                for kept in (results or {}).values():
                    if kept:
                        card.result = {**(card.result or {}), "kept_checkout": kept}
            await publish(self.server, db, chat, note)
