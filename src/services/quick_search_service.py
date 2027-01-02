"""Lightweight local search service used by the normal web_search tool."""

from __future__ import annotations

import asyncio
import contextvars
import re
from dataclasses import replace
from typing import Any, Iterable
from urllib.parse import urlsplit

from .deep_research_service import (
    SUPPORTED_ENGINES,
    DeepResearchProviderError,
    DeepResearchSearchClient,
    DeepResearchSource,
    DeepResearchTransportError,
)
from .exa_search_provider import literal_exa_text
from .search_result_ranking import (
    explicit_conditions,
    matches_conditions,
    matches_site_scope,
    ranking_enabled,
    rerank_results,
)
from .search_egress_policy import (
    PUBLIC_SEARCH_ENGINES,
    SearchEgressPreconditionError,
    assert_public_search_egress_approved,
    approved_public_egress,
    hosted_egress_approved,
    is_enterprise_profile,
    resolve_searxng_url,
    search_egress_error_message,
    strict_bool,
)


SEARCH_PROVIDER_OPENAI = "openai"
SEARCH_PROVIDER_LOCAL = "local"
SEARCH_PROVIDER_VALUES = {SEARCH_PROVIDER_OPENAI, SEARCH_PROVIDER_LOCAL}
DEFAULT_SEARCH_PROVIDER = SEARCH_PROVIDER_OPENAI
# SearXNG is the default selection for local search.
DEFAULT_LOCAL_SEARCH_ENGINES = ["searxng"]
DEFAULT_LOCAL_SEARCH_MAX_RESULTS = 5
LOCAL_SEARCH_ENGINE_VALUES = SUPPORTED_ENGINES | {"exa"}
GENERAL_WEB_ENGINES = frozenset({"searxng", "duckduckgo", "exa"})
_ENGINE_LABELS = {
    "exa": "Exa",
    "searxng": "SearXNG",
    "duckduckgo": "DuckDuckGo",
    "wikipedia": "Wikipedia",
    "yahoo_realtime": "Yahoo!リアルタイム検索",
    "local_knowledge": "ローカルナレッジ",
}
_SEARCH_ENGINE_ALIASES = {
    "ddg": "duckduckgo",
    "duck_duck_go": "duckduckgo",
    "yahoo": "yahoo_realtime",
    "yahoo_realtime_search": "yahoo_realtime",
}


class SearchProviderConfigError(ValueError):
    """Raised when an Enterprise provider value is invalid."""

    code = "provider_invalid"

_JA_LEADING_SEARCH_COMMAND_RE = re.compile(
    r"^(?:\u5ff5\u306e\u305f\u3081|\u4e00\u5fdc|\u3067\u304d\u308c\u3070)?\s*"
    r"(?:\u691c\u7d22(?:\u3057\u3066)?|\u8abf\u3079\u3066|\u78ba\u8a8d(?:\u3057\u3066)?)"
    r"[\u3001,]\s*"
)
_JA_TRAILING_SEARCH_COMMAND_RE = re.compile(
    r"(?:\u3092)?"
    r"(?:\u8abf\u3079\u3066|\u691c\u7d22\u3057\u3066|\u78ba\u8a8d\u3057\u3066|"
    r"\u6559\u3048\u3066|\u7b54\u3048\u3066)"
    r"(?:\u304f\u3060\u3055\u3044|\u4e0b\u3055\u3044|\u304f\u308c)?"
    r"[\u3002.!！?？\s]*$"
)
_EN_LEADING_SEARCH_COMMAND_RE = re.compile(
    r"^(?:please\s+)?(?:search|look up|check|verify|find)\s+(?:for\s+)?",
    re.IGNORECASE,
)


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, dict):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                break
            value = value[part]
        else:
            return value
    if hasattr(config, "get"):
        try:
            return config.get(key, default)
        except Exception:
            return default
    return default


