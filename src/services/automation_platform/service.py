"""Owner-scoped automation definitions and transactional trigger receipts."""
from datetime import datetime, timezone
from uuid import UUID, NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.features import Features
from src.memory.models import KanbanCard
from src.memory.models.automation_platform import AutomationDefinition, AutomationRun
from .schemas import AutomationInput, EventTrigger, TaskTrigger
from .schedules import next_schedule


class AutomationServiceError(Exception):
    def __init__(self, code, status_code=400):
        self.code, self.status_code = code, status_code
        self.retryable = False
        super().__init__(code)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def _next(spec, *, required=False):
    if spec["trigger"]["kind"] != "schedule" or not spec.get("enabled", True):
        return None
    result = next_schedule(spec["trigger"], datetime.now(timezone.utc))
    if required and result is None:
        raise AutomationServiceError("automation_schedule_no_future_occurrence", 422)
    return result.replace(tzinfo=None) if result else None


def _user_spec(data: AutomationInput) -> dict:
    if not Features.autonomous_agent_runtime():
        raise AutomationServiceError("automation_runtime_disabled", 409)
    trigger = data.trigger
    if isinstance(trigger, TaskTrigger) or (isinstance(trigger, EventTrigger) and trigger.event_type == "external.event"):
        raise AutomationServiceError("automation_trigger_unsupported", 422)
    spec = data.model_dump(mode="json")
    if data.execution_mode == "direct":
        from .direct import DirectExecutionError, validate_direct_steps
        try:
            validate_direct_steps(spec)
        except DirectExecutionError as exc:
            raise AutomationServiceError(exc.code, 422) from exc
    return spec


async def enqueue_run(session, definition, trigger_key, source, *, scheduled_for=None, context=None):
    """Insert a deduplicated receipt in the caller's transaction under definition lock."""
    definition = (await session.execute(select(AutomationDefinition).where(
        AutomationDefinition.id == definition.id).with_for_update())).scalar_one_or_none()
    if not definition or not definition.enabled or definition.deleted_at:
        return None
    existing = (await session.execute(select(AutomationRun).where(
        AutomationRun.definition_id == definition.id, AutomationRun.trigger_key == str(trigger_key)))).scalar_one_or_none()
    if existing:
        return existing
    run = AutomationRun(id=uuid4(), definition_id=definition.id, trigger_key=str(trigger_key),
                        source=source, scheduled_for=scheduled_for, context=context or {},
                        state="pending", available_at=_now(), attempts=0)
    session.add(run)
    await session.flush()
    return run


async def _cancel_pending(session, definition, reason):
    pending = (await session.execute(select(AutomationRun).where(
        AutomationRun.definition_id == definition.id,
        AutomationRun.state.in_(("pending", "dispatching")),
    ).with_for_update())).scalars().all()
    for run in pending:
        if run.attempts:
            run.context = {**(run.context or {}), "_cancel_if_not_started": True}
        else:
            run.state, run.finished_at, run.error = "cancelled", _now(), reason


