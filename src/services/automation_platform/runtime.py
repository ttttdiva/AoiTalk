"""Durable automation dispatcher and independently isolated periodic handlers."""
from __future__ import annotations

from src import feature_modules

import asyncio
import inspect
import json
import logging
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select

from src.memory.models import KanbanCard
from src.memory.models.automation_platform import AutomationDefinition, AutomationRun
from src.services import work_preemption

logger = logging.getLogger(__name__)
TERMINAL = {"succeeded", "failed", "cancelled"}
SOURCE = "automation"
#: What the end of a card means for the run that made it.
CARD_STATE = {"done": "succeeded", "failed": "failed", "cancelled": "cancelled"}
MAX_DISPATCH_ATTEMPTS = 5


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def execution_goal(goal, *, run_id, source, scheduled_for, context):
    """Bind the user's goal to this occurrence, not to a new recurring one."""
    facts = {"run_id": str(run_id), "source": source}
    if scheduled_for is not None:
        facts["scheduled_for"] = scheduled_for.replace(tzinfo=timezone.utc).isoformat()
    if source == "event":
        facts.update({key: str(context[key])[:200] for key in (
            "event_type", "event_id", "message_id", "conversation_id", "card_id", "task_id"
        ) if context.get(key)})
    return (
        goal + "\n\n[今回の自動実行] " + json.dumps(facts, ensure_ascii=False)
        + "\n登録済みの自動実行の今回分を実施してください。新しい定期実行を登録する依頼ではありません。"
        "実操作が依頼に含まれる場合は、許可済みのツールと権限で操作を実施し、結果を照合してください。"
        "予定・提案・調査結果だけで実操作を完了扱いにしないでください。"
        "既に実行済みか不明な外部操作は実行先・保存済み証跡を確認してから再開し、重複実行を避けてください。"
        "必要な本人確認や外部サービスの利用条件は維持し、操作できなかった場合は理由と未完了の内容を記録してください。"
    )


