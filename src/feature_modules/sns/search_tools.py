"""X の検索ツール(個人版だけ)。"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from ...llm import runtime_tool_registry
from ...tools.core import tool
from ...tools.registry import ToolRegistry


def _search_x_enabled(config: Any) -> bool:
    """Return the legacy toggle for the optional Grok X-search tool.

    ``x_search`` is the canonical direct X/Twitter search tool and is
    registered whenever the Search domain is enabled.  Keep this helper
    narrowly scoped to the backwards-compatible ``grok_x_search`` alias so
    the old ``search.x_enabled``/``search.grok_x_enabled`` settings continue
    to control Grok without hiding the canonical tool.
    """

    search_config = runtime_tool_registry._config_get(config, "search", {}) or {}
    if not isinstance(search_config, dict):
        return False
    configured = search_config.get(
        "x_enabled",
        search_config.get("grok_x_enabled", False),
    )
    if isinstance(configured, bool):
        return configured
    # Persisted YAML/DB values are not allowed to use Python truthiness:
    # ``"false"`` must keep the optional external Grok route disabled.
    return str(configured or "").strip().lower() in {"1", "true", "yes", "on"}


def register_x_search(registry: ToolRegistry, *, config: Any, client: Any, options: dict) -> bool:
    from ...tools.basic.x_search import x_search_impl

    @tool
    def x_search(
        query: str,
        max_results: int = 8,
        timeout_seconds: int = 45,
        provider: str = "",
        mode: str = "",
    ) -> str | dict:
        """設定または今回明示された方式でXの投稿を調べます。

        Args:
            query: X上で検索する語句または投稿URL
            max_results: 取得する元投稿の上限（1〜25）
            timeout_seconds: 検索の制限時間（秒）
            provider: 今回明示された方式。grok_build/grok_api/x_api/grok_bot/grok_web/x_cookie/yahoo。省略時は保存設定。
            mode: X APIはrecent/all、Cookieはlatest/top。通常は省略。
        """

        client_config = getattr(client, "config", None)
        active_config = client_config if client_config is not None else config
        return x_search_impl(
            query,
            max_results=max_results,
            timeout_seconds=timeout_seconds,
            config=active_config,
            **({"provider": provider} if provider else {}),
            **({"mode": mode} if mode else {}),
            **options,
        )

    return runtime_tool_registry._register_tool_definition(
        registry,
        x_search,
        owner="search",
        risk="medium",
        supports_parallel=False,
    )


def register_grok_alias(registry: ToolRegistry, *, config: Any, client: Any, options: dict) -> bool:
    registered = False
    current_client_config = getattr(client, "config", None)
    active_config = current_client_config if current_client_config is not None else config
    if _search_x_enabled(active_config):
        from ...tools.basic.grok_x_search import grok_x_search
        from ...tools.basic.x_search import _requested_provider, x_search_impl

        def legacy_grok_search(query: str, **arguments) -> str | dict:
            if _requested_provider() == "grok_api":
                return grok_x_search.function(query=query, **arguments)
            # A model can still call the historical alias, but only the user's
            # selected route controls outbound search in ordinary chat.
            client_config = getattr(client, "config", None)
            return x_search_impl(
                query,
                max_results=arguments.get("max_results", 8),
                timeout_seconds=arguments.get("timeout_seconds", 45),
                config=client_config if client_config is not None else config,
                **options,
            )

        registered = runtime_tool_registry._register_tool_definition(
            registry,
            replace(grok_x_search, function=legacy_grok_search),
            owner="search",
            risk="medium",
            supports_parallel=False,
        )
    return registered
