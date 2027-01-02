"""One authenticated transaction per project operation, including ACL recheck."""

from contextlib import asynccontextmanager
from uuid import UUID

from starlette.exceptions import HTTPException
from starlette.requests import Request

from ....services.task_management._shared import TaskManagementError
from ....services.task_management.tasks import _assert_generation_mutation_allowed
from ...datetime_utils import parse_utc_naive_datetime
from ...uuid_http import parse_uuid_or_400
from ._shared import TaskRouterContext


def _id(value: str, name: str) -> UUID:
    parsed = parse_uuid_or_400(value, name)
    if not parsed:
        raise HTTPException(400, f"Invalid {name}")
    return parsed


def _expected(request: Request, *, allow_new: bool = False):
    values = request.query_params.getlist("expected_updated_at")
    if not values:
        return None
    if len(values) != 1:
        raise HTTPException(400, "Invalid expected_updated_at")
    if allow_new and values[0] == "new":
        return "new"
    try:
        return parse_utc_naive_datetime(values[0])
    except (ValueError, OverflowError) as exc:
        raise HTTPException(400, "Invalid expected_updated_at") from exc


def project_scope(ctx: TaskRouterContext, service):
    @asynccontextmanager
    async def scoped(request: Request, raw: str, *, write: bool = True):
        actor, _ = await ctx.get_current_user(request)
        project_id = _id(raw, "project_id")
        session = await ctx.get_db_manager().get_session()
        try:
            await ctx.service.require_project_permission(
                session, project_id=project_id, user_id=actor, permission="write" if write else "read"
            )
            if write:
                await ctx.service._lock_project_acl_for_task_write(
                    session, project_ids=(project_id,), user_id=actor, require_read=True
                )
            yield service(session, project_id, actor)
            if write:
                _assert_generation_mutation_allowed()
                await session.commit()
        except TaskManagementError as exc:
            await session.rollback()
            raise ctx.translate_service_error(exc) from exc
        finally:
            await session.close()

    return scoped
