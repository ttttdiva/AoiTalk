"""Owner-scoped reports joined to read-only Git discovery."""
import asyncio
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4
import re

from src.api.operations import Depends
from starlette.exceptions import HTTPException
from starlette.requests import Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from src.api.routes.apps.work_items_routes import CloseRequest, CommittedChange
from src.services.app_repository_integration import AppRepositoryIntegration
from src.memory.models.app_external_work import AppExternalWork
from src.memory.models.tasks import Task
from src.memory.models import Project, ProjectMember
from src.memory.project_repository import ProjectRepository
from src.services.app_external_work import discover_external_work
from src.services import app_external_work_reporting as reporting
from src.services.app_external_work_reporting import result, stable_id
from src.services.app_repository_service import RepositoryError, RepositoryRegistry


class ExternalWorkReport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    branch: str
    worktree: str | None = None
    task_id: UUID | None = None
    agent: str | None = None
    state: Literal['working', 'implemented', 'awaiting_integration'] = 'working'
    summary: str | None = None
    reviewed_sha: str | None = None
    verification: str | None = None


class ExternalWorkLink(BaseModel):
    task_id: UUID | None


class CandidateTask(BaseModel):
    id: UUID
    title: str
    project_id: UUID


class ExternalWorkResult(BaseModel):
    id: UUID | None = None
    repo_id: UUID
    owner_user_id: UUID
    branch: str | None
    worktree: str | None
    identity: str | None = None
    task_id: UUID | None = None
    agent: str | None = None
    state: str | None = None
    summary: str | None = None
    reviewed_sha: str | None = None
    verification: str | None = None
    operation_json: dict | None = None
    updated_at: datetime | None = None
    candidate_tasks: list[CandidateTask] = []
    card_owned: bool = False
    target: bool = False
    primary: bool
    detached: bool
    dirty: bool | None
    sha: str | None
    committed_at: str | None
    author: str | None
    commit_summary: str | None
    diff_stat: str
    committed_change: CommittedChange | None = None


