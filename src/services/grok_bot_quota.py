"""Read the included weekly allowance displayed by the signed-in Grok Bot app."""

from __future__ import annotations

from typing import Any

from .agent_link.codes import AgentLinkFailure, LinkErrorCode
from .agent_link.grok_native import (
    GrokGatewayClient,
    HttpxTransport,
    WindowsDPAPIUnprotector,
    WindowsProfileReader,
)


async def collect_grok_bot_quota() -> dict[str, Any]:
    # Imported here because the provider dispatcher also calls this collector.
    from .provider_usage_adapters import _result, _window

    source = "Grok Bot Usage & Billing"
    try:
        client = GrokGatewayClient(
            WindowsProfileReader(), WindowsDPAPIUnprotector(), HttpxTransport(), timeout_s=8.0,
        )
        try:
            weekly = await client.get_weekly_usage()
        finally:
            await client.close()
    except AgentLinkFailure as exc:
        if exc.code in {
            LinkErrorCode.GROK_PROFILE_UNAVAILABLE, LinkErrorCode.GROK_AUTH_EXPIRED,
            LinkErrorCode.GROK_DPAPI_FAILED, LinkErrorCode.GROK_ACCOUNT_CHANGED,
        }:
            return _result("grok_bot", "auth_required", source, "Grok Bot のログインと選択中のアカウントを確認してください")
        return _result("grok_bot", "error", source, "Grok Bot の週間使用量を取得できませんでした")
    if weekly is None:
        return _result("grok_bot", "unavailable", source, "選択中のアカウントに数値付きの週間枠が表示されていません")
    percent, reset_at = weekly
    window = _window("weekly", "週枠", percent, reset_at, 7 * 24 * 3600)
    return _result("grok_bot", "ok", source, None, [window])