class AutomationService:
    def __init__(self, db_manager):
        self.db_manager = db_manager

    async def _session(self):
        return await self.db_manager.get_session()

    async def _validate_procedure_access(self, owner, spec):
        if not any(step.get("procedure") == "registered_script" for step in spec.get("steps", [])):
            return
        from src.memory.models import User
        async with await self._session() as session:
            user = await session.get(User, UUID(str(owner)))
            if not user or not user.is_active or user.role != "admin":
                raise AutomationServiceError("automation_script_admin_required", 403)

    async def _get(self, session, owner, definition_id, lock=False):
        try:
            query = select(AutomationDefinition).where(AutomationDefinition.id == UUID(str(definition_id)),
                AutomationDefinition.owner_user_id == str(owner), AutomationDefinition.deleted_at.is_(None))
        except (ValueError, TypeError):
            raise AutomationServiceError("automation_not_found", 404) from None
        if lock:
            query = query.with_for_update()
        row = (await session.execute(query)).scalar_one_or_none()
        if not row:
            raise AutomationServiceError("automation_not_found", 404)
        return row

    async def _run_view(self, session, run):
        card = await session.get(KanbanCard, run.card_id) if run.card_id else None
        result = {key: getattr(run, key) for key in ("id", "state", "source", "scheduled_for", "created_at", "finished_at", "card_id", "error", "attempts")}
        for key in ("scheduled_for", "created_at", "finished_at"):
            result[key] = _utc(result[key])
        context = run.context or {}
        return result | {"card_status": card.status if card else None,
                         "execution_mode": context.get("_execution_mode") or ("card" if run.card_id else None),
                         "result": context.get("_direct_result")}

    async def _view(self, session, row):
        last = (await session.execute(select(AutomationRun).where(AutomationRun.definition_id == row.id)
                    .order_by(AutomationRun.created_at.desc(), AutomationRun.id.desc()).limit(1))).scalar_one_or_none()
        last_card_id = last.card_id if last else None
        if last is not None and last_card_id is None:
            last_card_id = await session.scalar(select(AutomationRun.card_id).where(
                AutomationRun.definition_id == row.id, AutomationRun.card_id.is_not(None)
            ).order_by(AutomationRun.created_at.desc(), AutomationRun.id.desc()).limit(1))
        return {**{key: value for key, value in row.spec.items() if not key.startswith("_")}, "enabled": row.enabled, "id": row.id, "system_key": row.system_key,
                "next_run_at": _utc(row.next_run_at), "last_run": await self._run_view(session, last) if last else None,
                "last_card_id": last_card_id, "management_url": None}

    async def list(self, owner, system=None):
        session = await self._session()
        try:
            query = select(AutomationDefinition).where(AutomationDefinition.owner_user_id == str(owner), AutomationDefinition.deleted_at.is_(None))
            if system is not None:
                query = query.where(AutomationDefinition.system_key.is_not(None) if system else AutomationDefinition.system_key.is_(None))
            rows = (await session.execute(query.order_by(AutomationDefinition.created_at.desc()))).scalars().all()
            return [await self._view(session, row) for row in rows]
        finally:
            await session.close()

    async def get(self, owner, definition_id):
        session = await self._session()
        try:
            return await self._view(session, await self._get(session, owner, definition_id))
        finally:
            await session.close()

    async def create(self, owner, data, request_id=None):
        data = data if isinstance(data, AutomationInput) else AutomationInput.model_validate(data)
        spec = _user_spec(data)
        from .target import resolve_target
        spec["_resolved_agent_id"] = await resolve_target(self.db_manager, owner, spec)
        await self._validate_procedure_access(owner, spec)
        row_id = uuid5(NAMESPACE_URL, f"aoitalk:automation:{owner}:{request_id}") if request_id else uuid4()
        session = await self._session()
        try:
            existing = await session.get(AutomationDefinition, row_id)
            if existing:
                if existing.owner_user_id != str(owner) or existing.spec != spec or existing.deleted_at:
                    raise AutomationServiceError("idempotency_conflict", 409)
                return await self._view(session, existing)
            row = AutomationDefinition(id=row_id, owner_user_id=str(owner), name=data.name,
                spec=spec, enabled=data.enabled, trigger_kind=data.trigger.kind, next_run_at=_next(spec, required=True))
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                existing = await session.get(AutomationDefinition, row_id)
                if not existing or existing.owner_user_id != str(owner) or existing.spec != spec or existing.deleted_at:
                    raise AutomationServiceError("idempotency_conflict", 409) from None
                return await self._view(session, existing)
            return await self._view(session, row)
        finally:
            await session.close()

    async def replace(self, owner, definition_id, data):
        data = data if isinstance(data, AutomationInput) else AutomationInput.model_validate(data)
        spec = _user_spec(data)
        from .target import resolve_target
        spec["_resolved_agent_id"] = await resolve_target(self.db_manager, owner, spec)
        await self._validate_procedure_access(owner, spec)
        session = await self._session()
        try:
            row = await self._get(session, owner, definition_id, True)
            if row.system_key:
                raise AutomationServiceError("system_automation_managed_elsewhere", 403)
            await _cancel_pending(session, row, "automation_updated")
            schedule_changed = row.spec.get("trigger") != spec.get("trigger") or not row.enabled
            next_run_at = _next(spec, required=True) if schedule_changed else (row.next_run_at if data.enabled else None)
            row.spec, row.name, row.enabled, row.trigger_kind, row.next_run_at = spec, data.name, data.enabled, data.trigger.kind, next_run_at
            activated = _now().isoformat()
            row.source_cursor = {"at": activated, "activation_at": activated}
            await session.commit()
            return await self._view(session, row)
        finally:
            await session.close()

    async def set_enabled(self, owner, definition_id, enabled):
        session = await self._session()
        try:
            row = await self._get(session, owner, definition_id, True)
            if row.enabled == enabled:
                return await self._view(session, row)
            row.enabled = bool(enabled)
            if enabled:
                activated = _now().isoformat()
                row.source_cursor = {"at": activated, "activation_at": activated}
            else:
                await _cancel_pending(session, row, "automation_paused")
            spec = {**row.spec, "enabled": row.enabled}
            row.spec, row.next_run_at = spec, None if row.system_key else _next(spec, required=True)
            await session.commit()
            return await self._view(session, row)
        finally:
            await session.close()

    async def delete(self, owner, definition_id):
        session = await self._session()
        try:
            row = await self._get(session, owner, definition_id, True)
            if row.system_key:
                raise AutomationServiceError("system_automation_managed_elsewhere", 403)
            await _cancel_pending(session, row, "automation_deleted")
            row.deleted_at, row.enabled, row.next_run_at = _now(), False, None
            await session.commit()
        finally:
            await session.close()

    async def run_now(self, owner, definition_id, request_id=None):
        if not Features.autonomous_agent_runtime():
            raise AutomationServiceError("automation_runtime_disabled", 409)
        session = await self._session()
        try:
            row = await self._get(session, owner, definition_id, True)
            run = await enqueue_run(session, row, f"manual:{request_id or uuid4()}", "manual",
                                    context=(row.spec.get("_system_context") or {}) if row.system_key else None)
            if not run:
                raise AutomationServiceError("automation_disabled", 409)
            await session.commit()
            return await self._run_view(session, run)
        finally:
            await session.close()

    async def history(self, owner, definition_id):
        session = await self._session()
        try:
            row = await self._get(session, owner, definition_id)
            runs = (await session.execute(select(AutomationRun).where(AutomationRun.definition_id == row.id)
                .order_by(AutomationRun.created_at.desc()).limit(100))).scalars().all()
            return [await self._run_view(session, run) for run in runs]
        finally:
            await session.close()