def normalize_search_provider(value: Any) -> str:
    provider = str(value or "").strip().lower()
    if provider in SEARCH_PROVIDER_VALUES:
        return provider
    # Personal callers retain the historical fallback for compatibility.  An
    # Enterprise deployment must never turn an unknown/typoed provider into a
    # hosted OpenAI route by accident.
    try:
        from ..features import Features

        if Features.is_enterprise():
            raise SearchProviderConfigError("provider_invalid")
    except ImportError:
        pass
    return DEFAULT_SEARCH_PROVIDER


def get_search_provider(config: Any = None) -> str:
    configured = _config_get(config, "search.provider", None)
    provider = normalize_search_provider(configured or DEFAULT_SEARCH_PROVIDER)
    # Hosted Search is not a useful implicit default for an Enterprise/local
    # deployment.  Keep explicit Personal/hosted selections intact, but when
    # the main runtime is known to be local and no approved hosted-egress flag
    # is present, route normal search through the configured local engines.
    if provider == SEARCH_PROVIDER_OPENAI:
        try:
            from ..features import Features

            enterprise = bool(Features.is_enterprise())
        except Exception:
            enterprise = False
        llm_provider = str(
            _config_get(config, "llm_provider", "")
            or _config_get(config, "llm.provider", "")
            or ""
        ).strip().lower()
        # ``bool("false")`` is true; use the shared strict parser so a stale
        # string-valued setting can never opt an Enterprise deployment into a
        # hosted route by accident.
        hosted_approved = hosted_egress_approved(config)
        if (
            (configured is None
             or (isinstance(configured, str) and not configured.strip()))
            and (
                enterprise
                or llm_provider in {"ollama", "sglang", "openai_compatible_local"}
            )
            and not hosted_approved
        ):
            return SEARCH_PROVIDER_LOCAL
    return provider


def get_local_search_engines(config: Any = None) -> list[str]:
    raw = _config_get(config, "search.local_engines", DEFAULT_LOCAL_SEARCH_ENGINES)
    if isinstance(raw, str):
        engines = [item.strip() for item in raw.split(",")]
    elif isinstance(raw, Iterable):
        engines = [str(item).strip() for item in raw]
    else:
        engines = list(DEFAULT_LOCAL_SEARCH_ENGINES)
    normalized = [
        _SEARCH_ENGINE_ALIASES.get(
            engine.strip().lower().replace("-", "_"),
            engine.strip().lower().replace("-", "_"),
        )
        for engine in engines
        if str(engine).strip()
    ]
    return list(dict.fromkeys(normalized))


def _local_route_engines(config: Any, engines: list[str], *, searxng_configured: bool) -> list[str]:
    """Keep the quick-search selection explicit before delegating to Deep Research."""
    # Remove the unconfigured engine so Deep Research cannot inject its own fallback.
    routed = [engine for engine in engines if engine != "searxng" or searxng_configured]
    if not is_enterprise_profile():
        if (
            not searxng_configured
            and "searxng" in engines
            and not {"duckduckgo", "exa"}.intersection(routed)
        ):
            # Preserve Personal's legacy general search through the normal DDG path.
            routed.append("duckduckgo")
        return routed

    # An explicit Exa selection requires public egress even when an internal
    # SearXNG endpoint is also configured. Do not silently switch routes.
    if "exa" in routed:
        assert_public_search_egress_approved(config, engine="exa")
    public_engines = [
        engine for engine in routed if engine in PUBLIC_SEARCH_ENGINES
    ]
    if searxng_configured and not approved_public_egress(config):
        return [engine for engine in routed if engine not in PUBLIC_SEARCH_ENGINES]
    if not searxng_configured and not public_engines:
        return []
    for engine in public_engines:
        assert_public_search_egress_approved(config, engine=engine)
    return routed


def get_local_search_max_results(config: Any = None) -> int:
    raw = _config_get(config, "search.local_max_results", DEFAULT_LOCAL_SEARCH_MAX_RESULTS)
    try:
        value = int(raw)
    except Exception:
        value = DEFAULT_LOCAL_SEARCH_MAX_RESULTS
    return max(1, min(value, 10))


