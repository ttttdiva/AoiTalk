"""Read-only KT snapshot of the people in one authorized work chat, not their conversations."""
from collections import Counter
from urllib.parse import quote

from sqlalchemy import select

from src.memory.models import AgentRun
from . import names

_ROLES = {"build": "実装", "implement": "実装", "check": "確認", "verify": "確認", "research": "調査",
          "plan": "計画", "work": "作業", "fork": "分担", "explore": "調査"}
_STATES = {"running": "作業中", "ready": "準備中", "waiting": "空き待ち", "stopped": "停止中", "resting": "休み",
           "busy": "作業中", "idle": "待機中", "not_started": "開始前", "paused": "一時停止", "error": "失敗",
           "done": "完了", "completed": "完了", "failed": "失敗", "cancelled": "中止", "interrupted": "中断",
           "queued": "順番待ち", "limited": "利用制限"}


def _provider(value):
    key = (value or '').strip().replace('_', '-').lower()
    return '' if not key or key == 'aoidots' else key


def _node(key, parent, role, state, provider='', model=None, billing=None, *, label='', unselected=False):
    provider = _provider(provider)
    title = names.named(provider, model, billing) if provider in names.PROVIDERS else names.model('', model or '')
    return dict(creature_id=key, parent_creature_id=parent, name=label or title or role, role=role,
                model=title or ('未選択' if unselected else 'モデル未確認'), provider=provider,
                state=_STATES.get(state, '状態未確認'), status='busy' if state in ('running', 'busy') else
                'error' if state in ('error', 'failed') else 'stopped' if state in ('stopped', 'cancelled') else 'idle')


async def members(db, chat, labels):
    nodes = {}
    meta = {}
    for m in sorted(chat.members, key=lambda x: not x.lead):
        route = m.route or {}
        provider = _provider(route.get('provider') or route.get('executor') or m.assignee)
        model = route.get('model') or m.wanted_model
        if not provider and model and '/' in model:
            head, rest = model.split('/', 1)
            if _provider(head) in names.PROVIDERS:
                provider, model = _provider(head), rest
        role = '責任者' if m.lead else '外部担当' if m.kind == 'window' else _ROLES.get(m.role, '担当')
        state = 'failed' if m.error and m.state in ('resting', 'stopped') else m.state
        key = str(m.id)
        billing = (route.get('options') or {}).get('billing')
        node = _node(key, m.options.get('parent_member_id'), role, state, provider, model,
                     billing, label=labels[m.id], unselected=not provider and not model)
        if m.options.get('replaced_by'):
            node['state'] = '引き継ぎ済み'
        node['purpose'] = m.purpose[:160]
        nodes[key] = node
        meta[key] = (provider, model, billing, role, labels[m.id])

    # Only delegation ids within this card, session and owner. Never fetch objectives, payloads or outputs.
    runs = (await db.execute(select(AgentRun.id, AgentRun.parent_run_id, AgentRun.chat_member_id,
                                    AgentRun.provider, AgentRun.model, AgentRun.executor_id, AgentRun.status)
                             .where(AgentRun.session_id == chat.id, AgentRun.job_id == chat.card.id,
                                    AgentRun.user_id == str(chat.card.owner_id)).order_by(AgentRun.created_at))).all()
    by_run = {}
    active_runs = {}
    for r in runs:
        if r.parent_run_id and not r.chat_member_id:
            by_run[r.id] = 'run:' + str(r.id)
        elif str(r.chat_member_id) in nodes:
            member_key = str(r.chat_member_id)
            by_run[r.id] = member_key
            run_provider = _provider(r.provider) or _provider(r.executor_id)
            run_model = r.model
            if not run_provider and run_model and '/' in run_model:
                head, rest = run_model.split('/', 1)
                if _provider(head) in names.PROVIDERS:
                    run_provider, run_model = _provider(head), rest
            if run_provider or run_model:
                prev = active_runs.get(member_key)
                is_running = r.status in ('running', 'busy')
                if prev is None or is_running or not prev[2]:
                    active_runs[member_key] = (run_provider, run_model, is_running, r.status)
    for key, (run_provider, run_model, is_running, run_status) in active_runs.items():
        base_provider, base_model, base_billing, role, label = meta[key]
        provider = run_provider or base_provider
        model = run_model or base_model
        billing = base_billing if provider == base_provider and model == base_model else None
        current = nodes[key]
        updated = _node(key, current['parent_creature_id'], role, run_status if is_running else 'idle',
                        provider, model, billing, label=label, unselected=not provider and not model)
        if not is_running or current['state'] == '引き継ぎ済み':
            updated['state'] = current['state']
            updated['status'] = current['status']
        updated['purpose'] = current['purpose']
        nodes[key] = updated
    parents = {}
    for r in runs:
        if not r.parent_run_id or r.id not in by_run:
            continue
        parent, key = by_run.get(r.parent_run_id), by_run[r.id]
        if not r.chat_member_id:
            nodes[key] = _node(key, parent, '子担当', r.status, r.provider or r.executor_id, r.model)
        elif parent != key:
            parents.setdefault(key, set()).add(parent)
    for key, node in nodes.items():
        candidates = parents.get(key, set())
        if node['parent_creature_id']:
            candidates.add(node['parent_creature_id'])
        parent = next(iter(candidates)) if len(candidates) == 1 else None
        node['parent_creature_id'] = parent if parent in nodes and parent != key else None
        if not node['parent_creature_id'] and node['role'] != '責任者':
            node['relation'] = '親未確認'
    return dict(graph_id='work:' + str(chat.id), name='担当全体', kind='work', creatures=list(nodes.values()),
                channels=[], output_edges=[])


