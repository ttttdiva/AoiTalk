"""Shared owner-scoped external-work reporting operations."""
import asyncio
from datetime import datetime
from src.services.app_external_work import discover_external_work
from uuid import uuid5, NAMESPACE_URL
from starlette.exceptions import HTTPException
from sqlalchemy import select
from src.memory.models.app_external_work import AppExternalWork
from src.memory.models.tasks import Task
from src.memory.models import KanbanCard, Project, ProjectMember
from src.memory.project_repository import ProjectRepository

async def prepare_rows(session, owner, registry, repository_id):
    repo = await registry.get(repository_id)
    path = await registry.resolve(repository_id)
    # What an ended card left behind is ordinary unmerged work again.
    cards = (await session.execute(select(KanbanCard.worktree, KanbanCard.owner_id).where(
        KanbanCard.folded_into.is_(None), KanbanCard.status.in_(('queued', 'running', 'blocked'))))).all()
    branches = [{'repository': tree['repository'], 'branch': tree['branch'], 'other_owner': str(card_owner) != str(owner)}
                for tree, card_owner in cards if tree]
    rows = await asyncio.to_thread(discover_external_work, path, branches, include_owned=True, default_branch=repo.default_branch)
    history = (await session.scalars(select(AppExternalWork).where(AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner))).all()
    for row in rows:
        previous = sorted(str(r.id) for r in history if r.branch == row['branch'] and r.state in ('done', 'investigation_only', 'no_change_needed', 'cancelled'))
        row['generation'] = ':'.join(previous)
        row['target'] = bool(row['branch'] and row['branch'] == repo.default_branch)
    return rows

async def check_task(session, owner, task_id):
    if task_id is None:
        return
    task = await session.get(Task, task_id)
    project = await session.get(Project, task.project_id) if task else None
    member = await session.scalar(select(ProjectMember.project_id).where(ProjectMember.project_id == task.project_id, ProjectMember.user_id == owner)) if task else None
    if task is None or task.deleted_at is not None or project is None or project.deleted_at is not None or (project.owner_id != owner and not member) or not await ProjectRepository.has_permission(session, task.project_id, owner, 'write'):
        raise HTTPException(403, 'タスクを参照できません')

def stable_id(repo_id, owner, row):
    return uuid5(NAMESPACE_URL, f"aoitalk-external:{owner}:{repo_id}:{row['branch']}" + (':' + row['generation'] if row.get('generation') else ''))

def result(repo_id, owner, git, report):
    data = dict(git)
    private = data.pop('_other_owner', False)
    if private:
        data['card_owned'] = False
    data['commit_summary'] = data.pop('summary')
    data.update(repo_id=repo_id, owner_user_id=owner)
    if not report and git.get('branch') and not git['primary'] and not git['detached'] and not git.get('card_owned') and not git.get('target'):
        data['id'] = stable_id(repo_id, owner, git)
        data['identity'] = git['branch']
    if report:
        receipt = (report.operation_json or {}).get('committed_change')
        if receipt is not None:
            data['committed_change'] = receipt
        for name in ('id', 'identity', 'task_id', 'agent', 'state', 'summary', 'reviewed_sha', 'verification', 'operation_json', 'updated_at'):
            data[name] = getattr(report, name)
    return data


async def report_work(session, owner, rows, repository_id, payload):
    git = next((row for row in rows if row['branch'] == payload.branch), None)
    if git is None or git.get('card_owned') or git.get('target') or git['primary'] or git['detached'] or (payload.worktree is not None and payload.worktree != git['worktree']):
        raise HTTPException(400, '登録済みリポジトリのブランチと作業場所が一致しません')
    if payload.state in ('implemented', 'awaiting_integration') and (not payload.reviewed_sha or payload.reviewed_sha != git['sha'] or not (payload.verification or '').strip() or not (payload.summary or '').strip()):
        raise HTTPException(400, '現 HEAD のレビュー、検証と要約が必要です')
    await check_task(session, owner, payload.task_id)
    report = await session.scalar(select(AppExternalWork).where(AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner, AppExternalWork.branch == payload.branch, AppExternalWork.state.notin_(['done', 'investigation_only', 'no_change_needed', 'cancelled'])).with_for_update())
    if report is None:
        previous = await session.scalar(select(AppExternalWork).where(AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner, AppExternalWork.identity == payload.branch).with_for_update())
        if previous:
            previous.identity = f'{previous.branch}:{previous.id}'
            await session.flush()
        report = AppExternalWork(repo_id=repository_id, owner_user_id=owner, identity=payload.branch, branch=payload.branch)
        session.add(report)
    if (report.operation_json or {}).get('pending') or report.state == 'awaiting_cleanup':
        raise HTTPException(409, '操作中または反映済みの作業は変更できません')
    for name in ('task_id', 'agent', 'state', 'summary', 'reviewed_sha', 'verification'):
        setattr(report, name, getattr(payload, name))
    if git['dirty'] and payload.state in ('implemented', 'awaiting_integration'):
        report.state = 'awaiting_integration'
    report.operation_json = {**(report.operation_json or {}), 'committed_change': git.get('committed_change')}
    report.worktree = git['worktree']
    report.updated_at = datetime.utcnow()
    await session.flush()
    return result(repository_id, owner, git, report)

async def link_work(session, owner, rows, repository_id, work_id, payload):
    report = await session.scalar(select(AppExternalWork).where(AppExternalWork.id == work_id, AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner).with_for_update())
    if report and report.state in ('done', 'investigation_only', 'no_change_needed', 'cancelled'):
        raise HTTPException(409, '完了済みの作業は変更できません')
    git = next((row for row in rows if row['branch'] == report.branch), None) if report else next((row for row in rows if row.get('branch') and stable_id(repository_id, owner, row) == work_id), None)
    if git is None or git['primary'] or git['detached'] or git.get('card_owned') or git.get('target') or not git['sha']:
        raise HTTPException(404, '作業が見つかりません')
    await check_task(session, owner, payload.task_id)
    if report is None:
        report = await session.scalar(select(AppExternalWork).where(AppExternalWork.repo_id == repository_id, AppExternalWork.owner_user_id == owner, AppExternalWork.identity == git['branch']))
        if report and report.state in ('done', 'investigation_only', 'no_change_needed', 'cancelled'):
            report.identity = f'{report.branch}:{report.id}'
            await session.flush()
            report = None
        if report is None:
            report = AppExternalWork(id=work_id, repo_id=repository_id, owner_user_id=owner, identity=git['branch'], branch=git['branch'], worktree=git['worktree'])
            session.add(report)
    if (report.operation_json or {}).get('pending') or report.state == 'done':
        raise HTTPException(409, '操作中または完了済みの作業は変更できません')
    report.task_id = payload.task_id
    report.updated_at = datetime.utcnow()
    await session.flush()
    return result(repository_id, owner, git, report)
