import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import {
  isEffectiveTaskAssignment, MAX_TASK_AGENT_ASSIGNEES, normalizeTaskAgentAssignees,
  normalizeTaskAssignmentProjection, taskAgentAssigneeKey, taskAgentNames,
  type RegisteredTaskAssignment, type TaskAgentAssignee,
} from '../../../../../shared/task-agent-assignees';
import type { components } from '../../openapi';
import { api, autonomous, json } from '../../platform';
import { Icon } from '../../Icon';
import { Avatar } from './TaskParts';
import { showAttributePicker } from './attributePicker';
import { FetchState } from './Controls';
import { useLoad, type useCommand } from './data';
import { pathId, person, writable, type TaskDetail, type Workspace } from './model';
import s from './TaskAssignees.module.css';

type Props = {
  ctx: Workspace;
  task: TaskDetail & {metadata?:Record<string,unknown>};
  command: ReturnType<typeof useCommand>;
  open: boolean;
  setOpen: (open:boolean) => void;
  disabled: boolean;
  apply: (changes:Record<string,unknown>) => void;
  reload: () => void;
  children: JSX.Element;
};

const roles = {owner:'責任者',executor:'実行担当',reviewer:'レビュー',observer:'オブザーバー'};

export function TaskAssignees(props:Props) {
  let anchor!: HTMLButtonElement;
  const editable = () => writable(props.ctx,props.task.project_id);
  const enabled = () => !!props.task.id && autonomous(props.ctx.capabilities);
  const registered = useLoad(() => enabled() && props.ctx.online ? '/api/tasks/' + pathId(props.task.id) + '/agent-assignees' : '',
    async (url,signal) => {
      const id = props.task.id;
      return normalizeTaskAssignmentProjection(await api(url,{signal}),id);
    });
  createEffect(() => props.task.updated_at, () => { registered.reload(); }, {defer:true});
  const managed = () => editable() && registered.data()?.can_manage && !registered.data()?.truncated;
  const [expanded,setExpanded] = createSignal(false);
  const candidates = useLoad<components['schemas']['AgentIdentityListResponse']>(() =>
    props.open && expanded() && managed() ? '/api/agents?task_candidates=true&limit=200' : '');
  const owners = createMemo(() => new Set(registered.data()?.assignments
    .filter(row => row.assignment_role === 'owner' && row.state === 'active').map(row => row.agent_id)));
  const [query,setQuery] = createSignal('');
  const matches = createMemo(() => {
    const word = query().trim().toLocaleLowerCase();
    return candidates.data()?.agents.filter(agent => agent.state === 'active' && !agent.is_default_chat_agent && !owners().has(agent.id) &&
      [agent.display_name,agent.slug].some(value => value?.toLocaleLowerCase().includes(word))) ?? [];
  });
  const external = createMemo(() => {
    const data = props.task.metadata;
    if (!data || !Object.hasOwn(data,'agent_assignees')) return [];
    try { return normalizeTaskAgentAssignees(data.agent_assignees); }
    catch { return null; } // Invalid stored labels must not turn an edit into a replacement.
  });
  const humans = () => props.task.assignees?.map(person).join('、');
  const names = createMemo(() => {
    const agents = taskAgentNames(external() ?? [],registered.data()?.assignments ?? []);
    return [humans(),...agents].filter(Boolean).join('、');
  });
  const disabled = () => props.disabled || props.command.busy() || !props.ctx.online;

  function change(agentId:string, remove?:RegisteredTaskAssignment) {
    if (disabled() || !expanded() || !managed() || registered.busy() || !props.open) return;
    const taskId = props.task.id;
    if (remove ? !registered.data()?.assignments.includes(remove) :
      owners().has(agentId) || !matches().some(item => item.id === agentId)) return;
    const base = '/api/agents/' + pathId(agentId) + '/task-assignments';
    const url = remove ? base + '/' + pathId(remove.id) + '/revoke' : base;
    void props.command.createRequest(async () => {
      try {
        await api(url,json('POST',remove ? {} : {task_id:taskId,assignment_role:'owner'}));
      } finally {
        // This endpoint also advances the Task revision. Reconcile even after a lost reply.
        if (props.task.id === taskId) {
          registered.reload();
          props.reload();
        }
      }
    }, () => {});
  }

  function saveExternal(rows:TaskAgentAssignee[]) {
    if (disabled() || !external() || !editable()) return;
    // Only a single-key metadata patch may change external responsibility.
    props.apply({task_metadata:{agent_assignees:rows}});
  }

  const agentCount = () => (registered.data()?.assignments.length ?? 0) + (external()?.length ?? 0);

  function Panel() {
    let panel!:HTMLDivElement;
    onSettled(() => showAttributePicker(panel,anchor,()=>props.setOpen(false)));
    return <div role="group" aria-label="担当者の選択" class={s.panel} ref={panel}>
      <div tabindex="-1" data-autofocus>
        <Show when={editable()} fallback={<span>{humans() || '担当者なし'}</span>}>{props.children}</Show>
      </div>
      <Show when={enabled() || external()?.length || !external()}>
        <button class={s.disclosure} type="button" aria-expanded={expanded() ? 'true' : 'false'}
          onClick={() => setExpanded(value => !value)}>
          <Icon name="agents"/>エージェント
          <Show when={agentCount()}>{count => <span>{count()}</span>}</Show>
          <Icon name="chevron"/>
        </button>
        <div hidden={!expanded()}>
          <Show when={enabled()}>
            <FetchState query={registered}/>
            <Show when={!props.ctx.online}>オフラインのため担当を確認できません。</Show>
            <Show when={registered.data()}>{data => <>
              <Show when={data().truncated}><p role="alert">一部のみ表示中</p></Show>
              <For each={data().assignments} keyed={item => item.id}>{row =>
                <div class={s.line}>
                  <div>
                    <span>{row().display_name} · {roles[row().assignment_role]}{isEffectiveTaskAssignment(row()) ? '' : '（有効期間外）'}</span>
                    <Show when={row().active_from || row().active_until}><small>{row().active_from ?? '指定なし'} ～ {row().active_until ?? '指定なし'}</small></Show>
                  </div>
                  <Show when={managed() && row().state === 'active'}>
                    <button type="button" disabled={disabled() || registered.busy()}
                      aria-label={row().display_name + 'の' + roles[row().assignment_role] + '担当を外す'}
                      onClick={() => change(row().agent_id,row())}>外す</button>
                  </Show>
                </div>}
              </For>
              <Show when={managed() && expanded()}>
                <FetchState query={candidates}/>
                <Show when={candidates.data()}>
                  <Show when={(candidates.data()?.agents.length ?? 0) > 6 || query()}>
                    <input type="search" aria-label="エージェントを絞り込み" placeholder="エージェントを検索…"
                      value={query()} onInput={e => setQuery(e.currentTarget.value)}/>
                  </Show>
                  <div class={s.candidates} role="group" aria-label="エージェントの候補">
                    <For each={matches()} keyed={item => item.id} fallback={<span class="muted">{query() ? '一致するエージェントがいません' : '追加できるエージェントがいません'}</span>}>{item =>
                      <button type="button" disabled={disabled() || registered.busy()}
                        title={item().slug || item().display_name} onClick={() => change(item().id)}>
                        <span>{item().display_name}</span>
                        <span>責任者にする</span>
                      </button>}
                    </For>
                  </div>
                </Show>
              </Show>
            </>}</Show>
          </Show>
          <Show when={external()} fallback={<p role="alert">AoiTalkの外の担当を読み取れないため、変更できません。</p>}>{rows => <>
            <For each={rows()} keyed={taskAgentAssigneeKey}>{item =>
              <div class={s.line}>
                <span>{item().display_name}<small>{item().source} · {item().id}</small></span>
                <Show when={editable()}>
                  <button type="button" disabled={disabled()} aria-label={item().display_name + 'を担当から外す'}
                    onClick={() => saveExternal(rows().filter(row => taskAgentAssigneeKey(row) !== taskAgentAssigneeKey(item())))}>外す</button>
                </Show>
              </div>}
            </For>
            <Show when={editable()}>
              <ExternalForm rows={rows()} disabled={disabled()} save={saveExternal}/>
            </Show>
          </>}</Show>
        </div>
      </Show>
      <Show when={props.command.error()}><p role="alert">{props.command.error()}</p></Show>
    </div>;
  }

  return <>
    <button class={s.trigger} ref={anchor} type="button" title={editable() ? '担当者を編集' : '担当者を確認'} aria-expanded={props.open ? 'true' : 'false'}
      data-empty={names() ? undefined : 'true'}
      onClick={() => { setQuery(''); setExpanded(false); props.setOpen(!props.open); }}>
      <Show when={props.task.assignees?.[0]}>{first => <Avatar name={person(first())}/>}</Show>
      <span>{names() || (enabled() && !registered.data() ? registered.busy() ? '担当を確認中…' : '担当を確認できません' : '未割り当て')}</span>
    </button>
    <Show when={props.open}><Panel/></Show>
  </>;
}

