import { createEffect, createMemo, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, autonomous } from '../../platform';
import type { ChatRow } from '../work/api';
import { Status } from '../work/Status';
import { useLoad, type Load } from './data';
import { stamp, type Task, type Workspace } from './model';
import s from './TaskExecution.module.css';

type Source = ReturnType<typeof createTaskIndicators>;
type Refreshable = Pick<Load<unknown>, 'busy' | 'reload'>;

export function useExecutionRefresh(enabled: () => boolean, proposals: Refreshable) {
  createEffect(enabled, active => {
    if (!active) return;
    const refresh = () => {
      if (document.visibilityState !== 'visible' || navigator.onLine === false) return;
      if (!proposals.busy()) proposals.reload();
    };
    const timer = window.setInterval(refresh, 15000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  });
}

// Read only the current page, including collapsed rows. A page is normally 40 tasks;
// the proposal endpoint takes them in batches.
export function createTaskIndicators(ctx: () => Workspace, tasks: () => Task[]) {
  const key = createMemo(() => {
    const screen = ctx();
    if (!screen.online || !screen.user || !autonomous(screen.capabilities)) return '';
    const readable = new Set(screen.projects.filter(p => p.is_participating !== false).map(p => p.id));
    const ids = tasks().filter(t => readable.has(t.project_id) &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(t.id)).map(t => t.id);
    return ids.length ? JSON.stringify([screen.user.id, ...new Set(ids.sort())]) : '';
  });
  const chats = createMemo(() => {
    const result = new Map<string,ChatRow>();
    if (!key()) return result;
    const ids = new Set((JSON.parse(key()) as string[]).slice(1));
    for (const chat of ctx().work?.chats() ?? []) {
      if (!chat.task_id || !ids.has(chat.task_id) || chat.status === 'done' || chat.status === 'cancelled') continue;
      const current = result.get(chat.task_id);
      if (!current || (current.status === 'failed' && chat.status !== 'failed')) result.set(chat.task_id,chat);
    }
    return result;
  });
  const proposals = useLoad(key, async (scope,signal) => {
    const [, ...ids] = JSON.parse(scope) as string[];
    const result = new Map<string,number>();
    for (let i=0; i<ids.length; i+=50) {
      const batch = ids.slice(i,i+50);
      const data = await api<components['schemas']['TaskProposalsResponse']>('/api/task-proposals?task_ids=' + batch.join(','),{signal});
      for (const item of data.proposals) {
        if (item.status === 'pending' && batch.includes(item.task_id))
          result.set(item.task_id,(result.get(item.task_id) ?? 0) + 1);
      }
    }
    return result;
  });
  useExecutionRefresh(() => !!key() && !ctx().route.id, proposals);
  // A proposal may just have been approved or declined in the detail view.
  createEffect(() => ({id:ctx().route.id,key:key()}), (current, previous) => {
    if (!current.id && previous?.id && current.key && current.key === previous.key) proposals.reload();
  });
  const children = createMemo(() => {
    const counts = new Map<string,{closed:number; total:number; pending:number}>();
    for (const task of tasks()) {
      const parent = task.parent_task_id;
      if (!parent || parent === task.id) continue;
      const group = counts.get(parent) ?? {closed:0,total:0,pending:0};
      group.total++;
      if ((task.effective_status ?? task.status) === 'closed') group.closed++;
      group.pending += proposals.data()?.get(task.id) ?? 0;
      counts.set(parent,group);
    }
    return counts;
  });
  return {chats,work:() => key() ? ctx().work : undefined,proposals,children};
}

export function IndicatorNotice(props: {source:Source}) {
  const failed = () => [props.source.work()?.error() && 'チャット',props.source.proposals.error() && '提案'].filter(Boolean).join('・');
  return <Show when={failed()}>
    <div class={s.notice} role="status">{failed()}を取得できません。
      <button onClick={() => {
        const work = props.source.work();
        if (work?.error() && !work.loading()) void work.reload();
        if (props.source.proposals.error() && !props.source.proposals.busy()) props.source.proposals.reload();
      }}>再試行</button>
    </div>
  </Show>;
}

export function TaskIndicators(props:{task:Task; source:Source; separatePending?:boolean}) {
  // Only what still moves or waits for the owner. How finished work went is in the task itself.
  const chat = () => props.source.chats().get(props.task.id);
  const pending = () => props.source.proposals.data()?.get(props.task.id);
  const children = () => props.source.children().get(props.task.id);
  return <Show when={chat() || pending() || children()}>
    <span class={s.indicators}>
      <Show when={chat()}>{row =>
        <span title={['チャット',row().line,stamp(row().updated_at)].filter(Boolean).join('\n')}><Status row={row()}/></span>}
      </Show>
      <Show when={pending()}><span class={s.proposal} title={'承認待ちの提案 ' + pending() + '件'}>承認待ち {pending()}</span></Show>
      <Show when={children()}>{group => <>
        <Show when={!props.separatePending && group().pending}><span class={s.proposal} title="この一覧の子タスクの承認待ち提案">子の承認待ち {group().pending}</span></Show>
        <span class={s.count} title="この一覧の子タスクの完了数 / 件数">子 {group().closed}/{group().total}</span>
      </>}</Show>
    </span>
  </Show>;
}
