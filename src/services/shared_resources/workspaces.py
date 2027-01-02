"""Owner-selected remote execution. A reference is never a local WorkspaceSpec or path."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select

from src.memory.models.chats import ChatMember, ChatTurn
from src.memory.models.kanban import KanbanCard
from src.memory.models.shared_resources import Resource, ResourceEvent
from . import now
from .boundary import ResourceSection
from .cloudflare import CloudflareComputer, WorkspaceError


class Adapter(Protocol):
    origin: str
    calls: int
    executions: int

    async def send(self, workspace: str, seq: int, action: str, **fields) -> tuple[object, int]: ...


PROVIDERS = {'cloudflare': CloudflareComputer.configured}
TOOL = 'cloud_workspace'
BASE = ('list', 'read', 'write', 'search', 'init', 'status', 'diff', 'log', 'commit', 'artifact')


@dataclass(frozen=True)
class WorkspaceReference:
    owner: UUID
    card: UUID
    provider: str = 'cloudflare'

    @property
    def resource_id(self):
        return 'workspace:' + hashlib.sha256(f'{self.provider}:{self.owner}:{self.card}'.encode()).hexdigest()

    async def scope(self, db, run=None):
        query = select(KanbanCard, ChatMember).join(ChatMember, ChatMember.chat_id == KanbanCard.chat_id).where(
            KanbanCard.id == self.card, KanbanCard.owner_id == self.owner, KanbanCard.source != 'cli_session',
            ChatMember.lead.is_(True), ChatMember.kind == 'aoidots', ChatMember.writes.is_(True))
        if run:
            query = query.join(ChatTurn, ChatTurn.member_id == ChatMember.id).where(
                ChatTurn.run_id == UUID(str(run)), ChatTurn.chat_id == KanbanCard.chat_id,
                ChatTurn.state.in_(('starting', 'running')), ChatTurn.stop_at.is_(None),
                ChatTurn.ended_at.is_(None), KanbanCard.status == 'running')
        pair = (await db.execute(query)).one_or_none()
        if not pair:
            raise WorkspaceError('not_authorized')
        card, member = pair
        return {'member': str(member.id), 'task': str(card.task_id or ''), 'project': str(card.project_id or '')}


def actions(details, adapter):
    if (not adapter or details.get('origin') != adapter.origin or not details.get('selected')
            or details.get('pending') and details.get('state') != 'running'):
        return ()
    return (*BASE, *(('exec',) if details.get('code') and adapter.executions else ()),
            *(('clone',) if details.get('clone') else ()))


async def selection(runtime, ref, member):
    adapter = PROVIDERS[ref.provider]()
    if not adapter:
        return ()
    async with runtime._session() as db:
        row = await db.get(Resource, ref.resource_id)
        if not row or row.details.get('member') != str(member) or row.details.get('paused'):
            return ()
        try:
            scope = await ref.scope(db)
        except WorkspaceError:
            return ()
        return actions(row.details, adapter) if scope.items() <= row.details.items() else ()


def _new(key, details):
    return Resource(id=key, kind='workspace', name='Cloudflare Computer', mode='exclusive', slots=1, details=details)


def _counts(budget):
    day = now().date().isoformat()
    return {'day': day, 'calls': budget['calls'] if budget.get('day') == day else 0,
            'code_calls': budget['code_calls'] if budget.get('day', '')[:7] == day[:7] else 0}


async def _reserve(db, adapter, provider, action):
    # One account budget across owners, cards, reconnects and failed attempts.
    key = 'workspace:budget:' + provider
    row = await db.get(Resource, key)
    if not row:
        row = _new(key, {})
        db.add(row)
    counts = _counts(row.details)
    if counts['calls'] >= adapter.calls or action == 'exec' and counts['code_calls'] >= adapter.executions:
        raise WorkspaceError('budget')
    counts['calls'] += 1
    counts['code_calls'] += int(action == 'exec')
    row.details = counts


async def _start(runtime, ref, adapter, action, fields, run, request_id):
    async with runtime._session() as db:
        await runtime.service._lock(db)
        row = await db.get(Resource, ref.resource_id)
        d = dict(row.details)
        scope = await ref.scope(db, run)
        if not scope.items() <= d.items() or d['origin'] != adapter.origin or d.get('paused'):
            raise WorkspaceError('scope_changed')
        if not run and fields.pop('expected_seq') != d['seq']:
            raise WorkspaceError('stale')
        if run:
            if action not in actions(d, adapter):
                raise WorkspaceError('not_authorized')
            if action == 'clone':
                fields['repository'] = d['repository']
        elif action in ('download', 'publish'):
            if fields.get('sha256') not in d.get('artifacts', {}) or action == 'publish' and not d.get('publish'):
                raise WorkspaceError('not_authorized')
        elif action not in ('connect', 'destroy', 'delete'):
            raise WorkspaceError('not_authorized')
        if d.get('pending') and action != 'connect':
            raise WorkspaceError('reconnect_required')
        await _reserve(db, adapter, ref.provider, action)
        d.update(seq=d['seq'] + 1, pending=request_id, last=action, state='running')
        if action == 'connect':
            d.update(selected=False, repository=fields.get('repository'), code_requested=fields.pop('code', False))
        row.details = d
        db.add(ResourceEvent(request_id=request_id, event='workspace_dispatch', data={'action': action, 'seq': d['seq']}))
        await db.commit()
        return d['workspace'], d['seq']


async def _finish(runtime, ref, request_id, action, error, result, storage, fields):
    async with runtime._session() as db:
        await runtime.service._lock(db)
        row = await db.get(Resource, ref.resource_id)
        d = dict(row.details)
        if d.get('pending') != request_id:
            raise WorkspaceError('stale')
        d.update(state=error or 'done', pending=None)
        event = {'action': action, 'state': d['state']}
        if error in ('interrupted', 'disconnected', 'busy', 'stale', 'protocol', 'unavailable', 'authentication', 'blocked'):
            # No automatic replay. A later explicit connect must fence this sequence in the DO.
            d.update(selected=False, pending=request_id)
        if not error:
            d['storage'] = storage
            if action == 'connect':
                d.update(selected=True, code=result['code'] and d['code_requested'],
                         clone=result['clone'], publish=result['publish'])
            elif action == 'artifact':
                key = result['sha256']
                event['sha256'] = key
                d['artifacts'] = {**d.get('artifacts', {}), key: fields['path']}
            elif action == 'publish':
                d['published'] = {**d.get('published', {}), fields['sha256']: result['url']}
            elif action == 'destroy':
                d.update(workspace=secrets.token_hex(32), selected=False, artifacts={}, storage=0, state='deleted')
            elif action == 'exec' and result.get('exitCode') != 0:
                d['state'] = event['state'] = 'execution_failed'
        d['history'] = [*d.get('history', [])[-19:], {**event, 'at': now().isoformat() + 'Z'}]
        row.details = d
        db.add(ResourceEvent(request_id=request_id, event='workspace_result', data=event))
        await db.commit()


async def invoke(runtime, ref, action, *, run=None, **fields):
    adapter = PROVIDERS[ref.provider]()
    if not adapter:
        raise WorkspaceError('not_configured')
    request_id, owner = 'internal:' + uuid4().hex, 'user:' + str(ref.owner)
    section = ResourceSection(runtime, request_id, owner, ref.resource_id)
    identity = {'execution': request_id}
    async with runtime.section(request_id, owner, [{'resource_id': ref.resource_id, 'slots': 1}],
                               metadata={'card_id': str(ref.card), 'span': 'step'}, ttl_seconds=60):
        # The leased operation is the synchronous host transport, not a remote process.
        # A lost reply freezes the workspace independently of releasing this transport.
        await section.begin_operation(adapter='workspace_transport', identity=identity)
        try:
            workspace, seq = await _start(runtime, ref, adapter, action, fields, run, request_id)
            error, result, storage = 'interrupted', None, 0
            try:
                result, storage = await adapter.send(workspace, seq, action, **fields)
                error = None
                return result
            except WorkspaceError as exc:
                error = str(exc)
                raise
            finally:
                await asyncio.shield(_finish(runtime, ref, request_id, action, error, result, storage, fields))
        finally:
            await asyncio.shield(section.finish_operation(adapter='workspace_transport', identity=identity, confirmed=True))


async def manage(runtime, ref, action, *, seq, code=False, repository=None, sha256=None, path=None):
    async with runtime._session() as db:
        await runtime.service._lock(db)
        scope = await ref.scope(db)
        row = await db.get(Resource, ref.resource_id)
        if not row:
            adapter = PROVIDERS[ref.provider]()
            if action != 'connect' or not adapter:
                raise WorkspaceError('not_configured')
            row = _new(ref.resource_id, {**scope, 'owner': str(ref.owner), 'origin': adapter.origin,
                'workspace': secrets.token_hex(32), 'seq': 0, 'selected': False})
            db.add(row)
        if seq != row.details['seq']:
            raise WorkspaceError('stale')
        if action == 'disconnect':
            if row.details.get('state') == 'running' and row.details.get('last') == 'connect':
                raise WorkspaceError('busy')
            row.details = {**row.details, 'selected': False, 'state': 'disconnected', 'seq': seq + 1}
            db.add(ResourceEvent(request_id=ref.resource_id, event='workspace_disconnect'))
        await db.commit()
    if action == 'disconnect':
        return True
    args = {'repository': repository, 'code': code} if action == 'connect' else {}
    if action in ('download', 'publish'):
        args['sha256'] = sha256
    if action == 'delete':
        args['path'] = path
    return await invoke(runtime, ref, action, expected_seq=seq, **args)


async def overview(runtime, owner):
    adapter = PROVIDERS['cloudflare']()
    async with runtime._session() as db:
        budget = await db.get(Resource, 'workspace:budget:cloudflare')
        cards = (await db.scalars(select(KanbanCard).join(ChatMember, ChatMember.chat_id == KanbanCard.chat_id)
            .where(KanbanCard.owner_id == owner, KanbanCard.source != 'cli_session', ChatMember.lead.is_(True),
                   ChatMember.kind == 'aoidots', ChatMember.writes.is_(True)).order_by(KanbanCard.updated_at.desc()))).all()
        resources = {r.id: r.details for r in (await db.scalars(select(Resource).where(Resource.kind == 'workspace'))).all()
                     if r.details.get('owner') == str(owner)}
        rows = []
        for i, card in enumerate(cards):
            d = resources.get(WorkspaceReference(owner, card.id).resource_id, {})
            if i < 80 or d:
                rows.append({'card': str(card.id), 'title': card.title, 'actions': list(actions(d, adapter)),
                    **{key: d[key] for key in ('storage', 'last', 'history', 'state', 'artifacts', 'published',
                        'publish', 'repository', 'code_requested', 'seq') if key in d}})
        return {'configured': bool(adapter), 'daily': adapter.calls if adapter else 0,
                'monthly': adapter.executions if adapter else 0, 'rows': rows, **_counts(budget.details if budget else {})}


def definition(owner, card, run, allowed):
    from src.tools.core import ToolDefinition, ToolParam
    from ..aoidots_kanban import get_kanban

    async def execute(action, path=None, text=None):
        if not run or action not in allowed or action not in (*BASE, 'exec', 'clone'):
            return {'error': 'not_authorized'}
        if path is not None and (not isinstance(path, str) or len(path) > 240 or re.search(r'[\\:\x00-\x1f]', path)
                or any(p.lower() in ('', '.', '..', '.git') for p in path.split('/'))):
            return {'error': 'invalid_path'}
        if text is not None and (not isinstance(text, str) or len(text.encode()) > 262144):
            return {'error': 'invalid_text'}
        fields = {}
        if action in ('read', 'write', 'list', 'search', 'commit', 'artifact'):
            fields['path'] = path
        if action in ('write', 'search', 'commit', 'exec'):
            fields['text'] = text
        try:
            runtime = get_kanban().engine.server.get_shared_resource_runtime()
            ref = WorkspaceReference(UUID(str(owner)), UUID(str(card)))
            result = await invoke(runtime, ref, action, run=run, **fields)
            return {'result': result}
        except WorkspaceError as exc:
            return {'error': str(exc)}
        except (KeyError, RuntimeError, ValueError):
            return {'error': 'not_available'}

    return ToolDefinition(name=TOOL, owner='aoidots', is_async=True, side_effect='writes', function=execute,
        description='本人が選んだ永続クラウド作業場。PCとは別。許可された内容のみ送信。Gitはローカル、artifactは非公開の保存。'
                    + ('exec は読取専用の隔離JSモジュール、通信なし。export default async function () { return 42 } の形式。' if 'exec' in allowed else ''),
        parameters=[ToolParam('action', 'string', '操作', enum=list(allowed)),
                    ToolParam('path', 'string', '作業場内の相対パス。commitはこのファイルを追加してコミット', required=False),
                    ToolParam('text', 'string', 'ファイル全文・検索文字・コミット文・JSソース', required=False)])