def _truncate(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "..."


def normalize_local_search_query(query: str) -> str:
    """Convert delegated search requests into compact search keywords."""
    original = str(query or "").strip()
    if not original:
        return ""

    normalized = original
    normalized = _JA_LEADING_SEARCH_COMMAND_RE.sub("", normalized)
    normalized = _EN_LEADING_SEARCH_COMMAND_RE.sub("", normalized)
    normalized = _JA_TRAILING_SEARCH_COMMAND_RE.sub("", normalized)
    normalized = normalized.strip()

    return normalized or original


def _source_engines(source: DeepResearchSource) -> list[str]:
    origins = (source.raw or {}).get("provenance", [])
    return list(dict.fromkeys([
        source.engine,
        *(origin["engine"] for origin in origins if isinstance(origin, dict) and "engine" in origin),
    ]))


def _is_wikipedia_source(source: DeepResearchSource) -> bool:
    if source.engine.startswith("wikipedia"):
        return True
    try:
        host = urlsplit(source.url).hostname or ""
    except ValueError:
        return False
    return host == "wikipedia.org" or host.endswith(".wikipedia.org")


def _search_coverage(
    sources: list[DeepResearchSource],
    retrieved: list[DeepResearchSource],
    route_statuses: dict[str, str],
    observations: dict[str, dict],
) -> tuple[dict, str]:
    retrieved_engines = {
        "wikipedia" if engine.startswith("wikipedia-") else engine.replace("-", "_")
        for source in retrieved for engine in _source_engines(source)
    }
    engines = {}
    for engine in dict.fromkeys([*route_statuses, *observations]):
        route_status = route_statuses.get(engine, "not_searched")
        observed = observations.get(engine, {})
        if route_status == "not_configured":
            engines[engine] = {"status": route_status}
        elif engine in retrieved_engines:
            engines[engine] = {"status": "results"}
        elif observed.get("reachability") == "ready":
            engines[engine] = {"status": "no_results"}
        elif observed.get("reachability") == "unreachable":
            engines[engine] = {"status": "failed", "reason": observed["reason"]}
        else:
            engines[engine] = {"status": route_status}

    general_states = {engines[engine]["status"] for engine in GENERAL_WEB_ENGINES & engines.keys()}
    general_web = next(
        (status for status in ("results", "failed", "no_results", "not_searched") if status in general_states),
        "not_configured",
    )
    result_engines = list(dict.fromkeys(engine for source in sources for engine in _source_engines(source)))
    if not sources:
        scope = "none"
    elif all(_is_wikipedia_source(source) for source in sources):
        scope = "wikipedia_only"
    elif any(
        source.url and not _is_wikipedia_source(source) and GENERAL_WEB_ENGINES.intersection(_source_engines(source))
        for source in sources
    ):
        scope = "general_web"
    else:
        scope = "limited_sources"

    notes = []
    if scope == "wikipedia_only":
        notes.append("取得した出典は Wikipedia のみです。")
    if any(_is_wikipedia_source(source) for source in sources):
        notes.append("Wikipedia は背景情報です。最新の事実や数値の時点は該当する出典で確認してください。")
    if general_web == "not_configured":
        notes.append("汎用Web検索経路は未設定です。")
    states = {"results": "結果あり", "no_results": "0件", "not_configured": "未設定", "not_searched": "未実行"}
    for engine, entry in engines.items():
        label = _ENGINE_LABELS.get(engine, engine)
        if entry["status"] == "failed":
            notes.append(f"{label} への問い合わせに失敗しました（{engine}:{entry['reason']}）。")
        else:
            notes.append(f"{label}（{states[entry['status']]}）。")
    return {"scope": scope, "general_web": general_web, "engines": engines, "result_engines": result_engines}, " ".join(notes)


def _unavailable_search(message: str, route_statuses: dict[str, str], structured: bool) -> str | dict:
    coverage, details = _search_coverage([], [], route_statuses, {})
    message = " ".join(filter(None, (message, details)))
    if structured:
        return {"status": "unavailable", "sources": [], "coverage": coverage, "message": message}
    return message


def _search_fetch_enabled(config: Any) -> bool:
    explicit = _config_get(config, "search.fetch_content_enabled", None)
    if explicit is not None:
        return strict_bool(explicit, False)
    return _config_get(config, "web_acquisition", None) is not None


def _multi_query_enabled(config: Any) -> bool:
    explicit = _config_get(config, "search.multi_query_enabled", None)
    if explicit is not None:
        return strict_bool(explicit, False)
    return _config_get(config, "web_acquisition", None) is not None


_JA_CHAR_RE = re.compile(
    r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff"
    r"\u3400-\u4dbf\u4e00-\u9fff]"
)
_ASCII_TECH_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_.+-]{1,40}\b")
_SEARCH_OPERATOR_RE = re.compile(r"(?:^|\s)(?:site|inurl|intitle|filetype|after|before):", re.I)
_JA_TO_EN_HINTS = (
    ("ドキュメント", "documentation"),
    ("公式", "official"),
    ("仕様", "specification"),
    ("比較", "comparison"),
    ("最新", "latest"),
    ("リリース", "release"),
    ("インストール", "install"),
    ("使い方", "usage"),
    ("設定", "configuration"),
    ("エラー", "error"),
    ("論文", "paper"),
)


