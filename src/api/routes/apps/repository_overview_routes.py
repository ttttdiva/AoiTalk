"""Owner-scoped, read-only repository overview and explicit standard changes."""
import asyncio
from uuid import UUID
from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, Field
from src.services.app_repository_service import RepositoryRegistry, RepositoryError
from src.services.app_repository_standard import RepositoryStandard, StandardError

class Commands(BaseModel):
    setup: str
    start: str
    verify: str

class SharedResource(BaseModel):
    path: str
    use: str

class Config(BaseModel):
    version: int
    commands: Commands
    logs: str
    integration_branch: str
    shared_resources: list[SharedResource]
    app_manifest: str

class Overview(BaseModel):
    config: Config
    documents: list[str]
    logs: list[str]
    app_manifest_exists: bool
    app_id: UUID | None
    default_branch: str | None
    push_after_merge: bool

class Content(BaseModel):
    path: str
    content: str

class Proposal(BaseModel):
    expected_hash: str | None
    diff: str

class Preview(BaseModel):
    items: dict[str, Proposal]

class ApplyRequest(Preview):
    selected: list[str] = Field(max_length=32)

class ApplyResult(BaseModel):
    applied: list[str]
    failed: dict[str, str]

def register_repository_overview_routes(router, context, workspace_root=None):
    async def invoke(request, repository_id, action):
        user = await context.current_user(request)
        session = await context.get_db_manager().get_session()
        try:
            registry = RepositoryRegistry(session, context.user_id(user), workspace_root)
            try:
                item = await registry.get(repository_id)
            except RepositoryError as exc:
                raise HTTPException(404, 'リポジトリが見つかりません') from exc
            if item.kind != 'app' and str(user.get('role', '')).lower() != 'admin':
                raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
            path = await registry.resolve(repository_id)
            standard = await asyncio.to_thread(RepositoryStandard, path)
            return await asyncio.to_thread(action, standard, item)
        except (RepositoryError, StandardError) as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            await session.close()

    @router.get('/api/apps/repositories/{repository_id}/overview', response_model=Overview)
    async def overview(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        def load(s, item):
            config = s.read_config()
            try:
                s._read(config['app_manifest'])
                exists = True
            except StandardError:
                exists = False
            return dict(
                config=config, documents=s.list_documents(), logs=s.list_logs(), app_manifest_exists=exists,
                app_id=item.app_id, default_branch=item.default_branch,
                push_after_merge=item.push_after_merge,
            )
        return await invoke(request, repository_id, load)

    @router.get('/api/apps/repositories/{repository_id}/document', response_model=Content)
    async def document(repository_id: UUID, request: Request, path: str, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda s, item: {'path': path, 'content': s.read_document(path)})

    @router.get('/api/apps/repositories/{repository_id}/log', response_model=Content)
    async def log(repository_id: UUID, request: Request, path: str, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda s, item: {'path': path, 'content': s.read_log(path)})

    @router.post('/api/apps/repositories/{repository_id}/standard/preview', response_model=Preview)
    async def preview(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda s, item: {'items': s.preview()})

    @router.post('/api/apps/repositories/{repository_id}/standard/apply', response_model=ApplyResult)
    async def apply(repository_id: UUID, payload: ApplyRequest, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda s, item: s.apply({k: v.model_dump() for k, v in payload.items.items()}, payload.selected))