def _child(host, c, key, parent):
    model = c.get('model') or ''
    provider = (c.get('llm_name') or '').partition('/')[0]
    relay = host.endpoint.lookup(f'{host.owner.hex}-{model}') if model and provider != 'codex' else None
    if relay:
        provider, model = relay.route.provider, relay.model
    elif provider not in names.PROVIDERS:
        provider, model = '', ''
    if not model and provider in names.PROVIDERS:
        model = c['llm_name'].partition('/')[2]
        if model.startswith(('standard-', 'light-', 'hard-')):
            model = ''
    state = ('stopped' if c.get('killed') else 'paused' if c.get('paused') else
             'failed' if c['turn'].get('state') == 'failed' else c.get('status'))
    return _node(key, parent, '子担当', state, provider, model, label=c['name'])


def attach(view, host, member, team):
    """Fold only the verified coder root into its member. All other ids are session-local."""
    nodes = view['creatures']
    owner = next(n for n in nodes if n['creature_id'] == member)
    if team is None:
        owner['notice'] = '接続未確認'
        return
    prefix = f"{member}:{quote(team['graph_id'], safe='')}:"
    ids = {c['creature_id']: prefix + 'kt:' + c['creature_id'] for c in team['creatures']}
    ids[team['root_id']] = member
    counts = Counter(c['name'] for c in team['creatures'])
    named = {c['name']: ids[c['creature_id']] for c in team['creatures'] if counts[c['name']] == 1}
    for c in team['creatures']:
        key = ids[c['creature_id']]
        if key == member:
            continue
        parent = ids.get(c.get('parent_creature_id'))
        node = _child(host, c, key, parent if parent != key else None)
        if not node['parent_creature_id']:
            node['relation'] = '親未確認'
        nodes.append(node)
    for edge in team['output_edges']:
        source = ids.get(edge.get('from'))
        target = (ids.get(edge['to_creature_id']) if edge.get('to_creature_id') else
                  ids.get(edge.get('to')) or named.get(edge.get('to')))
        ident = edge.get('edge_id') or edge.get('id')
        if source and target and source != target and ident:
            view['output_edges'].append({'from': source, 'to_creature_id': target, 'edge_id': ident})
        else:
            owner['notice'] = '一部の接続未確認'
    if 'runs' not in team:
        owner['notice'] = '子担当の記録未確認'
        return
    seen = set()
    for run in team['runs']:
        name = run.get('name') or ''
        job = run.get('job_id')
        if not job and not (run.get('parent') and name and isinstance(run.get('run'), int)):
            owner['notice'] = '一部の子担当未確認'
            continue
        key = prefix + ('job:' + job if job else 'legacy:' + ':'.join(quote(str(run[k]), safe='') for k in ('parent', 'name', 'run')))
        if key in seen:
            continue
        seen.add(key)
        parent = named.get(run.get('parent'))
        outcome = run.get('success')
        state = 'done' if outcome is True else 'failed' if outcome is False else None
        node = _node(key, parent, _ROLES.get(name, '子担当'), state, label=name)
        if not parent:
            node['relation'] = '親未確認'
        nodes.append(node)
