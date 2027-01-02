"""Authenticated owner-only normal-chat tools for comprehensive personal health.

Tools:
- ``personal_health_summary``: minimal aggregated wearable statistics (1 metric).
- ``personal_health_overview``: unified read across owner-approved health domains.
- ``personal_health_record``: owner-stated log / meal / plan write inside a
  private-chat transaction lock with idempotency.

Deletes and AI permission toggles are strictly WebUI-only and never exposed as
AI tools. All outputs are strictly non-diagnostic.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import OperationalError, ProgrammingError

from ..api.routes.personal_health_routes import get_active_personal_health_service
from ..features import Features
from ..memory.database import get_database_manager
from ..memory.models.personal_health import (
    DEFAULT_HEALTH_ALLOWED_DOMAINS,
    PersonalHealthLog,
    PersonalHealthMeal,
    PersonalHealthPlan,
    encrypt_health_payload,
)
from ..services.google_drive_health_service import (
    DriveHealthError,
    GoogleDriveHealthService,
    get_active_health_service,
)
from ..services.health_sync_csv import HEALTH_METRICS
from ..services.personal_health_insights import build_health_overview
from ..services.personal_health_schemas import (
    HealthLogCreateRequest,
    HealthPlanCreateRequest,
    HealthPreferencesOut,
    MealCreateRequest,
    NutritionValues,
)
from ..services.personal_health_service import (
    JST,
    PersonalHealthService,
    _parse_iso_dt_and_jst_date,
    _utc_now,
)
from ..services.turn_context import get_turn_context, is_owner_chat_turn
from .core import ToolDefinition, ToolParam

_ALLOWED_PERIODS = ("day", "week", "month")
_ALLOWED_METRICS = tuple(sorted(HEALTH_METRICS))
_ALLOWED_SECTIONS = (
    "overview",
    "wearable",
    "checkups",
    "checkup_history",
    "meals",
    "logs",
    "plans",
    "insights",
)
_ALLOWED_RECORD_KINDS = ("log", "meal", "plan")
_SECTION_TO_DOMAIN = {
    "wearable": "wearable",
    "checkups": "checkups",
    "checkup_history": "checkups",
    "meals": "meals",
    "logs": "logs",
    "plans": "plans",
}
_RECORD_KIND_TO_DOMAIN = {
    "log": "logs",
    "meal": "meals",
    "plan": "plans",
}


def personal_health_tools_enabled() -> bool:
    return not Features.is_enterprise()


def _normalize_date_arg(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("invalid_health_range")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 10:
        raise ValueError("invalid_health_range")
    return cleaned


def _require_owner_turn() -> tuple[Any, UUID, UUID]:
    if not personal_health_tools_enabled():
        raise PermissionError("health_reference_denied")
    turn = get_turn_context()
    if (
        not turn.user_id
        or not turn.session_id
        or not is_owner_chat_turn(turn)
        or turn.project_id
        or turn.task_id
        or turn.suppress_automatic_context
    ):
        raise PermissionError("health_reference_denied")
    try:
        actor = UUID(str(turn.user_id))
        session_id = UUID(str(turn.session_id))
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("health_reference_denied") from None
    return turn, actor, session_id


def _get_drive_service() -> GoogleDriveHealthService:
    service = get_active_health_service()
    if service is None:
        service = GoogleDriveHealthService(lambda: get_database_manager().get_session())
    return service


def _get_health_service() -> PersonalHealthService:
    service = get_active_personal_health_service()
    if service is None:
        drive_service = get_active_health_service()
        factory = drive_service.session_factory if drive_service is not None else (lambda: get_database_manager().get_session())
        service = PersonalHealthService(factory)
    return service


async def _load_preferences_safe(
    health_service: PersonalHealthService,
    actor: UUID,
) -> HealthPreferencesOut:
    try:
        return await health_service.get_preferences(actor)
    except (OperationalError, ProgrammingError):
        # Legacy test DBs may only create GoogleDriveHealth tables without personal_health_preferences.
        return HealthPreferencesOut(
            ai_chat_enabled=True,
            allowed_domains=list(DEFAULT_HEALTH_ALLOWED_DOMAINS),
            require_privacy_guard=False,
            insights_notifications_enabled=False,
        )


def _enforce_domain_permission(prefs: HealthPreferencesOut, domain: str | None) -> None:
    if not prefs.ai_chat_enabled:
        raise PermissionError("health_reference_denied")
    if domain is not None and domain not in prefs.allowed_domains:
        raise PermissionError("health_reference_denied")


async def _personal_health_summary(
    metric: str,
    period: str = "day",
    start: str = "",
    end: str = "",
) -> dict[str, Any]:
    """Return minimal aggregated statistics for one metric in the owner's private chat."""
    turn, actor, session_id = _require_owner_turn()

    if not isinstance(metric, str) or metric not in HEALTH_METRICS:
        raise ValueError("invalid_health_metric")
    if not isinstance(period, str) or period not in _ALLOWED_PERIODS:
        raise ValueError("invalid_health_period")
    start_date = _normalize_date_arg(start)
    end_date = _normalize_date_arg(end)

    drive_service = _get_drive_service()
    health_service = _get_health_service()
    prefs = await _load_preferences_safe(health_service, actor)
    _enforce_domain_permission(prefs, "wearable")

    try:
        result = await drive_service.private_chat_summary(
            actor=actor,
            session_id=session_id,
            metric=metric,
            period=period,
            start=start_date,
            end=end_date,
        )
    except DriveHealthError as exc:
        if exc.status == 403:
            raise PermissionError(exc.code) from None
        if exc.status == 422:
            raise ValueError(exc.code) from None
        raise RuntimeError(exc.code) from None

    if get_turn_context() is not turn:
        raise PermissionError("health_reference_denied")
    return result


