"""Privacy-guarded checkup OCR and optional meal photo estimation.

Uses ``run_complimentary_vision`` in ``document_vision.py`` without
entering ``direct_outbound_scope()``. Under ``local_only`` or ``protected``
privacy modes, zero external vision calls are made and the caller receives a
clean manual-entry fallback draft.
"""
from __future__ import annotations

import hashlib
import logging
import math
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from ..llm.text_records import log_dropped, read_records, split_columns
from .clip_ingest.document_vision import run_complimentary_vision
from .personal_health_schemas import (
    CheckupCreateRequest,
    CheckupFlag,
    CheckupItemInput,
    MealCreateRequest,
    MealItemSchema,
    NutritionValues,
)
from .personal_health_service import JST

logger = logging.getLogger(__name__)

_CHECKUP_INSTRUCTIONS = """健診・検査結果票から印字内容を1項目1行で転記。診断や治療方針の判断はしない。
日付: YYYY-MM-DD
種類: annual/recheck/hospital/blood_test/other
施設: 医療機関名
所見: 総合判定や医師コメントの要約
検査: 項目名 | 印字値 | 単位 | 判定 | 印字基準範囲 | 下限 | 上限
"""

_MEAL_INSTRUCTIONS = """写真から料理とおおよその栄養を推定し、次の形式で1項目1行。
食事: 短いタイトル
時間帯: breakfast/lunch/dinner/snack/other
確度: high/medium/low
補足: 量の前提や誤差
料理: 料理名 | 量 | kcal | たんぱく質g | 脂質g | 炭水化物g | 塩分g | 食物繊維g
合計: kcal | たんぱく質g | 脂質g | 炭水化物g | 塩分g | 食物繊維g
"""

_FLAG_MAP: dict[str, CheckupFlag] = {
    "normal": "normal",
    "n": "normal",
    "a": "normal",
    "high": "high",
    "h": "high",
    "low": "low",
    "l": "low",
    "abnormal": "abnormal",
    "c": "abnormal",
    "d": "recheck",
    "recheck": "recheck",
    "要再検査": "recheck",
    "要精密検査": "recheck",
    "unknown": "unknown",
}


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _map_flag(raw: Any) -> CheckupFlag:
    s = str(raw or "").strip().lower()
    return _FLAG_MAP.get(s, "unknown")


@dataclass
class CheckupVisionResult:
    request: CheckupCreateRequest
    provider: str | None
    fallback_reason: str | None
    unread_pages: list[int]
    source_sha256: str


@dataclass
class MealVisionResult:
    request: MealCreateRequest
    provider: str | None
    fallback_reason: str | None
    source_sha256: str


def _parse_checkup(text: str, *, fallback_date: str) -> CheckupCreateRequest:
    records = read_records(text, ("日付", "種類", "施設", "所見", "検査"), job="checkup_vision")
    data = dict(records)
    dropped = 0
    try:
        exam_date = date.fromisoformat(data.get("日付", fallback_date)).isoformat()
    except ValueError:
        exam_date = fallback_date
        dropped += 1
    exam_type = data.get("種類", "annual")
    if exam_type not in {"annual", "recheck", "hospital", "blood_test", "other"}:
        exam_type = "annual"
        dropped += 1
    items = []
    for key, row in records:
        if key != "検査":
            continue
        name, value, unit, flag, ref, low, high = split_columns(row, 7)
        if not name or not value or len(items) >= 200:
            dropped += 1
            continue
        items.append(CheckupItemInput(
            raw_name=name[:120], raw_value=value[:80], value_numeric=_safe_float(value),
            unit=unit[:40], printed_flag=_map_flag(flag), ref_text=ref[:80],
            ref_low=_safe_float(low), ref_high=_safe_float(high),
            confirmed=False, needs_review=True,
        ))
    log_dropped("checkup_vision", dropped)
    if not items and not (data.get("施設") or data.get("所見") or data.get("日付") == exam_date):
        raise ValueError("empty checkup")
    return CheckupCreateRequest(
        exam_date=exam_date, exam_type=exam_type, facility_name=data.get("施設", "")[:120],
        notes=data.get("所見", "")[:2000], items=items,
        extraction_status="needs_review" if items else "unreadable",
    )


