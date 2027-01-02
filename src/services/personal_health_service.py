"""Core service for owner-private comprehensive personal health management.

Handles encrypted CRUD for checkups, optional meal logs, self-reported health
logs, goals/care plans, AI reference preferences, private meal photo storage,
and one-click AoiTalk Task creation.
"""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from src.runtime_paths import HOME_ROOT
from ..memory.models.personal_health import (
    DEFAULT_HEALTH_ALLOWED_DOMAINS,
    PersonalHealthCheckup,
    PersonalHealthLog,
    PersonalHealthMeal,
    PersonalHealthPlan,
    PersonalHealthPreference,
    decrypt_health_payload,
    encrypt_health_payload,
)
from .personal_health_schemas import (
    HEALTH_DOMAINS,
    CheckupCreateRequest,
    CheckupFlag,
    CheckupHistoryResponse,
    CheckupItemInput,
    CheckupItemOut,
    CheckupOut,
    CheckupTrendPoint,
    CheckupTrendSeries,
    CheckupUpdateRequest,
    HealthLogCreateRequest,
    HealthLogListResponse,
    HealthLogOut,
    HealthLogUpdateRequest,
    HealthPlanCreateRequest,
    HealthPlanListResponse,
    HealthPlanOut,
    HealthPlanUpdateRequest,
    HealthPreferencesOut,
    HealthPreferencesUpdateRequest,
    MealCreateRequest,
    MealItemSchema,
    MealListResponse,
    MealOut,
    MealUpdateRequest,
    NutritionValues,
    PlanTaskLinkResponse,
    normalize_checkup_item_key,
)

logger = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
_NOTIFY_AT = time(9, 0)
_ALLOWED_PHOTO_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _default_storage_root() -> Path:
    data_dir = (os.environ.get("AOITALK_DATA_DIR") or "").strip()
    base = Path(data_dir) if data_dir else (HOME_ROOT / "data")
    return base / "personal_health"


class PersonalHealthError(Exception):
    def __init__(self, code: str, status: int = 400, message: str | None = None):
        self.code = code
        self.status = status
        super().__init__(message or code)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso_utc(dt: datetime | None) -> str:
    if dt is None:
        return _utc_now().replace(tzinfo=timezone.utc).isoformat()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso_dt_and_jst_date(
    iso_dt: str | None,
    explicit_date_jst: str | None,
) -> tuple[datetime, date]:
    if iso_dt:
        try:
            parsed = datetime.fromisoformat(iso_dt.replace("Z", "+00:00"))
        except ValueError:
            raise PersonalHealthError("invalid_datetime", 422) from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=JST)
        utc_naive = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        jst_date = date.fromisoformat(explicit_date_jst) if explicit_date_jst else parsed.astimezone(JST).date()
        return utc_naive, jst_date
    if explicit_date_jst:
        try:
            jst_date = date.fromisoformat(explicit_date_jst)
        except ValueError:
            raise PersonalHealthError("invalid_date", 422) from None
        noon_jst = datetime.combine(jst_date, time(12, 0), tzinfo=JST)
        return noon_jst.astimezone(timezone.utc).replace(tzinfo=None), jst_date
    now_jst = datetime.now(JST)
    return now_jst.astimezone(timezone.utc).replace(tzinfo=None), now_jst.date()


def _compute_flag(item: CheckupItemInput) -> CheckupFlag:
    if item.printed_flag != "unknown":
        return item.printed_flag
    if item.value_numeric is not None:
        if item.ref_high is not None and item.value_numeric > item.ref_high:
            return "high"
        if item.ref_low is not None and item.value_numeric < item.ref_low:
            return "low"
        if item.ref_low is not None or item.ref_high is not None:
            return "normal"
    return "unknown"


