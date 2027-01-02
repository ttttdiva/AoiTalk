"""Revision-pinned policy helpers for ordinary Agent-to-Agent delegation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .agent_revision_v2 import (
    revision_delegate_policy as _revision_delegate_policy,
    revision_model_overrides as _revision_model_overrides,
    revision_tool_ids as _revision_tool_ids,
)


def revision_has_new_delegate_policy(revision: Any) -> bool:
    """Return whether the immutable revision has both P2 policy projections."""

    return (
        _revision_tool_ids(revision) is not None
        and _revision_delegate_policy(revision) is not None
    )


def intersect_revision_tool_ids(
    caller_revision: Any,
    worker_revision: Any,
) -> list[str] | None:
    """Return the caller/worker tool-ID intersection for migrated revisions.

    ``None`` preserves the legacy capability-only surface when either pinned
    revision predates the additive P2 fields.
    """

    if not (
        revision_has_new_delegate_policy(caller_revision)
        and revision_has_new_delegate_policy(worker_revision)
    ):
        return None
    caller_tools = _revision_tool_ids(caller_revision) or []
    worker_tools = _revision_tool_ids(worker_revision) or []
    caller_allowed = {
        item.strip().casefold()
        for item in caller_tools
        if isinstance(item, str) and item.strip()
    }
    seen: set[str] = set()
    result: list[str] = []
    for item in worker_tools:
        if not isinstance(item, str) or not item.strip():
            continue
        normalized = item.strip().casefold()
        if normalized in caller_allowed and normalized not in seen:
            result.append(item.strip())
            seen.add(normalized)
    return result


def revision_allows_agent_delegate(
    caller_revision: Any,
    *,
    tool_name: str,
    target_agent_id: Any,
    target_agent_owner_id: Any,
    caller_agent_owner_id: Any,
    owner_user_id: Any,
) -> bool:
    """Check the exact invoked tool ID and the caller revision's target policy."""

    normalized_tool = str(tool_name or "").strip().casefold()
    if normalized_tool != "delegate":
        return False

    tool_ids = _revision_tool_ids(caller_revision)
    policy = _revision_delegate_policy(caller_revision)
    has_any_p2_projection = (
        tool_ids is not None
        or policy is not None
        or _revision_model_overrides(caller_revision) is not None
    )
    if not has_any_p2_projection:
        return True
    if tool_ids is None or policy is None:
        # A partially projected revision cannot establish exact tool or target
        # authority, so it must not fall back to the historical behavior.
        return False
    pinned_tool_ids = {
        item.strip().casefold()
        for item in tool_ids
        if isinstance(item, str) and item.strip()
    }
    if "delegate" not in pinned_tool_ids:
        return False

    agents = policy.get("agents")
    if agents == "any_owned":
        owner = str(owner_user_id or "").strip()
        return bool(owner) and (
            str(caller_agent_owner_id or "").strip() == owner
            and str(target_agent_owner_id or "").strip() == owner
        )
    if not isinstance(agents, list):
        return False
    target_id = str(target_agent_id or "").strip().casefold()
    return bool(target_id) and target_id in {
        str(item).strip().casefold()
        for item in agents
        if isinstance(item, str) and item.strip()
    }


__all__ = [
    "intersect_revision_tool_ids",
    "revision_allows_agent_delegate",
    "revision_has_new_delegate_policy",
]
