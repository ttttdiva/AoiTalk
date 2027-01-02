"""Authenticated Task detail operations shared by the Web and native clients."""

from __future__ import annotations

from contextlib import asynccontextmanager

from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from src.api.operations import Depends, Operations
from src.services.task_management._shared import TaskManagementError
from src.services.task_management.tasks import _assert_generation_mutation_allowed

from ...datetime_utils import parse_utc_naive_datetime
from ...uuid_http import parse_uuid_or_400
from ._shared import TaskRouterContext


class NoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_updated_at: str | None = None


class DependencyRequest(NoteRequest):
    task_id: str
    depends_on_task_id: str


def _expected(value: str | None):
    if value is None:
        return None
    try:
        return parse_utc_naive_datetime(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "更新日時が不正です。") from exc


def register_task_relation_routes(router: Operations, ctx: TaskRouterContext) -> None:
    auth = ctx.require_auth_dependency

    @asynccontextmanager
    async def transaction(request: Request, *, write: bool):
        user_id, _ = await ctx.get_current_user(request)
        session = await ctx.get_db_manager().get_session()
        try:
            yield session, user_id
            if write:
                _assert_generation_mutation_allowed()
                await session.commit()
        except TaskManagementError as exc:
            await session.rollback()
            raise ctx.translate_service_error(exc) from exc
        finally:
            await session.close()

    @router.get("/task-dependencies")
    async def list_task_dependencies(
        request: Request, project_id: str | None = None, task_id: str | None = None, _auth=Depends(auth),
    ):
        from ....services.task_management.relations import list_edges

        filters = {}
        for key, value in (("task_id", task_id), ("project_id", project_id)):
            if len(request.query_params.getlist(key)) > 1:
                raise HTTPException(400, "対象範囲が重複しています。")
            if value is not None:
                filters[key] = parse_uuid_or_400(value, key)
        async with transaction(request, write=False) as (session, actor):
            return await list_edges(session, ctx.service, actor, **filters)

    @router.post("/task-dependencies", status_code=201)
    async def create_task_dependency(
        request: Request, payload: DependencyRequest, _auth=Depends(auth)
    ):
        from ....services.task_management.relations import create_edge

        async with transaction(request, write=True) as (session, actor):
            return await create_edge(
                session, ctx.service, actor,
                parse_uuid_or_400(payload.task_id, "task_id"),
                parse_uuid_or_400(payload.depends_on_task_id, "depends_on_task_id"),
                expected=_expected(payload.expected_updated_at),
            )

    @router.delete("/task-dependencies/{dependency_id}")
    async def delete_task_dependency(
        request: Request, dependency_id: str, _auth=Depends(auth)
    ):
        from ....services.task_management.relations import remove_edge

        async with transaction(request, write=True) as (session, actor):
            await remove_edge(
                session, ctx.service, actor,
                parse_uuid_or_400(dependency_id, "dependency_id"),
            )
            return {"success": True}

    async def open_note(request: Request, task_id: str, payload: NoteRequest | None, *, meeting: bool):
        from ....services.task_management.task_notes import open_task_note

        # Legacy clients send an empty POST. An explicitly supplied version is
        # checked on creation, not on replay of an existing link.
        payload = payload or NoteRequest()
        async with transaction(request, write=True) as (session, actor):
            return await open_task_note(
                session, ctx.service, actor, parse_uuid_or_400(task_id, "task_id"),
                meeting=meeting, expected=_expected(payload.expected_updated_at),
            )

    @router.post("/tasks/{task_id}/docs-node")
    async def create_task_docs_node(
        request: Request, task_id: str, payload: NoteRequest | None = None, _auth=Depends(auth),
    ):
        note = await open_note(request, task_id, payload, meeting=False)
        return JSONResponse(note, status_code=201 if note["created"] else 200)

    @router.post("/tasks/{task_id}/meeting-note")
    async def create_task_meeting_note(
        request: Request, task_id: str, payload: NoteRequest | None = None, _auth=Depends(auth),
    ):
        return await open_note(request, task_id, payload, meeting=True)
