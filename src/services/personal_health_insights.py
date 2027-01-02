"""Proactive personal health insights, baseline diff, and pre-visit summary.

All insights are strictly non-diagnostic: they compare recent records against
the owner's own 4-week baseline, highlight confirmed multi-year checkup trends,
surface conservative day-count observations across domains, and prompt medical
consultation when severe symptoms or recheck flags appear.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from .personal_health_schemas import (
    HealthBaselineHighlight,
    HealthInsightItem,
    HealthOverviewResponse,
    VisitSummaryResponse,
)
from .personal_health_service import JST, PersonalHealthService

_METRIC_LABELS = {
    "sleep": ("睡眠", "分"),
    "steps": ("歩数", "歩"),
    "heart_rate": ("心拍数", "bpm"),
    "spo2": ("SpO2", "%"),
}

_NON_DIAGNOSTIC_PROMPT = (
    "強い症状が続く場合や「要再検査」「要精密検査」の結果がある場合は、自己判断せず医療機関へご相談ください。"
)


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _compute_wearable_baselines(
    wearable_summary: dict[str, Any] | None,
    *,
    today_jst: date,
) -> tuple[list[HealthBaselineHighlight], list[str], dict[str, set[str]]]:
    highlights: list[HealthBaselineHighlight] = []
    lines: list[str] = []
    short_sleep_dates: set[str] = set()

    if not wearable_summary or wearable_summary.get("status") in {"disconnected", "disabled", "empty", "unknown_csv"}:
        status = (wearable_summary or {}).get("status", "disconnected")
        if status == "disconnected":
            lines.append("スマートウォッチ連携は未接続です。Google Drive 連携を設定すると睡眠・歩数・心拍・SpO2の推移が自動で反映されます。")
        elif status == "disabled":
            lines.append("スマートウォッチ同期は停止中です。設定から同期フォルダを有効にしてください。")
        elif status == "unknown_csv":
            lines.append("同期フォルダ内のCSV形式が未対応のため集計できませんでした。未対応列名を確認してください。")
        return highlights, lines, {"short_sleep": short_sleep_dates}

    rows = wearable_summary.get("rows") or []
    recent_cutoff = (today_jst - timedelta(days=6)).isoformat()
    baseline_start = (today_jst - timedelta(days=34)).isoformat()

    for metric in ("sleep", "steps", "heart_rate", "spo2"):
        label, unit = _METRIC_LABELS[metric]
        m_rows = [r for r in rows if r.get("metric") == metric and not r.get("partial")]
        recent_vals: list[float] = []
        base_vals: list[float] = []
        for r in m_rows:
            day_str = str(r.get("start") or "")
            raw_v = r.get("total") if metric in {"sleep", "steps"} else r.get("mean")
            v = _to_float(raw_v)
            if v is None:
                continue
            if metric == "sleep" and v < 360:
                short_sleep_dates.add(day_str)
            if day_str >= recent_cutoff:
                recent_vals.append(v)
            elif baseline_start <= day_str < recent_cutoff:
                base_vals.append(v)

        if not recent_vals:
            highlights.append(
                HealthBaselineHighlight(
                    metric=metric,
                    label=label,
                    summary="直近7日の確定データなし",
                    status="missing",
                )
            )
            continue

        recent_avg = sum(recent_vals) / len(recent_vals)
        if base_vals:
            base_avg = sum(base_vals) / len(base_vals)
            diff = recent_avg - base_avg
            if metric == "sleep":
                rec_h, rec_m = divmod(int(round(recent_avg)), 60)
                diff_m = int(round(diff))
                sign = "+" if diff_m >= 0 else ""
                status = "attention" if diff_m <= -45 else "normal"
                summary = f"直近7日平均 {rec_h}時間{rec_m:02d}分（4週基準比 {sign}{diff_m}分）"
                if diff_m <= -45:
                    lines.append(f"睡眠が普段の4週平均より {abs(diff_m)}分 短い傾向です（直近7日平均 {rec_h}時間{rec_m:02d}分）。")
            elif metric == "steps":
                diff_i = int(round(diff))
                sign = "+" if diff_i >= 0 else ""
                status = "attention" if base_avg > 0 and (diff / base_avg) <= -0.25 else "normal"
                summary = f"直近7日平均 {int(round(recent_avg)):,}歩（4週基準比 {sign}{diff_i:,}歩）"
                if status == "attention":
                    lines.append(f"歩数が普段より少なめです（直近7日平均 {int(round(recent_avg)):,}歩 / 基準比 {diff_i:,}歩）。")
            else:
                sign = "+" if diff >= 0 else ""
                status = "attention" if (metric == "heart_rate" and diff >= 6) or (metric == "spo2" and diff <= -1.0) else "normal"
                summary = f"直近7日平均 {recent_avg:.1f}{unit}（4週基準比 {sign}{diff:.1f}{unit}）"
                if status == "attention":
                    lines.append(f"{label}が普段の4週平均から変化しています（{summary}）。")
            highlights.append(HealthBaselineHighlight(metric=metric, label=label, summary=summary, status=status))
        else:
            if metric == "sleep":
                rec_h, rec_m = divmod(int(round(recent_avg)), 60)
                summary = f"直近7日平均 {rec_h}時間{rec_m:02d}分（基準蓄積中）"
            elif metric == "steps":
                summary = f"直近7日平均 {int(round(recent_avg)):,}歩（基準蓄積中）"
            else:
                summary = f"直近7日平均 {recent_avg:.1f}{unit}（基準蓄積中）"
            highlights.append(HealthBaselineHighlight(metric=metric, label=label, summary=summary, status="normal"))

    return highlights, lines, {"short_sleep": short_sleep_dates}


async def build_health_overview(
    owner: UUID,
    service: PersonalHealthService,
    health_drive_service: Any | None = None,
    *,
    now: datetime | None = None,
    allowed_domains: set[str] | list[str] | tuple[str, ...] | None = None,
) -> HealthOverviewResponse:
    now_jst = (now.astimezone(JST) if now and now.tzinfo else datetime.now(JST))
    today = now_jst.date()
    allowed = (
        set(allowed_domains)
        if allowed_domains is not None
        else {"wearable", "checkups", "meals", "logs", "plans"}
    )

    # 1. Wearable 35-day daily summary (7d recent + 28d baseline)
    wearable_summary: dict[str, Any] | None = None
    if "wearable" in allowed:
        if health_drive_service is not None:
            try:
                wearable_summary = await health_drive_service.summary(
                    owner,
                    period="day",
                    start=(today - timedelta(days=34)).isoformat(),
                    end=today.isoformat(),
                )
            except Exception:
                wearable_summary = {"status": "partial", "rows": [], "unknown_columns": []}
        highlights, today_lines, wearable_flags = _compute_wearable_baselines(wearable_summary, today_jst=today)
        wearable_status = str((wearable_summary or {}).get("status") or "disconnected")
        wearable_synced_at = (wearable_summary or {}).get("synced_at")
        unknown_csv_columns = list((wearable_summary or {}).get("unknown_columns") or [])
    else:
        highlights = []
        today_lines = []
        wearable_flags = {"short_sleep": set()}
        wearable_status = "restricted"
        wearable_synced_at = None
        unknown_csv_columns = []

    # 2. Checkups, meals, logs, plans (query only allowed domains)
    if "checkups" in allowed:
        history = await service.checkup_history(owner)
        latest_checkup = history.checkups[0] if history.checkups else None
        abnormal_items = (
            [
                item
                for item in latest_checkup.items
                if item.confirmed and item.computed_flag in {"high", "low", "abnormal", "recheck"}
            ]
            if latest_checkup
            else []
        )
    else:
        history = None
        latest_checkup = None
        abnormal_items = []

    if "meals" in allowed:
        meals_resp = await service.list_meals(
            owner,
            start=(today - timedelta(days=29)).isoformat(),
            end=today.isoformat(),
            limit=20,
        )
        recent_meals = meals_resp.meals[:5]
        meal_recorded_days_30d = meals_resp.recorded_days
    else:
        recent_meals = []
        meal_recorded_days_30d = 0

    if "logs" in allowed:
        logs_resp = await service.list_logs(
            owner,
            start=(today - timedelta(days=29)).isoformat(),
            end=today.isoformat(),
            limit=30,
        )
        all_logs = logs_resp.logs
    else:
        all_logs = []

    if "plans" in allowed:
        plans_resp = await service.list_plans(owner)
        active_goals = [p for p in plans_resp.plans if p.kind == "goal" and p.status == "active"]
        upcoming_care = [
            p
            for p in plans_resp.plans
            if p.kind != "goal" and p.status in {"active", "planned"}
        ]
    else:
        active_goals = []
        upcoming_care = []

    insights: list[HealthInsightItem] = []

    # Checkup multi-year rising trend & recheck caution
    needs_doctor_caution = any(item.computed_flag == "recheck" for item in abnormal_items)
    if history is not None:
        for series in history.series:
            if series.consecutive_rise_count >= 2:
                latest_pt = series.points[-1]
                insights.append(
                    HealthInsightItem(
                        kind="checkup_trend",
                        severity="attention",
                        title=f"{series.display_name}が連続して上昇しています",
                        detail=(
                            f"{len(series.points)}回の健診記録のうち直近{series.consecutive_rise_count + 1}回連続で上昇"
                            f"（最新: {latest_pt.raw_value}{(' ' + latest_pt.unit) if latest_pt.unit else ''} / {latest_pt.exam_date}）。"
                        ),
                    )
                )

    if abnormal_items and latest_checkup is not None:
        names = "・".join(i.raw_name for i in abnormal_items[:4])
        suffix = f" ほか{len(abnormal_items) - 4}件" if len(abnormal_items) > 4 else ""
        today_lines.append(f"最新の健診（{latest_checkup.exam_date}）で基準外・要確認の項目が{len(abnormal_items)}件あります（{names}{suffix}）。")

    # Severe symptom check -> non-diagnostic doctor consultation prompt
    severe_logs = [log for log in all_logs if (log.severity or 0) >= 4]
    if severe_logs or needs_doctor_caution:
        insights.append(
            HealthInsightItem(
                kind="caution",
                severity="caution",
                title="医療機関への相談をおすすめする記録があります",
                detail=_NON_DIAGNOSTIC_PROMPT,
            )
        )

    # Conservative cross-domain observation (with exact day count)
    if "wearable" in allowed and "logs" in allowed:
        symptom_dates = {
            log.logged_date_jst
            for log in all_logs
            if log.log_type in {"condition", "symptom"}
        }
        overlap_dates = sorted(wearable_flags["short_sleep"] & symptom_dates)
        if len(overlap_dates) >= 2:
            insights.append(
                HealthInsightItem(
                    kind="cross_domain",
                    severity="info",
                    title="睡眠が短い日と体調メモの重なり",
                    detail=(
                        f"直近30日で、睡眠6時間未満の日と体調・症状メモが重なった日が {len(overlap_dates)}日 あります"
                        f"（例: {', '.join(overlap_dates[-3:])}）。相関の参考としてご覧ください。"
                    ),
                )
            )

    # Care schedule reminders
    for plan in upcoming_care:
        if not plan.due_date:
            continue
        due = date.fromisoformat(plan.due_date)
        days_left = (due - today).days
        if days_left <= plan.remind_days_before:
            when_text = f"期限を{abs(days_left)}日過ぎています" if days_left < 0 else (
                "今日が予定日です" if days_left == 0 else f"あと{days_left}日（{plan.due_date}）"
            )
            insights.append(
                HealthInsightItem(
                    kind="care_due",
                    severity="attention" if days_left <= 7 else "info",
                    title=f"受診・健診の予定: {plan.title}",
                    detail=f"{when_text}。必要なら1クリックでAoiTalkタスクに登録できます。",
                )
            )

    if not today_lines:
        today_lines.append("直近の健康記録に大きな逸脱は見当たりません。気になる体調や食事があれば気軽に記録できます。")

    return HealthOverviewResponse(
        generated_at=now_jst.astimezone(timezone.utc).isoformat(),
        today_jst=today.isoformat(),
        today_summary_lines=today_lines,
        highlights=highlights,
        wearable_status=wearable_status,
        wearable_synced_at=wearable_synced_at,
        unknown_csv_columns=unknown_csv_columns,
        latest_checkup=latest_checkup,
        checkup_abnormal_items=abnormal_items,
        recent_meals=recent_meals,
        meal_recorded_days_30d=meal_recorded_days_30d,
        recent_logs=all_logs[:8],
        upcoming_care_plans=upcoming_care[:6],
        active_goals=active_goals[:6],
        insights=insights,
    )


async def build_visit_summary(
    owner: UUID,
    service: PersonalHealthService,
    *,
    days: int = 90,
    now: datetime | None = None,
) -> VisitSummaryResponse:
    now_jst = (now.astimezone(JST) if now and now.tzinfo else datetime.now(JST))
    today = now_jst.date()
    start_str = (today - timedelta(days=max(7, min(days, 365)) - 1)).isoformat()

    history = await service.checkup_history(owner)
    latest_checkup = history.checkups[0] if history.checkups else None
    flagged_series = [
        s
        for s in history.series
        if s.consecutive_rise_count >= 2 or s.latest_flag in {"high", "low", "abnormal", "recheck"}
    ]
    logs_resp = await service.list_logs(owner, start=start_str, end=today.isoformat(), limit=200)
    plans_resp = await service.list_plans(owner)

    return VisitSummaryResponse(
        generated_at=now_jst.astimezone(timezone.utc).isoformat(),
        window_days=days,
        latest_checkup=latest_checkup,
        abnormal_or_rising_series=flagged_series,
        recent_symptoms_and_notes=[
            log for log in logs_resp.logs if log.log_type in {"symptom", "condition", "note"}
        ][:20],
        medications=[log for log in logs_resp.logs if log.log_type == "medication"][:20],
        blood_pressure_logs=[log for log in logs_resp.logs if log.log_type == "blood_pressure"][:20],
        weight_logs=[log for log in logs_resp.logs if log.log_type == "weight"][:20],
        upcoming_care_plans=[p for p in plans_resp.plans if p.kind != "goal" and p.status in {"active", "planned"}][:10],
    )
