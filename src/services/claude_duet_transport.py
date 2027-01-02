"""Owner binding and readiness for Claude Duet's dedicated Edge channel."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import re

from src.runtime_paths import HOME_ROOT
from src.jobs.team_composition import setting
from src.jobs.types import FailureClass
from src.services.remote_agent_channel import RemoteAgentError

_CHANNEL = re.compile(r"https://claude\.ai/(?:messages|duet)/(chan_[A-Za-z0-9]+)")
_REF = re.compile(r"(?m)^AoiTalk task reference: ([a-f0-9]{32})$")
_CACHE = HOME_ROOT / "cache" / "claude_duet"
_JST = timezone(timedelta(hours=9))


CHANNEL_SETTING = "claude_duet.channel_url"


def normalize_channel_url(value: object) -> str:
    match = _CHANNEL.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= 256 else None
    return f"https://claude.ai/duet/{match[1]}" if match else ""


def target(config) -> str:
    return normalize_channel_url(setting(config, CHANNEL_SETTING, "") or os.getenv("AOITALK_DUET_CHANNEL_URL", ""))


def owner(config) -> str:
    return str(setting(config, "claude_duet.owner_user_id", "") or os.getenv("AOITALK_DUET_OWNER_USER_ID", "")).strip()


def owner_allowed(config, identity) -> bool:
    return bool(owner(config) and owner(config) == str(identity or "").strip())


def ready(config) -> bool:
    from src.services.claude_duet_browser_transport import allowance_ready
    return transport_ready(config) and allowance_ready(config, owner(config), target(config))


def transport_ready(config) -> bool:
    """Receiving an existing turn does not require an unused promotion."""
    from src.jobs.executors.remote_worker_gateway import public_origin
    from src.services.claude_duet_browser_transport import available
    return bool(target(config) and owner(config) and public_origin("claude_duet") and available(config))


def _error(message, kind=FailureClass.UNAVAILABLE):
    return RemoteAgentError(kind, message)


def _turn_prompt(prompt, marker):
    # Never include either complete result marker in the outgoing user text.
    return (prompt + "\n\nこの専用チャンネルに直接、今回の依頼の最終結果を返信してください。"
            "依頼の完了前に最終回答を出さないでください。回答本文の前後を次の独立した行で囲んでください。"
            "\n開始行：DUET_BEGIN_ と " + marker + " を空白なしで連結。"
            "\n終了行：DUET_END_ と同じ識別子を空白なしで連結。"
            "\n本文に必要なJSONがある場合、JSONそのものを保持してください。")


def _reset(text, now, duration=604800):
    # A clock without a weekday/date is sufficient only for the next 24h
    # window. Do not invent a weekly reset date from the current UI clock.
    match = re.search(r"(\d{1,2}):(\d{2})\s*\(([月火水木金土日])(?:曜日)?\)", text)
    local = now.astimezone(_JST)
    dated = re.search(r"(?<![\d年])(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})\s*にリセット", text)
    if dated:
        month, day, hour, minute = map(int, dated.groups())
        try:
            year = local.year + int(local.month == 12 and month == 1)
            at = datetime(year, month, day, hour, minute, tzinfo=_JST)
        except ValueError:
            return None
        if at <= local:
            return None
    elif match:
        try:
            at = local.replace(hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0)
        except ValueError:
            return None
        day = "月火水木金土日".index(match[3])
        at += timedelta(days=(day - at.weekday()) % 7)
        if at <= local:
            at += timedelta(days=7)
    elif duration == 86400:
        match = re.search(r"(\d{1,2}):(\d{2})\s*にリセット", text)
        if not match:
            return None
        try:
            at = local.replace(hour=int(match[1]), minute=int(match[2]), second=0, microsecond=0)
        except ValueError:
            return None
        if at <= local:
            at += timedelta(days=1)
    else:
        return None
    if at - local > timedelta(seconds=duration):
        return None
    return at.astimezone(timezone.utc).isoformat()


async def fetch_usage(config):
    from src.services.claude_duet_browser_transport import fetch_browser_usage
    return await fetch_browser_usage(config, owner(config), target(config))
