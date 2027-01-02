"""Shared Pydantic contracts, domain constants, and item normalization for personal health."""
from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool

HealthDomain = Literal["wearable", "checkups", "meals", "logs", "plans"]
HEALTH_DOMAINS: tuple[HealthDomain, ...] = ("wearable", "checkups", "meals", "logs", "plans")

ExamType = Literal["annual", "recheck", "hospital", "blood_test", "other"]
ExtractionStatus = Literal["verified", "needs_review", "manual", "unreadable"]
CheckupFlag = Literal["normal", "high", "low", "abnormal", "recheck", "unknown"]

MealSlot = Literal["breakfast", "lunch", "dinner", "snack", "other"]
MealEstimationStatus = Literal["estimated", "user_edited", "manual", "unestimated"]
MealConfidence = Literal["high", "medium", "low", "manual"]

LogType = Literal[
    "condition",
    "symptom",
    "weight",
    "blood_pressure",
    "temperature",
    "medication",
    "exercise",
    "alcohol",
    "note",
]
LogSource = Literal["web", "chat", "import"]

PlanKind = Literal[
    "goal",
    "checkup",
    "recheck",
    "clinic_visit",
    "dental",
    "vaccination",
    "medication_refill",
]
PlanStatus = Literal["active", "planned", "completed", "dismissed"]

# Common Japanese & English checkup item alias mapping -> canonical item_key + category.
CHECKUP_ITEM_ALIASES: dict[str, tuple[str, str]] = {
    "身長": ("height", "body"),
    "height": ("height", "body"),
    "体重": ("weight", "body"),
    "weight": ("weight", "body"),
    "bmi": ("bmi", "body"),
    "腹囲": ("waist", "body"),
    "収縮期血圧": ("systolic_bp", "blood_pressure"),
    "最高血圧": ("systolic_bp", "blood_pressure"),
    "systolic_bp": ("systolic_bp", "blood_pressure"),
    "拡張期血圧": ("diastolic_bp", "blood_pressure"),
    "最低血圧": ("diastolic_bp", "blood_pressure"),
    "diastolic_bp": ("diastolic_bp", "blood_pressure"),
    "ldlコレステロール": ("ldl_cholesterol", "lipids"),
    "ldl-c": ("ldl_cholesterol", "lipids"),
    "ldl": ("ldl_cholesterol", "lipids"),
    "hdlコレステロール": ("hdl_cholesterol", "lipids"),
    "hdl-c": ("hdl_cholesterol", "lipids"),
    "hdl": ("hdl_cholesterol", "lipids"),
    "中性脂肪": ("triglycerides", "lipids"),
    "tg": ("triglycerides", "lipids"),
    "総コレステロール": ("total_cholesterol", "lipids"),
    "空腹時血糖": ("fasting_glucose", "glucose"),
    "血糖": ("fasting_glucose", "glucose"),
    "hba1c": ("hba1c", "glucose"),
    "ast": ("ast", "liver"),
    "got": ("ast", "liver"),
    "ast(got)": ("ast", "liver"),
    "alt": ("alt", "liver"),
    "gpt": ("alt", "liver"),
    "alt(gpt)": ("alt", "liver"),
    "γ-gtp": ("gamma_gtp", "liver"),
    "γ-gt": ("gamma_gtp", "liver"),
    "ggt": ("gamma_gtp", "liver"),
    "クレアチニン": ("creatinine", "kidney"),
    "egfr": ("egfr", "kidney"),
    "尿酸": ("uric_acid", "kidney"),
    "ua": ("uric_acid", "kidney"),
    "白血球数": ("wbc", "blood"),
    "wbc": ("wbc", "blood"),
    "赤血球数": ("rbc", "blood"),
    "rbc": ("rbc", "blood"),
    "血色素量": ("hemoglobin", "blood"),
    "ヘモグロビン": ("hemoglobin", "blood"),
    "hb": ("hemoglobin", "blood"),
    "尿蛋白": ("urine_protein", "urine"),
    "尿糖": ("urine_glucose", "urine"),
}

_NON_KEY_RE = re.compile(r"[^a-z0-9_]+")


