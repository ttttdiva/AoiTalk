"""Owner-only comprehensive personal health management REST endpoints."""
from __future__ import annotations

from pathlib import Path
from uuid import UUID

from pydantic import BaseModel
from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from ...services.google_drive_health_service import get_active_health_service
from ...services.personal_health_insights import build_health_overview, build_visit_summary
from ...services.personal_health_schemas import (
    CheckupCreateRequest,
    CheckupHistoryResponse,
    CheckupOut,
    CheckupUpdateRequest,
    HealthImageUploadResponse,
    HealthLogCreateRequest,
    HealthLogListResponse,
    HealthLogOut,
    HealthLogUpdateRequest,
    HealthOverviewResponse,
    HealthPlanCreateRequest,
    HealthPlanListResponse,
    HealthPlanOut,
    HealthPlanUpdateRequest,
    HealthPreferencesOut,
    HealthPreferencesUpdateRequest,
    MealCreateRequest,
    MealListResponse,
    MealOut,
    MealUpdateRequest,
    PlanTaskLinkResponse,
    VisitSummaryResponse,
)
from ...services.personal_health_service import PersonalHealthError, PersonalHealthService
from ...services.personal_health_vision import estimate_meal_from_bytes, extract_checkup_from_bytes
from .personal_ledger_routes import require_interactive_owner

_MAX_CHECKUP_UPLOAD_BYTES = 15 * 1024 * 1024
_MAX_MEAL_UPLOAD_BYTES = 10 * 1024 * 1024
_CHECKUP_MIMES = {"image/png", "image/jpeg", "image/webp", "application/pdf"}
_MEAL_MIMES = {"image/png", "image/jpeg", "image/webp"}

_ACTIVE_PERSONAL_HEALTH_SERVICE: PersonalHealthService | None = None


def set_active_personal_health_service(service: PersonalHealthService | None) -> None:
    global _ACTIVE_PERSONAL_HEALTH_SERVICE
    _ACTIVE_PERSONAL_HEALTH_SERVICE = service


def get_active_personal_health_service() -> PersonalHealthService | None:
    return _ACTIVE_PERSONAL_HEALTH_SERVICE


class HealthDeleteResponse(BaseModel):
    deleted: bool = True


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


def _infer_mime_and_ext(filename: str | None, content_type: str | None, allowed: set[str]) -> tuple[str, str]:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    ext_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".pdf": "application/pdf"}
    if ct not in allowed and ext in ext_map:
        ct = ext_map[ext]
    if ct not in allowed:
        raise HTTPException(415, "unsupported_media_type")
    if not ext or ext not in ext_map:
        reverse = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "application/pdf": ".pdf"}
        ext = reverse[ct]
    return ct, ext


