"""Repository dashboard and detail, backed by one work projection."""
from typing import Any, Literal
from uuid import UUID
from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict, field_validator
from src.services.app_repository_service import RepositoryError, RepositoryRegistry
from src.services.app_repository_work_items import project_work


class CloseRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    state: Literal['investigation_only', 'no_change_needed', 'cancelled']
    reason: str

    @field_validator('reason')
    @classmethod
    def nonempty_reason(cls, value):
        if not value.strip():
            raise ValueError('理由が必要です')
        return value.strip()


class GitFile(BaseModel):
    code: str
    path: str

class GitStatus(BaseModel):
    available: bool
    clean: bool | None
    dirty: bool | None
    branch: str | None
    revision: str | None
    files: list[GitFile] | None

class Commit(BaseModel):
    sha: str
    author: str
    date: str
    subject: str

class ChangeEntry(BaseModel):
    path: str
    old_path: str | None
    binary: bool
    additions: int | None
    deletions: int | None

class CommittedChange(BaseModel):
    target_sha: str
    source_sha: str
    base_sha: str
    ahead: int
    behind: int
    files: int
    additions: int
    deletions: int
    binary_files: int
    entries: list[ChangeEntry]

class CardWork(BaseModel):
    id: str
    title: str
    status: str
    state: str
    reason: str | None
    branch: str | None
    worktree: str | None
    agent_name: str
    committed_change: CommittedChange | None = None
    diff: str | None
    dirty: bool | None
    result_summary: str | None = None

class ExternalWork(BaseModel):
    id: str
    agent_name: str | None
    state: str
    summary: str | None
    branch: str
    worktree: str | None
    reviewed_sha: str | None
    verification: str | None
    committed_change: CommittedChange | None = None
    diff: str | None
    dirty: bool | None

class WorkItem(BaseModel):
    id: str
    task_id: str | None
    title: str | None
    task_status: str | None
    project_id: str | None = None
    knowledge_node_id: str | None = None
    cards: list[CardWork]
    external_work: list[ExternalWork]

class Counts(BaseModel):
    total: int
    states: dict[str, int]

class RepositoryWork(BaseModel):
    id: str
    name: str
    path: str
    kind: str
    source: str
    manual: bool
    parent_id: UUID | None = None
    parent_path: str | None = None
    app_id: UUID | None = None
    default_branch: str | None = None
    push_after_merge: bool
    scan_error: str | None = None
    status: GitStatus
    latest_commit: Commit | None
    items: list[WorkItem]
    counts: Counts

class ParentGroup(BaseModel):
    id: UUID
    name: str
    path: str
    scan_error: str | None = None
    excluded_count: int

class Dashboard(BaseModel):
    parents: list[ParentGroup] = []
    repos: list[RepositoryWork]
    counts: Counts

def register_work_items_routes(router, context, workspace_root=None):
    async def load(request, repository_id=None, state=None):
        user = await context.current_user(request)
        owner = context.user_id(user)
        admin = str(user.get('role', '')).lower() == 'admin'
        session = await context.get_db_manager().get_session()
        try:
            registry = RepositoryRegistry(session, owner, workspace_root)
            if repository_id is None:
                repos = await registry.list(include_external=admin)
            else:
                repo = await registry.get(repository_id)
                if repo.kind != 'app' and not admin:
                    raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
                await registry.describe(repo)
                repos = [repo]
            result = await project_work(session, owner, user.get('role'), repos, workspace_root, detail=repository_id is not None)
            await session.commit()
            if repository_id is not None:
                if not result:
                    raise HTTPException(404, 'リポジトリが見つかりません')
                return result[0]
            states = {}
            for repo in result:
                for state_name, count in repo['counts']['states'].items():
                    states[state_name] = states.get(state_name, 0) + count
            counts = {'total': sum(r['counts']['total'] for r in result), 'states': states}
            if state:
                for repo in result:
                    repo['items'] = [item for item in repo['items'] if state in ({work.get('state') for work in item['cards'] + item['external_work']} | ({item['task_status']} if not item['cards'] and not item['external_work'] else set()))]
                result = [r for r in result if r['items']]
            return {'repos': result, 'counts': counts, 'parents': [{'id': r.id, 'name': r.name, 'path': r.path, 'scan_error': r.scan_error, 'excluded_count': getattr(r, 'excluded_count', 0)} for r in repos if r.kind == 'parent']}
        except RepositoryError as exc:
            await session.rollback()
            raise HTTPException(400, str(exc)) from exc
        finally:
            await session.close()

    @router.get('/api/apps/repositories/dashboard', response_model=Dashboard)
    async def dashboard(request: Request, state: str | None = None, _: None = Depends(context.require_auth_dependency)):
        return await load(request, state=state)

    @router.get('/api/apps/repositories/{repository_id}/work-items', response_model=RepositoryWork)
    async def detail(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await load(request, repository_id)