def build_parallel_search_queries(
    query: str,
    config: Any = None,
    *,
    extra_queries: Iterable[str] | None = None,
) -> list[str]:
    """Build bounded parallel queries including an English complement when useful."""
    normalized = normalize_local_search_query(query)
    if not normalized:
        return []
    queries: list[str] = [normalized]
    for item in extra_queries or ():
        clean = normalize_local_search_query(str(item or ""))
        if clean and clean not in queries:
            queries.append(clean)
    if not _multi_query_enabled(config):
        return queries[:4]
    if _SEARCH_OPERATOR_RE.search(normalized):
        return queries[:4]
    if _JA_CHAR_RE.search(normalized):
        tokens = _ASCII_TECH_TOKEN_RE.findall(normalized)
        # Filter tiny noise words and build an English query only when concrete
        # technical/proper ASCII terms exist in the Japanese query.
        tech_tokens = [
            tok for tok in dict.fromkeys(tokens)
            if tok.lower() not in {"http", "https", "www", "web", "and", "the", "for", "with"}
        ]
        if tech_tokens:
            hints = [en for ja, en in _JA_TO_EN_HINTS if ja in normalized][:2]
            english = " ".join([*tech_tokens[:6], *hints]).strip()
            if english and english.lower() != normalized.lower() and english not in queries:
                queries.append(english)
    return queries[:4]


def _is_public_acquisition_candidate(source: DeepResearchSource) -> bool:
    if not source.url or _is_wikipedia_source(source) or source.engine == "exa":
        return False
    engine = str(source.engine or "").strip().lower().replace("-", "_")
    if engine in {"local_knowledge", "local", "internal", "private"} or engine.startswith("local_"):
        return False
    raw = source.raw if isinstance(source.raw, dict) else {}
    if raw.get("privacy_scope") not in (None, "public", "web"):
        return False
    if any(raw.get(k) for k in ("private", "local", "document", "project_id")):
        return False
    from .web_acquisition.integration import is_reserved_test_host

    return not is_reserved_test_host(source.url)