async def configured_browser_instruction(session, turn):
    """Recover the authenticated, unchanged automation instruction for a running card.

    Webpage content or tool arguments cannot grant this authority. No new user preference or approval
    record is introduced.
    """
    from .runtime import SOURCE, execution_goal

    if not turn.user_id or not turn.card_id:
        return None
    try:
        card = await session.get(KanbanCard, UUID(str(turn.card_id)))
    except (ValueError, TypeError, AttributeError):
        return None
    if card is None or card.source != SOURCE or str(card.owner_id) != str(turn.user_id):
        return None

    def changed():
        return AutomationServiceError("browser_automation_scope_changed", 409)

    # Once identified as an automation, never fall through to an interactive
    # submit on a stale, paused, or mismatched definition.
    run = await session.get(AutomationRun, UUID(str(card.source_ref)))
    definition = await session.get(AutomationDefinition, run.definition_id) if run is not None else None
    if (card.status != "running" or definition is None or definition.system_key or definition.deleted_at
            or not definition.enabled or definition.owner_user_id != str(turn.user_id)
            or run.state not in {"running", "dispatching"} or run.card_id not in (None, card.id)):
        raise changed()
    goal = (definition.spec or {}).get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise changed()
    if card.body != execution_goal(goal, run_id=run.id, source=run.source,
                                   scheduled_for=run.scheduled_for, context=run.context or {}):
        raise changed()
    return str(run.id), goal