class AutomationRuntime:
    def __init__(self, db_manager, board, *, scan_interval=15, dispatch_interval=3, dispatch_workers=3,
                 shutdown_pending=None):
        # ``board`` returns the kanban, or None where there is none.
        self.db_manager, self.board = db_manager, board
        self.scan_interval, self.dispatch_interval = scan_interval, dispatch_interval
        self.dispatch_workers = dispatch_workers
        self.procedures, self.periodic, self.tasks = {}, {}, []
        self.user_procedures = {}
        self._direct_leases = {}
        self._shutdown_pending = shutdown_pending
        # edition:personal begin free-team
        self.day = None
        # edition:personal end free-team
        self._periodic_tasks = {}

    # edition:personal begin free-team
    def register_day(self, server, board):
        from .day_clock import DayClock

        if self.day is not None:
            return
        self.day = DayClock(self, server, board)
        board.followers.append(self.day.follow)
        capture = getattr(server, "_knowledge_capture_worker", None)
        if capture is not None:
            capture.day_server = server
        for key in ("project_steward", "memory_maintenance"):
            self.periodic.pop(key, None)
            if task := self._periodic_tasks.pop(key, None):
                task.cancel()
        if self.tasks:
            self.tasks.append(asyncio.create_task(self.day.run(), name="aoidots-day"))
    # edition:personal end free-team

    @property
    def config(self):
        if (board := self.board()) is None:
            raise RuntimeError("kanban unavailable")
        return board.config

    def _draining(self):
        return self._shutdown_pending is not None and self._shutdown_pending()

    def register_procedure(self, system_key, callback):
        if system_key in self.procedures:
            raise ValueError("duplicate automation procedure")
        self.procedures[system_key] = callback

    def register_periodic(self, key, async_callback, interval_seconds, initial_delay_seconds=0):
        if key in self.periodic or interval_seconds <= 0 or initial_delay_seconds < 0:
            raise ValueError("invalid or duplicate periodic handler")
        self.periodic[key] = (async_callback, interval_seconds, initial_delay_seconds)

    async def _session(self):
        value = self.db_manager.get_session()
        return await value if inspect.isawaitable(value) else value

    async def _loop(self, key, callback, interval, delay=0):
        if delay:
            await asyncio.sleep(delay)
        while True:
            try:
                await callback()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Automation handler %s failed", key)
            await asyncio.sleep(interval)

    async def start(self):
        if self.tasks:
            return
        self.tasks = [asyncio.create_task(self._loop("scan", self.scan, self.scan_interval)),
                      asyncio.create_task(self._loop("reconcile", self._reconcile, self.dispatch_interval))]
        self.tasks.extend(asyncio.create_task(self._loop(f"dispatch-{index}", self.dispatch, self.dispatch_interval))
                          for index in range(self.dispatch_workers))
        self._periodic_tasks = {key: asyncio.create_task(self._loop(key, callback, interval, delay))
                                for key, (callback, interval, delay) in self.periodic.items()}
        self.tasks.extend(self._periodic_tasks.values())

        # edition:personal begin free-team
        if self.day is not None:
            self.tasks.append(asyncio.create_task(self.day.run(), name="aoidots-day"))
        # edition:personal end free-team

    async def stop(self):
        tasks, self.tasks = self.tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def scan(self):
        from .service import enqueue_run
        from .schedules import latest_schedule, next_schedule
        session = await self._session()
        try:
            now = utcnow()
            rows = (await session.execute(select(AutomationDefinition).where(
                AutomationDefinition.enabled.is_(True), AutomationDefinition.deleted_at.is_(None),
                AutomationDefinition.trigger_kind == "schedule", AutomationDefinition.next_run_at <= now,
            ).order_by(AutomationDefinition.next_run_at, AutomationDefinition.id)
                .with_for_update(skip_locked=True).limit(100))).scalars().all()
            for definition in rows:
                due = definition.next_run_at
                spec = definition.spec
                boundary = now.replace(tzinfo=timezone.utc)
                if spec.get("missed_policy") != "skip":
                    latest = latest_schedule(spec["trigger"], boundary)
                    if latest:
                        due = max(due, latest.replace(tzinfo=None))
                if spec.get("missed_policy") != "skip" or (now - due).total_seconds() <= self.scan_interval * 2:
                    await enqueue_run(session, definition, f"schedule:{due.isoformat()}", "schedule", scheduled_for=due)
                following = next_schedule(spec["trigger"], boundary)
                definition.next_run_at = following.astimezone(timezone.utc).replace(tzinfo=None) if following else None
            await session.commit()
        finally:
            await session.close()
        session = await self._session()
        try:
            from .sources import poll_task_events
            await poll_task_events(session)
            await session.commit()
        finally:
            await session.close()

    async def assert_direct_current(self, run_id, *, renew_seconds=None):
        from .direct import DirectExecutionError
        token, activation, spec = self._direct_leases[str(run_id)]
        session = await self._session()
        try:
            run = await session.get(AutomationRun, UUID(str(run_id)), with_for_update=bool(renew_seconds))
            definition = await session.get(AutomationDefinition, run.definition_id) if run else None
            if (not run or run.lease_token != token or run.state != "dispatching"
                    or not run.lease_until or run.lease_until <= utcnow()
                    or not definition or not definition.enabled or definition.deleted_at
                    or definition.source_cursor != activation or definition.spec != spec
                    or (run.context or {}).get("_cancel_if_not_started")):
                raise DirectExecutionError("automation_definition_changed")
            if renew_seconds:
                run.lease_until = utcnow() + timedelta(seconds=renew_seconds)
                await session.commit()
        finally:
            await session.close()

    async def dispatch(self):
        if self._draining():
            return
        with ExitStack() as lifetime:
            await self._dispatch_one(lifetime)

    async def _dispatch_one(self, lifetime: ExitStack):
        session = await self._session()
        try:
            now = utcnow()
            candidate = (await session.execute(select(AutomationRun.id, AutomationRun.definition_id).where(
                AutomationRun.state.in_(("pending", "dispatching")),
                AutomationRun.available_at <= now,
                or_(AutomationRun.lease_until.is_(None), AutomationRun.lease_until < now),
            ).order_by(AutomationRun.created_at).limit(1))).first()
            if not candidate:
                return
            definition = (await session.execute(select(AutomationDefinition).where(
                AutomationDefinition.id == candidate.definition_id).with_for_update(skip_locked=True))).scalar_one_or_none()
            if not definition:
                return
            run = (await session.execute(select(AutomationRun).where(
                AutomationRun.id == candidate.id, AutomationRun.state.in_(("pending", "dispatching")),
                AutomationRun.available_at <= now,
                or_(AutomationRun.lease_until.is_(None), AutomationRun.lease_until < now),
            ).with_for_update(skip_locked=True))).scalar_one_or_none()
            if not run:
                return
            # A prior dispatcher may have made the card before losing its lease.
            card = (await session.execute(select(KanbanCard).where(
                KanbanCard.folded_into.is_(None), KanbanCard.source == SOURCE, KanbanCard.source_ref == str(run.id)))).scalar_one_or_none()
            if card:
                run.card_id, run.state = card.id, CARD_STATE.get(card.status, "running")
                run.finished_at = card.finished_at if run.state in TERMINAL else None
                run.lease_until, run.lease_token = None, None
                await session.commit()
                return
            if not definition.enabled or definition.deleted_at or (run.context or {}).get("_cancel_if_not_started"):
                run.state, run.finished_at, run.error = "cancelled", now, "automation disabled"
                run.lease_until, run.lease_token = None, None
                await session.commit()
                return
            if (run.context or {}).get("_direct_started"):
                # A previous process may have performed an external effect.
                # Never replay it blindly after a lost lease.
                run.state, run.finished_at, run.error = "failed", now, "direct_execution_interrupted"
                run.lease_until, run.lease_token = None, None
                from .notifications import notify_terminal
                await notify_terminal(session, definition, run)
                await session.commit()
                return
            if run.attempts >= MAX_DISPATCH_ATTEMPTS:
                run.state, run.finished_at, run.error = "failed", now, "dispatch_attempts_exhausted"
                run.lease_until, run.lease_token = None, None
                from .notifications import notify_terminal
                await notify_terminal(session, definition, run)
                await session.commit()
                return
            active_card = select(KanbanCard.id).where(
                KanbanCard.folded_into.is_(None), KanbanCard.id == AutomationRun.card_id, KanbanCard.status.not_in(tuple(CARD_STATE)),
            ).exists()
            active = (await session.execute(select(AutomationRun.id).where(
                AutomationRun.definition_id == definition.id, AutomationRun.id != run.id,
                or_(AutomationRun.state == "dispatching", active_card),
            ).limit(1))).scalar_one_or_none()
            if active:
                policy = definition.spec.get("overlap_policy", "skip")
                if policy == "wait":
                    run.available_at = now + timedelta(seconds=15)
                else:
                    run.state, run.finished_at = "skipped", now
                run.lease_until, run.lease_token = None, None
                await session.commit()
                return
            if self.board() is None and definition.system_key not in self.procedures:
                run.available_at = now + timedelta(seconds=30)
                await session.commit()
                return
            token = uuid4()
            timeout_seconds, lease_seconds = 240, 300
            if definition.system_key and (limits := feature_modules.procedure_limits(definition.spec.get("_system_procedure"))):
                timeout_seconds, lease_seconds = limits
            run_id, system_key, spec, context, owner, source = run.id, definition.system_key, definition.spec, run.context or {}, definition.owner_user_id, run.source
            activation = definition.source_cursor
            scheduled_for = run.scheduled_for
            direct = spec.get("execution_mode") == "direct"
            if direct:
                # Unlike a card, an external effect cannot be replayed
                # after _direct_started. Cover both the claim commit and the
                # terminal receipt, even on the exception path.
                lifetime.enter_context(work_preemption.non_preemptible("automation_direct"))
                if getattr(getattr(self.board(), "update", None), "waiting", False):
                    # AoiTalk restarts as soon as the direct runs under way are over. This one starts after that.
                    run.available_at = now + timedelta(seconds=15)
                    await session.commit()
                    return
            # A reservation may have begun while we waited for the DB locks.
            if self._draining():
                return
            run.state, run.lease_token, run.lease_until = "dispatching", token, now + timedelta(seconds=lease_seconds)
            run.attempts = (run.attempts or 0) + 1
            if direct:
                run.context = {**context, "_execution_mode": "direct", "_direct_started": True}
            await session.commit()
            try:
                if direct:
                    from .direct import DirectContext, execute_direct
                    from .target import resolve_target
                    self._direct_leases[str(run_id)] = (token, activation, spec)
                    try:
                        internal = self.procedures.get(spec.get("_system_procedure")) if system_key else None
                        if system_key and not internal:
                            raise RuntimeError("direct system procedure unavailable")
                        agent_id = spec.get("agent_id") if internal else await resolve_target(self.db_manager, owner, spec)
                        if source == "event" and spec.get("trigger", {}).get("semantic_condition"):
                            from .semantics import evaluate
                            if not await evaluate(self.config, self.db_manager, owner, agent_id, spec, context, run_id):
                                await self._finish(run_id, token, "skipped")
                                return
                        elif source == "event" and context.get("event_type") == "chat.message" and context.get("message_id"):
                            from .sources import read_chat_source
                            async with await self._session() as source_session:
                                if await read_chat_source(source_session, owner, context) is None:
                                    await self._finish(run_id, token, "skipped")
                                    return
                        async def reserve_attempt(seconds):
                            # A direct run may also execute external procedures. Keep
                            # their watchdog and renew the fenced lease before a
                            # model attempt would run into it.
                            now = asyncio.get_running_loop().time()
                            if watchdog.when() - now < seconds + 30:
                                await self.assert_direct_current(run_id, renew_seconds=lease_seconds)
                                watchdog.reschedule(now + timeout_seconds)

                        ctx = DirectContext(owner, str(run_id), str(definition.id), spec.get("project_id"),
                                            str(agent_id), spec["goal"], source,
                                            {key: value for key, value in context.items() if not key.startswith("_")},
                                            reserve_attempt=reserve_attempt)
                        async with asyncio.timeout(timeout_seconds) as watchdog:
                            if internal:
                                await self.assert_direct_current(ctx.run_id)
                                result = await internal(self, ctx, spec, context)
                            else:
                                result = await execute_direct(self, spec, ctx)
                        if internal and result.get("_outcome") == "failed":
                            await self._finish(run_id, token, "error", error=result.get("_error", "procedure_failed"),
                                               retryable=False, direct_result=result)
                        else:
                            await self._finish(run_id, token, "succeeded", direct_result=result)
                    finally:
                        self._direct_leases.pop(str(run_id), None)
                    return
                if system_key and system_key in self.procedures:
                    await self.procedures[system_key](definition, context)
                    state = "succeeded"
                else:
                    board = self.board()
                    if board is None:
                        raise RuntimeError("kanban unavailable")
                    from .target import resolve_target
                    dispatch_spec = {**spec, "project_id": spec.get("project_id") or (context.get("project_id") if source == "event" else None)}
                    agent_id = await resolve_target(self.db_manager, owner, dispatch_spec)
                    if source == "event" and spec.get("trigger", {}).get("semantic_condition"):
                        from .semantics import evaluate
                        if not await evaluate(self.config, self.db_manager, owner, agent_id, dispatch_spec, context, run_id):
                            await self._finish(run_id, token, "skipped")
                            return
                    elif source == "event" and context.get("event_type") == "chat.message" and context.get("message_id"):
                        from .sources import read_chat_source
                        async with await self._session() as source_session:
                            if await read_chat_source(source_session, owner, context) is None:
                                await self._finish(run_id, token, "skipped")
                                return
                    goal = execution_goal(spec["goal"], run_id=run_id, source=source,
                                          scheduled_for=scheduled_for, context=context)
                    guard = await self._session()
                    try:
                        current = (await guard.execute(select(AutomationDefinition).where(
                            AutomationDefinition.id == definition.id).with_for_update())).scalar_one()
                        if not current.enabled or current.deleted_at or current.spec != spec or current.source_cursor != activation:
                            await self._finish(run_id, token, "cancelled")
                            return
                        leased = await guard.scalar(select(AutomationRun).where(
                            AutomationRun.id == run_id, AutomationRun.state == "dispatching",
                            AutomationRun.lease_token == token, AutomationRun.lease_until > utcnow(),
                        ).with_for_update())
                        if leased is None:
                            return
                        card = await board.add(
                            owner, spec["name"], goal, key=f"automation:{run_id}", source=SOURCE, source_ref=str(run_id),
                            project_id=dispatch_spec.get("project_id"),
                            folder=await board.project_folder(guard, UUID(str(owner)), dispatch_spec.get("project_id")),
                        )
                        leased.card_id = card.id
                        leased.state, leased.error = "running", None
                        leased.lease_until, leased.lease_token = None, None
                        await guard.commit()
                    finally:
                        await guard.close()
                    return
                await self._finish(run_id, token, state)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Automation run %s failed", run_id)
                await self._finish(run_id, token, "error", error=getattr(exc, "code", "dispatch_failed"),
                                   retryable=not direct and getattr(exc, "retryable", True))
        finally:
            await session.close()

    async def _finish(self, run_id, token, state, *, error=None, retryable=True, direct_result=None):
        session = await self._session()
        try:
            run = (await session.execute(select(AutomationRun).where(
                AutomationRun.id == run_id).with_for_update())).scalar_one_or_none()
            if not run or run.lease_token != token:
                return
            now = utcnow()
            if direct_result is not None:
                run.context = {**(run.context or {}), "_direct_result": direct_result}
            if state == "error":
                run.error = error
                if retryable and run.attempts < MAX_DISPATCH_ATTEMPTS:
                    run.state, run.available_at = "pending", now + timedelta(seconds=min(300, 2 ** run.attempts * 5))
                else:
                    run.state, run.finished_at = "failed", now
            else:
                run.state, run.error = state, None
                if state in TERMINAL or state == "skipped":
                    run.finished_at = now
            run.lease_token, run.lease_until = None, None
            if run.state in TERMINAL and (run.context or {}).get("_direct_started"):
                definition = await session.get(AutomationDefinition, run.definition_id)
                from .notifications import notify_terminal
                await notify_terminal(session, definition, run)
            await session.commit()
        finally:
            await session.close()

    async def _reconcile(self):
        session = await self._session()
        try:
            rows = (await session.execute(select(AutomationRun, KanbanCard).join(
                KanbanCard, AutomationRun.card_id == KanbanCard.id).where(
                KanbanCard.folded_into.is_(None),
                or_(and_(AutomationRun.state == "running", KanbanCard.status.in_(tuple(CARD_STATE))),
                    # A person tried the failed card again.
                    and_(AutomationRun.state == "failed", KanbanCard.status != "failed")),
            ).order_by(AutomationRun.created_at, AutomationRun.id).limit(100)
                .with_for_update(skip_locked=True, of=AutomationRun))).all()
            for run, card in rows:
                if card.status not in CARD_STATE:
                    run.state, run.finished_at = "running", None
                    continue
                run.state, run.finished_at = CARD_STATE[card.status], card.finished_at or utcnow()
            await session.commit()
        finally:
            await session.close()
