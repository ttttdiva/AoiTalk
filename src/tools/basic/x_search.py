"""Normal-chat X search routing and result presentation."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ...services.outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway, PrivacyError
from ...services.search_egress_policy import check_search_egress
from ...services.turn_context import get_turn_context
from ...services.x_search_types import XSearchPost, XSearchResult, x_post_sources
from ...services.yahoo_realtime_search_service import x_status_id
from ..core import tool

DEFAULT_X_SEARCH_PROVIDER = "grok_build"
X_SEARCH_LABELS = {
    "grok_build": "Grok Build",
    "grok_api": "Grok API",
    "x_api": "X API",
    "grok_bot": "Grok Bot",
    "grok_web": "Grok Web",
    "x_cookie": "X Cookie",
    "yahoo": "Yahoo!リアルタイム検索",
}
_X_PROVIDER_NAMES = {
    "grok build": "grok_build",
    "grok api": "grok_api",
    "x api": "x_api",
    "grok bot": "grok_bot",
    "無料grok web": "grok_web",
    "grok web": "grok_web",
    "x cookie": "x_cookie",
    "cookie": "x_cookie",
    "cookie方式": "x_cookie",
    "yahoo!リアルタイム検索": "yahoo",
    "yahooリアルタイム検索": "yahoo",
    "yahoo": "yahoo",
}
_X_PROVIDER_PATTERN = "|".join(re.escape(name) for name in _X_PROVIDER_NAMES)
_X_PROVIDER_REQUEST = re.compile(
    rf"(?<![a-z0-9_])(?P<ja>{_X_PROVIDER_PATTERN})\s*(?:で|を使って|を使用して|経由)"
    rf"|\b(?:using|via|with)\s+(?P<en>{_X_PROVIDER_PATTERN})(?![a-z0-9_])",
)
X_SEARCH_INSTRUCTIONS = (
    "X/Twitterの情報は `x_search` を使ってください。通常は保存された方式を使います。"
    "今回のユーザー依頼で方式が明示された場合だけ provider にその方式を指定してください"
    "（例「今回はCookieで」は x_cookie）。失敗や出典不足の場合も方式を切り替えず、"
    "使った方式と元投稿URLを回答に示し、取得した投稿本文と生成要約を区別してください。"
)
_PROVIDER_DESTINATIONS = {
    "grok_build": ("https://grok.com", "grok_build_cli"),
    "grok_bot": ("https://grok.com/bot", "grok_bot_chat"),
    "grok_web": ("https://grok.com", "dedicated_browser"),
    "x_cookie": ("https://x.com", "twscrape"),
}
_RESULT_MESSAGES = {
    "no_results": "該当するX投稿が見つかりませんでした。",
    "uncited": "元投稿URLを確認できませんでした。",
    "auth_required": "検索方式に必要なログインまたは認証設定を確認してください。",
    "authorization_required": "この方式の外部サービスによる利用許可と有効化が必要です。",
    "verification_required": "専用EdgeでGrokの認証を完了してください。",
    "rate_limited": "検索の利用上限に達しました。",
    "timeout": "検索が制限時間を超えました。",
    "unavailable": "検索を実行できませんでした。",
    "privacy_blocked": "外部送信とプライバシーポリシーの設定により検索を停止しました。",
    "invalid_query": "検索クエリを指定してください。",
    "invalid_provider": "指定されたX検索方式を確認してください。",
    "invalid_mode": "指定されたX検索範囲を確認してください。",
}


def _service_function(name: str):
    """Resolve a Yahoo service symbol lazily.

    Keeping this import lazy makes the basic-tool package importable while the
    optional service is being installed and also gives tests a narrow patch
    seam.  The service itself remains the sole owner of Yahoo HTML/API
    parsing.
    """

    from ...services import yahoo_realtime_search_service as service

    return getattr(service, name)


def is_x_url(value: str) -> bool:
    """Return whether *value* is a direct X/Twitter status URL."""

    return bool(_service_function("is_x_url")(value))


def looks_like_x_search_request(value: str) -> bool:
    """Return whether prose contains an unambiguous X-search intent."""

    return bool(_service_function("looks_like_x_search_request")(value))


async def search_yahoo_realtime(
    client: Any,
    query: str,
    *,
    limit: int = 8,
    privacy_gateway: Any = None,
    config: Any = None,
):
    """Delegate to the canonical Yahoo realtime service.

    ``client`` is retained as the first argument to match the shared service
    contract.  Passing ``None`` asks the service to create its own short-lived
    HTTP client.
    """

    implementation = _service_function("search_yahoo_realtime")
    kwargs = {"limit": limit}
    if privacy_gateway is not None:
        kwargs["privacy_gateway"] = privacy_gateway
    if config is not None:
        kwargs["config"] = config
    return await implementation(client, query, **kwargs)


def _run_async(coro_factory, timeout: int = 45):
    """Run an async search for synchronous tool callers."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    # Preserve request-local privacy/turn ContextVars when a synchronous
    # caller invokes the bridge from an already-running event loop.  Avoid a
    # context-manager shutdown: after a timeout, ``__exit__`` would wait for a
    # Yahoo coroutine that ignored cancellation and defeat this bridge's
    # fail-fast contract.
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    context = contextvars.copy_context()
    future = executor.submit(lambda: context.run(asyncio.run, coro_factory()))
    try:
        return future.result(timeout=timeout)
    finally:
        if not future.done():
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)