def register_personal_health_routes(app, server, *, service: PersonalHealthService | None = None):
    svc = service or PersonalHealthService(lambda: server._db_manager.get_session())
    set_active_personal_health_service(svc)

    async def owner(request: Request) -> UUID:
        return UUID(await require_interactive_owner(server, request))

    async def invoke(awaitable):
        try:
            return await awaitable
        except PersonalHealthError as exc:
            raise HTTPException(exc.status, exc.code) from None

    # --- Overview & Pre-Visit Summary ---
    @app.get("/api/personal-health/overview", response_model=HealthOverviewResponse)
    async def health_overview(response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(build_health_overview(user_id, svc, get_active_health_service()))

    @app.get("/api/personal-health/visit-summary", response_model=VisitSummaryResponse)
    async def health_visit_summary(response: Response, days: int = 90, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(build_visit_summary(user_id, svc, days=days))

    # --- Checkups ---
    @app.get("/api/personal-health/checkups", response_model=list[CheckupOut])
    async def health_list_checkups(response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.list_checkups(user_id))

    @app.get("/api/personal-health/checkups/history", response_model=CheckupHistoryResponse)
    async def health_checkup_history(response: Response, item_key: str | None = None, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.checkup_history(user_id, item_key=item_key))

    @app.post("/api/personal-health/checkups", response_model=CheckupOut)
    async def health_create_checkup(payload: CheckupCreateRequest, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.create_checkup(user_id, payload))

    @app.post("/api/personal-health/checkups/upload", response_model=HealthImageUploadResponse)
    async def health_upload_checkup(request: Request, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "file_required")
        mime, ext = _infer_mime_and_ext(getattr(upload, "filename", None), getattr(upload, "content_type", None), _CHECKUP_MIMES)
        raw = await upload.read()
        if not raw:
            raise HTTPException(422, "empty_file")
        if len(raw) > _MAX_CHECKUP_UPLOAD_BYTES:
            raise HTTPException(413, "file_too_large")
        exam_date_hint = str(form.get("exam_date") or "").strip() or None
        config = getattr(server, "config", None)
        prefs = await invoke(svc.get_preferences(user_id))
        extracted = await extract_checkup_from_bytes(
            raw,
            mime=mime,
            suffix=ext,
            config=config,
            user_id=user_id,
            exam_date_hint=exam_date_hint,
            require_privacy_guard=prefs.require_privacy_guard,
        )
        created = await invoke(
            svc.create_checkup(
                user_id,
                extracted.request,
                extraction_provider=extracted.provider,
                source_sha256=extracted.source_sha256,
                unread_pages=extracted.unread_pages,
                attachment_bytes=raw if ext != ".pdf" else None,
                attachment_ext=ext,
            )
        )
        return HealthImageUploadResponse(
            kind="checkup",
            checkup=created,
            provider=extracted.provider,
            fallback_reason=extracted.fallback_reason,
            unread_pages=extracted.unread_pages,
        )

    @app.patch("/api/personal-health/checkups/{checkup_id}", response_model=CheckupOut)
    async def health_update_checkup(
        checkup_id: UUID, payload: CheckupUpdateRequest, response: Response, user_id: UUID = Depends(owner)
    ):
        _no_store(response)
        return await invoke(svc.update_checkup(user_id, checkup_id, payload))

    @app.delete("/api/personal-health/checkups/{checkup_id}", response_model=HealthDeleteResponse)
    async def health_delete_checkup(checkup_id: UUID, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        await invoke(svc.delete_checkup(user_id, checkup_id))
        return HealthDeleteResponse(deleted=True)

    # --- Meals ---
    @app.get("/api/personal-health/meals", response_model=MealListResponse)
    async def health_list_meals(
        response: Response,
        start: str | None = None,
        end: str | None = None,
        limit: int = 100,
        user_id: UUID = Depends(owner),
    ):
        _no_store(response)
        return await invoke(svc.list_meals(user_id, start=start, end=end, limit=min(max(limit, 1), 300)))

    @app.post("/api/personal-health/meals", response_model=MealOut)
    async def health_create_meal(payload: MealCreateRequest, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.create_meal(user_id, payload))

    @app.post("/api/personal-health/meals/upload", response_model=HealthImageUploadResponse)
    async def health_upload_meal(request: Request, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "file_required")
        mime, ext = _infer_mime_and_ext(getattr(upload, "filename", None), getattr(upload, "content_type", None), _MEAL_MIMES)
        raw = await upload.read()
        if not raw:
            raise HTTPException(422, "empty_file")
        if len(raw) > _MAX_MEAL_UPLOAD_BYTES:
            raise HTTPException(413, "file_too_large")
        eaten_date_jst = str(form.get("eaten_date_jst") or "").strip() or None
        meal_slot = str(form.get("meal_slot") or "other").strip() or "other"
        config = getattr(server, "config", None)
        prefs = await invoke(svc.get_preferences(user_id))
        estimated = await estimate_meal_from_bytes(
            raw,
            mime=mime,
            suffix=ext,
            config=config,
            user_id=user_id,
            eaten_date_jst=eaten_date_jst,
            meal_slot=meal_slot,
            require_privacy_guard=prefs.require_privacy_guard,
        )
        created = await invoke(
            svc.create_meal(
                user_id,
                estimated.request,
                photo_bytes=raw,
                photo_ext=ext,
                source_sha256=estimated.source_sha256,
            )
        )
        return HealthImageUploadResponse(
            kind="meal",
            meal=created,
            provider=estimated.provider,
            fallback_reason=estimated.fallback_reason,
        )

    @app.get("/api/personal-health/meals/{meal_id}/photo")
    async def health_meal_photo(meal_id: UUID, user_id: UUID = Depends(owner)):
        data, mime = await invoke(svc.read_meal_photo(user_id, meal_id))
        return Response(content=data, media_type=mime, headers={"Cache-Control": "private, no-store"})

    @app.patch("/api/personal-health/meals/{meal_id}", response_model=MealOut)
    async def health_update_meal(
        meal_id: UUID, payload: MealUpdateRequest, response: Response, user_id: UUID = Depends(owner)
    ):
        _no_store(response)
        return await invoke(svc.update_meal(user_id, meal_id, payload))

    @app.delete("/api/personal-health/meals/{meal_id}", response_model=HealthDeleteResponse)
    async def health_delete_meal(meal_id: UUID, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        await invoke(svc.delete_meal(user_id, meal_id))
        return HealthDeleteResponse(deleted=True)

    # --- Logs ---
    @app.get("/api/personal-health/logs", response_model=HealthLogListResponse)
    async def health_list_logs(
        response: Response,
        log_type: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = 200,
        user_id: UUID = Depends(owner),
    ):
        _no_store(response)
        return await invoke(svc.list_logs(user_id, log_type=log_type, start=start, end=end, limit=min(max(limit, 1), 500)))

    @app.post("/api/personal-health/logs", response_model=HealthLogOut)
    async def health_create_log(payload: HealthLogCreateRequest, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.create_log(user_id, payload))

    @app.patch("/api/personal-health/logs/{log_id}", response_model=HealthLogOut)
    async def health_update_log(
        log_id: UUID, payload: HealthLogUpdateRequest, response: Response, user_id: UUID = Depends(owner)
    ):
        _no_store(response)
        return await invoke(svc.update_log(user_id, log_id, payload))

    @app.delete("/api/personal-health/logs/{log_id}", response_model=HealthDeleteResponse)
    async def health_delete_log(log_id: UUID, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        await invoke(svc.delete_log(user_id, log_id))
        return HealthDeleteResponse(deleted=True)

    # --- Plans (Goals & Care Schedule) ---
    @app.get("/api/personal-health/plans", response_model=HealthPlanListResponse)
    async def health_list_plans(
        response: Response,
        kind: str | None = None,
        status: str | None = None,
        user_id: UUID = Depends(owner),
    ):
        _no_store(response)
        return await invoke(svc.list_plans(user_id, kind=kind, status=status))

    @app.post("/api/personal-health/plans", response_model=HealthPlanOut)
    async def health_create_plan(payload: HealthPlanCreateRequest, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.create_plan(user_id, payload))

    @app.patch("/api/personal-health/plans/{plan_id}", response_model=HealthPlanOut)
    async def health_update_plan(
        plan_id: UUID, payload: HealthPlanUpdateRequest, response: Response, user_id: UUID = Depends(owner)
    ):
        _no_store(response)
        return await invoke(svc.update_plan(user_id, plan_id, payload))

    @app.delete("/api/personal-health/plans/{plan_id}", response_model=HealthDeleteResponse)
    async def health_delete_plan(plan_id: UUID, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        await invoke(svc.delete_plan(user_id, plan_id))
        return HealthDeleteResponse(deleted=True)

    @app.post("/api/personal-health/plans/{plan_id}/task", response_model=PlanTaskLinkResponse)
    async def health_create_plan_task(plan_id: UUID, response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.create_task_for_plan(user_id, plan_id))

    # --- Preferences ---
    @app.get("/api/personal-health/preferences", response_model=HealthPreferencesOut)
    async def health_get_preferences(response: Response, user_id: UUID = Depends(owner)):
        _no_store(response)
        return await invoke(svc.get_preferences(user_id))

    @app.patch("/api/personal-health/preferences", response_model=HealthPreferencesOut)
    async def health_update_preferences(
        payload: HealthPreferencesUpdateRequest, response: Response, user_id: UUID = Depends(owner)
    ):
        _no_store(response)
        return await invoke(svc.update_preferences(user_id, payload))

    return svc