async def _personal_health_overview(
    section: str = "overview",
    item_key: str = "",
    days: int = 30,
) -> dict[str, Any]:
    """Read owner-approved personal health data in a private owner chat."""
    turn, actor, session_id = _require_owner_turn()
    if section not in _ALLOWED_SECTIONS:
        raise ValueError("invalid_health_section")
    window_days = max(1, min(int(days or 30), 365))

    drive_service = _get_drive_service()
    health_service = _get_health_service()

    try:
        await drive_service._require_private_chat(actor, session_id)
    except DriveHealthError as exc:
        raise PermissionError(exc.code) from None

    prefs = await _load_preferences_safe(health_service, actor)
    required_domain = _SECTION_TO_DOMAIN.get(section)
    _enforce_domain_permission(prefs, required_domain)
    allowed = set(prefs.allowed_domains)
    today = datetime.now(JST).date()
    start_str = (today - timedelta(days=window_days - 1)).isoformat()
    end_str = today.isoformat()

    if section == "overview":
        ov = await build_health_overview(
            actor,
            health_service,
            drive_service if "wearable" in allowed else None,
            allowed_domains=allowed,
        )
        result: dict[str, Any] = ov.model_dump(mode="json")
    elif section == "wearable":
        result = await drive_service.summary(actor, period="day", start=start_str, end=end_str)
    elif section == "checkups":
        checkups = await health_service.list_checkups(actor)
        result = {"checkups": [c.model_dump(mode="json") for c in checkups]}
    elif section == "checkup_history":
        hist = await health_service.checkup_history(actor, item_key=item_key.strip() or None)
        result = hist.model_dump(mode="json")
    elif section == "meals":
        meals = await health_service.list_meals(actor, start=start_str, end=end_str, limit=60)
        result = meals.model_dump(mode="json")
    elif section == "logs":
        logs = await health_service.list_logs(actor, start=start_str, end=end_str, limit=100)
        result = logs.model_dump(mode="json")
    elif section == "plans":
        plans = await health_service.list_plans(actor)
        result = plans.model_dump(mode="json")
    else:  # insights
        ov = await build_health_overview(
            actor,
            health_service,
            drive_service if "wearable" in allowed else None,
            allowed_domains=allowed,
        )
        result = {
            "today_summary_lines": ov.today_summary_lines,
            "insights": [i.model_dump(mode="json") for i in ov.insights],
        }

    # Re-verify private chat membership before returning health data.
    try:
        await drive_service._require_private_chat(actor, session_id)
    except DriveHealthError as exc:
        raise PermissionError(exc.code) from None
    if get_turn_context() is not turn:
        raise PermissionError("health_reference_denied")
    return result


