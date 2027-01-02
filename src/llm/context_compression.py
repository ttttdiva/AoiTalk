"""Lightweight model-context shaping for tool results.

This module intentionally keeps compression deterministic and local. It shapes
the payload sent back to the model while callers keep the original tool result
for UI, logging, retries, and grounding guards.
"""

from __future__ import annotations

import ast
import copy
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


DEFAULT_MIN_CHARS = 3000
DEFAULT_MAX_CHARS = 12000
DEFAULT_ERROR_PROTECT_CHARS = 8000

SEARCH_TOOLS = {
    "web_search",
    # edition:personal begin sns
    "x_search",
    "grok_x_search",
    # edition:personal end sns
    "knowledge_search",
    "knowledge_query",
    "search_past_chats",
}
STRUCTURED_QUERY_TOOLS = {
    "knowledge_query",
    "docs_query",
}
FILE_PREVIEW_TOOLS = {
    "read_file",
}
FILE_LISTING_TOOLS = {
    "search_files",
    "list_directory",
}
PROTECTED_LATEST_TOOLS = {
    "get_project_progress",
}
MEDIA_TOOL_NAMES = frozenset({"media_search", "media_read"})
MEDIA_TARGET_KINDS = frozenset({"media", "docs", "knowledge", "conversation"})

ERROR_MARKERS = (
    "error:",
    "tool not found:",
    "tool execution error:",
    "traceback",
    "exception",
    "fatal",
)
IMPORTANT_ROW_MARKERS = (
    "error",
    "failed",
    "fatal",
    "warning",
    "deadline",
    "due",
    "priority",
    "status",
    "url",
    "path",
    "date",
)