def normalize_checkup_item_key(raw_name: str, explicit_key: str | None = None) -> tuple[str, str]:
    """Return ``(canonical_item_key, category)`` for a checkup item name."""
    if explicit_key and explicit_key.strip():
        cleaned = _NON_KEY_RE.sub("_", explicit_key.strip().lower()).strip("_")
        if cleaned:
            for key, cat in CHECKUP_ITEM_ALIASES.values():
                if key == cleaned:
                    return key, cat
            return cleaned[:64], "other"
    compact = re.sub(r"[\s　]+", "", str(raw_name or "")).lower()
    if compact in CHECKUP_ITEM_ALIASES:
        return CHECKUP_ITEM_ALIASES[compact]
    for alias, pair in CHECKUP_ITEM_ALIASES.items():
        if alias in compact and len(alias) >= 2:
            return pair
    ascii_key = _NON_KEY_RE.sub("_", compact).strip("_")
    if ascii_key:
        return ascii_key[:64], "other"
    return f"item_{abs(hash(compact)) % 100000:05d}", "other"


class CheckupItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)
    raw_name: str = Field(min_length=1, max_length=120)
    item_key: str | None = Field(default=None, max_length=64)
    category: str | None = Field(default=None, max_length=40)
    raw_value: str = Field(min_length=1, max_length=80)
    value_numeric: float | None = None
    unit: str = Field(default="", max_length=40)
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str = Field(default="", max_length=80)
    printed_flag: CheckupFlag = "unknown"
    confirmed: StrictBool = True
    needs_review: StrictBool = False


class CheckupItemOut(BaseModel):
    id: str
    raw_name: str
    item_key: str
    category: str
    raw_value: str
    value_numeric: float | None = None
    unit: str = ""
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str = ""
    printed_flag: CheckupFlag = "unknown"
    computed_flag: CheckupFlag = "unknown"
    confirmed: bool = True
    needs_review: bool = False


class CheckupCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exam_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    exam_type: ExamType = "annual"
    facility_name: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000)
    items: list[CheckupItemInput] = Field(default_factory=list, max_length=200)
    extraction_status: ExtractionStatus = "manual"
    source_docs_node_id: UUID | None = None


class CheckupUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exam_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    exam_type: ExamType | None = None
    facility_name: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[CheckupItemInput] | None = Field(default=None, max_length=200)
    extraction_status: ExtractionStatus | None = None


class CheckupOut(BaseModel):
    id: UUID
    exam_date: str
    exam_type: ExamType
    facility_name: str = ""
    notes: str = ""
    extraction_status: ExtractionStatus
    extraction_provider: str | None = None
    has_attachment: bool = False
    source_docs_node_id: UUID | None = None
    unread_pages: list[int] = Field(default_factory=list)
    items: list[CheckupItemOut] = Field(default_factory=list)
    abnormal_count: int = 0
    unconfirmed_count: int = 0
    created_at: str
    updated_at: str


class CheckupTrendPoint(BaseModel):
    checkup_id: UUID
    exam_date: str
    raw_value: str
    value_numeric: float | None = None
    unit: str = ""
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str = ""
    flag: CheckupFlag = "unknown"


class CheckupTrendSeries(BaseModel):
    item_key: str
    display_name: str
    category: str
    unit: str
    points: list[CheckupTrendPoint] = Field(default_factory=list)
    consecutive_rise_count: int = 0
    latest_flag: CheckupFlag = "unknown"


class CheckupHistoryResponse(BaseModel):
    checkups: list[CheckupOut] = Field(default_factory=list)
    series: list[CheckupTrendSeries] = Field(default_factory=list)
    excluded_unconfirmed_checkups: int = 0


class NutritionValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calories_kcal: float | None = Field(default=None, ge=0, le=10000)
    protein_g: float | None = Field(default=None, ge=0, le=500)
    fat_g: float | None = Field(default=None, ge=0, le=500)
    carbs_g: float | None = Field(default=None, ge=0, le=1500)
    salt_g: float | None = Field(default=None, ge=0, le=100)
    fiber_g: float | None = Field(default=None, ge=0, le=200)


class MealItemSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    portion: str = Field(default="", max_length=80)
    calories_kcal: float | None = Field(default=None, ge=0, le=10000)
    protein_g: float | None = Field(default=None, ge=0, le=500)
    fat_g: float | None = Field(default=None, ge=0, le=500)
    carbs_g: float | None = Field(default=None, ge=0, le=1500)
    salt_g: float | None = Field(default=None, ge=0, le=100)
    fiber_g: float | None = Field(default=None, ge=0, le=200)


class MealCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eaten_at: str | None = Field(default=None, max_length=40)
    eaten_date_jst: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    meal_slot: MealSlot = "other"
    title: str = Field(min_length=1, max_length=160)
    items: list[MealItemSchema] = Field(default_factory=list, max_length=40)
    nutrition: NutritionValues = Field(default_factory=NutritionValues)
    estimation_status: MealEstimationStatus = "manual"
    confidence: MealConfidence | None = "manual"
    notes: str = Field(default="", max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=128)


class MealUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eaten_at: str | None = Field(default=None, max_length=40)
    eaten_date_jst: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    meal_slot: MealSlot | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    items: list[MealItemSchema] | None = Field(default=None, max_length=40)
    nutrition: NutritionValues | None = None
    portion_scale: float | None = Field(default=None, gt=0.05, le=5.0)
    notes: str | None = Field(default=None, max_length=2000)


class MealOut(BaseModel):
    id: UUID
    eaten_at: str
    eaten_date_jst: str
    meal_slot: MealSlot
    title: str
    items: list[MealItemSchema] = Field(default_factory=list)
    estimated: NutritionValues = Field(default_factory=NutritionValues)
    edited: NutritionValues | None = None
    effective: NutritionValues = Field(default_factory=NutritionValues)
    estimation_status: MealEstimationStatus
    confidence: MealConfidence | None = None
    has_photo: bool = False
    notes: str = ""
    created_at: str
    updated_at: str


class MealListResponse(BaseModel):
    meals: list[MealOut] = Field(default_factory=list)
    recorded_days: int = 0
    unrecorded_days: int = 0
    window_days: int = 0
    note: str = "記録のない日は欠食・0kcal扱いにしていません。"


class HealthLogCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logged_at: str | None = Field(default=None, max_length=40)
    logged_date_jst: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    log_type: LogType = "condition"
    summary: str = Field(min_length=1, max_length=500)
    metrics: dict[str, Any] = Field(default_factory=dict)
    severity: int | None = Field(default=None, ge=1, le=5)
    notes: str = Field(default="", max_length=2000)
    source: LogSource = "web"
    idempotency_key: str | None = Field(default=None, max_length=128)


class HealthLogUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logged_at: str | None = Field(default=None, max_length=40)
    logged_date_jst: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    log_type: LogType | None = None
    summary: str | None = Field(default=None, min_length=1, max_length=500)
    metrics: dict[str, Any] | None = None
    severity: int | None = Field(default=None, ge=1, le=5)
    notes: str | None = Field(default=None, max_length=2000)


class HealthLogOut(BaseModel):
    id: UUID
    logged_at: str
    logged_date_jst: str
    log_type: LogType
    summary: str
    metrics: dict[str, Any] = Field(default_factory=dict)
    severity: int | None = None
    notes: str = ""
    source: LogSource
    created_at: str
    updated_at: str


class HealthLogListResponse(BaseModel):
    logs: list[HealthLogOut] = Field(default_factory=list)


class HealthPlanCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: PlanKind = "goal"
    title: str = Field(min_length=1, max_length=160)
    status: PlanStatus = "active"
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    remind_days_before: int = Field(default=14, ge=0, le=365)
    metric_key: str | None = Field(default=None, max_length=64)
    target_value: float | None = None
    target_min: float | None = None
    target_max: float | None = None
    unit: str = Field(default="", max_length=40)
    cadence: Literal["daily", "weekly", "target", "once"] = "daily"
    related_checkup_id: UUID | None = None
    related_item_key: str | None = Field(default=None, max_length=64)
    notes: str = Field(default="", max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=128)


class HealthPlanUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=160)
    status: PlanStatus | None = None
    due_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    remind_days_before: int | None = Field(default=None, ge=0, le=365)
    metric_key: str | None = Field(default=None, max_length=64)
    target_value: float | None = None
    target_min: float | None = None
    target_max: float | None = None
    unit: str | None = Field(default=None, max_length=40)
    cadence: Literal["daily", "weekly", "target", "once"] | None = None
    notes: str | None = Field(default=None, max_length=2000)


