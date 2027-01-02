"""X の URL や明示の X 検索を、汎用の Web 検索より先に Yahoo リアルタイム検索へ回す(個人版だけ)。"""
from __future__ import annotations

import importlib
from collections.abc import Mapping

from ...services.outbound_privacy_service import OutboundPrivacyGateway
from ...services.search_egress_policy import assert_public_search_egress_approved
from ...tools.basic.x_search import (
    format_yahoo_x_results,
    is_x_url,
    looks_like_x_search_request,
    search_yahoo_realtime_sync,
    yahoo_result_has_results,
)

# ``tools.basic`` は同じ名前の道具を公開しているので、``from ... import web_search`` では
# module でなく道具が返る。module そのものを取り出す。
web_search = importlib.import_module("...tools.basic.web_search", __package__)


def is_x_search_route(query: str) -> bool:
    """Recognize only explicit X URL/search intent for normal chat routing.

    The canonical Yahoo service owns the actual URL parser and intent
    vocabulary.  Keeping this tiny predicate here makes the hard-route easy to
    test and, importantly, avoids treating a bare ``X``/``DirectX`` mention as
    a social-search request.
    """

    value = str(query or "").strip()
    if not value:
        return False
    try:
        return bool(is_x_url(value) or looks_like_x_search_request(value))
    except Exception:
        # An optional Yahoo service must never make ordinary web search
        # unavailable.  Its absence simply disables the special route.
        return False


def try_yahoo_x_search(
    query: str,
    *,
    max_results: int = 8,
    config=None,
    usage_context=None,
    privacy_gateway: OutboundPrivacyGateway | None = None,
    structured: bool = False,
) -> str | dict | None:
    """Return a formatted Yahoo result, or ``None`` to activate fallback."""

    try:
        gateway = privacy_gateway
        if gateway is None and config is not None:
            gateway = (
                web_search._privacy_gateway_for_config(config, usage_context)
                if usage_context is not None
                else web_search._privacy_gateway_for_config(config)
            )
        result = search_yahoo_realtime_sync(
            query,
            max_results=max_results,
            timeout_seconds=45,
            privacy_gateway=gateway,
            config=config,
        )
    except Exception as exc:  # noqa: BLE001 - fallback is intentional
        # Personal compatibility keeps the historical fallback.  Enterprise
        # must not turn a Yahoo outage into an implicit second external
        # provider call (especially an approved Hosted OpenAI route).
        if web_search._enterprise_profile():
            print("[Tool] Yahoo X検索を停止しました（egress_unreachable）")
            return "X検索（Yahooリアルタイム）に到達できませんでした（egress_unreachable）。承認済みネットワーク経路を確認してください。"
        print("[Tool] Yahoo X検索をスキップしました（provider_unreachable）")
        return None
    status = str(
        result.get("status", "")
        if isinstance(result, Mapping)
        else getattr(result, "status", "")
    ).strip().lower()
    if status in {"blocked", "privacy_blocked"}:
        if web_search._enterprise_profile():
            return "X検索（Yahooリアルタイム）はプライバシーポリシーにより停止しました。"
        return None
    if status in {"timeout"}:
        if web_search._enterprise_profile():
            return "X検索（Yahooリアルタイム）が制限時間を超えました（engine_timeout）。ネットワーク設定を確認してください。"
        return None
    if status in {
        "egress_unreachable",
        "network_error",
        "http_error",
        "redirect_rejected",
        "invalid_endpoint",
        "body_too_large",
        "parse_error",
    }:
        if web_search._enterprise_profile():
            return "X検索（Yahooリアルタイム）に到達できませんでした（egress_unreachable）。承認済みネットワーク経路を確認してください。"
        return None
    if not yahoo_result_has_results(result):
        return None
    options = {"structured": True} if structured else {}
    return format_yahoo_x_results(query, result, max_results=max_results, **options)


def preroute(query, active_config, usage_context, options):
    """``("result", 値)`` を返すと汎用の検索は行わない。"""
    # Explicit X URLs and strong X-search wording are a hard route to the
    # canonical Yahoo backend.  Enterprise must pass the shared egress gate
    # before this route constructs a privacy gateway or starts Yahoo HTTP.
    # Personal deployments retain the historical Yahoo-first behaviour.
    if is_x_search_route(query):
        if web_search._enterprise_profile():
            try:
                endpoint = web_search._config_value(
                    active_config,
                    "deep_research.yahoo_realtime_url",
                    web_search._config_value(active_config, "search.yahoo_realtime_url", None),
                )
                assert_public_search_egress_approved(
                    active_config,
                    engine="yahoo_realtime",
                    endpoint=endpoint,
                )
            except web_search.SearchEgressPreconditionError as exc:
                return "result", web_search.search_egress_error_message(exc)
        yahoo_result = try_yahoo_x_search(
            query,
            config=active_config,
            usage_context=usage_context,
            **options,
        )
        if yahoo_result:
            return "result", yahoo_result
    return None