def _normalize_checkup_items(items: list[CheckupItemInput]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        key, default_cat = normalize_checkup_item_key(item.raw_name, item.item_key)
        computed = _compute_flag(item)
        normalized.append(
            {
                "id": item.id or str(uuid4()),
                "raw_name": item.raw_name.strip(),
                "item_key": key,
                "category": (item.category or default_cat).strip() or "other",
                "raw_value": item.raw_value.strip(),
                "value_numeric": item.value_numeric,
                "unit": item.unit.strip(),
                "ref_low": item.ref_low,
                "ref_high": item.ref_high,
                "ref_text": item.ref_text.strip(),
                "printed_flag": item.printed_flag,
                "computed_flag": computed,
                "confirmed": bool(item.confirmed),
                "needs_review": bool(item.needs_review),
            }
        )
    return normalized


def _scale_nutrition(base: NutritionValues, scale: float) -> NutritionValues:
    def _mul(val: float | None) -> float | None:
        if val is None:
            return None
        return round(val * scale, 1)

    return NutritionValues(
        calories_kcal=_mul(base.calories_kcal),
        protein_g=_mul(base.protein_g),
        fat_g=_mul(base.fat_g),
        carbs_g=_mul(base.carbs_g),
        salt_g=_mul(base.salt_g),
        fiber_g=_mul(base.fiber_g),
    )


class PersonalHealthService:
    """Owner-private comprehensive health CRUD and task integration service."""

    def __init__(
        self,
        session_factory,
        *,
        task_service=None,
        storage_root: Path | None = None,
    ):
        self.session_factory = session_factory
        self._task_service = task_service
        self._storage_root = Path(storage_root) if storage_root is not None else _default_storage_root()

    def _safe_media_path(self, owner: UUID, filename: str) -> Path:
        owner_dir = (self._storage_root / str(owner)).resolve()
        candidate = (owner_dir / filename).resolve()
        if owner_dir not in candidate.parents:
            raise PersonalHealthError("invalid_media_path", 400)
        return candidate

    def _save_private_bytes(self, owner: UUID, prefix: str, row_id: UUID, data: bytes, ext: str) -> str:
        clean_ext = ext.lower() if ext.lower() in _ALLOWED_PHOTO_EXTS else ".png"
        filename = f"{prefix}_{row_id}{clean_ext}"
        target = self._safe_media_path(owner, filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return filename

    def _delete_private_file(self, owner: UUID, filename: str | None) -> None:
        if not filename:
            return
        try:
            target = self._safe_media_path(owner, filename)
            if target.exists():
                target.unlink()
        except Exception as exc:
            logger.warning("Failed to remove private health attachment (%s)", type(exc).__name__)

    # ------------------------------------------------------------------
    # Checkups
    # ------------------------------------------------------------------
    def _checkup_out(self, row: PersonalHealthCheckup) -> CheckupOut:
        payload = decrypt_health_payload(
            PersonalHealthCheckup.__tablename__, row.user_id, row.id, row.payload_enc
        )
        raw_items = payload.get("items") or []
        items = [CheckupItemOut.model_validate(item) for item in raw_items]
        abnormal = sum(1 for item in items if item.confirmed and item.computed_flag in {"high", "low", "abnormal", "recheck"})
        unconfirmed = sum(1 for item in items if not item.confirmed)
        return CheckupOut(
            id=row.id,
            exam_date=row.exam_date.isoformat(),
            exam_type=row.exam_type,
            facility_name=str(payload.get("facility_name") or ""),
            notes=str(payload.get("notes") or ""),
            extraction_status=row.extraction_status,
            extraction_provider=row.extraction_provider,
            has_attachment=bool(payload.get("attachment_filename")),
            source_docs_node_id=row.source_docs_node_id,
            unread_pages=list(row.unread_pages or []),
            items=items,
            abnormal_count=abnormal,
            unconfirmed_count=unconfirmed,
            created_at=_iso_utc(row.created_at),
            updated_at=_iso_utc(row.updated_at),
        )

    async def list_checkups(self, owner: UUID) -> list[CheckupOut]:
        async with await self.session_factory() as session:
            rows = (
                await session.execute(
                    select(PersonalHealthCheckup)
                    .where(PersonalHealthCheckup.user_id == owner)
                    .order_by(PersonalHealthCheckup.exam_date.desc(), PersonalHealthCheckup.created_at.desc())
                )
            ).scalars().all()
            return [self._checkup_out(row) for row in rows]

    async def get_checkup(self, owner: UUID, checkup_id: UUID) -> CheckupOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthCheckup).where(
                        PersonalHealthCheckup.id == checkup_id,
                        PersonalHealthCheckup.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("checkup_not_found", 404)
            return self._checkup_out(row)

    async def create_checkup(
        self,
        owner: UUID,
        req: CheckupCreateRequest,
        *,
        extraction_provider: str | None = None,
        source_sha256: str | None = None,
        unread_pages: list[int] | None = None,
        attachment_bytes: bytes | None = None,
        attachment_ext: str = ".png",
    ) -> CheckupOut:
        row_id = uuid4()
        attachment_filename: str | None = None
        if attachment_bytes:
            attachment_filename = self._save_private_bytes(owner, "checkup", row_id, attachment_bytes, attachment_ext)
        payload = {
            "facility_name": req.facility_name.strip(),
            "notes": req.notes.strip(),
            "items": _normalize_checkup_items(req.items),
            "attachment_filename": attachment_filename,
        }
        now = _utc_now()
        row = PersonalHealthCheckup(
            id=row_id,
            user_id=owner,
            exam_date=date.fromisoformat(req.exam_date),
            exam_type=req.exam_type,
            extraction_status=req.extraction_status,
            extraction_provider=extraction_provider,
            source_sha256=source_sha256,
            source_docs_node_id=req.source_docs_node_id,
            unread_pages=list(unread_pages or []),
            payload_enc=encrypt_health_payload(PersonalHealthCheckup.__tablename__, owner, row_id, payload),
            created_at=now,
            updated_at=now,
        )
        async with await self.session_factory() as session:
            session.add(row)
            await session.commit()
            return self._checkup_out(row)

    async def update_checkup(self, owner: UUID, checkup_id: UUID, req: CheckupUpdateRequest) -> CheckupOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthCheckup).where(
                        PersonalHealthCheckup.id == checkup_id,
                        PersonalHealthCheckup.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("checkup_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthCheckup.__tablename__, owner, row.id, row.payload_enc
            )
            if req.exam_date is not None:
                row.exam_date = date.fromisoformat(req.exam_date)
            if req.exam_type is not None:
                row.exam_type = req.exam_type
            if req.facility_name is not None:
                payload["facility_name"] = req.facility_name.strip()
            if req.notes is not None:
                payload["notes"] = req.notes.strip()
            if req.items is not None:
                payload["items"] = _normalize_checkup_items(req.items)
            if req.extraction_status is not None:
                row.extraction_status = req.extraction_status
            elif req.items is not None and all(i.get("confirmed") for i in payload["items"]):
                if row.extraction_status == "needs_review":
                    row.extraction_status = "verified"
            row.payload_enc = encrypt_health_payload(PersonalHealthCheckup.__tablename__, owner, row.id, payload)
            row.updated_at = _utc_now()
            await session.commit()
            return self._checkup_out(row)

    async def delete_checkup(self, owner: UUID, checkup_id: UUID) -> None:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthCheckup).where(
                        PersonalHealthCheckup.id == checkup_id,
                        PersonalHealthCheckup.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("checkup_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthCheckup.__tablename__, owner, row.id, row.payload_enc
            )
            filename = payload.get("attachment_filename")
            await session.delete(row)
            await session.commit()
        self._delete_private_file(owner, filename)

    async def checkup_history(self, owner: UUID, *, item_key: str | None = None) -> CheckupHistoryResponse:
        checkups = await self.list_checkups(owner)
        # Build chronological series separated by (item_key, unit) so different units never mix.
        grouped: dict[tuple[str, str], list[tuple[CheckupOut, CheckupItemOut]]] = defaultdict(list)
        excluded_checkups = 0
        for checkup in sorted(checkups, key=lambda c: (c.exam_date, c.created_at)):
            if checkup.unconfirmed_count > 0:
                excluded_checkups += 1
            for item in checkup.items:
                if not item.confirmed:
                    continue
                if item_key and item.item_key != item_key:
                    continue
                grouped[(item.item_key, item.unit)].append((checkup, item))

        series_list: list[CheckupTrendSeries] = []
        for (key, unit), entries in sorted(grouped.items()):
            points = [
                CheckupTrendPoint(
                    checkup_id=c.id,
                    exam_date=c.exam_date,
                    raw_value=it.raw_value,
                    value_numeric=it.value_numeric,
                    unit=it.unit,
                    ref_low=it.ref_low,
                    ref_high=it.ref_high,
                    ref_text=it.ref_text,
                    flag=it.computed_flag,
                )
                for c, it in entries
            ]
            # Count consecutive rises at the tail for numeric points
            numeric_vals = [p.value_numeric for p in points if p.value_numeric is not None]
            consecutive_rise = 0
            for idx in range(len(numeric_vals) - 1, 0, -1):
                if numeric_vals[idx] > numeric_vals[idx - 1]:
                    consecutive_rise += 1
                else:
                    break
            latest_item = entries[-1][1]
            series_list.append(
                CheckupTrendSeries(
                    item_key=key,
                    display_name=latest_item.raw_name,
                    category=latest_item.category,
                    unit=unit,
                    points=points,
                    consecutive_rise_count=consecutive_rise,
                    latest_flag=latest_item.computed_flag,
                )
            )
        return CheckupHistoryResponse(
            checkups=checkups,
            series=series_list,
            excluded_unconfirmed_checkups=excluded_checkups,
        )

    # ------------------------------------------------------------------
    # Meals (Optional Logging — never treat unrecorded days as 0kcal)
    # ------------------------------------------------------------------
    def _meal_out(self, row: PersonalHealthMeal) -> MealOut:
        payload = decrypt_health_payload(
            PersonalHealthMeal.__tablename__, row.user_id, row.id, row.payload_enc
        )
        estimated = NutritionValues.model_validate(payload.get("estimated") or {})
        edited_raw = payload.get("edited")
        edited = NutritionValues.model_validate(edited_raw) if edited_raw is not None else None
        effective = edited if edited is not None else estimated
        items = [MealItemSchema.model_validate(i) for i in (payload.get("items") or [])]
        return MealOut(
            id=row.id,
            eaten_at=_iso_utc(row.eaten_at),
            eaten_date_jst=row.eaten_date_jst.isoformat(),
            meal_slot=row.meal_slot,
            title=str(payload.get("title") or ""),
            items=items,
            estimated=estimated,
            edited=edited,
            effective=effective,
            estimation_status=row.estimation_status,
            confidence=row.confidence,
            has_photo=bool(payload.get("photo_filename")),
            notes=str(payload.get("notes") or ""),
            created_at=_iso_utc(row.created_at),
            updated_at=_iso_utc(row.updated_at),
        )

    async def list_meals(
        self,
        owner: UUID,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int = 100,
    ) -> MealListResponse:
        today = datetime.now(JST).date()
        end_date = date.fromisoformat(end) if end else today
        start_date = date.fromisoformat(start) if start else end_date - timedelta(days=29)
        if end_date < start_date:
            raise PersonalHealthError("invalid_date_range", 422)

        async with await self.session_factory() as session:
            rows = (
                await session.execute(
                    select(PersonalHealthMeal)
                    .where(
                        PersonalHealthMeal.user_id == owner,
                        PersonalHealthMeal.eaten_date_jst >= start_date,
                        PersonalHealthMeal.eaten_date_jst <= end_date,
                    )
                    .order_by(PersonalHealthMeal.eaten_at.desc())
                    .limit(limit)
                )
            ).scalars().all()
            meals = [self._meal_out(row) for row in rows]
        window_days = (end_date - start_date).days + 1
        recorded_days = len({m.eaten_date_jst for m in meals})
        return MealListResponse(
            meals=meals,
            recorded_days=recorded_days,
            unrecorded_days=max(0, window_days - recorded_days),
            window_days=window_days,
        )

    async def create_meal(
        self,
        owner: UUID,
        req: MealCreateRequest,
        *,
        photo_bytes: bytes | None = None,
        photo_ext: str = ".png",
        source_sha256: str | None = None,
    ) -> MealOut:
        eaten_at, eaten_date_jst = _parse_iso_dt_and_jst_date(req.eaten_at, req.eaten_date_jst)
        async with await self.session_factory() as session:
            if req.idempotency_key:
                existing = (
                    await session.execute(
                        select(PersonalHealthMeal).where(
                            PersonalHealthMeal.user_id == owner,
                            PersonalHealthMeal.idempotency_key == req.idempotency_key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return self._meal_out(existing)

            row_id = uuid4()
            photo_filename: str | None = None
            if photo_bytes:
                photo_filename = self._save_private_bytes(owner, "meal", row_id, photo_bytes, photo_ext)
            estimated_dict = req.nutrition.model_dump()
            edited_dict = estimated_dict if req.estimation_status == "manual" else None
            payload = {
                "title": req.title.strip(),
                "items": [i.model_dump() for i in req.items],
                "estimated": estimated_dict,
                "edited": edited_dict,
                "photo_filename": photo_filename,
                "notes": req.notes.strip(),
            }
            now = _utc_now()
            row = PersonalHealthMeal(
                id=row_id,
                user_id=owner,
                eaten_at=eaten_at,
                eaten_date_jst=eaten_date_jst,
                meal_slot=req.meal_slot,
                estimation_status=req.estimation_status,
                confidence=req.confidence,
                source_sha256=source_sha256,
                idempotency_key=req.idempotency_key,
                payload_enc=encrypt_health_payload(PersonalHealthMeal.__tablename__, owner, row_id, payload),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return self._meal_out(row)

    async def update_meal(self, owner: UUID, meal_id: UUID, req: MealUpdateRequest) -> MealOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthMeal).where(
                        PersonalHealthMeal.id == meal_id,
                        PersonalHealthMeal.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("meal_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthMeal.__tablename__, owner, row.id, row.payload_enc
            )
            if req.eaten_at is not None or req.eaten_date_jst is not None:
                eaten_at, eaten_date_jst = _parse_iso_dt_and_jst_date(
                    req.eaten_at or _iso_utc(row.eaten_at),
                    req.eaten_date_jst,
                )
                row.eaten_at = eaten_at
                row.eaten_date_jst = eaten_date_jst
            if req.meal_slot is not None:
                row.meal_slot = req.meal_slot
            if req.title is not None:
                payload["title"] = req.title.strip()
            if req.items is not None:
                payload["items"] = [i.model_dump() for i in req.items]
            if req.nutrition is not None:
                payload["edited"] = req.nutrition.model_dump()
                row.estimation_status = "user_edited"
            elif req.portion_scale is not None:
                base = NutritionValues.model_validate(payload.get("estimated") or {})
                payload["edited"] = _scale_nutrition(base, req.portion_scale).model_dump()
                row.estimation_status = "user_edited"
            if req.notes is not None:
                payload["notes"] = req.notes.strip()
            row.payload_enc = encrypt_health_payload(PersonalHealthMeal.__tablename__, owner, row.id, payload)
            row.updated_at = _utc_now()
            await session.commit()
            return self._meal_out(row)

    async def delete_meal(self, owner: UUID, meal_id: UUID) -> None:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthMeal).where(
                        PersonalHealthMeal.id == meal_id,
                        PersonalHealthMeal.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("meal_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthMeal.__tablename__, owner, row.id, row.payload_enc
            )
            photo_filename = payload.get("photo_filename")
            await session.delete(row)
            await session.commit()
        self._delete_private_file(owner, photo_filename)

    async def read_meal_photo(self, owner: UUID, meal_id: UUID) -> tuple[bytes, str]:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthMeal).where(
                        PersonalHealthMeal.id == meal_id,
                        PersonalHealthMeal.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("meal_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthMeal.__tablename__, owner, row.id, row.payload_enc
            )
            filename = payload.get("photo_filename")
            if not filename:
                raise PersonalHealthError("photo_not_found", 404)
        target = self._safe_media_path(owner, filename)
        if not target.exists():
            raise PersonalHealthError("photo_not_found", 404)
        mime = _ALLOWED_PHOTO_EXTS.get(target.suffix.lower(), "application/octet-stream")
        return target.read_bytes(), mime

    # ------------------------------------------------------------------
    # Self-Reported Logs
    # ------------------------------------------------------------------
    def _log_out(self, row: PersonalHealthLog) -> HealthLogOut:
        payload = decrypt_health_payload(
            PersonalHealthLog.__tablename__, row.user_id, row.id, row.payload_enc
        )
        return HealthLogOut(
            id=row.id,
            logged_at=_iso_utc(row.logged_at),
            logged_date_jst=row.logged_date_jst.isoformat(),
            log_type=row.log_type,
            summary=str(payload.get("summary") or ""),
            metrics=dict(payload.get("metrics") or {}),
            severity=row.severity,
            notes=str(payload.get("notes") or ""),
            source=row.source,
            created_at=_iso_utc(row.created_at),
            updated_at=_iso_utc(row.updated_at),
        )

    async def list_logs(
        self,
        owner: UUID,
        *,
        log_type: str | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = 200,
    ) -> HealthLogListResponse:
        async with await self.session_factory() as session:
            query = select(PersonalHealthLog).where(PersonalHealthLog.user_id == owner)
            if log_type:
                query = query.where(PersonalHealthLog.log_type == log_type)
            if start:
                query = query.where(PersonalHealthLog.logged_date_jst >= date.fromisoformat(start))
            if end:
                query = query.where(PersonalHealthLog.logged_date_jst <= date.fromisoformat(end))
            rows = (
                await session.execute(query.order_by(PersonalHealthLog.logged_at.desc()).limit(limit))
            ).scalars().all()
            return HealthLogListResponse(logs=[self._log_out(row) for row in rows])

    async def create_log(self, owner: UUID, req: HealthLogCreateRequest) -> HealthLogOut:
        logged_at, logged_date_jst = _parse_iso_dt_and_jst_date(req.logged_at, req.logged_date_jst)
        async with await self.session_factory() as session:
            if req.idempotency_key:
                existing = (
                    await session.execute(
                        select(PersonalHealthLog).where(
                            PersonalHealthLog.user_id == owner,
                            PersonalHealthLog.idempotency_key == req.idempotency_key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return self._log_out(existing)

            row_id = uuid4()
            payload = {
                "summary": req.summary.strip(),
                "metrics": dict(req.metrics or {}),
                "notes": req.notes.strip(),
            }
            now = _utc_now()
            row = PersonalHealthLog(
                id=row_id,
                user_id=owner,
                logged_at=logged_at,
                logged_date_jst=logged_date_jst,
                log_type=req.log_type,
                severity=req.severity,
                source=req.source,
                idempotency_key=req.idempotency_key,
                payload_enc=encrypt_health_payload(PersonalHealthLog.__tablename__, owner, row_id, payload),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return self._log_out(row)

    async def update_log(self, owner: UUID, log_id: UUID, req: HealthLogUpdateRequest) -> HealthLogOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthLog).where(
                        PersonalHealthLog.id == log_id,
                        PersonalHealthLog.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("log_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthLog.__tablename__, owner, row.id, row.payload_enc
            )
            if req.logged_at is not None or req.logged_date_jst is not None:
                logged_at, logged_date_jst = _parse_iso_dt_and_jst_date(
                    req.logged_at or _iso_utc(row.logged_at),
                    req.logged_date_jst,
                )
                row.logged_at = logged_at
                row.logged_date_jst = logged_date_jst
            if req.log_type is not None:
                row.log_type = req.log_type
            if req.summary is not None:
                payload["summary"] = req.summary.strip()
            if req.metrics is not None:
                payload["metrics"] = dict(req.metrics)
            if req.severity is not None:
                row.severity = req.severity
            if req.notes is not None:
                payload["notes"] = req.notes.strip()
            row.payload_enc = encrypt_health_payload(PersonalHealthLog.__tablename__, owner, row.id, payload)
            row.updated_at = _utc_now()
            await session.commit()
            return self._log_out(row)

    async def delete_log(self, owner: UUID, log_id: UUID) -> None:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthLog).where(
                        PersonalHealthLog.id == log_id,
                        PersonalHealthLog.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("log_not_found", 404)
            await session.delete(row)
            await session.commit()

    # ------------------------------------------------------------------
    # Plans (Goals & Care / Checkup Schedule) + One-Click AoiTalk Task
    # ------------------------------------------------------------------
    def _plan_out(self, row: PersonalHealthPlan) -> HealthPlanOut:
        payload = decrypt_health_payload(
            PersonalHealthPlan.__tablename__, row.user_id, row.id, row.payload_enc
        )
        return HealthPlanOut(
            id=row.id,
            kind=row.kind,
            title=str(payload.get("title") or ""),
            status=row.status,
            due_date=row.due_date.isoformat() if row.due_date else None,
            remind_days_before=int(row.remind_days_before or 0),
            metric_key=payload.get("metric_key"),
            target_value=payload.get("target_value"),
            target_min=payload.get("target_min"),
            target_max=payload.get("target_max"),
            unit=str(payload.get("unit") or ""),
            cadence=str(payload.get("cadence") or "daily"),
            related_checkup_id=row.related_checkup_id,
            related_item_key=payload.get("related_item_key"),
            linked_task_id=row.linked_task_id,
            notes=str(payload.get("notes") or ""),
            created_at=_iso_utc(row.created_at),
            updated_at=_iso_utc(row.updated_at),
        )

    async def list_plans(
        self,
        owner: UUID,
        *,
        kind: str | None = None,
        status: str | None = None,
    ) -> HealthPlanListResponse:
        async with await self.session_factory() as session:
            query = select(PersonalHealthPlan).where(PersonalHealthPlan.user_id == owner)
            if kind:
                query = query.where(PersonalHealthPlan.kind == kind)
            if status:
                query = query.where(PersonalHealthPlan.status == status)
            rows = (
                await session.execute(
                    query.order_by(PersonalHealthPlan.due_date.asc().nullslast(), PersonalHealthPlan.created_at.desc())
                )
            ).scalars().all()
            return HealthPlanListResponse(plans=[self._plan_out(row) for row in rows])

    async def create_plan(self, owner: UUID, req: HealthPlanCreateRequest) -> HealthPlanOut:
        async with await self.session_factory() as session:
            if req.idempotency_key:
                existing = (
                    await session.execute(
                        select(PersonalHealthPlan).where(
                            PersonalHealthPlan.user_id == owner,
                            PersonalHealthPlan.idempotency_key == req.idempotency_key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return self._plan_out(existing)

            row_id = uuid4()
            payload = {
                "title": req.title.strip(),
                "metric_key": req.metric_key,
                "target_value": req.target_value,
                "target_min": req.target_min,
                "target_max": req.target_max,
                "unit": req.unit.strip(),
                "cadence": req.cadence,
                "related_item_key": req.related_item_key,
                "notes": req.notes.strip(),
            }
            now = _utc_now()
            row = PersonalHealthPlan(
                id=row_id,
                user_id=owner,
                kind=req.kind,
                status=req.status,
                due_date=date.fromisoformat(req.due_date) if req.due_date else None,
                remind_days_before=req.remind_days_before,
                related_checkup_id=req.related_checkup_id,
                idempotency_key=req.idempotency_key,
                payload_enc=encrypt_health_payload(PersonalHealthPlan.__tablename__, owner, row_id, payload),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            return self._plan_out(row)

    async def update_plan(self, owner: UUID, plan_id: UUID, req: HealthPlanUpdateRequest) -> HealthPlanOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthPlan).where(
                        PersonalHealthPlan.id == plan_id,
                        PersonalHealthPlan.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("plan_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthPlan.__tablename__, owner, row.id, row.payload_enc
            )
            if req.title is not None:
                payload["title"] = req.title.strip()
            if req.status is not None:
                row.status = req.status
            if req.due_date is not None:
                row.due_date = date.fromisoformat(req.due_date)
            if req.remind_days_before is not None:
                row.remind_days_before = req.remind_days_before
            if req.metric_key is not None:
                payload["metric_key"] = req.metric_key
            if req.target_value is not None:
                payload["target_value"] = req.target_value
            if req.target_min is not None:
                payload["target_min"] = req.target_min
            if req.target_max is not None:
                payload["target_max"] = req.target_max
            if req.unit is not None:
                payload["unit"] = req.unit.strip()
            if req.cadence is not None:
                payload["cadence"] = req.cadence
            if req.notes is not None:
                payload["notes"] = req.notes.strip()
            row.payload_enc = encrypt_health_payload(PersonalHealthPlan.__tablename__, owner, row.id, payload)
            row.updated_at = _utc_now()
            await session.commit()
            return self._plan_out(row)

    async def delete_plan(self, owner: UUID, plan_id: UUID) -> None:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthPlan).where(
                        PersonalHealthPlan.id == plan_id,
                        PersonalHealthPlan.user_id == owner,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("plan_not_found", 404)
            await session.delete(row)
            await session.commit()

    async def create_task_for_plan(self, owner: UUID, plan_id: UUID) -> PlanTaskLinkResponse:
        """Create one private AoiTalk Task for a health plan; repeat returns the existing task."""
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthPlan)
                    .where(PersonalHealthPlan.id == plan_id, PersonalHealthPlan.user_id == owner)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                raise PersonalHealthError("plan_not_found", 404)
            payload = decrypt_health_payload(
                PersonalHealthPlan.__tablename__, owner, row.id, row.payload_enc
            )
            title = str(payload.get("title") or "健康予定")
            if row.linked_task_id is not None:
                return PlanTaskLinkResponse(
                    plan_id=row.id,
                    task_id=row.linked_task_id,
                    created=False,
                    title=title,
                    due_date=row.due_date.isoformat() if row.due_date else None,
                )
            if self._task_service is None:
                from .task_management_service import TaskManagementService

                self._task_service = TaskManagementService()
            due_dt = datetime.combine(row.due_date, _NOTIFY_AT) if row.due_date else None
            notes = str(payload.get("notes") or "")
            desc_lines = [f"種別: {row.kind}"]
            if row.due_date:
                desc_lines.append(f"予定日: {row.due_date.isoformat()}")
            if notes:
                desc_lines.append(notes)
            task = await self._task_service.create_task(
                session,
                user_id=owner,
                title=f"【健康】{title}",
                description="\n".join(desc_lines),
                end_at=due_dt,
                reminder_offsets=[0] if due_dt else [],
                notifications_enabled=bool(due_dt),
                source="personal_health",
                commit=False,
                task_metadata={"personal_health": {"plan_id": str(row.id), "kind": row.kind}},
            )
            task_id = UUID(str(task["id"]))
            row.linked_task_id = task_id
            row.updated_at = _utc_now()
            await session.commit()
            return PlanTaskLinkResponse(
                plan_id=row.id,
                task_id=task_id,
                created=True,
                title=title,
                due_date=row.due_date.isoformat() if row.due_date else None,
            )

    # ------------------------------------------------------------------
    # Preferences (Owner-only AI reference & notification permissions)
    # ------------------------------------------------------------------
    async def get_preferences(self, owner: UUID) -> HealthPreferencesOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthPreference).where(PersonalHealthPreference.user_id == owner)
                )
            ).scalar_one_or_none()
            if row is None:
                return HealthPreferencesOut(
                    ai_chat_enabled=True,
                    allowed_domains=list(DEFAULT_HEALTH_ALLOWED_DOMAINS),
                    require_privacy_guard=False,
                    insights_notifications_enabled=False,
                    updated_at=None,
                )
            domains = [d for d in (row.allowed_domains or []) if d in HEALTH_DOMAINS]
            return HealthPreferencesOut(
                ai_chat_enabled=bool(row.ai_chat_enabled),
                allowed_domains=domains,
                require_privacy_guard=bool(row.require_privacy_guard),
                insights_notifications_enabled=bool(row.insights_notifications_enabled),
                updated_at=_iso_utc(row.updated_at),
            )

    async def update_preferences(
        self, owner: UUID, req: HealthPreferencesUpdateRequest
    ) -> HealthPreferencesOut:
        async with await self.session_factory() as session:
            row = (
                await session.execute(
                    select(PersonalHealthPreference).where(PersonalHealthPreference.user_id == owner)
                )
            ).scalar_one_or_none()
            now = _utc_now()
            if row is None:
                row = PersonalHealthPreference(
                    user_id=owner,
                    ai_chat_enabled=True,
                    allowed_domains=list(DEFAULT_HEALTH_ALLOWED_DOMAINS),
                    require_privacy_guard=False,
                    insights_notifications_enabled=False,
                    updated_at=now,
                )
                session.add(row)
            if req.ai_chat_enabled is not None:
                row.ai_chat_enabled = bool(req.ai_chat_enabled)
            if req.allowed_domains is not None:
                row.allowed_domains = list(dict.fromkeys(d for d in req.allowed_domains if d in HEALTH_DOMAINS))
            if req.require_privacy_guard is not None:
                row.require_privacy_guard = bool(req.require_privacy_guard)
            if req.insights_notifications_enabled is not None:
                row.insights_notifications_enabled = bool(req.insights_notifications_enabled)
            row.updated_at = now
            await session.commit()
        return await self.get_preferences(owner)