_NUTRIENTS = ("calories_kcal", "protein_g", "fat_g", "carbs_g", "salt_g", "fiber_g")


def _nutrition(columns: list[str]) -> NutritionValues:
    values = {key: value for key, value in zip(_NUTRIENTS, columns) if value}
    try:
        return NutritionValues(**values)
    except ValidationError as exc:
        log_dropped("meal_vision", exc.error_count())
        for error in exc.errors():
            values.pop(error["loc"][0], None)
        return NutritionValues(**values)


def _parse_meal(text: str, *, fallback_date_jst: str, fallback_slot: str) -> MealCreateRequest:
    records = read_records(text, ("食事", "時間帯", "確度", "補足", "料理", "合計"), job="meal_vision")
    data = dict(records)
    dropped = 0
    slot = data.get("時間帯", fallback_slot)
    if slot not in {"breakfast", "lunch", "dinner", "snack", "other"}:
        slot = "other"
        dropped += 1
    confidence = data.get("確度", "low")
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
        dropped += 1
    items = []
    for key, row in records:
        if key != "料理":
            continue
        name, portion, *columns = split_columns(row, 8)
        if not name or len(items) >= 40:
            dropped += 1
            continue
        items.append(MealItemSchema(name=name[:120], portion=portion[:80], **_nutrition(columns).model_dump()))
    log_dropped("meal_vision", dropped)
    nutrition = _nutrition(split_columns(data.get("合計", ""), 6))
    title = data.get("食事") or "・".join(item.name for item in items[:3])
    if not title and not nutrition.model_fields_set:
        raise ValueError("empty meal")
    return MealCreateRequest(
        eaten_date_jst=fallback_date_jst, meal_slot=slot, title=title[:160] or "食事記録（要確認）",
        items=items, nutrition=nutrition, estimation_status="estimated",
        confidence=confidence, notes=data.get("補足", "")[:2000],
    )