def register_external_work_routes(router, context, workspace_root=None):
    async def invoke(request, repository_id, action):
        user = await context.current_user(request)
        if str(user.get('role', '')).lower() != 'admin':
            raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
        owner = context.user_id(user)
        session = await context.get_db_manager().get_session()
        try:
            registry = RepositoryRegistry(session, owner, workspace_root)
            rows = await reporting.prepare_rows(session, owner, registry, repository_id)
            result = await action(session, owner, rows)
            await session.commit()
            return result
        except RepositoryError as exc:
            await session.rollback()
            raise HTTPException(400, str(exc)) from exc
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    @router.get('/api/apps/repositories/{repository_id}/branches', response_model=list[ExternalWorkResult])
    async def list_branches(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(session, owner, rows):
            return [result(repository_id, owner, row, None) for row in rows]
        return await invoke(request, repository_id, action)

    @router.get('/api/apps/repositories/{repository_id}/external-work', response_model=list[ExternalWorkResult])
    async def list_work(repository_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        async def action(session, owner, rows):
            reports = (await session.scalars(select(AppExternalWork).where(AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner))).all()
            active = {r.branch: r for r in reports if r.state not in ('done', 'investigation_only', 'no_change_needed', 'cancelled')}
            matched = set()
            tasks = (await session.scalars(select(Task).where(Task.deleted_at.is_(None)))).all()
            projects = {p.id: p for p in (await session.scalars(select(Project).where(Project.deleted_at.is_(None)))).all()}
            memberships = set((await session.scalars(select(ProjectMember.project_id).where(ProjectMember.user_id == owner))).all())
            accessible = []
            permissions = {}
            for task in tasks:
                project = projects.get(task.project_id)
                if not project or (project.owner_id != owner and task.project_id not in memberships):
                    continue
                if task.project_id not in permissions:
                    permissions[task.project_id] = await ProjectRepository.has_permission(session, task.project_id, owner, 'read')
                if permissions[task.project_id]:
                    accessible.append(task)
            items = []
            for row in rows:
                if row.get('card_owned'):
                    continue
                report = active.get(row['branch'])
                if report:
                    matched.add(report.id)
                item = result(repository_id, owner, row, report)
                text = (str(row.get('branch') or '') + ' ' + str(row.get('commit_message') or '')).lower()
                tokens = re.findall(r'(?<![a-z0-9])[a-f0-9]{8}(?:-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})?(?![a-z0-9])', text)
                item['candidate_tasks'] = [dict(id=task.id, title=task.title, project_id=task.project_id) for task in accessible if any(str(task.id).startswith(token) for token in tokens)]
                items.append(item)
            for report in reports:
                if report.id not in matched and not any(row['branch'] == report.branch and row.get('card_owned') for row in rows) and report.state in ('awaiting_cleanup', 'done', 'investigation_only', 'no_change_needed', 'cancelled'):
                    git = dict(branch=report.branch, worktree=report.worktree, primary=False, detached=False,
                               dirty=None, sha=report.reviewed_sha, committed_at=None, author=None,
                               summary=None, diff_stat='')
                    items.append(result(repository_id, owner, git, report))
            return items
        return await invoke(request, repository_id, action)

    @router.post('/api/apps/repositories/{repository_id}/external-work', response_model=ExternalWorkResult)
    async def report_work(repository_id: UUID, payload: ExternalWorkReport, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda session, owner, rows: reporting.report_work(session, owner, rows, repository_id, payload))

    @router.post('/api/apps/repositories/{repository_id}/external-work/{work_id}/link', response_model=ExternalWorkResult)
    async def link_work(repository_id: UUID, work_id: UUID, payload: ExternalWorkLink, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await invoke(request, repository_id, lambda session, owner, rows: reporting.link_work(session, owner, rows, repository_id, work_id, payload))
    async def operate(request, repository_id, work_id, kind):
        user = await context.current_user(request)
        if str(user.get('role', '')).lower() != 'admin':
            raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
        owner = context.user_id(user)
        session = await context.get_db_manager().get_session()
        lock = None
        try:
            registry = RepositoryRegistry(session, owner, workspace_root)
            repo = await registry.get(repository_id)
            path = await registry.resolve(repository_id)
            lock = AppRepositoryIntegration(path, None, 'placeholder', '0' * 40, 'placeholder-target')._lock()
            await asyncio.to_thread(lock.__enter__)
            report = await session.scalar(select(AppExternalWork).where(
                AppExternalWork.id == work_id, AppExternalWork.repo_id == repository_id,
                AppExternalWork.owner_user_id == owner).with_for_update())
            if report is None:
                raise HTTPException(404, '作業が見つかりません')
            operation = report.operation_json or {}
            if operation.get('pending') and operation.get('kind') != kind:
                raise HTTPException(409, '別の操作が進行中です')
            if report.state == 'done' or (kind == 'integrate' and report.state == 'awaiting_cleanup' and not operation.get('pending')):
                return report
            if kind == 'cleanup' and report.state != 'awaiting_cleanup':
                raise HTTPException(409, '反映が完了していません')
            if kind == 'integrate' and report.state not in ('implemented', 'awaiting_integration'):
                raise HTTPException(409, 'レビュー済みの作業ではありません')
            if not report.reviewed_sha or not (report.verification or '').strip() or not (report.summary or '').strip():
                raise HTTPException(400, 'レビューと検証が必要です')
            pending = bool(operation.get('pending'))
            if pending and (operation.get('kind') != kind or any(operation.get(k) != getattr(report, k) for k in ('branch', 'worktree', 'reviewed_sha'))):
                raise HTTPException(409, '操作の記録が変わりました')
            target_branch = operation.get('target_branch') if pending or kind == 'cleanup' else repo.default_branch
            push = operation.get('push') if pending or kind == 'cleanup' else bool(repo.push_after_merge)
            if not target_branch or push is None or report.branch == target_branch:
                raise HTTPException(400, '統合先ブランチは操作できません')
            # A Job's workspace is never an external-work operation target.
            checked_rows = await reporting.prepare_rows(session, owner, registry, repository_id)
            if any(row['branch'] == report.branch and row.get('card_owned') for row in checked_rows):
                raise HTTPException(409, 'カードが所有する作業です')
            rows = await asyncio.to_thread(discover_external_work, path)
            git = next((row for row in rows if row['branch'] == report.branch), None)
            if kind == 'integrate' and not pending and (not git or git['primary'] or git['detached'] or git['sha'] != report.reviewed_sha or git['worktree'] != report.worktree):
                raise HTTPException(409, 'レビュー後に作業が変わりました')
            intent = operation if pending else dict(id=str(uuid4()), pending=True, kind=kind, branch=report.branch,
                          worktree=report.worktree, reviewed_sha=report.reviewed_sha,
                          target_branch=target_branch, push=push,
                          remote_sha=operation.get('remote_sha'), committed_change=operation.get('committed_change'))
            report.operation_json = intent
            report.updated_at = datetime.utcnow()
            await session.commit()
            service = AppRepositoryIntegration(path, intent['worktree'], intent['branch'], intent['reviewed_sha'],
                                               intent['target_branch'], push=intent['push'])
            outcome = await asyncio.to_thread(service._integrate_locked) if kind == 'integrate' else await asyncio.to_thread(service._cleanup_locked, intent.get('remote_sha'))
            report = await session.scalar(select(AppExternalWork).where(
                AppExternalWork.id == work_id, AppExternalWork.repo_id == repository_id,
                AppExternalWork.owner_user_id == owner).with_for_update().execution_options(populate_existing=True))
            if report is None or report.operation_json != intent or any(getattr(report, k) != intent[k] for k in ('branch', 'worktree', 'reviewed_sha')):
                raise HTTPException(409, '操作の記録が変わりました')
            report.state = outcome.state
            report.operation_json = {**intent, 'pending': False, 'state': outcome.state,
                                     'reason': outcome.reason, 'target_sha': outcome.target_sha,
                                     'remote_sha': outcome.remote_sha if kind == 'integrate' else intent.get('remote_sha')}
            report.updated_at = datetime.utcnow()
            await session.commit()
            return report
        except RepositoryError as exc:
            await session.rollback()
            raise HTTPException(400, str(exc)) from exc
        except Exception:
            await session.rollback()
            raise
        finally:
            if lock is not None:
                await asyncio.to_thread(lock.__exit__, None, None, None)
            await session.close()

    class OperationResult(BaseModel):
        model_config = ConfigDict(from_attributes=True)
        id: UUID
        state: str
        operation_json: dict | None

    @router.post('/api/apps/repositories/{repository_id}/external-work/{work_id}/integrate', response_model=OperationResult)
    async def integrate_work(repository_id: UUID, work_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await operate(request, repository_id, work_id, 'integrate')

    @router.post('/api/apps/repositories/{repository_id}/external-work/{work_id}/cleanup', response_model=OperationResult)
    async def cleanup_work(repository_id: UUID, work_id: UUID, request: Request, _: None = Depends(context.require_auth_dependency)):
        return await operate(request, repository_id, work_id, 'cleanup')

    @router.post('/api/apps/repositories/{repository_id}/external-work/{work_id}/close', response_model=OperationResult)
    async def close_work(repository_id: UUID, work_id: UUID, payload: CloseRequest, request: Request, _: None = Depends(context.require_auth_dependency)):
        user = await context.current_user(request)
        if str(user.get('role', '')).lower() != 'admin':
            raise HTTPException(403, 'サーバーファイルへの管理権限が必要です')
        owner = context.user_id(user)
        session = await context.get_db_manager().get_session()
        lock = None
        try:
            registry = RepositoryRegistry(session, owner, workspace_root)
            repo = await registry.get(repository_id)
            path = await registry.resolve(repository_id)
            lock = AppRepositoryIntegration(path, None, 'placeholder', '0' * 40, 'placeholder-target')._lock()
            await asyncio.to_thread(lock.__enter__)
            report = await session.scalar(select(AppExternalWork).where(AppExternalWork.id == work_id, AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner).with_for_update())
            if report is None:
                raise HTTPException(404, '作業が見つかりません')
            if report.state in ('done', 'investigation_only', 'no_change_needed', 'cancelled'):
                return report
            if (report.operation_json or {}).get('pending') or report.state == 'awaiting_cleanup':
                raise HTTPException(409, '操作中または反映済みの作業です')
            rows = await reporting.prepare_rows(session, owner, registry, repository_id)
            git = next((row for row in rows if row['branch'] == report.branch), None)
            if not git or git.get('card_owned') or git['primary'] or git['detached'] or git['worktree'] != report.worktree or not git['sha'] or report.branch == repo.default_branch:
                raise HTTPException(409, '作業場所を確認できません')
            service = AppRepositoryIntegration(path, git['worktree'], report.branch, git['sha'], repo.default_branch)
            await asyncio.to_thread(service._validate)
            target = await asyncio.to_thread(service._oid, service._ref(repo.default_branch))
            if not target:
                raise HTTPException(409, '統合先を確認できません')
            clean = git['dirty'] is False and (git['worktree'] is None or await asyncio.to_thread(service._safe_links) is not None)
            same = (await asyncio.to_thread(service._git, 'diff', '--quiet', target, git['sha'], check=False)).returncode == 0
            if payload.state != 'cancelled':
                if not clean or not same or report.reviewed_sha != git['sha'] or not (report.summary or '').strip() or not (report.verification or '').strip():
                    raise HTTPException(409, '成果・レビュー・検証または変更なしを確認できません')
            integrated = await asyncio.to_thread(service._ancestor, git['sha'], target)
            retained = not clean or not integrated
            reason = payload.reason
            if retained and payload.state != 'cancelled':
                raise HTTPException(409, '未統合のコミットがあります')
            if not retained:
                result = await asyncio.to_thread(service._cleanup_locked)
                if result.state != 'done':
                    raise HTTPException(409, result.reason)
            report.state = payload.state
            report.operation_json = dict(committed_change=(report.operation_json or {}).get('committed_change'), kind='close', pending=False, state=payload.state, reason=reason, retained=retained,
                                         branch=report.branch, worktree=report.worktree, sha=git['sha'], target_sha=target)
            report.updated_at = datetime.utcnow()
            await session.commit()
            return report
        except RepositoryError as exc:
            await session.rollback()
            raise HTTPException(400, str(exc)) from exc
        except Exception:
            await session.rollback()
            raise
        finally:
            if lock is not None:
                await asyncio.to_thread(lock.__exit__, None, None, None)
            await session.close()
