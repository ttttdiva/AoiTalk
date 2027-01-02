"""HTTP contracts for the Apps repository registry."""
import asyncio
from pathlib import Path
from typing import Literal
from uuid import UUID
from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, Field
from src.services.app_repository_service import RepositoryRegistry, RepositoryError, read_git_status
from src.memory.models.app_repositories import AppRepository, AppRepositoryParent
from sqlalchemy import select


class RepositoryCreate(BaseModel):
    kind: Literal['external', 'parent']
    path: str


class RepositoryUpdate(BaseModel):
    default_branch: str | None = None
    push_after_merge: bool | None = None

class ChildUpdate(BaseModel):
    excluded: bool

class ChildResponse(BaseModel):
    id: UUID
    name: str
    path: str
    excluded: bool


class RepositoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    owner_user_id: UUID
    kind: str
    path: str
    app_id: UUID | None
    archived: bool
    manual: bool
    default_branch: str | None
    push_after_merge: bool
    source: str
    parent_id: UUID | None
    parent_path: str | None
    name: str
    scan_error: str | None


def register_repository_routes(router, context, workspace_root=None, *, get_app_config=None):
    async def actor(request):
        user = await context.current_user(request)
        return user

    async def delegating_owner(request):
        # Resolve a signed session or bearer independently of the internal proxy identity.
        scope = {**request.scope, 'headers': [
            (key, value) for key, value in request.scope['headers']
            if key.lower() != b'x-internal-auth' and not key.lower().startswith(b'x-forwarded-')
        ]}
        try:
            user = await actor(Request(scope))
        except HTTPException as exc:
            if exc.status_code == 401:
                return None
            raise
        if (
            user.get('_authority_source') not in {'web_session', 'bearer'}
            or user.get('is_agent')
            or any(user.get(key) not in (None, '', 'human', 'user') for key in ('actor_type', 'principal_kind'))
        ):
            return None
        return context.user_id(user)

    async def invoke(request, action):
        user = await actor(request)
        owner = context.user_id(user)
        admin = str(user.get('role', '')).lower() == 'admin'
        session = await context.get_db_manager().get_session()
        try:
            reg = RepositoryRegistry(session, owner, workspace_root, config=get_app_config() if get_app_config else None)
            result = await action(reg, session, admin)
            if isinstance(result, list):
                for item in result:
                    if isinstance(item, AppRepository):
                        await reg.describe(item)
            elif hasattr(result, 'kind'):
                await reg.describe(result)
            await session.commit()
            return result
        except RepositoryError as e:
            await session.rollback()
            raise HTTPException(400, str(e)) from e
        finally:
            await session.close()

    @router.get('/api/apps/repositories', response_model=list[RepositoryResponse])
    async def list_repositories(request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            return await reg.list(include_external=admin)
        return await invoke(request, action)

    @router.post('/api/apps/repositories', response_model=RepositoryResponse)
    async def create_repository(payload: RepositoryCreate, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            if not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            return await reg.register(payload.kind, payload.path)
        return await invoke(request, action)

    @router.get('/api/apps/repositories/{repository_id}', response_model=RepositoryResponse)
    async def get_repository(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            await reg.sync_apps()
            item = await reg.get(repository_id)
            if item.kind != 'app' and not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            return item
        return await invoke(request, action)

    @router.get('/api/apps/repositories/{repository_id}/status')
    async def repository_status(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            item = await reg.get(repository_id)
            if item.kind != 'app' and not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            path = await reg.resolve(repository_id)
            return await asyncio.to_thread(read_git_status, path)
        return await invoke(request, action)

    @router.patch('/api/apps/repositories/{repository_id}', response_model=RepositoryResponse)
    async def update_repository(repository_id: UUID, payload: RepositoryUpdate, request: Request, _: None = Depends(context.require_auth_dependency)):
        changes = payload.model_dump(exclude_unset=True)

        async def action(reg, session, admin):
            item = await reg.get(repository_id, for_update=True)
            if item.kind != 'app' and not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            return await reg.patch(item, changes)
        return await invoke(request, action)

    @router.delete('/api/apps/repositories/{repository_id}')
    async def delete_repository(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            if not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            await reg.delete(repository_id)
            return {'success': True}
        return await invoke(request, action)

    @router.post('/api/apps/repositories/{repository_id}/rescan', response_model=RepositoryResponse)
    async def rescan_repository(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            if not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            return await reg.rescan(repository_id)
        return await invoke(request, action)

    @router.get('/api/apps/repositories/{parent_id}/children', response_model=list[ChildResponse])
    async def children(parent_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            if not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            await reg.rescan(parent_id)
            rows = (await session.execute(select(AppRepository, AppRepositoryParent).join(AppRepositoryParent, AppRepositoryParent.repository_id == AppRepository.id).where(AppRepositoryParent.parent_id == parent_id, AppRepository.owner_user_id == reg.owner).order_by(AppRepository.path))).all()
            return [dict(id=item.id, name=Path(item.path).name, path=item.path, excluded=link.excluded) for item, link in rows]
        return await invoke(request, action)

    @router.patch('/api/apps/repositories/{parent_id}/children/{child_id}', response_model=ChildResponse)
    async def update_child(parent_id: UUID, child_id: UUID, payload: ChildUpdate, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(reg, session, admin):
            if not admin:
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            child, link, path = await reg.validate_child(parent_id, child_id)
            link.excluded = payload.excluded
            return dict(id=child.id, name=path.name, path=str(path), excluded=link.excluded)
        return await invoke(request, action)

    from .external_work_routes import register_external_work_routes
    register_external_work_routes(router, context, workspace_root)
