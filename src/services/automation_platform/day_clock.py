"""One serial consumer, woken by commits and deadlines. Never wait for a model in a card follower."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import json
from uuid import UUID

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from src.jobs import librarian, quota_status
from src.memory.models import ConversationMessage, ConversationSession, DayEntry, KanbanCard, Project, User
from src.memory.models.automation import HeartbeatRunState
from src.services import aoidots_choice, aoidots_spare
from src.services.chats import day

from . import day_work
from .day_effects import recording

logger = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))


def _line(changes):
    if not changes:
        return ""
    first = changes[0]
    action = "記録しました" if first.before is None else "更新しました"
    after = json.loads(first.after)
    if first.target == "memory" and after.get("status") == "forgotten":
        action = "整理して、記憶から外しました"
    if first.target == "task":
        action = "依頼に合わせて整理しました"
    if first.target == "skill" and not after.get("enabled"):
        action = "使わないようにしました"
    others = f"ほか{len(changes) - 1}件" if len(changes) > 1 else ""
    return f"{first.label}{others}を{action}。"


class DayClock:
    def __init__(self, runtime, server, board):
        self.runtime, self.server, self.board = runtime, server, board
        self.pending = {}
        self.claimed = {}
        self.wake = asyncio.Event()
        self.blocked = {}
        self.deadlines = set()
        self.owner = None
        self.loop = asyncio.get_running_loop()

    def schedule(self, key, at=None):
        self.pending[key] = at or datetime.utcnow()
        self.wake.set()

    async def follow(self, board, card):
        if card.folded_into or not card.chat_id or (self.owner and card.owner_id != self.owner):
            return
        status = "request" if card.status in ("queued", "running") else card.status
        round_id = 0 if status == "request" else card.round
        key = f"card:{card.id}:{round_id}:{status}"
        # Persist the wake before the board marks this outcome as delivered.
        async with board.session() as db:
            row = await day.begin(db, card.owner_id, key, "tasks")
            if row is None:
                return
            ident = row.id
            await db.commit()
        self.claimed[key] = (card.owner_id, ident)
        self.schedule(key)
        if status != "request":
            self.schedule(f"room:{card.id}:{round_id}:{status}")

    def _flushed(self, db, context):
        for row in (*db.new, *db.dirty):
            if isinstance(row, ConversationMessage) and row.role in ("user", "assistant"):
                db.info.setdefault(self, set()).add(row.session_id)

    def _committed(self, db):
        if not db.in_nested_transaction():
            for ident in db.info.pop(self, ()):
                self.loop.call_soon_threadsafe(self.schedule, f"quiet:{ident}",
                                               datetime.utcnow() + timedelta(seconds=librarian.DEFAULT_IDLE_SECONDS))

    def _rollback(self, db):
        if not db.in_nested_transaction():
            db.info.pop(self, None)

    def quota(self, statuses):
        now = datetime.now(timezone.utc)
        self.deadlines = {at for at in self.deadlines if at > now}
        for name, status in statuses.items():
            if status.recovery_pending or quota_status.exhausted(statuses, name, now=now):
                failure = status.recovery_failed_at or status.observed_at
                if failure:
                    if failure.tzinfo is None:
                        failure = failure.replace(tzinfo=timezone.utc)
                    self.blocked[name] = max(failure, self.blocked.get(name, failure))
                else:
                    self.blocked.setdefault(name, now)
            elif name in self.blocked and quota_status.observed_recovery(status, self.blocked[name], now):
                stamp = self.blocked.pop(name)
                self.schedule(f"recovered:{name}:{stamp.isoformat()}")
            if quota_status.expires_with_surplus(status, now):
                for deadline in quota_status.surplus_deadlines(statuses, name, now=now):
                    if deadline.at not in self.deadlines:
                        self.deadlines.add(deadline.at)
                        self.schedule(f"surplus:{deadline.at.isoformat()}")

    async def _startup(self):
        async with self.board.session() as db:
            self.owner = await db.scalar(select(User.id).where(User.is_active.is_(True), User.role == "admin")
                                         .order_by(User.created_at).limit(1))
            if not self.owner:
                return
            stale = (await db.scalars(select(DayEntry).where(DayEntry.owner_id == self.owner,
                                                              DayEntry.state == "doing"))).all()
            for row in stale:
                if row.key not in self.claimed:
                    self.schedule(row.key, row.at + day.LEASE)
            recent = (await db.scalars(select(ConversationSession).where(
                ConversationSession.user_id == str(self.owner), ConversationSession.deleted_at.is_(None),
                ConversationSession.last_activity >= datetime.utcnow() - timedelta(days=1)))).all()
            now = datetime.utcnow()
            for index, conv in enumerate(recent):
                self.schedule(f"quiet:{conv.id}", max(now + timedelta(seconds=index * 10),
                                                       conv.last_activity + timedelta(seconds=librarian.DEFAULT_IDLE_SECONDS)))
            for index, card in enumerate((await db.scalars(select(KanbanCard).where(
                    KanbanCard.owner_id == self.owner, KanbanCard.folded_into.is_(None), KanbanCard.chat_id.is_not(None),
                    KanbanCard.updated_at >= datetime.utcnow() - timedelta(days=1),
                    KanbanCard.status.in_(("done", "failed", "cancelled", "blocked"))))).all()):
                key = f"card:{card.id}:{card.round}:{card.status}"
                if key not in self.pending:
                    self.schedule(key, now + timedelta(seconds=index * 10))
        self.morning()

    def today(self, owner):
        if self.owner is None or owner == self.owner:
            self.schedule(f"today:{datetime.now(JST).date()}")

    def morning(self):
        now = datetime.now(JST)
        today = now.replace(hour=6, minute=0, second=0, microsecond=0)
        self.schedule(f"morning:{today.date()}", today.astimezone(timezone.utc).replace(tzinfo=None))

    async def run(self):
        hooks = [("after_flush", self._flushed), ("after_commit", self._committed), ("after_rollback", self._rollback)]
        from . import quota_listeners

        quota_listeners.add(self)
        for name, hook in hooks:
            event.listen(Session, name, hook)
        try:
            while self.owner is None:
                try:
                    await self._startup()
                except Exception:
                    self.owner = None
                    logger.warning("日記を読み直します", exc_info=True)
                if self.owner is None:
                    await asyncio.sleep(60)
            while True:
                self.wake.clear()
                key = min(self.pending, key=self.pending.get) if self.pending else None
                delay = (self.pending[key] - datetime.utcnow()).total_seconds() if key else None
                if delay is None or delay > 0:
                    try:
                        await asyncio.wait_for(self.wake.wait(), delay)
                    except TimeoutError:
                        pass
                    continue
                self.pending.pop(key)
                if key.startswith("morning:"):
                    tomorrow = datetime.now(JST).replace(hour=6, minute=0, second=0, microsecond=0) + timedelta(days=1)
                    self.schedule(f"morning:{tomorrow.date()}", tomorrow.astimezone(timezone.utc).replace(tzinfo=None))
                if self.runtime._draining():
                    self.schedule(key, datetime.utcnow() + timedelta(minutes=1))
                    continue
                try:
                    await self.process(key)
                except Exception:
                    logger.warning("日記の処理をやり直します", exc_info=True)
                    self.schedule(key, datetime.utcnow() + day.LEASE)
        finally:
            quota_listeners.discard(self)
            for name, hook in hooks:
                event.remove(Session, name, hook)

    async def process(self, key):
        reason, _, subject = key.partition(":")
        owner = self.owner
        kind = {"card": "tasks", "quiet": "tidy", "project": "projects", "morning": "morning", "skills": "skills",
                "today": "morning", "memory": "tidy"}.get(reason, "quota")
        async with self.board.session() as db:
            if reason == "quiet":
                conversation_id, _, saved = subject.partition(":")
                conv = await db.get(ConversationSession, UUID(conversation_id))
                if saved and (not conv or conv.deleted_at or conv.last_activity.isoformat() != saved):
                    old = await day.begin(db, owner, key, kind)
                    if old:
                        changes = await day._effects(db, old.id)
                        view = await day.complete(db, old, _line(changes))
                        await db.commit()
                        if view.text:
                            await day.publish(self.server, owner, view)
                    if conv and not conv.deleted_at:
                        self.schedule(f"quiet:{conversation_id}")
                    return
                if not conv or conv.user_id != str(owner) or conv.deleted_at or conv.is_group_chat or (
                        conv.context or {}).get("surface") == "chat":
                    return
                stamp = conv.last_activity
                due = stamp + timedelta(seconds=librarian.DEFAULT_IDLE_SECONDS)
                if due > datetime.utcnow():
                    self.schedule(f"quiet:{conv.id}", due)
                    return
                # The occasion is the unread set itself, not a timestamp: a
                # late-saved or edited utterance changes the fingerprint even
                # when last_activity does not move.
                key = f"quiet:{conv.id}:{librarian.unread_fingerprint(await librarian.unread_messages(db, conv))}"
            claim = self.claimed.pop(key, None)
            if claim:
                claimed_owner, ident = claim
                if claimed_owner != owner:
                    return
            else:
                row = await day.begin(db, owner, key, kind)
                if row is None:
                    return
                ident = row.id
                changes = await day._effects(db, ident)
                if changes:
                    view = await day.complete(db, row, _line(changes), error="中断前に保存できた変更です。")
                    await db.commit()
                    await day.publish(self.server, owner, view)
                    return
                await db.commit()
        if reason in ("room", "recovered", "surplus"):
            await self._spare(ident, reason, subject)
            return
        with recording(ident, owner):
            if reason == "card":
                card_id, round_id, status = subject.split(":")
                async with self.board.session() as db:
                    card = await db.get(KanbanCard, UUID(card_id))
                if card and card.owner_id == owner and not card.folded_into and (
                        (status == "request" and card.status in ("queued", "running")) or
                        (card.status == status and card.round == int(round_id))):
                    await day_work.tidy(self.board, owner, ident, card=card)
            elif reason == "quiet":
                async with self.board.session() as db:
                    conv = await db.get(ConversationSession, UUID(conversation_id))
                    reading = None
                    if conv and conv.last_activity == stamp and not conv.deleted_at:
                        reading = await librarian.quiet(self.board, db, conv)
                if reading and await day_work.tidy(self.board, owner, ident, reading=reading):
                    self.schedule(f"quiet:{conversation_id}")
            elif reason in ("morning", "today"):
                await self._plan(subject)
            elif reason == "skills":
                from src.services import aoidots_skills
                await aoidots_skills.retire_unused(self.board, owner)
            elif reason == "memory":
                worker = self.server._memory_maintenance_worker
                if worker and (await worker.settings())["enabled"]:
                    summary = await worker.run_once(trigger="schedule", owner=owner)
                    if summary["errors"]:
                        raise RuntimeError("記憶の一部を整理できませんでした")
            elif reason == "project":
                await self._project(UUID(subject.split(":")[0]))
        async with self.board.session() as db:
            changes = await day._effects(db, ident)
        await day.finish(self.server, ident, _line(changes))

    async def _spare(self, ident, reason, subject):
        choice = await aoidots_choice.choose(self.board, self.board.config, str(self.owner), "work", "light", part=True)
        if any(reason != "surplus" or (route.options.get("ledger") or {}).get("surplus_reset") == subject
               for route in choice.entries):
            chat = await aoidots_spare.start(self.server, self.board, self.owner)
            if chat:
                await day.finish(self.server, ident, f"空いた枠で「{chat.title}」を始めました。",
                                 refs=[{"kind": "chat", "id": chat.id, "label": chat.title}])
                return
        await day.finish(self.server, ident, "")

    async def _plan(self, date):
        self.schedule(f"skills:{date}")
        self.schedule(f"memory:{date}")
        self.schedule(f"room:{date}")
        if self.server._project_steward_worker is not None:
            async with self.board.session() as db:
                projects = await db.scalars(select(Project.id).where(Project.owner_id == self.owner,
                    Project.deleted_at.is_(None), Project.is_completed.is_(False)))
                for index, project in enumerate(projects):
                    self.schedule(f"project:{project}:{date}", datetime.utcnow() + timedelta(minutes=index))
        self.quota(quota_status.cached())

    async def _project(self, project):
        # A generation may take minutes. Read and write the small run state in
        # short sessions and keep no pooled connection open while it runs, so a
        # slow project cannot starve the other users of the pool.
        async with self.board.session() as db:
            current = await db.get(Project, project)
            if not current or current.owner_id != self.owner or current.deleted_at or current.is_completed:
                return
            state = await db.scalar(select(HeartbeatRunState).where(
                HeartbeatRunState.heartbeat_name == "project_steward", HeartbeatRunState.scope_type == "project",
                HeartbeatRunState.scope_id == str(project)))
            if state is None:
                state = HeartbeatRunState(heartbeat_name="project_steward", scope_type="project",
                                          scope_id=str(project), project_id=project)
                db.add(state)
            state.last_started_at = datetime.utcnow()
            cursor, selection = state.cursor_json, state.selection_state_json
            await db.commit()
        result = await day_work.steward(self.board, self.owner, project, cursor, selection)
        async with self.board.session() as db:
            state = await db.scalar(select(HeartbeatRunState).where(
                HeartbeatRunState.heartbeat_name == "project_steward", HeartbeatRunState.scope_type == "project",
                HeartbeatRunState.scope_id == str(project)))
            if state is None:
                return
            state.cursor_json = result.get("cursor_json", state.cursor_json)
            state.selection_state_json = result.get("selection_state_json", state.selection_state_json)
            state.last_completed_at = state.last_success_at = datetime.utcnow()
            await db.commit()
