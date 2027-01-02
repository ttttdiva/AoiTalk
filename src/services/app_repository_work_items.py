"""Read-only, owner-scoped projection of repository work."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from sqlalchemy import select

from src.memory.models.app_external_work import AppExternalWork
from src.memory.models.apps import TaskAppLink
from src.memory.models.kanban import KanbanCard
from src.memory.models.projects import Project, ProjectMember
from src.memory.models.tasks import Task
from src.services.app_external_work import discover_external_work
from src.services.app_repository_service import RepositoryError, RepositoryRegistry, _git, read_git_status
from src.services.project_permissions import has_effective_project_permission


def _path(value):
    if not isinstance(value, str) or not value:
        return None
    return os.path.normcase(os.path.realpath(value))


def _repository_for(data, by_id, by_path):
    rid = str(data.get('repository_id') or '')
    if rid:
        return by_id.get(rid)
    return by_path.get(_path(data.get('repo_path')))


def _git_facts(path):
    status = read_git_status(path)
    result = _git(path, 'log', '-1', '--format=%H%x00%an%x00%aI%x00%s')
    fields = result.stdout.strip().split('\0', 3) if result.returncode == 0 else []
    return status, dict(zip(('sha', 'author', 'date', 'subject'), fields)) if len(fields) == 4 else None


async def project_work(session, owner, role, repositories, workspace_root=None, *, detail=False):
    """Load shared records once, then construct the same detail for every repository."""
    repos = [r for r in repositories if r.kind != 'parent']
    if not repos:
        return []
    by_id = {str(r.id): r for r in repos}
    by_path = {_path(r.path): r for r in repos}
    by_app = {r.app_id: r for r in repos if r.app_id}
    buckets = {r.id: {} for r in repos}
    registry = RepositoryRegistry(session, owner, workspace_root)
    projects = (await session.execute(select(Project, ProjectMember.permissions).outerjoin(
        ProjectMember, (ProjectMember.project_id == Project.id) & (ProjectMember.user_id == owner)
    ).where(Project.deleted_at.is_(None)))).all()
    allowed = {p.id: p for p, permissions in projects if has_effective_project_permission(
        user_id=owner, user_role=role, project_owner_id=p.owner_id,
        member_permissions=permissions, permission='read')}
    tasks = (await session.scalars(select(Task).where(Task.project_id.in_(allowed), Task.deleted_at.is_(None)))).all() if allowed else []
    tasks_by_id = {str(t.id): t for t in tasks}
    def row(repo, task=None, key=None):
        key = 'task:' + str(task.id) if task else key
        bucket = buckets[repo.id]
        if key not in bucket:
            bucket[key] = {'id': key, 'task_id': str(task.id) if task else None,
                           'title': task.title if task else None, 'task_status': task.status if task else None,
                           'project_id': str(task.project_id) if task else None,
                           'knowledge_node_id': str(task.knowledge_node_id) if task and task.knowledge_node_id else None,
                           'cards': [], 'external_work': []}
        return bucket[key]
    for task in tasks:
        repo = _repository_for(allowed[task.project_id].project_metadata or {}, by_id, by_path)
        if repo:
            row(repo, task)
    links = (await session.scalars(select(TaskAppLink).where(TaskAppLink.app_id.in_(by_app)))).all() if by_app else []
    for link in links:
        task = tasks_by_id.get(str(link.task_id))
        if task:
            row(by_app[link.app_id], task)
    for card in (await session.scalars(select(KanbanCard).where(
            KanbanCard.owner_id == owner, KanbanCard.folded_into.is_(None), KanbanCard.options["chat"].as_boolean().is_not(True)))).all():
        tree = card.worktree or {}
        repo = by_path.get(_path(tree.get('repository') or card.folder))
        if repo:
            row(repo, tasks_by_id.get(str(card.task_id)), 'card:' + str(card.id))['cards'].append({
                'id': str(card.id), 'title': card.title, 'status': card.status, 'state': 'working' if card.status == 'running' else card.status, 'reason': card.error,
                'branch': tree.get('branch'), 'worktree': tree.get('path'), 'agent_name': card.assignee or 'AoiDots',
                'result_summary': card.summary, 'diff': None, 'dirty': None})
    reports = (await session.scalars(select(AppExternalWork).where(
        AppExternalWork.owner_user_id == owner, AppExternalWork.repo_id.in_([r.id for r in repos])))).all()
    for report in reports:
        repo = by_id[str(report.repo_id)]
        task = tasks_by_id.get(str(report.task_id))
        row(repo, task, 'external:' + str(report.id))['external_work'].append({
            'id': str(report.id), 'agent_name': report.agent, 'state': report.state,
            'summary': report.summary, 'branch': report.branch, 'worktree': report.worktree,
            'reviewed_sha': report.reviewed_sha, 'verification': report.verification, 'committed_change': (report.operation_json or {}).get('committed_change'), 'diff': None, 'dirty': None,
        })
    result = []
    for repo in repos:
        try:
            path = await registry.resolve(repo.id)
            status, latest = await asyncio.to_thread(_git_facts, path)
            try:
                discovered = await asyncio.to_thread(discover_external_work, path, default_branch=repo.default_branch) if detail else []
            except (RepositoryError, OSError):
                discovered = []
            by_branch = {entry['branch']: entry for entry in discovered if entry.get('branch')}
            for item in buckets[repo.id].values():
                for work in item['cards'] + item['external_work']:
                    fact = by_branch.get(work.get('branch'))
                    if fact and not work.get('committed_change') and (not work.get('reviewed_sha') or work['reviewed_sha'] == fact['sha']):
                        work['committed_change'] = fact.get('committed_change')
                    if fact and fact.get('worktree') and (not work.get('worktree') or _path(work['worktree']) == _path(fact['worktree'])):
                        work['diff'] = fact['diff_stat']
                        work['dirty'] = fact['dirty']
        except (RepositoryError, OSError):
            status, latest = {'available': False, 'clean': None, 'dirty': None, 'branch': None, 'revision': None, 'files': None}, None
        items = list(buckets[repo.id].values())
        states = {}
        for item in items:
            for state in ({x.get('state') for x in item['cards'] + item['external_work']} | ({item['task_status']} if not item['cards'] and not item['external_work'] else set())) - {None}:
                states[state] = states.get(state, 0) + 1
        result.append({'id': str(repo.id), 'name': getattr(repo, 'name', Path(repo.path).name),
                       'path': repo.path, 'kind': repo.kind, 'source': repo.source, 'manual': repo.manual,
                       'parent_id': repo.parent_id, 'parent_path': repo.parent_path, 'app_id': repo.app_id,
                       'default_branch': repo.default_branch, 
                       'push_after_merge': repo.push_after_merge, 'scan_error': repo.scan_error, 'status': status, 'latest_commit': latest,
                       'items': items, 'counts': {'total': len(items), 'states': states}})
    return result