def _value(item: Any, name: str, default: Any = "") -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def yahoo_posts(result: Any) -> list[Any]:
    """Extract canonical Yahoo posts without depending on a concrete class."""

    if result is None:
        return []
    posts = _value(result, "posts", None)
    if posts is None and isinstance(result, (list, tuple)):
        posts = result
    if not isinstance(posts, (list, tuple)):
        return []
    return [post for post in posts if post is not None]


def yahoo_result_has_results(result: Any) -> bool:
    """Use the service's explicit success flag, falling back to post count."""

    posts = yahoo_posts(result)
    flag = _value(result, "has_results", None)
    # A positive flag is meaningful only when actual posts accompany it;
    # callers must be able to fall back after a malformed/empty envelope.
    return bool(posts) and (flag is None or bool(flag))


def format_yahoo_x_results(
    query: str,
    result: Any,
    *,
    heading: str = "Yahoo!リアルタイム検索",
    max_results: int | None = None,
    structured: bool = False,
) -> str | dict:
    """Format canonical Yahoo posts with URL, body, author, and timestamp."""

    posts = yahoo_posts(result)
    if max_results is not None:
        try:
            posts = posts[: max(1, min(int(max_results), 25))]
        except (TypeError, ValueError):
            pass
    if not posts:
        if structured:
            return {"status": "no_results", "sources": []}
        return "Yahoo!リアルタイム検索では該当するX投稿を取得できませんでした。"

    lines = [f"{heading}: {str(query or '').strip()}", ""]
    citations = []
    for index, post in enumerate(posts, start=1):
        text = str(_value(post, "text", "") or "").strip()
        url = str(_value(post, "url", "") or "").strip()
        author_name = str(_value(post, "author_name", "") or "").strip()
        author_handle = str(_value(post, "author_handle", "") or "").strip()
        published_at = str(_value(post, "published_at", "") or "").strip()

        if author_handle and not author_handle.startswith("@"):
            author_handle = f"@{author_handle}"
        author = " ".join(value for value in (author_name, author_handle) if value)
        if structured:
            if url:
                excerpt = f"{text} / 日時: {published_at}" if published_at else text
                citations.append({"title": author or "X の投稿", "excerpt": excerpt, "url": url})
            continue
        # Keep each post readable even if Yahoo omits one optional field.
        lines.append(f"[{index}] 本文: {text or '(本文なし)'}")
        if author:
            lines.append(f"投稿者: {author}")
        if published_at:
            lines.append(f"日時: {published_at}")
        if url:
            lines.append(f"URL: {url}")
        lines.append("")
    if structured:
        return {"status": "results" if citations else "uncited", "sources": citations}
    return "\n".join(lines).strip()


def search_yahoo_realtime_sync(
    query: str,
    *,
    max_results: int = 8,
    timeout_seconds: int = 45,
    client: Any = None,
    privacy_gateway: Any = None,
    config: Any = None,
):
    """Synchronous bridge used by normal-chat tools."""

    limit = max(1, min(int(max_results), 25))
    return _run_async(
        lambda: search_yahoo_realtime(
            client,
            str(query or "").strip(),
            limit=limit,
            privacy_gateway=privacy_gateway,
            config=config,
        ),
        timeout=max(1, int(timeout_seconds)),
    )