async def extract_checkup_from_bytes(
    data: bytes,
    *,
    mime: str,
    suffix: str,
    config: Any,
    user_id: UUID,
    exam_date_hint: str | None = None,
    require_privacy_guard: bool = False,
    vision_runner=run_complimentary_vision,
) -> CheckupVisionResult:
    """Extract structured checkup items from image/PDF bytes with privacy guard."""
    sha256 = hashlib.sha256(data).hexdigest()
    today_str = exam_date_hint or datetime.now(JST).date().isoformat()
    if require_privacy_guard:
        logger.info("Health checkup vision skipped because require_privacy_guard is enabled")
        return CheckupVisionResult(
            request=CheckupCreateRequest(
                exam_date=today_str,
                exam_type="annual",
                notes="外部送信プライバシーガードが有効なため自動読み取りをスキップしました。手入力で項目を追加できます。",
                items=[],
                extraction_status="unreadable",
            ),
            provider=None,
            fallback_reason="health_privacy_guard_required",
            unread_pages=[],
            source_sha256=sha256,
        )
    with tempfile.NamedTemporaryFile(suffix=suffix or ".png", delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    try:
        try:
            res = await vision_runner(
                tmp_path,
                mime,
                config=config,
                user_id=user_id,
                instructions=_CHECKUP_INSTRUCTIONS,
                user_prompt="添付の健康診断結果・検査結果票を読み取ってください。",
                source_kind="personal_health_checkup_vision",
                max_output_tokens=4000,
            )
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            logger.info("Health checkup vision skipped/fallback (%s)", reason)
            return CheckupVisionResult(
                request=CheckupCreateRequest(
                    exam_date=today_str,
                    exam_type="annual",
                    notes="自動読み取りをスキップしました。手入力で項目を追加できます。",
                    items=[],
                    extraction_status="unreadable",
                ),
                provider=None,
                fallback_reason=reason,
                unread_pages=[],
                source_sha256=sha256,
            )

        unread_pages = list(res.get("unread_pages") or [])
        output_text = str(res.get("output_text") or "")
        if not output_text.strip():
            return CheckupVisionResult(
                request=CheckupCreateRequest(
                    exam_date=today_str,
                    exam_type="annual",
                    notes="画像/PDFから文字を読み取れませんでした。手入力で補完してください。",
                    items=[],
                    extraction_status="unreadable",
                ),
                provider=res.get("provider"),
                fallback_reason="empty_vision_output",
                unread_pages=unread_pages,
                source_sha256=sha256,
            )
        try:
            req = _parse_checkup(output_text, fallback_date=today_str)
            return CheckupVisionResult(
                request=req,
                provider=res.get("provider"),
                fallback_reason=None,
                unread_pages=unread_pages,
                source_sha256=sha256,
            )
        except Exception as exc:
            logger.warning("Health checkup vision parse failed (%s)", type(exc).__name__)
            return CheckupVisionResult(
                request=CheckupCreateRequest(
                    exam_date=today_str,
                    exam_type="annual",
                    notes="読み取り結果の整形に失敗しました。手入力で修正してください。",
                    items=[],
                    extraction_status="unreadable",
                ),
                provider=res.get("provider"),
                fallback_reason="invalid_vision_output",
                unread_pages=unread_pages,
                source_sha256=sha256,
            )
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


async def estimate_meal_from_bytes(
    data: bytes,
    *,
    mime: str,
    suffix: str,
    config: Any,
    user_id: UUID,
    eaten_date_jst: str | None = None,
    meal_slot: str = "other",
    require_privacy_guard: bool = False,
    vision_runner=run_complimentary_vision,
) -> MealVisionResult:
    """Estimate dish & nutrition from an optional meal photo with privacy guard."""
    sha256 = hashlib.sha256(data).hexdigest()
    today_str = eaten_date_jst or datetime.now(JST).date().isoformat()
    if require_privacy_guard:
        logger.info("Health meal vision skipped because require_privacy_guard is enabled")
        return MealVisionResult(
            request=MealCreateRequest(
                eaten_date_jst=today_str,
                meal_slot=meal_slot if meal_slot in {"breakfast", "lunch", "dinner", "snack", "other"} else "other",
                title="食事写真（未推定・手入力可）",
                estimation_status="unestimated",
                confidence=None,
                notes="外部送信プライバシーガードが有効なため写真のみ保存しました。必要に応じて栄養を手入力できます。",
            ),
            provider=None,
            fallback_reason="health_privacy_guard_required",
            source_sha256=sha256,
        )
    with tempfile.NamedTemporaryFile(suffix=suffix or ".png", delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    try:
        try:
            res = await vision_runner(
                tmp_path,
                mime,
                config=config,
                user_id=user_id,
                instructions=_MEAL_INSTRUCTIONS,
                user_prompt="添付の食事写真から料理と栄養・カロリーを推定してください。",
                source_kind="personal_health_meal_vision",
                max_output_tokens=2000,
            )
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            logger.info("Health meal vision skipped/fallback (%s)", reason)
            return MealVisionResult(
                request=MealCreateRequest(
                    eaten_date_jst=today_str,
                    meal_slot=meal_slot if meal_slot in {"breakfast", "lunch", "dinner", "snack", "other"} else "other",
                    title="食事写真（未推定・手入力可）",
                    estimation_status="unestimated",
                    confidence=None,
                    notes="プライバシー設定または外部Vision未利用のため写真のみ保存しました。必要に応じて栄養を手入力できます。",
                ),
                provider=None,
                fallback_reason=reason,
                source_sha256=sha256,
            )

        output_text = str(res.get("output_text") or "")
        try:
            req = _parse_meal(output_text, fallback_date_jst=today_str, fallback_slot=meal_slot)
            return MealVisionResult(
                request=req,
                provider=res.get("provider"),
                fallback_reason=None,
                source_sha256=sha256,
            )
        except Exception as exc:
            logger.warning("Health meal vision parse failed (%s)", type(exc).__name__)
            return MealVisionResult(
                request=MealCreateRequest(
                    eaten_date_jst=today_str,
                    meal_slot=meal_slot if meal_slot in {"breakfast", "lunch", "dinner", "snack", "other"} else "other",
                    title="食事写真（推定失敗・手入力可）",
                    estimation_status="unestimated",
                    confidence=None,
                    notes="推定結果の整形に失敗しました。手入力で編集できます。",
                ),
                provider=res.get("provider"),
                fallback_reason="invalid_vision_output",
                source_sha256=sha256,
            )
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
