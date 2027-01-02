"""HTTP parameters for bounded Task detail; the projections are shared with agents."""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from starlette.exceptions import HTTPException
from starlette.requests import Request

from ....services.task_management._shared import TaskManagementError
from ....services.task_management.read_projection import read_task_section
from ._shared import _parse_browse_scope


# The HTTP contract uses the original section set and response shapes.
_DETAIL_SECTIONS = {
    "task", "description", "metadata", "comments", "references",
    "activities", "occurrences", "time_entries",
}


def _query_int(
    request: Request,
    name: str,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    raw_values = request.query_params.getlist(name)
    if not raw_values:
        return default
    if len(raw_values) != 1:
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    try:
        value = int(raw_values[0])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {name}") from exc
    if value < minimum or (maximum is not None and value > maximum):
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    return value


async def get_task_section(
    session: Any,
    *,
    service: Any,
    user_id: UUID,
    task_id: UUID,
    request: Request,
    serialize_reference: Callable[..., Any],
    serialize_relation: Callable[..., Any],
) -> dict[str, Any]:
    section = request.query_params.get("section")
    if section not in _DETAIL_SECTIONS:
        raise HTTPException(status_code=400, detail="Invalid section")
    limit = _query_int(request, "limit", 50, 1, 100)
    offset = _query_int(request, "offset", 0, 0, None if section in {"description", "metadata"} else 10000)
    max_chars = _query_int(request, "max_chars", 4000, 1, 20000)
    browse_project_id, browse_space_id = _parse_browse_scope(request)
    try:
        return await read_task_section(
            session,
            service=service,
            user_id=user_id,
            task_id=task_id,
            section=section,
            limit=limit,
            offset=offset,
            max_chars=max_chars,
            fingerprint=request.query_params.get("fingerprint"),
            browse_project_id=browse_project_id,
            browse_space_id=browse_space_id,
            serialize_reference=serialize_reference,
            serialize_relation=serialize_relation,
        )
    except TaskManagementError as exc:
        if exc.detail and exc.detail.get("code") in {"fingerprint_required", "task_read_stale"}:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        raise