async def _search_yahoo(query: str, *, config: Any, max_results: int) -> XSearchResult:
    result = await search_yahoo_realtime(None, query, limit=max_results, config=config)
    status = _value(result, "status")
    if status == "success":
        return XSearchResult("results", sources=[
            XSearchPost(**{key: str(_value(post, key) or "") for key in
                           ("url", "text", "author_name", "author_handle", "published_at")})
            for post in yahoo_posts(result)
        ])
    if status in {"no_results", "timeout", "invalid_query"}:
        return XSearchResult(status)
    if status in {"blocked", "privacy_blocked", "egress_unreachable"}:
        return XSearchResult("privacy_blocked")
    return XSearchResult("unavailable")


def _provider_search(provider: str):
    # Defer imports of optional transports until their route is selected.
    if provider in {"grok_api", "x_api"}:
        from ...services.x_search_api_provider import search_grok_api, search_x_api

        return search_grok_api if provider == "grok_api" else search_x_api
    if provider in {"grok_build", "grok_bot"}:
        from ...services.x_search_grok_provider import search_grok_bot, search_grok_build

        return search_grok_build if provider == "grok_build" else search_grok_bot
    if provider == "grok_web":
        from ...services.x_search_grok_web_provider import search_grok_web

        return search_grok_web
    from ...services.x_search_cookie_provider import search_x_cookie

    return search_x_cookie


async def _search_selected(
    provider: str, query: str, *, config: Any, max_results: int, timeout_seconds: int, mode: str | None,
) -> XSearchResult:
    if provider == "yahoo":
        return await _search_yahoo(query, config=config, max_results=max_results)

    decision = check_search_egress(config, "grok" if provider == "grok_api" else provider)
    if not decision.allowed:
        return XSearchResult("auth_required" if decision.code == "credential_missing" else "privacy_blocked")

    turn = get_turn_context()
    search = _provider_search(provider)
    options = dict(config=config, user_id=turn.user_id, max_results=max_results,
                   timeout_seconds=timeout_seconds, mode=mode)
    if provider in {"grok_api", "x_api"}:
        # The HTTP adapters protect the actual wire request, including its query.
        return await search(query, **options)

    destination, transport = _PROVIDER_DESTINATIONS[provider]
    gateway = OutboundPrivacyGateway(config, user_id=turn.user_id, session_id=turn.session_id)

    async def send(payload):
        wire_query = payload.get("query") if isinstance(payload, Mapping) else None
        if not isinstance(wire_query, str) or not wire_query.strip():
            raise PrivacyError("X search has no approved query")
        return await search(wire_query, **options)

    result = await gateway.execute(
        {"query": query},
        descriptor=EgressDescriptor(
            action="x_search", transport=transport, destination=destination, provider=provider, tool="x_search",
        ),
        sender=send,
        base_url=destination,
        source_kind="x_search",
    )
    return replace(result, summary=gateway.restore_aliases(result.summary)) if result.summary else result


def _configured_provider(config: Any) -> str:
    if isinstance(config, Mapping) and isinstance(config.get("search"), Mapping):
        value = config["search"].get("x_provider")
    elif config is not None:
        value = config.get("search.x_provider", DEFAULT_X_SEARCH_PROVIDER)
    else:
        value = None
    return str(value or DEFAULT_X_SEARCH_PROVIDER).strip().casefold()


def _requested_provider() -> str | None:
    from ...llm.tool_policy import get_current_user_input

    user_input = unicodedata.normalize("NFKC", get_current_user_input() or "").casefold()
    methods = {
        _X_PROVIDER_NAMES[match.group("ja") or match.group("en")]
        for match in _X_PROVIDER_REQUEST.finditer(user_input)
    }
    return next(iter(methods)) if len(methods) == 1 else None


