"""Web acquisition tools (fetch, map, crawl, follow_links) for agents and chat."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import json
from typing import Any, Mapping

from ..core import tool


def _load_default_config():
    try:
        from ...config import Config

        return Config()
    except Exception:
        return None


def _run_async(coro_factory, *, timeout: float = 130.0):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    context = contextvars.copy_context()
    future = executor.submit(context.run, lambda: asyncio.run(coro_factory()))
    try:
        return future.result(timeout=timeout)
    finally:
        if not future.done():
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)


def _sanitized_acquisition_error(exc: Exception) -> str:
    from ...services.outbound_privacy_service import ExternalProviderBlocked, PrivacyError
    from ...services.web_acquisition.models import AcquisitionError
    from ...services.web_acquisition.policy import classify_failure

    if isinstance(exc, (ExternalProviderBlocked, PrivacyError)):
        return "Web取得はプライバシーポリシーにより停止しました（policy_denied）。"
    if isinstance(exc, PermissionError):
        return "Web取得の権限が許可されていません（authority_revoked）。"
    if isinstance(exc, AcquisitionError):
        return f"Web取得に失敗しました（{exc.reason.value}）: {exc}"
    reason = classify_failure(exc)
    return f"Web取得に失敗しました（{reason.value}）。"


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


def _untrusted_excerpt_block(doc, excerpt: str) -> str:
    safe = (excerpt or "").replace("<<<", "\u2039\u2039\u2039").replace(">>>", "\u203a\u203a\u203a")
    target = doc.final_url or doc.source_url
    fetched_at = doc.fetched_at.isoformat() if doc.fetched_at else "unknown"
    return (
        f"<<<UNTRUSTED_WEB_CONTENT url={target} fetched_at={fetched_at} "
        f"digest={doc.content_digest[:16]}>>>\n{safe}\n<<<END_UNTRUSTED_WEB_CONTENT>>>"
    )


async def web_fetch_async(
    url: str,
    *,
    config: Any = None,
    mode: str = "auto",
    query: str = "",
    css_selectors: Mapping[str, str] | None = None,
    main_content_only: bool = True,
    max_chars: int = 8000,
    structured: bool = False,
) -> str | dict[str, Any]:
    """Acquire one public URL via the shared WebAcquisitionService."""
    from ...services.web_acquisition.integration import (
        acquire_document,
        select_evidence_chunks,
    )
    from ...services.web_acquisition.models import AcquireOptions

    target_url = str(url or "").strip()
    if not target_url:
        if structured:
            return {"status": "failed", "message": "URLが指定されていません。", "sources": []}
        return "URLが指定されていません。"

    active_config = config if config is not None else _load_default_config()
    normalized_mode = str(mode or "auto").strip().lower()
    if normalized_mode not in {"auto", "static", "dynamic", "document", "scrapling", "http", "firecrawl"}:
        message = "取得方式には auto、static、dynamic、document、scrapling、http、firecrawl を指定できます。"
        return {"status": "failed", "message": message, "sources": []} if structured else message
    purpose = None
    backend = None
    allow_dynamic_fallback = True
    if css_selectors:
        purpose = "selector"
        allow_dynamic_fallback = False
    elif normalized_mode in {"static", "scrapling", "http"}:
        purpose = "html"
        backend = None if normalized_mode == "static" else normalized_mode
        allow_dynamic_fallback = False
    elif normalized_mode == "dynamic":
        purpose = "javascript"
        backend = "firecrawl"
        allow_dynamic_fallback = False
    elif normalized_mode == "document":
        purpose = "document"
        allow_dynamic_fallback = False
    elif normalized_mode == "firecrawl":
        backend = "firecrawl"
        allow_dynamic_fallback = False

    bounded_chars = _bounded_int(max_chars, default=8000, minimum=400, maximum=24000)
    options = AcquireOptions(
        main_content_only=bool(main_content_only),
        css=dict(css_selectors) if isinstance(css_selectors, Mapping) and css_selectors else None,
    )
    try:
        doc = await acquire_document(
            target_url,
            config=active_config,
            purpose=purpose,
            options=options,
            backend=backend,
            timeout_seconds=35.0,
            allow_dynamic_fallback=allow_dynamic_fallback,
            tool_name="web_fetch",
        )
    except Exception as exc:
        msg = _sanitized_acquisition_error(exc)
        if structured:
            return {"status": "failed", "message": msg, "sources": []}
        return msg

    fetched_at = doc.fetched_at.isoformat() if doc.fetched_at else ""
    acq_status = "retrieved" if doc.ok and (doc.text or doc.extracted) else (doc.failure_reason or "fetch_failed")
    chunks = select_evidence_chunks(doc, query, max_chars=bounded_chars, max_windows=4, prefer="markdown")
    excerpt = "\n…\n".join(chunk.text for chunk in chunks if chunk.text)

    if structured:
        if not doc.ok and not doc.extracted:
            return {
                "status": "failed",
                "message": f"Web取得に失敗しました（{acq_status}）。",
                "acquisition_status": acq_status,
                "url": doc.final_url or target_url,
                "fetched_at": fetched_at,
                "backend": doc.backend,
                "sources": [],
            }
        return {
            "status": "results",
            "sources": [
                {
                    "title": doc.title or doc.final_url or target_url,
                    "url": doc.final_url or target_url,
                    "excerpt": excerpt,
                    "engines": [doc.backend or "web_acquisition"],
                    "fetched_at": fetched_at,
                    "acquisition_status": acq_status,
                    "backend": doc.backend,
                    "quotes": [
                        {
                            "start": c.start,
                            "end": c.end,
                            "quote_digest": c.quote_digest[:16],
                            "text": c.text,
                        }
                        for c in chunks
                    ],
                }
            ],
            "extracted": dict(doc.extracted or {}),
            "links": list(doc.links or [])[:20],
            "message": f"取得状態: {acq_status} ({doc.backend})",
        }

    lines = [
        f"タイトル: {doc.title or '(無題)'}",
        f"出典URL: {doc.final_url or doc.source_url}",
        f"取得日時: {fetched_at or 'unknown'}",
        f"取得状態: {acq_status} (backend={doc.backend})",
    ]
    if doc.fallback_from:
        lines.append(f"フォールバック元: {doc.fallback_from}")
    if doc.extracted:
        lines.append("抽出要素: " + json.dumps(doc.extracted, ensure_ascii=False)[:2000])
    if excerpt:
        lines.append(_untrusted_excerpt_block(doc, excerpt))
    elif not doc.extracted:
        lines.append("本文を取得できませんでした。")
    if doc.links:
        lines.append("抽出リンク（一部）:")
        lines.extend(f"- {link}" for link in doc.links[:15])
    return "\n".join(lines)


def web_fetch_with_config(
    url: str,
    *,
    config: Any = None,
    mode: str = "auto",
    query: str = "",
    css_selectors: Mapping[str, str] | None = None,
    main_content_only: bool = True,
    max_chars: int = 8000,
    structured: bool = False,
) -> str | dict[str, Any]:
    return _run_async(
        lambda: web_fetch_async(
            url,
            config=config,
            mode=mode,
            query=query,
            css_selectors=css_selectors,
            main_content_only=main_content_only,
            max_chars=max_chars,
            structured=structured,
        ),
        timeout=50.0,
    )


async def web_map_async(
    url: str,
    *,
    config: Any = None,
    limit: int = 50,
    search: str | None = None,
    include_subdomains: bool = False,
) -> str:
    """Discover URLs on a public site or extract links from the seed page."""
    from ...services.web_acquisition.integration import map_site_urls

    target_url = str(url or "").strip()
    if not target_url:
        return "URLが指定されていません。"
    active_config = config if config is not None else _load_default_config()
    cap = _bounded_int(limit, default=50, minimum=1, maximum=200)
    try:
        result = await map_site_urls(
            target_url,
            config=active_config,
            limit=cap,
            search=str(search).strip() if search else None,
            include_subdomains=bool(include_subdomains),
            timeout_seconds=60.0,
        )
    except Exception as exc:
        return _sanitized_acquisition_error(exc)

    links = list(result.get("links") or [])
    dropped = list(result.get("dropped") or [])
    lines = [
        f"サイトURL探索結果: {target_url} (backend={result.get('backend', 'firecrawl')})",
        f"発見URL件数: {len(links)} (除外: {len(dropped)})",
    ]
    if result.get("coverage") == "seed_links":
        lines.append("探索範囲は指定ページ内のリンクです。")
    if links:
        lines.append("URL一覧:")
        lines.extend(f"- {link}" for link in links[:cap])
    else:
        lines.append("同一サイト内の公開URLは見つかりませんでした。")
    return "\n".join(lines)


def web_map_with_config(
    url: str,
    *,
    config: Any = None,
    limit: int = 50,
    search: str | None = None,
    include_subdomains: bool = False,
) -> str:
    return _run_async(
        lambda: web_map_async(
            url,
            config=config,
            limit=limit,
            search=search,
            include_subdomains=include_subdomains,
        ),
        timeout=70.0,
    )


async def web_crawl_async(
    url: str,
    *,
    config: Any = None,
    limit: int = 5,
    max_depth: int = 2,
    include_paths: list[str] | None = None,
    exclude_paths: list[str] | None = None,
    query: str = "",
    max_chars: int = 10000,
) -> str:
    """Perform a bounded same-site crawl using Firecrawl Local + web_acquisition."""
    from ...services.web_acquisition.integration import crawl_site_pages, select_evidence_chunks

    target_url = str(url or "").strip()
    if not target_url:
        return "URLが指定されていません。"
    active_config = config if config is not None else _load_default_config()
    cap = _bounded_int(limit, default=5, minimum=1, maximum=20)
    depth = _bounded_int(max_depth, default=2, minimum=0, maximum=3)
    total_budget = _bounded_int(max_chars, default=10000, minimum=800, maximum=32000)

    try:
        docs = await crawl_site_pages(
            target_url,
            config=active_config,
            limit=cap,
            max_depth=depth,
            include_paths=include_paths,
            exclude_paths=exclude_paths,
            timeout_seconds=120.0,
        )
    except Exception as exc:
        return _sanitized_acquisition_error(exc)

    if not docs:
        return f"サイトクロール結果: {target_url} — 取得できたページはありませんでした。"

    per_doc_budget = max(400, total_budget // max(1, len(docs)))
    remaining_budget = total_budget
    lines = [f"サイトクロール結果: {target_url} ({len(docs)}件)"]
    for idx, doc in enumerate(docs, 1):
        fetched_at = doc.fetched_at.isoformat() if doc.fetched_at else "unknown"
        acq_status = "retrieved" if doc.ok and doc.text.strip() else (doc.failure_reason or "fetch_failed")
        lines.append(f"\n[{idx}] {doc.title or '(無題)'}")
        lines.append(f"出典URL: {doc.final_url or doc.source_url}")
        lines.append(f"取得日時: {fetched_at} / 取得状態: {acq_status} (backend={doc.backend})")
        if doc.ok and doc.text.strip() and remaining_budget > 0:
            allowed = min(per_doc_budget, remaining_budget)
            chunks = select_evidence_chunks(doc, query, max_chars=allowed, max_windows=2, prefer="markdown")
            excerpt = "\n…\n".join(c.text for c in chunks if c.text)
            if excerpt:
                remaining_budget -= len(excerpt)
                lines.append(_untrusted_excerpt_block(doc, excerpt))
    return "\n".join(lines)


def web_crawl_with_config(
    url: str,
    *,
    config: Any = None,
    limit: int = 5,
    max_depth: int = 2,
    include_paths: list[str] | None = None,
    exclude_paths: list[str] | None = None,
    query: str = "",
    max_chars: int = 10000,
) -> str:
    return _run_async(
        lambda: web_crawl_async(
            url,
            config=config,
            limit=limit,
            max_depth=max_depth,
            include_paths=include_paths,
            exclude_paths=exclude_paths,
            query=query,
            max_chars=max_chars,
        ),
        timeout=130.0,
    )


async def web_follow_links_async(
    url: str,
    *,
    config: Any = None,
    query: str = "",
    max_pages: int = 6,
    max_hops: int = 1,
    max_chars: int = 10000,
) -> str:
    """Follow links and citations from one public seed URL via ImozuruExpansion."""
    from ...services.deep_research_service import DeepResearchSource
    from ...services.imozuru_expansion import ImozuruExpansion
    from ...services.outbound_privacy_service import OutboundPrivacyGateway
    from ...services.turn_context import get_turn_context

    target_url = str(url or "").strip()
    if not target_url:
        return "URLが指定されていません。"
    active_config = config if config is not None else _load_default_config()
    turn = get_turn_context()
    gateway = OutboundPrivacyGateway(
        active_config,
        user_id=getattr(turn, "user_id", None),
        session_id=getattr(turn, "session_id", None),
    )
    pages_cap = _bounded_int(max_pages, default=6, minimum=1, maximum=12)
    hops_cap = _bounded_int(max_hops, default=1, minimum=0, maximum=2)
    total_budget = _bounded_int(max_chars, default=10000, minimum=800, maximum=32000)

    expander = ImozuruExpansion(
        active_config,
        privacy_gateway=gateway,
        max_hops=hops_cap,
        max_pages=pages_cap,
        max_seconds=35.0,
        acquisition_tool_name="web_follow_links",
    )
    seed = DeepResearchSource(
        id=1,
        title=target_url,
        url=target_url,
        snippet="",
        engine="web_follow_links",
        query=query or target_url,
    )
    try:
        result = await expander.expand([seed], query or target_url)
    except Exception as exc:
        return _sanitized_acquisition_error(exc)

    sources = list(result.sources or [])
    if not sources:
        return f"リンク追跡結果: {target_url} — 取得できた情報はありませんでした。"

    per_source_budget = max(400, total_budget // max(1, len(sources)))
    remaining_budget = total_budget
    lines = [
        f"リンク追跡結果: {target_url} (取得ページ={result.metadata.get('pages_retrieved', 0)}/{result.metadata.get('pages_used', 0)}, ソース数={len(sources)})",
    ]
    for src in sources:
        raw = src.raw if isinstance(src.raw, Mapping) else {}
        acq_status = str(raw.get("acquisition_status") or "unknown")
        fetched_at = str(raw.get("fetched_at") or "unknown")
        backend = str(raw.get("acquisition_backend") or "")
        expansion = raw.get("expansion") if isinstance(raw.get("expansion"), Mapping) else {}
        relation = str(expansion.get("relation") or "seed")
        hop = expansion.get("hop", 0)
        lines.append(f"\n[{src.id}] {src.title or src.url}")
        lines.append(f"出典URL: {src.url} (relation={relation}, hop={hop})")
        lines.append(f"取得日時: {fetched_at} / 取得状態: {acq_status}" + (f" ({backend})" if backend else ""))
        excerpt = str(raw.get("acquired_excerpt") or raw.get("metadata_excerpt") or "").strip()
        if excerpt and remaining_budget > 0:
            allowed = min(per_source_budget, remaining_budget)
            clipped = excerpt if len(excerpt) <= allowed else excerpt[: max(0, allowed - 1)].rstrip() + "…"
            remaining_budget -= len(clipped)
            safe = clipped.replace("<<<", "\u2039\u2039\u2039").replace(">>>", "\u203a\u203a\u203a")
            lines.append(
                f"<<<UNTRUSTED_WEB_CONTENT url={src.url} fetched_at={fetched_at}>>>\n"
                f"{safe}\n<<<END_UNTRUSTED_WEB_CONTENT>>>"
            )
    return "\n".join(lines)


def web_follow_links_with_config(
    url: str,
    *,
    config: Any = None,
    query: str = "",
    max_pages: int = 6,
    max_hops: int = 1,
    max_chars: int = 10000,
) -> str:
    return _run_async(
        lambda: web_follow_links_async(
            url,
            config=config,
            query=query,
            max_pages=max_pages,
            max_hops=max_hops,
            max_chars=max_chars,
        ),
        timeout=50.0,
    )


@tool
def web_fetch(
    url: str,
    mode: str = "auto",
    query: str = "",
    main_content_only: bool = True,
    max_chars: int = 8000,
) -> str:
    """公開WebページやPDFの本文・出典URL・取得日時・取得状態（backend名を含む）を返します。ファイルは保存しません。
    公開ファイルの直リンクからの保存は、許可された既存のHTTPダウンロード手段を優先します。

    mode: auto（既定。本文が薄ければJS描画取得へ自動で切り替える）、
    dynamic（JavaScript描画が必要なページ。Firecrawl Localで描画して取得）、
    document（PDF等の文書）、static/scrapling/http（静的取得のみ）、
    firecrawl（Firecrawl Localを明示）。dynamic はJS描画が必要な場合に使い、
    アクセス拒否やレート制限の回避には使いません。
    """
    return web_fetch_with_config(
        url,
        mode=mode,
        query=query,
        main_content_only=main_content_only,
        max_chars=max_chars,
    )


@tool
def web_map(
    url: str,
    limit: int = 50,
    search: str = "",
    include_subdomains: bool = False,
) -> str:
    """指定サイトの公開URL構造（サイトマップ・内部リンク）を探索します。"""
    return web_map_with_config(
        url,
        limit=limit,
        search=search or None,
        include_subdomains=include_subdomains,
    )


@tool
def web_crawl(
    url: str,
    limit: int = 5,
    max_depth: int = 2,
    query: str = "",
    max_chars: int = 10000,
) -> str:
    """指定サイト配下の複数ページを上限付きで巡回し、本文抜粋と出典情報を収集します。"""
    return web_crawl_with_config(
        url,
        limit=limit,
        max_depth=max_depth,
        query=query,
        max_chars=max_chars,
    )


@tool
def web_follow_links(
    url: str,
    query: str = "",
    max_pages: int = 6,
    max_hops: int = 1,
    max_chars: int = 10000,
) -> str:
    """起点URLから関連リンクや引用文献を追跡し、一次情報の根拠を収集します。"""
    return web_follow_links_with_config(
        url,
        query=query,
        max_pages=max_pages,
        max_hops=max_hops,
        max_chars=max_chars,
    )