function ExternalForm(props:{rows:TaskAgentAssignee[]; disabled:boolean; save:(rows:TaskAgentAssignee[])=>void}) {
  const [source,setSource] = createSignal('dot');
  const [id,setId] = createSignal('');
  const [name,setName] = createSignal('');
  const [error,setError] = createSignal('');
  const disabled = () => props.disabled || props.rows.length >= MAX_TASK_AGENT_ASSIGNEES;
  function add() {
    if (disabled()) return;
    setError('');
    if (source().trim() === 'aoitalk') { setError('AoiTalkのエージェントは候補から選んでください。'); return; }
    try {
      const rows = normalizeTaskAgentAssignees([...props.rows,{source:source(),id:id(),display_name:name()}]);
      if (rows.length === props.rows.length) { setError('この識別元とIDは登録済みです。'); return; }
      props.save(rows);
    } catch { setError('識別元・ID・表示名を確認してください。'); }
  }
  // Compare with the draft only after the saved rows change, never while typing.
  createEffect(() => props.rows, rows => {
    if (untrack(() => rows.some(row => row.source === source().trim() && row.id === id().trim() && row.display_name === name().trim()))) {
      setId(''); setName('');
    }
  });
  return <details class={s.external}>
    <summary>外部エージェントを追加（{props.rows.length}/{MAX_TASK_AGENT_ASSIGNEES}）</summary>
    <fieldset disabled={disabled()}>
      <label>識別元<input value={source()} maxlength={64} onInput={e => setSource(e.currentTarget.value)}/></label>
      <label>エージェントID<input value={id()} onInput={e => setId(e.currentTarget.value)}/></label>
      <label>表示名<input value={name()} onInput={e => setName(e.currentTarget.value)}/></label>
      <button type="button" class="outline" disabled={!id().trim() || !name().trim() || !source().trim()} onClick={add}>担当を追加</button>
    </fieldset>
    <Show when={error()}><p role="alert">{error()}</p></Show>
  </details>;
}