def _format_result(provider: str, result: XSearchResult, *, structured: bool) -> str | dict:
    label = X_SEARCH_LABELS.get(provider, "X検索方式を判別できません")
    valid_sources: dict[str, XSearchPost] = {}
    seen_ids = set()
    for post in result.sources:
        parsed = x_post_sources(post.url, 1)
        if parsed and (post_id := x_status_id(parsed[0].url)) not in seen_ids:
            seen_ids.add(post_id)
            valid_sources[parsed[0].url] = post
    status = result.status
    if status == "results" and not valid_sources:
        status = "uncited"
    message = result.detail or _RESULT_MESSAGES.get(status, "")
    citations = []
    lines = [f"X検索方式: {label}"]
    if message:
        lines.append(message)
    if result.summary:
        lines.extend(("", f"Grokによる生成要約:\n{result.summary}"))
    if valid_sources:
        lines.extend(("", "元投稿:"))
    for url, post in valid_sources.items():
        handle = f"@{post.author_handle.lstrip('@')}" if post.author_handle else ""
        author = " ".join(filter(None, (post.author_name, handle)))
        fields = [f"本文: {post.text}" if post.text else "",
                  f"投稿者: {author}" if author else "",
                  f"日時: {post.published_at}" if post.published_at else ""]
        excerpt = "\n".join(filter(None, fields))
        lines.extend(("", excerpt, url) if excerpt else (url,))
        citations.append({"title": author or "Xの投稿", "excerpt": excerpt, "url": url,
                          "text": post.text, "author_name": post.author_name,
                          "author_handle": post.author_handle, "published_at": post.published_at})
    if structured:
        return {"provider": provider, "provider_label": label, "status": status,
                "summary": result.summary, "message": message, "sources": citations}
    return "\n".join(lines)


async def x_search_async(
    query: str,
    *,
    max_results: int = 8,
    timeout_seconds: int = 45,
    config: Any = None,
    structured: bool = False,
    provider: str | None = None,
    mode: str | None = None,
) -> str | dict:
    """Execute exactly one selected X search route."""
    selected = _requested_provider() or str(provider or _configured_provider(config)).strip().casefold()
    query = str(query or "").strip()
    allowed_modes = {"x_api": {"recent", "all"}, "x_cookie": {"latest", "top"}}
    if selected not in X_SEARCH_LABELS:
        return _format_result("", XSearchResult("invalid_provider"), structured=structured)
    if not query:
        return _format_result(selected, XSearchResult("invalid_query"), structured=structured)
    if mode and mode not in allowed_modes.get(selected, set()):
        return _format_result(selected, XSearchResult("invalid_mode"), structured=structured)
    try:
        limit = max(1, min(int(max_results), 25))
        timeout = max(1, min(int(timeout_seconds), 180))
        result = await asyncio.wait_for(
            _search_selected(selected, query, config=config, max_results=limit, timeout_seconds=timeout, mode=mode or None),
            timeout=timeout,
        )
    except TimeoutError:
        result = XSearchResult("timeout")
    except PrivacyError:
        result = XSearchResult("privacy_blocked")
    except Exception:
        # Transport errors may include sensitive endpoint, account or query text.
        result = XSearchResult("unavailable")
    return _format_result(selected, result, structured=structured)


def x_search_impl(
    query: str, *, max_results: int = 8, timeout_seconds: int = 45, config: Any = None,
    structured: bool = False, provider: str | None = None, mode: str | None = None,
) -> str | dict:
    return _run_async(
        lambda: x_search_async(
            query, max_results=max_results, timeout_seconds=timeout_seconds, config=config,
            structured=structured, provider=provider, mode=mode,
        ),
        timeout=max(1, min(int(timeout_seconds), 180)) + 5,
    )


@tool
def x_search(
    query: str,
    max_results: int = 8,
    timeout_seconds: int = 45,
    provider: str = "",
    mode: str = "",
) -> str:
    """設定または今回明示された方式でXの投稿を検索します。

    Args:
        query: X上で検索するキーワードまたは投稿URL
        max_results: 最大取得件数（1〜25）
        timeout_seconds: 検索のタイムアウト秒数
        provider: 今回明示された方式。grok_build/grok_api/x_api/grok_bot/grok_web/x_cookie/yahoo。省略時は保存設定。
        mode: X APIではrecent/all、Cookieではlatest/top。通常は省略。
    """

    return x_search_impl(
        query,
        max_results=max_results,
        timeout_seconds=timeout_seconds,
        provider=provider,
        mode=mode,
    )


__all__ = [
    "x_search",
    "x_search_impl",
    "search_yahoo_realtime",
    "search_yahoo_realtime_sync",
    "format_yahoo_x_results",
    "yahoo_posts",
    "yahoo_result_has_results",
    "is_x_url",
    "looks_like_x_search_request",
]
