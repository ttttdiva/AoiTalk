"""Owner/channel-scoped Claude Duet observations. Manual values are display only."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.runtime_paths import HOME_ROOT

_LOG = logging.getLogger(__name__)
PROMO_END = datetime(2027, 1, 9, 7, 59, tzinfo=timezone.utc)
FRESH_FOR = timedelta(minutes=5)
# Measured again well before that: the next poll (1 minute) and the read itself (40 seconds) still fit in.
REFRESH_AFTER = timedelta(minutes=3)
_SOURCES = {"owner_web": "利用者が確認したClaude Web使用量",
            "browser_ui": "Claude Web 使用量（登録済みEdge）"}
DailyLimitState = Literal["limited", "not_limited", "unknown"]
_WINDOW_SPECS = {
    "duet_weekly": ("Duet 週次特典", 604800),
    "duet_daily": ("Duet 24時間上限", 86400),
}
_NOTE = "Duet 特典のみ。通常プランや追加課金への切替は使わない。"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DuetCreditMeter(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    used: float = Field(ge=0, le=1000000, strict=True)
    limit: float = Field(gt=0, le=1000000, strict=True)
    resets_at: datetime | None = None

    @model_validator(mode="after")
    def timezone_required(self):
        if self.resets_at is not None and self.resets_at.tzinfo is None:
            raise ValueError("リセット日時にはタイムゾーンが必要です。")
        return self


class DuetWebCreditObservation(BaseModel):
    """Owner-confirmed values from the official Web usage page, display only."""
    model_config = ConfigDict(extra="forbid")
    weekly: DuetCreditMeter
    daily_limit_state: DailyLimitState
    daily: DuetCreditMeter | None = None
    same_account_confirmed: Literal[True]

    @model_validator(mode="after")
    def daily_consistent(self):
        if (self.daily_limit_state == "limited") != (self.daily is not None):
            raise ValueError("24時間上限の有無と入力内容が一致しません。")
        return self


def _path(owner_id: str, channel_url: str) -> Path:
    identity = hashlib.sha256(json.dumps([owner_id, channel_url], ensure_ascii=False).encode("utf-8")).hexdigest()
    data = Path(os.getenv("AOITALK_DATA_DIR") or HOME_ROOT / "data")
    return data / "provider_usage" / "claude_duet" / (identity + ".json")


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing quota timestamp")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("quota timestamp has no timezone")
    return dt.astimezone(timezone.utc)


def _amount(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid quota amount")
    amount = float(value)
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("invalid quota amount")
    return amount


def _windows(values: Any, stamp: datetime, daily_state: DailyLimitState) -> list[dict[str, Any]]:
    # Missing the daily meter is NOT proof that the daily limit was lifted.
    if daily_state not in {"limited", "not_limited", "unknown"}:
        raise ValueError("invalid daily limit state")
    expected = ("duet_weekly", "duet_daily") if daily_state == "limited" else ("duet_weekly",)
    if not isinstance(values, list) or len(values) != len(expected):
        raise ValueError("incomplete Duet quota observation")
    found = {}
    for value in values:
        if not isinstance(value, dict):
            raise ValueError("invalid Duet quota window")
        key = value.get("key")
        if key not in expected or key in found or value.get("unit") != "usd":
            raise ValueError("invalid Duet quota window")
        label, duration = _WINDOW_SPECS[key]
        used, limit = _amount(value.get("used")), _amount(value.get("limit"))
        if limit <= 0:
            raise ValueError("invalid Duet limit")
        reset = None
        if value.get("resets_at") is not None:
            candidate = _timestamp(value["resets_at"])
            if stamp < candidate <= stamp + timedelta(seconds=duration):
                reset = candidate.isoformat()
        found[key] = {
            "key": key, "label": label, "used": used, "limit": limit,
            "remaining": max(0.0, limit - used),
            "used_percent": min(100.0, 100.0 * used / limit),
            "unit": "usd", "resets_at": reset,
            "window_duration_seconds": duration, "note": _NOTE,
        }
    return [found[key] for key in expected]


def _load(path: Path, now: datetime) -> tuple[datetime, list[dict[str, Any]], str, DailyLimitState, str]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != 2:
        raise ValueError("invalid Duet observation version")
    stamp = _timestamp(value.get("observed_at"))
    if stamp > now or stamp >= PROMO_END:
        raise ValueError("invalid Duet observation time")
    source, daily_state = value.get("source"), value.get("daily_limit_state")
    if source not in _SOURCES:
        raise ValueError("invalid Duet observation source")
    credits = value.get("credits", "unknown")
    if credits not in ("off", "on", "unknown", "plan"):
        raise ValueError("invalid Duet usage credits state")
    return stamp, _windows(value.get("windows"), stamp, daily_state), source, daily_state, credits


def record_browser_observation(owner_id: str, channel_url: str, windows: list[dict[str, Any]],
                               *, observed_at: datetime | None = None, credits: str = "unknown",
                               no_daily_limit: bool = False) -> bool:
    """Record scoped browser evidence; a missing daily meter remains unknown."""
    daily_state = "limited" if any(w.get("key") == "duet_daily" for w in windows) else "unknown"
    if no_daily_limit and daily_state == "unknown":
        daily_state = "not_limited"
    return _record(owner_id, channel_url, windows, "browser_ui", daily_state, observed_at=observed_at,
                   credits=credits)


def record_web_observation(owner_id: str, channel_url: str, observation: DuetWebCreditObservation) -> bool:
    stamp = _now()
    windows = []
    for key, meter in (("duet_weekly", observation.weekly), ("duet_daily", observation.daily)):
        if meter is None:
            continue
        if meter.resets_at is not None and not stamp < meter.resets_at <= stamp + timedelta(seconds=_WINDOW_SPECS[key][1]):
            return False
        windows.append({"key": key, "unit": "usd", **meter.model_dump(mode="json")})
    return _record(owner_id, channel_url, windows, "owner_web", observation.daily_limit_state, observed_at=stamp)


def _record(owner_id: str, channel_url: str, windows: list[dict[str, Any]], source: str,
            daily_state: DailyLimitState, *, observed_at: datetime | None = None, credits: str = "unknown") -> bool:
    if not owner_id or not channel_url:
        return False
    path = _path(owner_id, channel_url)
    temp: Path | None = None
    try:
        now = _now()
        stamp = observed_at or now
        if stamp.tzinfo is None or stamp > now or stamp >= PROMO_END:
            return False
        stamp = stamp.astimezone(timezone.utc)
        normalized = _windows(windows, stamp, daily_state)
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path) + ".lock", timeout=0.5):
            try:
                previous, _, previous_source, _, _ = _load(path, now)
                if previous > stamp or (previous == stamp and previous_source == "browser_ui" and source == "owner_web"):
                    return False
            except (OSError, ValueError, TypeError, OverflowError):
                pass
            payload = {"version": 2, "observed_at": stamp.isoformat(), "windows": normalized,
                       "source": source, "daily_limit_state": daily_state, "credits": credits}
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                    prefix=path.stem + ".", suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            temp = None
        return True
    except (OSError, ValueError, TypeError, OverflowError, Timeout) as error:
        _LOG.warning("Claude Duet observation persistence failed: %s", type(error).__name__)
        return False
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def read_observation(owner_id: str, channel_url: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Read the last verified observation; never start, activate or navigate an app."""
    now = now or _now()
    result = {
        "id": "claude_duet", "label": "Claude Duet", "status": "not_configured",
        "source": None, "observed_at": None, "detail_message": None, "windows": [],
    }
    if not owner_id or not channel_url:
        return result
    if now >= PROMO_END:
        result.update(status="unavailable", detail_message="Duet 特典期限終了。")
        return result
    try:
        stamp, windows, source, daily_state, credits = _load(_path(owner_id, channel_url), now)
    except (OSError, ValueError, TypeError, OverflowError):
        result.update(status="unavailable", detail_message="登録済みEdgeの利用枠を確認できません。")
        return result
    fresh = source == "browser_ui" and daily_state == "limited" and now - stamp < FRESH_FOR and all(
        window["resets_at"] is not None and _timestamp(window["resets_at"]) > now
        for window in windows
    )
    if source == "owner_web":
        detail = "本人がWeb画面で確認した値（現在残高・実行許可とは別）。"
        if daily_state == "not_limited":
            detail += " 24時間上限なしと本人が確認。"
        elif daily_state == "unknown":
            detail += " 24時間上限の適用有無は未確認。"
    else:
        detail = "登録済みEdgeの公式画面で確認した値。送信直前には別途確認します。"
        if daily_state == "not_limited":
            detail += " 24時間上限なし。自動送信は停止中です。"
        elif daily_state == "unknown":
            detail += " 24時間上限の適用有無は未確認。"
        elif not fresh:
            detail += " 現在残高は未確認。"
        if any(w["remaining"] <= 0 for w in windows):
            detail += " 観測時点で特典枠を使い切っています。"
        if credits == "plan":
            detail += " 通常プラン枠の利用が表示されているため送信を停止しています。"
            fresh = False
        elif credits != "off":
            detail += " 使用クレジットが有効です。" if credits == "on" else " 使用クレジットの設定は未確認です。"
            fresh = False
    result.update(
        status="ok" if fresh else "stale", source=_SOURCES[source],
        observed_at=stamp.isoformat(), windows=windows, detail_message=detail,
    )
    return result
