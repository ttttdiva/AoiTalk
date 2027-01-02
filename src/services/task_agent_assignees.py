"""Task responsibility references. These labels never create Agent authority."""

from __future__ import annotations

import re
from typing import Any

MAX_TASK_AGENT_ASSIGNEES = 20


def normalize_task_agent_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    if metadata is None or "agent_assignees" not in metadata:
        return metadata
    values = metadata["agent_assignees"]
    message = "Invalid agent assignees: provide source, id and display_name"
    if not isinstance(values, list) or len(values) > MAX_TASK_AGENT_ASSIGNEES:
        raise ValueError(message)
    result: dict[tuple[str, str], dict[str, str]] = {}
    for value in values:
        if not isinstance(value, dict) or not all(
            isinstance(value.get(key), str) for key in ("source", "id", "display_name")
        ):
            raise ValueError(message)
        source, worker_id, name = (value[key].strip() for key in ("source", "id", "display_name"))
        if (
            not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", source)
            or not 1 <= len(worker_id) <= 512
            or not 1 <= len(name) <= 160
            or re.search(r"[\x00-\x1f\x7f]", worker_id + name)
        ):
            raise ValueError(message)
        if source == "aoitalk":
            raise ValueError("Registered Agents must use AgentTaskAssignment")
        result[(source, worker_id)] = {"source": source, "id": worker_id, "display_name": name}
    return {**metadata, "agent_assignees": list(result.values())}


def task_agent_metadata_update(metadata: dict[str, Any]) -> dict[str, Any]:
    """Legacy editors cannot overwrite the reserved external-assignee field."""
    if set(metadata) == {"agent_assignees"}:
        return normalize_task_agent_metadata(metadata)
    return {key: value for key, value in metadata.items() if key != "agent_assignees"}
