"""Project tables and encrypted row operations, using the shared project ACL transaction."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request

from ....services.project_records import ProjectRecords
from ...operations import Depends, Operations
from ._shared import TaskRouterContext
from .project_scope import _expected, _id, project_scope


class RecordTablePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=100000)


class RecordFieldPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str | None = Field(None, max_length=200)
    field_type: Literal["text", "long_text", "number", "date", "select", "multi_select",
                        "checkbox", "url", "file"] | None = None
    is_title: bool | None = None
    is_due: bool | None = None


class RecordValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    values: dict[str, Any] = Field(max_length=1000)
    schema_version: int | None = None


def register_record_routes(router: Operations, ctx: TaskRouterContext) -> None:
    auth = Depends(ctx.require_auth_dependency)
    scoped = project_scope(ctx, ProjectRecords)
    base = "/projects/{project_id}/records"
    table = base + "/{table_id}"

    @router.get(base)
    async def list_record_tables(request: Request, project_id: str, _auth=auth):
        async with scoped(request, project_id, write=False) as records:
            return await records.tables()

    @router.post(base, status_code=201)
    async def create_record_table(request: Request, project_id: str, payload: RecordTablePatch, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.create(payload)

    @router.get(table)
    async def get_record_table(request: Request, project_id: str, table_id: str,
                               offset: int = 0, limit: int | None = None, _auth=auth):
        async with scoped(request, project_id, write=False) as records:
            return await records.detail(_id(table_id, "table_id"), max(0, offset),
                                        None if limit is None else max(1, min(limit, 500)))

    @router.patch(table)
    async def edit_record_table(request: Request, project_id: str, table_id: str, payload: RecordTablePatch, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.change(_id(table_id, "table_id"), _expected(request),
                                        payload.model_dump(exclude_unset=True))

    @router.delete(table)
    async def delete_record_table(request: Request, project_id: str, table_id: str, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.change(_id(table_id, "table_id"), _expected(request), None)

    @router.post(table + "/fields", status_code=201)
    async def create_record_field(request: Request, project_id: str, table_id: str, payload: RecordFieldPatch, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.field(_id(table_id, "table_id"), None, None, payload.model_dump(exclude_unset=True))

    @router.patch(table + "/fields/{field_id}")
    async def edit_record_field(request: Request, project_id: str, table_id: str, field_id: str,
                                payload: RecordFieldPatch, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.field(_id(table_id, "table_id"), _id(field_id, "field_id"),
                                       _expected(request), payload.model_dump(exclude_unset=True))

    @router.delete(table + "/fields/{field_id}")
    async def delete_record_field(request: Request, project_id: str, table_id: str, field_id: str, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.field(_id(table_id, "table_id"), _id(field_id, "field_id"), _expected(request), None)

    @router.post(table + "/rows", status_code=201)
    async def create_record_row(request: Request, project_id: str, table_id: str, payload: RecordValues, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.row(_id(table_id, "table_id"), None, None, payload)

    @router.patch(table + "/rows/{row_id}")
    async def edit_record_row(request: Request, project_id: str, table_id: str, row_id: str,
                              payload: RecordValues, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.row(_id(table_id, "table_id"), _id(row_id, "row_id"), _expected(request), payload)

    @router.delete(table + "/rows/{row_id}")
    async def delete_record_row(request: Request, project_id: str, table_id: str, row_id: str, _auth=auth):
        async with scoped(request, project_id) as records:
            return await records.row(_id(table_id, "table_id"), _id(row_id, "row_id"), _expected(request), None)