DATA_URL_RE = re.compile(
    r"(?P<prefix>['\"]data_url['\"]\s*:\s*)(?P<quote>['\"])data:[^'\"]+(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
DIRECT_DATA_URL_RE = re.compile(
    r"data:[a-z0-9.+-]+/[a-z0-9.+-]+;base64,[a-z0-9+/=\r\n]+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ContextCompressionPolicy:
    enabled: bool = False
    min_chars: int = DEFAULT_MIN_CHARS
    max_chars: int = DEFAULT_MAX_CHARS
    preserve_recent_tool_results: int = 2
    ccr_enabled: bool = False
    ccr_ttl_seconds: int = 1800
    strip_data_urls: bool = True
    protect_error_outputs_under_chars: int = DEFAULT_ERROR_PROTECT_CHARS
    protect_latest_project_progress: bool = True
    strategies: Mapping[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class CompressionResult:
    text: str
    original_chars: int
    compressed_chars: int
    strategy: str
    ccr_id: str | None = None
    reversible: bool = False


def context_compression_policy(
    config: Any,
    *,
    max_chars: int | None = None,
) -> ContextCompressionPolicy:
    configured_max = _parse_int(
        _config_get(config, "context_compression.tool_result_max_chars", None)
    )
    if configured_max is None:
        configured_max = _parse_int(
            _config_get(config, "context_compression.max_chars", None)
        )
    effective_max = configured_max or max_chars or DEFAULT_MAX_CHARS
    strategies = {
        "json": _config_bool(config, "context_compression.strategies.json", True),
        "log": _config_bool(config, "context_compression.strategies.log", True),
        "search": _config_bool(config, "context_compression.strategies.search", True),
        "file_preview": _config_bool(
            config,
            "context_compression.strategies.file_preview",
            True,
        ),
        "file_listing": _config_bool(
            config,
            "context_compression.strategies.file_listing",
            True,
        ),
        "text_head_tail": _config_bool(
            config,
            "context_compression.strategies.text_head_tail",
            True,
        ),
    }
    return ContextCompressionPolicy(
        enabled=_config_bool(config, "context_compression.enabled", False),
        min_chars=max(
            0,
            _parse_int(_config_get(config, "context_compression.min_chars", None))
            or DEFAULT_MIN_CHARS,
        ),
        max_chars=max(1, int(effective_max)),
        preserve_recent_tool_results=max(
            0,
            _parse_int(
                _config_get(
                    config,
                    "context_compression.protect.recent_tool_results",
                    None,
                )
            )
            or 2,
        ),
        ccr_enabled=_config_bool(config, "context_compression.ccr_enabled", False),
        ccr_ttl_seconds=max(
            1,
            _parse_int(_config_get(config, "context_compression.ccr_ttl_seconds", None))
            or 1800,
        ),
        strip_data_urls=_config_bool(config, "context_compression.strip_data_urls", True),
        protect_error_outputs_under_chars=max(
            0,
            _parse_int(
                _config_get(
                    config,
                    "context_compression.protect.error_outputs_under_chars",
                    None,
                )
            )
            or DEFAULT_ERROR_PROTECT_CHARS,
        ),
        protect_latest_project_progress=_config_bool(
            config,
            "context_compression.protect.latest_project_progress",
            True,
        ),
        strategies=strategies,
    )


def compact_media_tool_result(
    *,
    tool_name: str,
    output: str,
    max_chars: int | None,
) -> CompressionResult | None:
    """Keep media search/read results parseable while reducing only safe fields.

    ``media_search`` carries opaque ``read_args`` objects that are handed back
    to ``media_read``.  ``media_read`` carries source citations and URLs that
    must remain exact enough for grounding.  This public seam is shared by the
    normal model-result path and provider-specific overflow retries; callers
    must use the returned JSON as-is instead of applying a second clipper.

    ``None`` means that the value is not a recognized media contract (or is not
    a structured object), so the caller may use its ordinary fallback.
    """

    raw = str(output or "")
    payload = _parse_structured(raw)
    if not isinstance(payload, dict):
        return None

    resolved_name = str(tool_name or "").strip()
    if not resolved_name:
        resolved_name = _infer_media_tool_name(payload)
    elif resolved_name not in MEDIA_TOOL_NAMES:
        return None
    if resolved_name not in MEDIA_TOOL_NAMES:
        return None

    limit = _parse_int(max_chars)
    if limit is None or limit <= 0 or len(raw) <= limit:
        return CompressionResult(
            text=raw,
            original_chars=len(raw),
            compressed_chars=len(raw),
            strategy=f"{resolved_name}_structured",
        )

    if resolved_name == "media_search":
        text = _compact_media_search_payload(payload, limit)
    else:
        text = _compact_media_read_payload(payload, limit)
    return CompressionResult(
        text=text,
        original_chars=len(raw),
        compressed_chars=len(text),
        strategy=f"{resolved_name}_structured",
    )


def model_tool_result_payload(
    *,
    tool_name: str,
    output: str,
    user_input: str = "",
    max_chars: int | None = None,
    config: Any = None,
    legacy_clip: Callable[[str, int | None], str] | None = None,
) -> CompressionResult:
    """Build the tool-result payload sent to the model.

    The default-off path delegates to the caller's legacy clipper, so existing
    runtime behavior stays stable until the feature is explicitly enabled.
    """

    policy = context_compression_policy(config, max_chars=max_chars)
    clipper = legacy_clip or _legacy_clip
    raw = str(output or "")
    if tool_name in {"docs_overview", "docs_search", "docs_read"}:
        protocol = _compress_docs_protocol(raw, max_chars or policy.max_chars)
        if protocol is not None:
            return CompressionResult(text=protocol, original_chars=len(raw), compressed_chars=len(protocol),
                                     strategy="docs_protocol")
    if tool_name == "docs_read":
        document = _compress_docs_document_page(raw, max_chars or policy.max_chars)
        if document is not None:
            return CompressionResult(
                text=document, original_chars=len(raw), compressed_chars=len(document),
                strategy="docs_document_page",
            )
    media_limit = (
        max_chars
        if max_chars is not None and max_chars > 0
        else policy.max_chars if policy.enabled else None
    )
    media = compact_media_tool_result(
        tool_name=tool_name,
        output=raw,
        max_chars=media_limit,
    )
    if media is not None:
        return media
    if not policy.enabled:
        # Exact query metadata is a tool contract, including when optional
        # context compression is disabled. Never byte-clip a structured total.
        text = (
            _compress_structured_query(raw, user_input, max_chars)
            if tool_name in STRUCTURED_QUERY_TOOLS
            and max_chars and max_chars > 0 and len(raw) > max_chars
            else clipper(raw, max_chars)
        )
        return CompressionResult(
            text=text,
            original_chars=len(raw),
            compressed_chars=len(text),
            strategy="disabled",
        )
    return compress_tool_result_for_model(
        tool_name=tool_name,
        output=raw,
        user_input=user_input,
        max_chars=max_chars,
        config=config,
        policy=policy,
        legacy_clip=clipper,
    )


def compress_tool_result_for_model(
    *,
    tool_name: str,
    output: str,
    user_input: str,
    max_chars: int | None,
    config: Any = None,
    policy: ContextCompressionPolicy | None = None,
    legacy_clip: Callable[[str, int | None], str] | None = None,
) -> CompressionResult:
    policy = policy or context_compression_policy(config, max_chars=max_chars)
    clipper = legacy_clip or _legacy_clip
    target_chars = max(1, max_chars or policy.max_chars)
    raw = str(output or "")
    # Document pages contain exact source spans. Generic JSON ranking, URL
    # stripping or head/tail clipping would silently lose content and the
    # continuation contract, even when optional compression is disabled.
    if tool_name == "docs_read":
        document = _compress_docs_document_page(raw, target_chars)
        if document is not None:
            return CompressionResult(
                text=document, original_chars=len(raw), compressed_chars=len(document),
                strategy="docs_document_page",
            )
    media = compact_media_tool_result(
        tool_name=tool_name,
        output=raw,
        max_chars=target_chars,
    )
    if media is not None:
        return media
    source = raw
    stripped_data_url = False

    if policy.strip_data_urls:
        source, stripped_data_url = _strip_data_urls(source)

    fallback = (
        _compress_structured_query(source, user_input, target_chars)
        if tool_name in STRUCTURED_QUERY_TOOLS and len(source) > target_chars
        else clipper(source, target_chars)
    )
    protected = _protected_reason(tool_name, source, policy)
    if protected:
        return CompressionResult(
            text=fallback,
            original_chars=len(raw),
            compressed_chars=len(fallback),
            strategy=protected,
        )

    if len(source) <= policy.min_chars and len(source) <= target_chars:
        strategy = "data_url_stripped" if stripped_data_url else "below_threshold"
        return CompressionResult(
            text=fallback,
            original_chars=len(raw),
            compressed_chars=len(fallback),
            strategy=strategy,
        )

    strategy = "text_head_tail"
    candidate: str
    if tool_name in FILE_PREVIEW_TOOLS and _strategy_enabled(policy, "file_preview"):
        candidate = _compress_file_preview(source, target_chars)
        strategy = "file_preview"
    elif tool_name in FILE_LISTING_TOOLS and _strategy_enabled(policy, "file_listing"):
        candidate = _compress_json_like(source, user_input, target_chars)
        strategy = "file_listing"
    elif tool_name in STRUCTURED_QUERY_TOOLS:
        candidate = _compress_structured_query(source, user_input, target_chars)
        strategy = "structured_query"
    elif tool_name in SEARCH_TOOLS and _strategy_enabled(policy, "search"):
        candidate = _compress_search_output(source, user_input, target_chars)
        strategy = "search"
    elif _strategy_enabled(policy, "json") and _looks_like_structured(source):
        candidate = _compress_json_like(source, user_input, target_chars)
        strategy = "json"
    elif _strategy_enabled(policy, "log") and _looks_like_log(source):
        candidate = _compress_log_output(source, target_chars)
        strategy = "log"
    else:
        candidate = _compress_head_tail_text(source, target_chars, label="text")

    if stripped_data_url:
        strategy = f"{strategy}+data_url_stripped"
    return _accept_result(
        candidate=candidate,
        fallback=fallback,
        original=raw,
        source=source,
        strategy=strategy,
    )


def _infer_media_tool_name(payload: dict[str, Any]) -> str:
    """Infer a media contract only from stable, tool-specific fields."""

    success = payload.get("success")
    if type(success) is not bool:
        return ""

    results = payload.get("results")
    if isinstance(results, list):
        if any(
            isinstance(item, dict)
            and _is_media_read_args(item.get("read_args"))
            for item in results
        ):
            return "media_search"
        # Empty searches have no row-level read_args.  Require the result
        # aggregate and several coverage fields before treating an arbitrary
        # JSON list as the media search contract.
        if (
            {"total_count", "returned_count", "truncated", "complete"}
            <= payload.keys()
            and len(
                {
                    key
                    for key in (
                        "searched_scope",
                        "lane_status",
                        "query_sources",
                        "next_step",
                        "warnings",
                    )
                    if key in payload
                }
            )
            >= 2
        ):
            return "media_search"

    text = payload.get("text")
    if isinstance(text, str):
        target_kind = payload.get("target_kind")
        citation = payload.get("citation")
        locator = payload.get("locator")
        has_url = "original_url" in payload or "conversation_url" in payload
        if (
            target_kind in MEDIA_TARGET_KINDS
            and (
                isinstance(citation, dict)
                or isinstance(locator, dict)
                or bool(payload.get("unit_id"))
            )
        ):
            return "media_read"
        # The media target's read response has unit_id/source identifiers but
        # no target_kind; canonical Docs/Knowledge/Conversation responses have
        # citation plus an original/conversation URL.
        if (
            has_url
            and isinstance(citation, dict)
            and ("complete" in payload or "warnings" in payload)
        ):
            return "media_read"
        if (
            has_url
            and bool(payload.get("unit_id"))
            and bool(payload.get("source_kind"))
            and bool(payload.get("source_id"))
        ):
            return "media_read"
    return ""


def _is_media_read_args(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    target_kind = value.get("target_kind")
    scope = value.get("scope")
    if target_kind not in MEDIA_TARGET_KINDS or not isinstance(scope, str) or not scope:
        return False
    if target_kind == "media":
        return bool(value.get("unit_id"))
    locator = value.get("locator")
    citation = value.get("citation")
    expected_kind = {
        "docs": "docs_node",
        "knowledge": "knowledge_document",
        "conversation": "conversation_message",
    }[target_kind]
    return (
        isinstance(locator, dict)
        and locator.get("kind") == expected_kind
        and bool(locator.get("id"))
        and isinstance(citation, dict)
    )


def _compact_media_search_payload(payload: dict[str, Any], max_chars: int) -> str:
    """Reduce result count/snippets while preserving media_read handoff data."""

    original_results = payload.get("results")
    if not isinstance(original_results, list) or not original_results:
        # Error/no-results envelopes contain the authoritative status and
        # coverage explanation.  Minify only the JSON representation; never
        # generic-clip their messages or warnings into a partial contract.
        return _dump_media_json(payload)

    original_count = len(original_results)
    candidate_counts: list[int] = []
    for count in (original_count, 8, 4, 2, 1):
        bounded = max(1, min(original_count, count))
        if bounded not in candidate_counts:
            candidate_counts.append(bounded)

    last = _dump_media_json(payload)
    for result_count in candidate_counts:
        snippet_limits: list[int] = []
        for limit in (
            max(8, min(300, max_chars // max(4, result_count * 2))),
            max(8, min(160, max_chars // max(6, result_count * 3))),
            24,
            8,
            1,
        ):
            if limit not in snippet_limits:
                snippet_limits.append(limit)
        for snippet_limit in snippet_limits:
            compacted = copy.deepcopy(payload)
            compacted_results: list[Any] = []
            for result in original_results[:result_count]:
                if not isinstance(result, dict):
                    compacted_results.append(result)
                    continue
                item = copy.deepcopy(result)
                snippet = item.get("snippet")
                if isinstance(snippet, str) and len(snippet) > snippet_limit:
                    item["snippet"] = _clip_media_string(snippet, snippet_limit)
                    item["snippet_truncated"] = True
                compacted_results.append(item)
            compacted["results"] = compacted_results
            if "returned_count" in compacted:
                compacted["returned_count"] = len(compacted_results)
            if "truncated" in compacted:
                compacted["truncated"] = bool(compacted.get("truncated")) or (
                    len(compacted_results) < original_count
                )
            last = _dump_media_json(compacted)
            if len(last) <= max_chars:
                return last
    # An opaque locator/citation may be larger than the entire nominal budget;
    # keep the shortest valid contract rather than cutting JSON or read_args.
    return last


def _compact_media_read_payload(payload: dict[str, Any], max_chars: int) -> str:
    """Reduce only canonical read text while retaining source metadata."""

    original_text = payload.get("text")
    if not isinstance(original_text, str) or not original_text:
        # Error payloads and empty reads retain their complete status envelope.
        return _dump_media_json(payload)

    last = _dump_media_json(payload)
    text_limits: list[int] = []
    for limit in (
        max(8, max_chars // 2),
        max(8, max_chars // 4),
        24,
        8,
        1,
    ):
        if limit not in text_limits:
            text_limits.append(limit)
    for text_limit in text_limits:
        compacted = copy.deepcopy(payload)
        compacted["text"] = _clip_media_string(original_text, text_limit)
        shortened = len(original_text) > text_limit
        if shortened:
            compacted["text_truncated"] = True
            # A context-shortened body must never be presented as complete
            # source evidence, even when the producer omitted the field.
            compacted["complete"] = False
        last = _dump_media_json(compacted)
        if len(last) <= max_chars:
            return last
    return last


def _clip_media_string(value: str, limit: int) -> str:
    text = str(value or "")
    if limit <= 0 or len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1].rstrip() + "…"


def _compress_docs_document_page(raw: str, max_chars: int) -> str | None:
    try:
        page = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(page, dict) or page.get("schema") != "docs_read_projection.v1":
        return None
    if len(raw) <= max_chars:
        return raw
    if page.get("write_token") or page.get("view") == "edit":
        # Edit pagination is server-enforced.  Never synthesize a public
        # fingerprint/offset cursor or expose a write lease alongside source
        # content that was silently omitted from model context.  The prior
        # request token lets the model replay the same durable checkpoint.
        return json.dumps({"success": False, "error_code": "docs_edit_context_budget",
            "retry_target": page.get("root_id"), "retry_view": "edit",
            "retry_cursor": page.get("request_cursor", ""),
            "requires_larger_context_budget": True}, separators=(",", ":"))
    from ..services.docs_read_projection import _cursor

    segments = page.get("segments", [])
    if not isinstance(segments, list):
        return None
    kept = list(segments)
    while True:
        end = page["page_start"] + len(kept)
        reduced = {**page, "segments": kept, "page_end": end, "has_more": True,
                   "next_cursor": _cursor(page["read_fingerprint"], end),
                   "model_context_omitted_segments": len(segments) - len(kept)}
        if not kept:
            reduced["requires_larger_context_budget"] = True
        rendered = json.dumps(reduced, ensure_ascii=False, separators=(",", ":"))
        if len(rendered) <= max_chars or not kept:
            # Never clip the remaining cursor/coverage envelope into invalid
            # JSON. A very small model budget cannot safely carry this view.
            return rendered
        kept.pop()


def _compress_docs_protocol(raw: str, max_chars: int) -> str | None:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("schema") not in {"docs_coverage.v1", "docs_retrieval.v1", "docs_neighborhood.v1"}:
        return None
    if len(raw) <= max_chars:
        return raw
    if value["schema"] == "docs_coverage.v1":
        # Replaying this cursor at a smaller page budget restores the server
        # checkpoint. Never show the advance cursor without its evidence.
        return json.dumps({"success": False, "error_code": "docs_coverage_context_budget",
            "run_id": value["run_id"], "retry_cursor": value["request_cursor"],
            "retry_page_chars": max(6000, max_chars - 1000),
            "requires_larger_context_budget": max_chars < 7000}, separators=(",", ":"))
    if value["schema"] == "docs_neighborhood.v1":
        return json.dumps({"schema": "docs_neighborhood.v1", "root_id": value["root_id"],
            "links": value.get("links", [])[:10], "coverage_complete": False,
            "model_context_omitted": True, "next_action": "Read linked IDs explicitly with view='record'"},
            ensure_ascii=False, separators=(",", ":"))
    compact = {"schema": "docs_retrieval.v1", "hit_ids": value.get("hit_ids", []),
               "coverage_complete": False, "model_context_omitted": True,
               "coverage_note": value.get("coverage_note", ""),
               "next_action": "Use docs_read(view='record') on the hit IDs for complete content"}
    return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))


def _protected_reason(
    tool_name: str,
    source: str,
    policy: ContextCompressionPolicy,
) -> str:
    if (
        policy.protect_latest_project_progress
        and tool_name in PROTECTED_LATEST_TOOLS
    ):
        return "protected_project_progress"
    lowered = source.lstrip().casefold()
    if (
        len(source) <= policy.protect_error_outputs_under_chars
        and any(marker in lowered[:800] for marker in ERROR_MARKERS)
    ):
        return "protected_error"
    return ""


def _compress_file_preview(text: str, max_chars: int) -> str:
    value = _parse_structured(text)
    if not isinstance(value, dict):
        return _compress_head_tail_text(text, max_chars, label="file_preview")

    metadata_keys = (
        "path",
        "type",
        "extension",
        "mime_type",
        "size_bytes",
        "truncated",
        "success",
    )
    lines = ["[AoiTalk context compressed: file_preview]"]
    for key in metadata_keys:
        if key in value:
            lines.append(f"{key}: {value.get(key)}")
    content = value.get("content")
    if isinstance(content, str) and content:
        header = "\n".join(lines) + "\n\ncontent:\n"
        content_budget = max(200, max_chars - len(header))
        return header + _compress_head_tail_text(
            content,
            content_budget,
            label="file_content",
            include_header=False,
        )

    compact = {
        key: value[key]
        for key in metadata_keys
        if key in value
    }
    if "message" in value:
        compact["message"] = value["message"]
    return _limit_text(
        "\n".join(lines) + "\n\n" + _dump_json(compact),
        max_chars,
    )


def _compress_json_like(text: str, user_input: str, max_chars: int) -> str:
    value = _parse_structured(text)
    if value is None:
        return _compress_head_tail_text(text, max_chars, label="structured_text")
    compacted = _compact_structured_value(value, user_input)
    dumped = _dump_json(compacted)
    if len(dumped) <= max_chars:
        return dumped
    return _compress_head_tail_text(dumped, max_chars, label="json")


def _compress_structured_query(text: str, user_input: str, max_chars: int) -> str:
    """Keep source-reported query aggregates distinct from displayed rows."""

    if len(text) <= max_chars:
        return text
    value = _parse_structured(text)
    if not isinstance(value, dict):
        # Only the producer's fixed-position metadata line establishes exact
        # group counts. Rendered titles/fields may contain arbitrary newlines,
        # including text that looks like a count header.
        # JSON permits Unicode line separators inside strings; only the
        # producer's literal newline delimits the metadata envelope.
        lines = text.split("\n")
        if lines and re.match(r"^count=\d+\s+total_matches=", lines[0]):
            if len(lines) > 1 and lines[1].startswith("query_metadata="):
                try:
                    metadata = json.loads(lines[1][len("query_metadata="):])
                except (TypeError, ValueError):
                    metadata = None
                if isinstance(metadata, dict):
                    envelope = {
                        key: metadata[key] for key in (
                            "total_matches", "returned", "offset", "has_more",
                            "next_offset", "truncated", "order_by", "order", "group_by",
                        ) if key in metadata
                    }
                    groups = metadata.get("group_counts")
                    if isinstance(groups, dict):
                        envelope["groups"] = [
                            {"key": key, "count": count} for key, count in groups.items()
                        ]
                        envelope["group_total"] = len(groups)
                    envelope["items"] = [
                        {"excerpt": line[:400], "excerpt_truncated": len(line) > 400}
                        for line in lines[2:] if line.strip()
                    ]
                    return _compress_structured_query(
                        json.dumps(envelope, ensure_ascii=False), user_input, max_chars
                    )
            # Compatibility results without machine metadata have only one
            # trustworthy total header. Quote every later line as evidence.
            notice = "[Document excerpts only; group totals unavailable in this context.]"
            selected = [lines[0], notice]
            if len("\n".join(selected)) > max_chars:
                counts = re.findall(r"(?:^|\s)((?:count|total_matches)=\S+)", lines[0])
                compact_header = " ".join(counts)
                return compact_header if len(compact_header) <= max_chars else ""
            for line in lines[1:]:
                excerpt = "> " + line[:400]
                if len("\n".join([*selected, excerpt])) > max_chars:
                    break
                selected.append(excerpt)
            return "\n".join(selected)
        return _compress_head_tail_text(text, max_chars, label="structured_query")

    if not any(key in value for key in ("count", "total_matches", "total_count")):
        return _compress_json_like(text, user_input, max_chars)

    def dump(item: Any) -> str:
        return json.dumps(item, ensure_ascii=False, separators=(",", ":"), default=str)

    # Input property order must never decide whether a total survives. Keep
    # source pagination fields unchanged; model context is a separate window.
    metadata_keys = (
        "operation", "count", "total_matches", "total_count", "returned",
        "returned_count", "truncated", "has_more", "limit", "offset",
        "next_offset", "next_cursor", "order_by", "order", "group_by",
        "group_total", "total_groups", "group_semantics", "date_from", "date_to",
    )
    result = {key: value[key] for key in metadata_keys if key in value}
    failed = value.get("success") is False or bool(value.get("error"))
    if failed:
        result["success"] = False
        result["error"] = "Query failed; source totals may be unavailable."
    totals = [value[key] for key in ("total_matches", "total_count") if key in value]
    if not totals:
        totals = [value.get("count")]
    notice = {
        "rows_are_context_bounded": True,
        "source_counts_are_authoritative": not failed and all(
            isinstance(total, int) and not isinstance(total, bool) and total >= 0
            for total in totals
        ),
        "do_not_infer_count_from_displayed_rows": True,
    }
    result["_aoitalk_query_context"] = notice
    row_keys = [key for key in ("groups", "items", "documents") if isinstance(value.get(key), list)]
    for key in row_keys:
        result[key] = []
        result[f"{key}_omitted"] = len(value[key])

    if len(dump(result)) > max_chars:
        # Very small budgets still retain the authoritative counts before any
        # descriptive metadata. If even this cannot fit, return no partial JSON.
        result = {key: value[key] for key in ("count", "total_matches", "total_count", "group_total", "total_groups") if key in value}
        if failed:
            result["success"] = False
            result["error"] = "Query failed"
        if len(dump({**result, "rows_omitted": True})) <= max_chars:
            result["rows_omitted"] = True
        if len(dump(result)) > max_chars:
            return "null" if max_chars >= 4 else ""
        return dump(result)

    # Keep query order (especially timelines) and complete rows. Alias arrays
    # advance together, so items/documents cannot describe different pages.
    aliases = "items" in row_keys and "documents" in row_keys and value["items"] == value["documents"]
    for key in row_keys:
        if aliases and key == "documents":
            continue
        keys = ["items", "documents"] if aliases and key == "items" else [key]
        for index, row in enumerate(value[key]):
            for alias in keys:
                result[alias].append(row)
                result[f"{alias}_omitted"] = len(value[alias]) - index - 1
            if len(dump(result)) > max_chars:
                for alias in keys:
                    result[alias].pop()
                    result[f"{alias}_omitted"] += 1
                break
    return dump(result)


def _compress_search_output(text: str, user_input: str, max_chars: int) -> str:
    structured = _parse_structured(text)
    if structured is not None:
        return _compress_json_like(text, user_input, max_chars)

    lines = text.splitlines()
    query_terms = _query_terms(user_input)
    selected: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        lowered = line.casefold()
        if "http://" in lowered or "https://" in lowered:
            selected.append((index, line))
        elif query_terms and any(term in lowered for term in query_terms):
            selected.append((index, line))
        elif any(
            marker in lowered for marker in ("published", "date", "title", "source")
        ):
            selected.append((index, line))
    return _selected_lines_summary(
        label="search",
        lines=lines,
        selected=selected,
        max_chars=max_chars,
        first=8,
        last=8,
    )


def _compress_log_output(text: str, max_chars: int) -> str:
    lines = text.splitlines()
    selected = [
        (index, line)
        for index, line in enumerate(lines)
        if any(marker in line.casefold() for marker in ERROR_MARKERS)
    ]
    return _selected_lines_summary(
        label="log",
        lines=lines,
        selected=selected,
        max_chars=max_chars,
        first=10,
        last=20,
    )


def _selected_lines_summary(
    *,
    label: str,
    lines: list[str],
    selected: list[tuple[int, str]],
    max_chars: int,
    first: int,
    last: int,
) -> str:
    if len("\n".join(lines)) <= max_chars:
        return "\n".join(lines)
    keep: list[tuple[int, str]] = []
    keep.extend((index, line) for index, line in enumerate(lines[:first]))
    keep.extend(selected)
    tail_start = max(0, len(lines) - last)
    keep.extend(
        (tail_start + offset, line)
        for offset, line in enumerate(lines[tail_start:])
    )
    deduped = _dedupe_indexed_lines(keep)
    omitted = max(0, len(lines) - len(deduped))
    body = "\n".join(f"{index + 1}: {line}" for index, line in deduped)
    header = (
        f"[AoiTalk context compressed: {label}]\n"
        f"original_lines: {len(lines)}\n"
        f"omitted_lines: {omitted}\n\n"
    )
    return _limit_text(header + body, max_chars)


def _compress_head_tail_text(
    text: str,
    max_chars: int,
    *,
    label: str,
    include_header: bool = True,
) -> str:
    if len(text) <= max_chars:
        return text
    header = ""
    if include_header:
        header = (
            f"[AoiTalk context compressed: {label}]\n"
            f"original_chars: {len(text)}\n\n"
        )
    marker = "\n\n... [middle omitted for model context] ...\n\n"
    keep = max(0, max_chars - len(header) - len(marker))
    if keep <= 0:
        return text[:max_chars].rstrip()
    head = max(1, int(keep * 0.55))
    tail = max(1, keep - head)
    return header + text[:head].rstrip() + marker + text[-tail:].lstrip()


def _compact_structured_value(value: Any, user_input: str) -> Any:
    if isinstance(value, list):
        return _compact_list(value, user_input)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, list):
                compacted = _compact_list(item, user_input)
                result[key] = (
                    compacted.get("items", compacted)
                    if isinstance(compacted, dict)
                    else compacted
                )
                if isinstance(compacted, dict) and "_aoitalk_dropped" in compacted:
                    result[f"{key}_omitted"] = compacted["_aoitalk_dropped"]
            elif isinstance(item, dict):
                result[key] = _compact_structured_value(item, user_input)
            else:
                result[key] = item
        return result
    return value


def _compact_list(items: list[Any], user_input: str, max_items: int = 20) -> dict[str, Any]:
    if len(items) <= max_items:
        return {"items": items}

    query_terms = _query_terms(user_input)
    selected: list[tuple[int, Any]] = []
    selected.extend((index, item) for index, item in enumerate(items[:3]))
    tail_start = max(0, len(items) - 3)
    selected.extend(
        (tail_start + offset, item)
        for offset, item in enumerate(items[tail_start:])
    )
    for index, item in enumerate(items):
        item_text = _item_search_text(item)
        lowered = item_text.casefold()
        if query_terms and any(term in lowered for term in query_terms):
            selected.append((index, item))
        elif any(marker in lowered for marker in ("error", "failed", "fatal", "warning")):
            selected.append((index, item))
    for index, item in enumerate(items):
        item_text = _item_search_text(item)
        lowered = item_text.casefold()
        if any(marker in lowered for marker in IMPORTANT_ROW_MARKERS):
            selected.append((index, item))

    keep = sorted(_dedupe_indexed_items_preserve_order(selected)[:max_items])
    dropped = max(0, len(items) - len(keep))
    return {
        "items": [item for _, item in keep],
        "_aoitalk_dropped": {
            "count": dropped,
            "hint": "Rows omitted for model context.",
        },
    }


def _strip_data_urls(text: str) -> tuple[str, bool]:
    structured = _parse_structured(text)
    if structured is not None:
        stripped, changed = _remove_data_urls(structured)
        if changed:
            return _dump_json(stripped), True

    changed = False

    def replace_keyed(match: re.Match[str]) -> str:
        nonlocal changed
        changed = True
        return (
            f"{match.group('prefix')}{match.group('quote')}"
            "<omitted for model context>"
            f"{match.group('quote')}"
        )

    value = DATA_URL_RE.sub(replace_keyed, text)
    if DIRECT_DATA_URL_RE.search(value):
        changed = True
        value = DIRECT_DATA_URL_RE.sub("<data_url omitted for model context>", value)
    return value, changed


def _remove_data_urls(value: Any) -> tuple[Any, bool]:
    if isinstance(value, dict):
        changed = False
        result: dict[Any, Any] = {}
        for key, item in value.items():
            if str(key) == "data_url":
                result[key] = "<omitted for model context>"
                changed = True
            else:
                result[key], item_changed = _remove_data_urls(item)
                changed = changed or item_changed
        return result, changed
    if isinstance(value, list):
        changed = False
        result = []
        for item in value:
            stripped, item_changed = _remove_data_urls(item)
            result.append(stripped)
            changed = changed or item_changed
        return result, changed
    if (
        isinstance(value, str)
        and value.startswith("data:")
        and ";base64," in value[:120]
    ):
        return "<omitted for model context>", True
    return value, False


def _accept_result(
    *,
    candidate: str,
    fallback: str,
    original: str,
    source: str,
    strategy: str,
) -> CompressionResult:
    text = candidate.strip()
    if not text:
        text = fallback
        strategy = "fallback_empty"
    elif len(text) >= len(source):
        text = fallback
        strategy = "fallback_inflation"
    return CompressionResult(
        text=text,
        original_chars=len(original),
        compressed_chars=len(text),
        strategy=strategy,
    )


def _limit_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return _compress_head_tail_text(
        text,
        max_chars,
        label="text",
        include_header=False,
    )


def _parse_structured(text: str) -> Any:
    value = text.strip()
    if not value:
        return None
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    try:
        return json.loads(value)
    except Exception:
        pass
    try:
        return ast.literal_eval(value)
    except Exception:
        return None


def _looks_like_structured(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("{") or stripped.startswith("[")


def _looks_like_log(text: str) -> bool:
    lowered = text.casefold()
    if "\n" not in text:
        return False
    return (
        any(marker in lowered for marker in ERROR_MARKERS)
        or len(text.splitlines()) > 40
    )


def _query_terms(user_input: str) -> set[str]:
    terms = {
        token.casefold()
        for token in re.findall(r"[\w./:-]{3,}", str(user_input or ""))
    }
    return {term for term in terms if not term.isdigit()}


def _item_search_text(item: Any) -> str:
    if isinstance(item, (dict, list)):
        return _dump_json(item)
    return str(item)


def _dedupe_indexed_lines(items: list[tuple[int, str]]) -> list[tuple[int, str]]:
    seen: set[int] = set()
    result: list[tuple[int, str]] = []
    for index, line in sorted(items, key=lambda entry: entry[0]):
        if index in seen:
            continue
        seen.add(index)
        result.append((index, line))
    return result


def _dedupe_indexed_items_preserve_order(
    items: list[tuple[int, Any]]
) -> list[tuple[int, Any]]:
    seen: set[int] = set()
    result: list[tuple[int, Any]] = []
    for index, item in items:
        if index in seen:
            continue
        seen.add(index)
        result.append((index, item))
    return result


def _dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _dump_media_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _strategy_enabled(policy: ContextCompressionPolicy, strategy: str) -> bool:
    return bool(policy.strategies.get(strategy, True))


def _legacy_clip(text: str, max_chars: int | None) -> str:
    if not max_chars or max_chars <= 0 or len(text) <= max_chars:
        return text
    suffix = "\n... (truncated to fit the model context budget)"
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if isinstance(config, dict):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value
    getter = getattr(config, "get", None)
    if callable(getter):
        return getter(key, default)
    return default


def _config_bool(config: Any, key: str, default: bool) -> bool:
    value = _config_get(config, key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().casefold()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return bool(value) if value is not None else default


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
