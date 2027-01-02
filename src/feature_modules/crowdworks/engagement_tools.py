"""案件(応募先)の登録・評価・応募下書きの道具(個人版だけ)。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ...memory.models.operations import (
    _is_http_url_candidate,
    default_opportunity_title,
    safe_opportunity_title,
    sanitize_source_url,
)
from ...tools.core import ToolDefinition, tool
from ...tools.operations_direct import _effective_project_id, _invoke, _validate_text

# Keep model-facing source ingestion bounded below the service's hard limit.
# The service performs the authoritative validation again.
MAX_SOURCE_TEXT_BYTES = 2_000_000
MAX_SOURCE_URL_BYTES = 4_000
MAX_TITLE_BYTES = 1_000
MAX_MESSAGE_BYTES = 2_000_000


def _derive_title(title: str | None, source_url: str | None, source_text: str | None) -> str:
    candidate = _validate_text(title, "title", MAX_TITLE_BYTES) or ""
    if candidate.strip():
        return candidate
    url_value = (source_url or "").strip()
    if url_value:
        candidate = default_opportunity_title(url_value)
    else:
        # Derive a short label from the first non-empty source line.  This is
        # only persisted as the opportunity title and is independently bounded.
        candidate = next((line.strip() for line in (source_text or "").splitlines() if line.strip()), "Opportunity")
        if _is_http_url_candidate(candidate):
            candidate = default_opportunity_title(candidate)
    encoded = candidate.encode("utf-8")
    if len(encoded) > MAX_TITLE_BYTES:
        candidate = encoded[:MAX_TITLE_BYTES].decode("utf-8", "ignore").rstrip()
    return candidate or "Opportunity"


def _safe_opportunity(value: Mapping[str, Any]) -> dict[str, Any]:
    """Whitelist an opportunity without retaining its source body."""

    result = {
        key: value.get(key)
        for key in (
            "id",
            "owner_user_id",
            "project_id",
            "connection_id",
            "title",
            "source_url",
            "source_snapshot_hash",
            "source_hash",
            "source_untrusted",
            "status",
            "created_by",
            "created_at",
            "updated_at",
        )
        if key in value
    }
    raw_source_url = result.get("source_url")
    raw_source_text = value.get("source_text")
    if "source_url" in result:
        result["source_url"] = sanitize_source_url(raw_source_url)
    if "title" in result:
        result["title"] = safe_opportunity_title(
            result.get("title"),
            raw_source_url,
            raw_source_text,
        )
    return result


def _safe_evaluation(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value.get(key)
        for key in (
            "id",
            "opportunity_id",
            "owner_user_id",
            "project_id",
            "version",
            "estimated_effort_hours",
            "estimated_cost",
            "estimated_revenue",
            "fit",
            "risks",
            "missing_requirements",
            "summary",
            "evidence_refs",
            "created_by",
            "created_at",
        )
        if key in value
    }


def _safe_draft(value: Mapping[str, Any]) -> dict[str, Any]:
    """Expose draft identity/version/hash but not its application message."""

    return {
        key: value.get(key)
        for key in (
            "id",
            "opportunity_id",
            "owner_user_id",
            "project_id",
            "version",
            "offered_price",
            "currency",
            "delivery_estimate",
            "artifact_version_ids",
            "draft_hash",
            "created_by",
            "created_at",
        )
        if key in value
    }


def _safe_opportunity_detail(value: Mapping[str, Any]) -> dict[str, Any]:
    result = _safe_opportunity(value)
    evaluations = value.get("evaluations")
    if isinstance(evaluations, Sequence) and not isinstance(evaluations, (str, bytes, bytearray)):
        result["evaluations"] = [
            _safe_evaluation(item) for item in evaluations if isinstance(item, Mapping)
        ]
    drafts = value.get("drafts")
    if isinstance(drafts, Sequence) and not isinstance(drafts, (str, bytes, bytearray)):
        result["drafts"] = [_safe_draft(item) for item in drafts if isinstance(item, Mapping)]
    return result


@tool
async def operations_create_opportunity(
    source_url: Optional[str] = None,
    source_text: Optional[str] = None,
    title: Optional[str] = None,
    connection_id: Optional[str] = None,
    project_id: Optional[str] = None,
) -> dict[str, Any]:
    """Create an opportunity from bounded, untrusted user-supplied URL/text."""

    url_value = _validate_text(source_url, "source_url", MAX_SOURCE_URL_BYTES)
    text_value = _validate_text(source_text, "source_text", MAX_SOURCE_TEXT_BYTES)
    if not url_value and not text_value:
        raise ValueError("source_url or source_text is required")
    project_value = _effective_project_id(project_id)
    title_value = _derive_title(title, url_value, text_value)
    result = await _invoke(
        "create_opportunity",
        title=title_value,
        source_url=url_value,
        source_text=text_value,
        connection_id=connection_id,
        project_id=project_value,
    )
    safe = _safe_opportunity(result if isinstance(result, Mapping) else {})
    # Return a compact summary rather than source text.  The hash is retained
    # as the stable evidence identity for later evaluation/draft operations.
    return {
        "opportunity_id": safe.get("id"),
        "id": safe.get("id"),
        "project_id": safe.get("project_id"),
        "connection_id": safe.get("connection_id"),
        "title": safe.get("title"),
        "source_url": safe.get("source_url"),
        "source_snapshot_hash": safe.get("source_snapshot_hash") or safe.get("source_hash"),
        "status": safe.get("status"),
        "source_untrusted": True,
        "summary": "Opportunity created; source content is retained only as a hashed untrusted snapshot.",
    }


@tool
async def operations_record_evaluation(
    opportunity_id: str,
    estimated_effort_hours: Optional[float] = None,
    estimated_cost: Optional[float] = None,
    estimated_revenue: Optional[float] = None,
    fit: Optional[str] = None,
    risks: Optional[list[Any]] = None,
    missing_requirements: Optional[list[Any]] = None,
    summary: Optional[str] = None,
    evidence_refs: Optional[list[Any]] = None,
) -> dict[str, Any]:
    """Record the next immutable evaluation version for an opportunity."""

    result = await _invoke(
        "create_evaluation",
        opportunity_id=opportunity_id,
        estimated_effort_hours=estimated_effort_hours,
        estimated_cost=estimated_cost,
        estimated_revenue=estimated_revenue,
        fit=fit,
        risks=risks,
        missing_requirements=missing_requirements,
        summary=summary,
        evidence_refs=evidence_refs,
    )
    return _safe_evaluation(result if isinstance(result, Mapping) else {})


@tool
async def operations_create_application_draft(
    opportunity_id: str,
    message: str,
    offered_price: Optional[float] = None,
    currency: Optional[str] = None,
    delivery_estimate: Optional[str] = None,
    artifact_version_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Create a versioned application draft for an accessible opportunity."""

    message_value = _validate_text(message, "message", MAX_MESSAGE_BYTES, required=True)
    result = await _invoke(
        "create_draft",
        opportunity_id=opportunity_id,
        message=message_value,
        offered_price=offered_price,
        currency=currency,
        delivery_estimate=delivery_estimate,
        artifact_version_ids=artifact_version_ids,
    )
    safe = _safe_draft(result if isinstance(result, Mapping) else {})
    return {
        **safe,
        "draft_id": safe.get("id"),
        "summary": "Versioned application draft created; the message body is not included in durable tool output.",
    }


@tool
async def operations_get_opportunity(
    opportunity_id: str,
    include_versions: bool = True,
) -> dict[str, Any]:
    """Read accessible opportunity state and safe evaluation/draft versions."""

    result = await _invoke(
        "get_opportunity",
        opportunity_id=opportunity_id,
        include_versions=bool(include_versions),
    )
    return _safe_opportunity_detail(result if isinstance(result, Mapping) else {})


ENGAGEMENT_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    operations_create_opportunity,
    operations_record_evaluation,
    operations_create_application_draft,
    operations_get_opportunity,
)
