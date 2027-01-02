"""Surface HiAPI campaign admission counters from AoiTalk's reservation ledger."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .hiapi_campaign import campaign_status, utcnow
from .hiapi_campaign_ledger import _day


async def fetch_hiapi_quota(config: Any) -> dict[str, Any]:
    now = utcnow()
    campaign = await campaign_status(config)
    reason = campaign["reason"]
    messages = {
        "disabled": "キャンペーン利用は無効です",
        "outside_period": "キャンペーン期間外です",
        "key_unconfigured": "HiAPI の API キーが未設定です",
        "header_unconfigured": "キャンペーン用ヘッダーが未設定です",
        "invalid_limits": "キャンペーンの上限設定を確認してください",
        "accounting_unavailable": "AoiTalk の使用量台帳を取得できませんでした",
        "quota_exhausted": "AoiTalk で設定したキャンペーン上限に到達しました",
    }
    ends_at = datetime.fromisoformat(campaign["ends_at"]) if campaign["ends_at"] else None
    next_day = _day(now)[1]
    daily_reset = next_day.isoformat() if ends_at and next_day < ends_at else None
    windows = []
    for key, label in (("daily", "日次枠"), ("total", "キャンペーン全期間")):
        used, limit = campaign[f"{key}_used"], campaign[f"{key}_limit"]
        if type(used) is not int or used < 0 or type(limit) is not int or limit <= 0:
            continue
        window = {
            "key": key, "label": label, "unit": "tokens", "used": used, "limit": limit,
            "remaining": max(0, limit - used), "used_percent": min(100, 100 * used / limit),
            "resets_at": daily_reset if key == "daily" and campaign["in_period"] else None,
            "window_duration_seconds": 86400 if key == "daily" else None,
            "note": None,
        }
        if ends_at and (key == "total" or daily_reset is None):
            window["note"] = f"キャンペーン終了 {ends_at.isoformat()}"
        windows.append(window)
    status = "ok" if windows and reason in ("", "quota_exhausted") else "unavailable"
    if reason in ("disabled", "key_unconfigured", "header_unconfigured"):
        status = "not_configured"
    return {
        "id": "hiapi", "label": "HiAPI キャンペーン", "status": status,
        "source": "AoiTalk 利用台帳（予約・未確定分を含む）", "observed_at": now.isoformat(),
        "detail_message": messages.get(reason), "windows": windows,
    }