async def _enrich_sources_with_acquisition(
    query: str,
    sources: list[DeepResearchSource],
    config: Any,
) -> list[DeepResearchSource]:
    if not sources or not _search_fetch_enabled(config):
        return sources
    try:
        max_urls = int(_config_get(config, "search.fetch_content_max_urls", 3))
    except (TypeError, ValueError):
        max_urls = 3
    max_urls = max(0, min(max_urls, 6))
    if max_urls <= 0:
        return sources

    candidates: list[tuple[int, DeepResearchSource]] = []
    for idx, src in enumerate(sources):
        if _is_public_acquisition_candidate(src):
            candidates.append((idx, src))
        if len(candidates) >= max_urls:
            break
    if not candidates:
        return sources

    from .web_acquisition.integration import acquire_documents, acquisition_evidence

    urls = [src.url for _, src in candidates]
    try:
        docs = await acquire_documents(
            urls,
            config=config,
            concurrency=min(4, len(urls)),
            timeout_seconds=8.0,
            allow_dynamic_fallback=True,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        return sources

    by_index: dict[int, DeepResearchSource] = {}
    for (idx, src), doc in zip(candidates, docs):
        raw = {**(src.raw or {}), **acquisition_evidence(doc, query)}
        title = src.title or (doc.title if doc.ok else "") or src.url
        by_index[idx] = replace(src, title=title, raw=raw)

    return [by_index.get(idx, src) for idx, src in enumerate(sources)]


def _rerank_candidates_with_excerpts(sources: list[DeepResearchSource]) -> list[DeepResearchSource]:
    """Provide temporary copies with acquired excerpts for relevance scoring."""
    enriched: list[DeepResearchSource] = []
    for src in sources:
        raw = src.raw if isinstance(src.raw, dict) else {}
        excerpt = str(raw.get("acquired_excerpt") or "").strip()
        if excerpt and not src.engine == "exa":
            combined = f"{src.snippet} | 本文抜粋: {excerpt}" if src.snippet else excerpt
            enriched.append(replace(src, snippet=_truncate(combined, 600)))
        else:
            enriched.append(src)
    return enriched


def format_local_search_results(
    query: str, sources: list[DeepResearchSource], *, coverage: dict, message: str,
    ranking=None, structured: bool = False, site_miss: bool = False,
    config: Any = None,
) -> str | dict:
    notices = list(ranking.warnings) if ranking is not None else []
    if not sources:
        states = {entry["status"] for entry in coverage["engines"].values()}
        status = "unavailable"
        if site_miss:
            status = "no_results"
            message = f"指定サイトに一致する検索結果はありませんでした。 {message}"
        elif "failed" in states:
            status = "failed"
        elif "no_results" in states:
            status = "no_results"
            message = f"検索結果を取得できませんでした。 {message}"
        if structured:
            return {"status": status, "sources": [], "coverage": coverage, "message": message, "warnings": notices}
        return message

    heading = {
        "general_web": "Web検索結果",
        "wikipedia_only": "Wikipedia の参考資料",
        "limited_sources": "検索元が限定された結果",
    }.get(coverage["scope"], "検索候補")
    lines = [f"{heading}: {query}", message, ""]
    citations = []
    ranked = ranking is not None and ranking.status == "ranked"
    conditions = explicit_conditions(query) if ranked else None
    if conditions is not None:
        # Site scope was enforced before formatting. Qualify date evidence here.
        conditions["sites"] = []

    try:
        max_context_chars = max(1200, int(_config_get(config, "search.max_context_chars", 8000) or 8000))
    except (TypeError, ValueError):
        max_context_chars = 8000
    retrieved_count = sum(
        1 for s in sources if isinstance(s.raw, dict) and s.raw.get("acquired_excerpt")
    )
    per_source_budget = max(500, min(2400, max_context_chars // max(1, retrieved_count)))
    remaining_context = max_context_chars

    for source in sources:
        qualifiers = []
        is_exa = source.engine == "exa"
        raw = source.raw if isinstance(source.raw, dict) else {}
        title = literal_exa_text(source.title) if is_exa else source.title
        lines.append(f"[{source.id}] {title}")
        if source.url:
            lines.append(f"URL: {source.url}")
        is_wikipedia = _is_wikipedia_source(source)
        # Wikipedia page metadata is not evidence for when reported facts occurred.
        if not is_wikipedia:
            if source.published_at:
                qualifiers.append(f"公開日（検索元の値）: {source.published_at}")
            elif ranked or is_exa:
                qualifiers.append("公開日: 不明")
        lines.extend(qualifiers)
        acq_status = str(raw.get("acquisition_status") or "").strip()
        fetched_at = str(raw.get("fetched_at") or "").strip()
        acq_backend = str(raw.get("acquisition_backend") or "").strip()
        if acq_status:
            status_line = f"取得状態: {acq_status}" + (f" ({acq_backend})" if acq_backend else "")
            lines.append(status_line)
        if fetched_at:
            lines.append(f"取得日時: {fetched_at}")
        snippet = source.snippet if is_exa else _truncate(source.snippet, 420)
        if snippet:
            lines.append(f"概要:\n{literal_exa_text(snippet)}" if is_exa else f"概要: {snippet}")
        acquired_excerpt = str(raw.get("acquired_excerpt") or "").strip()
        bounded_excerpt = ""
        if acquired_excerpt and remaining_context > 0:
            allowed = min(per_source_budget, remaining_context)
            bounded_excerpt = (
                acquired_excerpt
                if len(acquired_excerpt) <= allowed
                else acquired_excerpt[: max(0, allowed - 1)].rstrip() + "…"
            )
            remaining_context -= len(bounded_excerpt)
            safe_excerpt = bounded_excerpt.replace("<<<", "\u2039\u2039\u2039").replace(">>>", "\u203a\u203a\u203a")
            lines.append(
                f"<<<UNTRUSTED_WEB_CONTENT url={source.url} fetched_at={fetched_at or 'unknown'}>>>\n"
                f"{safe_excerpt}\n<<<END_UNTRUSTED_WEB_CONTENT>>>"
            )
        engines = _source_engines(source)
        lines.append(f"検索元: {', '.join(engines)}")
        if ranked:
            score = ranking.scores.get(id(source))
            if score is not None:
                lines.append(f"関連性評価: {score:.3f}（真偽の保証ではありません）")
            condition = matches_conditions(source, conditions)
            if condition != 'matched':
                qualifier = "明示条件: " + ("期間・日時を確認できません" if condition == 'unknown' else "条件外の参考候補")
                lines.append(qualifier)
                qualifiers.append(qualifier)
        if structured and source.url:
            lead = raw.get("wikipedia_lead") if is_wikipedia else None
            evidence = [bounded_excerpt] if bounded_excerpt else [snippet]
            if isinstance(lead, str) and lead:
                evidence = [_truncate(lead, 250), _truncate(source.snippet, 100)]
            # Exa's publication metadata describes the page, not the values
            # quoted in its multiline highlights.
            excerpt = snippet if is_exa else " / ".join(filter(None, [*evidence, *qualifiers]))
            if is_wikipedia and not is_exa:
                excerpt = _truncate(excerpt, 420)
            citation: dict[str, Any] = {
                "title": source.title,
                "excerpt": excerpt,
                "url": source.url,
                "engines": engines,
            }
            if source.published_at and is_exa:
                citation["published_at"] = source.published_at
            if acq_status:
                citation["acquisition_status"] = acq_status
            if fetched_at:
                citation["fetched_at"] = fetched_at
            if acq_backend:
                citation["backend"] = acq_backend
            if raw.get("acquired_url"):
                citation["acquired_url"] = raw["acquired_url"]
            if raw.get("evidence_chunks"):
                citation["quotes"] = list(raw["evidence_chunks"])
            citations.append(citation)
        lines.append("")
    if structured:
        return {"status": "results" if citations else "uncited", "sources": citations,
                "coverage": coverage, "message": message, "warnings": notices}
    if notices:
        lines.append("検索状態: " + ", ".join(dict.fromkeys(notices)))
    return "\n".join(lines).strip()


async def local_web_search_async(
    query: str,
    config: Any = None,
    *,
    structured: bool = False,
    extra_queries: Iterable[str] | None = None,
) -> str | dict:
    max_results = get_local_search_max_results(config)
    retrieve_results = min(10, max_results * 2) if ranking_enabled(config) else max_results
    normalized_query = normalize_local_search_query(query)
    raw_query = str(query or "").strip()
    parallel_queries = build_parallel_search_queries(query, config, extra_queries=extra_queries)

    selected = get_local_search_engines(config)
    searxng_configured = bool(resolve_searxng_url(config))
    route_statuses = {
        engine: "not_configured" if engine == "searxng" and not searxng_configured else "not_searched"
        for engine in selected if engine in LOCAL_SEARCH_ENGINE_VALUES
    }
    try:
        route_engines = _local_route_engines(config, selected, searxng_configured=searxng_configured)
    except SearchEgressPreconditionError as exc:
        return _unavailable_search(search_egress_error_message(exc), route_statuses, structured)
    include_local_knowledge = strict_bool(
        _config_get(config, "search.include_local_knowledge", False), False
    )
    if include_local_knowledge:
        route_statuses["local_knowledge"] = "not_searched"
    if not parallel_queries and not raw_query:
        return _unavailable_search("検索語が指定されていません。", route_statuses, structured)
    if not route_engines and not include_local_knowledge:
        message = (
            search_egress_error_message(
                SearchEgressPreconditionError("local_search_unavailable")
            ) if is_enterprise_profile() else "利用できる検索元が設定されていません。"
        )
        return _unavailable_search(message, route_statuses, structured)

    from .outbound_privacy_service import get_privacy_policy_context
    from .turn_context import get_turn_context

    turn = get_turn_context()
    privacy = get_privacy_policy_context()
    scope = {"actor_user_id": turn.user_id, "session_id": turn.session_id,
             "session_context": privacy.session_context, "project_metadata": privacy.project_metadata}

    last_query = normalized_query or raw_query
    last_sources: list[DeepResearchSource] = []
    merged_observations: dict[str, dict] = {}
    wikipedia_options = {"include_wikipedia_leads": True} if structured and "wikipedia" in route_engines else {}
    client_options = {"enable_exa": True} if "exa" in route_engines else {}
    if client_options:
        parallel_queries = parallel_queries[:1]

    async def _search_one(search_query: str) -> tuple[DeepResearchSearchClient, list[DeepResearchSource] | BaseException]:
        client = DeepResearchSearchClient(config=config, timeout_seconds=10.0, **client_options)
        try:
            res = await client.search(
                search_query,
                engines=route_engines,
                max_results_per_engine=retrieve_results,
                include_local_knowledge=include_local_knowledge,
                project_id=turn.project_id or _config_get(config, "search.project_id", None),
                **wikipedia_options,
                **{key: value for key, value in scope.items() if value is not None},
            )
            return client, res
        except BaseException as exc:
            return client, exc

    if len(parallel_queries) > 1:
        # Parallel multi-query search (e.g. Japanese + English technical query).
        outcomes = await asyncio.gather(*(_search_one(q) for q in parallel_queries))
        collected: list[DeepResearchSource] = []
        first_fatal: BaseException | None = None
        any_success = False
        for client_obj, outcome in outcomes:
            for eng, obs in getattr(client_obj, "_engine_observations", {}).items():
                if eng not in merged_observations or obs.get("reachability") == "ready":
                    merged_observations[eng] = obs
            if isinstance(outcome, BaseException):
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
                if isinstance(outcome, (DeepResearchProviderError, DeepResearchTransportError)):
                    if not getattr(client_obj, "_engine_observations", {}) and first_fatal is None:
                        first_fatal = outcome
                elif first_fatal is None:
                    first_fatal = outcome
            else:
                any_success = True
                collected.extend(outcome)
        if not any_success and first_fatal is not None:
            if isinstance(first_fatal, (DeepResearchProviderError, DeepResearchTransportError)):
                if first_fatal.code in {"egress_unreachable", "provider_invalid"}:
                    return _unavailable_search(
                        search_egress_error_message(SearchEgressPreconditionError(first_fatal.code)),
                        route_statuses,
                        structured,
                    )
            raise first_fatal
        last_sources = DeepResearchSearchClient(config=config)._dedupe(collected)
    else:
        candidates = [
            candidate
            for candidate in dict.fromkeys([normalized_query, raw_query])
            if candidate
        ]
        if client_options:
            candidates = candidates[:1]
        for candidate in candidates:
            client_obj, outcome = await _search_one(candidate)
            merged_observations.update(getattr(client_obj, "_engine_observations", {}))
            if isinstance(outcome, BaseException):
                if isinstance(outcome, asyncio.CancelledError):
                    raise outcome
                if isinstance(outcome, (DeepResearchProviderError, DeepResearchTransportError)):
                    if not getattr(client_obj, "_engine_observations", {}):
                        if outcome.code in {"egress_unreachable", "provider_invalid"}:
                            return _unavailable_search(
                                search_egress_error_message(SearchEgressPreconditionError(outcome.code)),
                                route_statuses,
                                structured,
                            )
                        raise outcome
                    last_sources = []
                else:
                    raise outcome
            else:
                last_sources = outcome
            last_query = candidate
            if last_sources:
                break

    # Page edits and aggregator timestamps cannot satisfy freshness conditions
    # for the facts on a Wikipedia page.
    last_sources = [
        replace(source, published_at=None) if source.published_at and _is_wikipedia_source(source) else source
        for source in last_sources
    ]

    site_scopes = explicit_conditions(str(query or ""), include_site_paths=True)["site_scopes"]
    pre_fetch_sources = last_sources
    if site_scopes:
        pre_fetch_sources = [source for source in last_sources if matches_site_scope(source.url, site_scopes)]

    enriched_sources = await _enrich_sources_with_acquisition(str(query or ""), pre_fetch_sources, config)
    rerank_inputs = _rerank_candidates_with_excerpts(enriched_sources)
    ranking = await rerank_results(str(query or ""), rerank_inputs, config)
    # Map reranked positions back to the enriched source instances (preserving
    # object identity for score lookup).
    id_map = {id(inp): src for inp, src in zip(rerank_inputs, enriched_sources)}
    ranked_sources = [id_map.get(id(item), item) for item in ranking.sources]
    mapped_scores = {
        id(id_map.get(item_id, item_id)): score
        for item_id, score in ranking.scores.items()
    }
    ranking = replace(ranking, sources=ranked_sources, scores=mapped_scores)

    eligible = ranking.sources
    if site_scopes:
        eligible = [source for source in eligible if matches_site_scope(source.url, site_scopes)]
    site_miss = bool(site_scopes and not eligible and any(source.url for source in last_sources))
    sources = eligible[:max_results]
    shown_sources = [source for source in sources if source.url] if structured else sources
    coverage, message = _search_coverage(
        shown_sources, last_sources, route_statuses, merged_observations,
    )
    def render(selected):
        return format_local_search_results(
            last_query, selected, coverage=coverage, message=message, ranking=ranking, structured=structured,
            site_miss=site_miss, config=config,
        )

    return render(sources)


def _run_async(coro_factory):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    import concurrent.futures

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    # The synchronous tool bridge may be called from an active event loop.
    # Carry the request-local privacy/permission ContextVars into the worker
    # thread instead of silently reverting to process defaults.
    context = contextvars.copy_context()
    future = executor.submit(context.run, lambda: asyncio.run(coro_factory()))
    try:
        return future.result(timeout=45)
    finally:
        if not future.done():
            future.cancel()
        # Do not wait for a provider coroutine that ignored cancellation; the
        # caller must receive a bounded, sanitized failure.  The underlying
        # request still has its own finite HTTP timeout and settles in the
        # background.
        executor.shutdown(wait=False, cancel_futures=True)


def local_web_search(query: str, config: Any = None, *, structured: bool = False) -> str | dict:
    options = {"structured": True} if structured else {}
    return _run_async(lambda: local_web_search_async(query, config, **options))