async def _personal_health_record(
    kind: str,
    title_or_summary: str,
    date_jst: str = "",
    log_type: str = "condition",
    severity: int | None = None,
    meal_slot: str = "other",
    calories_kcal: float | None = None,
    plan_kind: str = "goal",
    due_date: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Record an owner-stated health log, meal, or plan inside a private chat lock."""
    turn, actor, session_id = _require_owner_turn()
    if kind not in _ALLOWED_RECORD_KINDS:
        raise ValueError("invalid_record_kind")
    summary_text = str(title_or_summary or "").strip()
    if not summary_text:
        raise ValueError("title_or_summary_required")

    date_clean = _normalize_date_arg(date_jst)
    due_clean = _normalize_date_arg(due_date)
    drive_service = _get_drive_service()
    health_service = _get_health_service()

    prefs = await _load_preferences_safe(health_service, actor)
    _enforce_domain_permission(prefs, _RECORD_KIND_TO_DOMAIN[kind])

    # Build deterministic idempotency key per turn/message + content.
    msg_marker = str(getattr(turn, "message_id", None) or getattr(turn, "turn_id", None) or "chat")
    raw_key = f"{session_id}:{msg_marker}:{kind}:{summary_text}:{date_clean or ''}:{due_clean or ''}"
    idem_key = "chat:" + hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:40]

    # Lock the private conversation row in the SAME transaction as the write.
    from sqlalchemy import select as sa_select

    async with await health_service.session_factory() as session:
        try:
            await drive_service._require_private_chat(actor, session_id, transaction=session)
        except DriveHealthError as exc:
            raise PermissionError(exc.code) from None

        now = _utc_now()
        if kind == "log":
            req = HealthLogCreateRequest(
                logged_date_jst=date_clean,
                log_type=log_type if log_type in {
                    "condition", "symptom", "weight", "blood_pressure", "temperature",
                    "medication", "exercise", "alcohol", "note",
                } else "condition",
                summary=summary_text[:500],
                severity=severity,
                notes=str(notes or "").strip()[:2000],
                source="chat",
                idempotency_key=idem_key,
            )
            existing = (
                await session.execute(
                    sa_select(PersonalHealthLog).where(
                        PersonalHealthLog.user_id == actor,
                        PersonalHealthLog.idempotency_key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return {"kind": "log", "created": False, "record": health_service._log_out(existing).model_dump(mode="json")}
            logged_at, logged_date = _parse_iso_dt_and_jst_date(None, req.logged_date_jst)
            row_id = uuid4()
            payload = {"summary": req.summary, "metrics": {}, "notes": req.notes}
            row = PersonalHealthLog(
                id=row_id,
                user_id=actor,
                logged_at=logged_at,
                logged_date_jst=logged_date,
                log_type=req.log_type,
                severity=req.severity,
                source="chat",
                idempotency_key=idem_key,
                payload_enc=encrypt_health_payload(PersonalHealthLog.__tablename__, actor, row_id, payload),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return {"kind": "log", "created": True, "record": health_service._log_out(row).model_dump(mode="json")}

        if kind == "meal":
            req = MealCreateRequest(
                eaten_date_jst=date_clean,
                meal_slot=meal_slot if meal_slot in {"breakfast", "lunch", "dinner", "snack", "other"} else "other",
                title=summary_text[:160],
                nutrition=NutritionValues(calories_kcal=calories_kcal),
                estimation_status="manual",
                confidence="manual",
                notes=str(notes or "").strip()[:2000],
                idempotency_key=idem_key,
            )
            existing = (
                await session.execute(
                    sa_select(PersonalHealthMeal).where(
                        PersonalHealthMeal.user_id == actor,
                        PersonalHealthMeal.idempotency_key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return {"kind": "meal", "created": False, "record": health_service._meal_out(existing).model_dump(mode="json")}
            eaten_at, eaten_date = _parse_iso_dt_and_jst_date(None, req.eaten_date_jst)
            row_id = uuid4()
            nut_dict = req.nutrition.model_dump()
            payload = {
                "title": req.title,
                "items": [],
                "estimated": nut_dict,
                "edited": nut_dict,
                "photo_filename": None,
                "notes": req.notes,
            }
            row = PersonalHealthMeal(
                id=row_id,
                user_id=actor,
                eaten_at=eaten_at,
                eaten_date_jst=eaten_date,
                meal_slot=req.meal_slot,
                estimation_status="manual",
                confidence="manual",
                idempotency_key=idem_key,
                payload_enc=encrypt_health_payload(PersonalHealthMeal.__tablename__, actor, row_id, payload),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return {"kind": "meal", "created": True, "record": health_service._meal_out(row).model_dump(mode="json")}

        # kind == "plan"
        req = HealthPlanCreateRequest(
            kind=plan_kind if plan_kind in {
                "goal", "checkup", "recheck", "clinic_visit", "dental", "vaccination", "medication_refill",
            } else "goal",
            title=summary_text[:160],
            due_date=due_clean,
            notes=str(notes or "").strip()[:2000],
            idempotency_key=idem_key,
        )
        existing = (
            await session.execute(
                sa_select(PersonalHealthPlan).where(
                    PersonalHealthPlan.user_id == actor,
                    PersonalHealthPlan.idempotency_key == idem_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return {"kind": "plan", "created": False, "record": health_service._plan_out(existing).model_dump(mode="json")}
        from datetime import date as py_date

        row_id = uuid4()
        payload = {
            "title": req.title,
            "metric_key": None,
            "target_value": None,
            "target_min": None,
            "target_max": None,
            "unit": "",
            "cadence": "daily",
            "related_item_key": None,
            "notes": req.notes,
        }
        row = PersonalHealthPlan(
            id=row_id,
            user_id=actor,
            kind=req.kind,
            status="active",
            due_date=py_date.fromisoformat(req.due_date) if req.due_date else None,
            remind_days_before=14,
            idempotency_key=idem_key,
            payload_enc=encrypt_health_payload(PersonalHealthPlan.__tablename__, actor, row_id, payload),
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.commit()
        return {"kind": "plan", "created": True, "record": health_service._plan_out(row).model_dump(mode="json")}


def build_personal_health_tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name="personal_health_summary",
            description=(
                "Read minimal aggregated personal health statistics (day/week/month) for one metric "
                "from the authenticated owner's synced exports in a private chat. "
                "Returns only aggregated statistics and coverage (no raw CSV rows, filenames, folder IDs, "
                "or account identifiers). Use strictly for personal reference and trend tracking, never for "
                "medical diagnosis or clinical judgment."
            ),
            function=_personal_health_summary,
            parameters=[
                ToolParam(
                    "metric",
                    "string",
                    "Single health metric to aggregate.",
                    enum=list(_ALLOWED_METRICS),
                ),
                ToolParam(
                    "period",
                    "string",
                    "Aggregation period in JST (day, week starting Monday, or month).",
                    required=False,
                    default="day",
                    enum=list(_ALLOWED_PERIODS),
                ),
                ToolParam(
                    "start",
                    "string",
                    "Optional inclusive start date in JST (YYYY-MM-DD). Defaults to 30-day window ending at end.",
                    required=False,
                    default="",
                ),
                ToolParam(
                    "end",
                    "string",
                    "Optional inclusive end date in JST (YYYY-MM-DD). Defaults to today in JST.",
                    required=False,
                    default="",
                ),
            ],
            is_async=True,
            owner="health",
            side_effect="none",
            risk="low",
            supports_parallel=True,
        ),
        ToolDefinition(
            name="personal_health_overview",
            description=(
                "Read the authenticated owner's approved personal health records in a private chat: "
                "overview, wearable summary, health checkups, multi-year checkup history, optional meal logs, "
                "self-reported condition/vital logs, goals/care plans, or insights. "
                "Respects the owner's allowed_domains preference."
            ),
            function=_personal_health_overview,
            parameters=[
                ToolParam(
                    "section",
                    "string",
                    "Health data section to read.",
                    required=False,
                    default="overview",
                    enum=list(_ALLOWED_SECTIONS),
                ),
                ToolParam(
                    "item_key",
                    "string",
                    "Optional canonical checkup item key (e.g. ldl_cholesterol, hba1c) when section=checkup_history.",
                    required=False,
                    default="",
                ),
                ToolParam(
                    "days",
                    "integer",
                    "Lookback window in days (1-365, default 30).",
                    required=False,
                    default=30,
                ),
            ],
            is_async=True,
            owner="health",
            side_effect="none",
            risk="low",
            supports_parallel=True,
        ),
        ToolDefinition(
            name="personal_health_record",
            description=(
                "Record a health log (condition, symptom, weight, blood pressure, medication, note), "
                "optional meal entry, or health goal/care plan explicitly stated by the owner in a private chat. "
                "Never record AI-inferred diagnoses or unstated symptoms. Idempotent per chat turn."
            ),
            function=_personal_health_record,
            parameters=[
                ToolParam(
                    "kind",
                    "string",
                    "Record category to create.",
                    enum=list(_ALLOWED_RECORD_KINDS),
                ),
                ToolParam(
                    "title_or_summary",
                    "string",
                    "Concise owner-stated summary, meal title, or goal/plan title.",
                ),
                ToolParam(
                    "date_jst",
                    "string",
                    "Optional JST date (YYYY-MM-DD). Defaults to today.",
                    required=False,
                    default="",
                ),
                ToolParam(
                    "log_type",
                    "string",
                    "Log type when kind=log (condition, symptom, weight, blood_pressure, temperature, medication, exercise, alcohol, note).",
                    required=False,
                    default="condition",
                ),
                ToolParam(
                    "severity",
                    "integer",
                    "Optional symptom severity 1-5 when kind=log.",
                    required=False,
                ),
                ToolParam(
                    "meal_slot",
                    "string",
                    "Meal slot when kind=meal (breakfast, lunch, dinner, snack, other).",
                    required=False,
                    default="other",
                ),
                ToolParam(
                    "calories_kcal",
                    "number",
                    "Optional estimated or stated calories in kcal when kind=meal.",
                    required=False,
                ),
                ToolParam(
                    "plan_kind",
                    "string",
                    "Plan kind when kind=plan (goal, checkup, recheck, clinic_visit, dental, vaccination, medication_refill).",
                    required=False,
                    default="goal",
                ),
                ToolParam(
                    "due_date",
                    "string",
                    "Optional target/due date (YYYY-MM-DD) when kind=plan.",
                    required=False,
                    default="",
                ),
                ToolParam(
                    "notes",
                    "string",
                    "Optional additional notes stated by the owner.",
                    required=False,
                    default="",
                ),
            ],
            is_async=True,
            owner="health",
            side_effect="writes",
            risk="medium",
            supports_parallel=False,
        ),
    ]