class HealthPlanOut(BaseModel):
    id: UUID
    kind: PlanKind
    title: str
    status: PlanStatus
    due_date: str | None = None
    remind_days_before: int = 14
    metric_key: str | None = None
    target_value: float | None = None
    target_min: float | None = None
    target_max: float | None = None
    unit: str = ""
    cadence: str = "daily"
    related_checkup_id: UUID | None = None
    related_item_key: str | None = None
    linked_task_id: UUID | None = None
    notes: str = ""
    created_at: str
    updated_at: str


class HealthPlanListResponse(BaseModel):
    plans: list[HealthPlanOut] = Field(default_factory=list)


class PlanTaskLinkResponse(BaseModel):
    plan_id: UUID
    task_id: UUID
    created: bool
    title: str
    due_date: str | None = None


class HealthPreferencesOut(BaseModel):
    ai_chat_enabled: bool = True
    allowed_domains: list[HealthDomain] = Field(default_factory=lambda: list(HEALTH_DOMAINS))
    require_privacy_guard: bool = False
    insights_notifications_enabled: bool = False
    updated_at: str | None = None
    privacy_notice: str = (
        "AIチャット参照を許可すると、使用中のチャットモデルへ許可範囲の集計・記録が渡されます。"
        "健康記録を削除しても、過去のチャット会話履歴に書かれた内容は自動では消えません。"
    )


class HealthPreferencesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_chat_enabled: StrictBool | None = None
    allowed_domains: list[HealthDomain] | None = None
    require_privacy_guard: StrictBool | None = None
    insights_notifications_enabled: StrictBool | None = None


class HealthInsightItem(BaseModel):
    kind: Literal["baseline", "checkup_trend", "cross_domain", "care_due", "caution"]
    severity: Literal["info", "attention", "caution"]
    title: str
    detail: str
    disclaimer: str | None = None


class HealthBaselineHighlight(BaseModel):
    metric: str
    label: str
    summary: str
    status: Literal["normal", "attention", "missing"]


class HealthOverviewResponse(BaseModel):
    generated_at: str
    today_jst: str
    today_summary_lines: list[str] = Field(default_factory=list)
    highlights: list[HealthBaselineHighlight] = Field(default_factory=list)
    wearable_status: str = "disconnected"
    wearable_synced_at: str | None = None
    unknown_csv_columns: list[str] = Field(default_factory=list)
    latest_checkup: CheckupOut | None = None
    checkup_abnormal_items: list[CheckupItemOut] = Field(default_factory=list)
    recent_meals: list[MealOut] = Field(default_factory=list)
    meal_recorded_days_30d: int = 0
    recent_logs: list[HealthLogOut] = Field(default_factory=list)
    upcoming_care_plans: list[HealthPlanOut] = Field(default_factory=list)
    active_goals: list[HealthPlanOut] = Field(default_factory=list)
    insights: list[HealthInsightItem] = Field(default_factory=list)
    medical_disclaimer: str = (
        "強い症状や要精密検査の結果がある場合は医療機関へご相談ください。"
    )


class VisitSummaryResponse(BaseModel):
    generated_at: str
    window_days: int
    latest_checkup: CheckupOut | None = None
    abnormal_or_rising_series: list[CheckupTrendSeries] = Field(default_factory=list)
    recent_symptoms_and_notes: list[HealthLogOut] = Field(default_factory=list)
    medications: list[HealthLogOut] = Field(default_factory=list)
    blood_pressure_logs: list[HealthLogOut] = Field(default_factory=list)
    weight_logs: list[HealthLogOut] = Field(default_factory=list)
    upcoming_care_plans: list[HealthPlanOut] = Field(default_factory=list)
    medical_disclaimer: str = (
        "受診時の情報整理用メモです。"
    )


class HealthImageUploadResponse(BaseModel):
    kind: Literal["checkup", "meal"]
    checkup: CheckupOut | None = None
    meal: MealOut | None = None
    provider: str | None = None
    fallback_reason: str | None = None
    unread_pages: list[int] = Field(default_factory=list)
