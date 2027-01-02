import { createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { autonomous } from '../../platform';
import type { ChatRow } from '../work/api';
import { Face } from '../work/Face';
import { Status } from '../work/Status';
import type { Work } from '../work/store';
import { FetchState } from './Controls';
import { useLoad } from './data';
import { stamp, type Task, type Workspace } from './model';
import { SectionHeader } from './TaskParts';
import s from './TaskExecution.module.css';

export function ProjectChats(props: {ctx: Workspace; projectId: string}) {
  return <Related ctx={props.ctx} projectId={props.projectId}/>;
}

export function TaskChats(props: {ctx: Workspace; task: Task}) {
  return <Related ctx={props.ctx} projectId={props.task.project_id} taskId={props.task.id}/>;
}

type Scope = {ctx: Workspace; projectId: string; taskId?: string};

function Related(props: Scope) {
  const allowed = () => autonomous(props.ctx.capabilities) && !props.taskId?.startsWith('remote:') &&
    !props.projectId.startsWith('remote:') && props.ctx.projects.some(p => p.id === props.projectId && p.is_participating !== false);
  return <Show when={allowed() && props.ctx.work} keyed>{work =>
    <Show when={props.taskId ?? props.projectId} keyed>{id =>
      <Rows {...props} work={work} id={id}/>}
    </Show>}
  </Show>;
}

function Rows(props: Scope & {work: Work; id: string}) {
  const {work,taskId,id} = untrack(() => ({work: props.work, taskId: props.taskId, id: props.id}));
  const step = taskId ? 4 : 20;
  const [limit, setLimit] = createSignal(step);
  const scope = taskId ? {task_id: id} : {project_id: id};
  // The shell already has every open chat. Fetch older results only when its list is partial.
  const [older, setOlder] = createSignal<ChatRow[]>([]);
  const [cursor, setCursor] = createSignal('');
  const history = useLoad(() => work.more() && props.ctx.online ? cursor() || 'first' : '', async (key, signal) => {
    const page = await work.api.chats({...scope, ...(key !== 'first' && {before: key})});
    if (signal.aborted) return;
    const next = page.chats.at(-1)?.updated_at;
    if (page.more && (!next || next === key)) throw new Error('過去のチャットを取得できません。');
    setOlder(previous => key === 'first' ? page.chats : [...previous,...page.chats]);
    return page.more ? next : undefined;
  });
  const rows = createMemo(() => {
    const combined = new Map<string,ChatRow>();
    for (const row of [...work.chats(), ...(work.more() ? older() : [])]) {
      if (props.taskId ? row.task_id !== props.taskId : row.project_id !== props.projectId) continue;
      if (!combined.has(row.id)) combined.set(row.id, row);
    }
    return [...combined.values()];
  });
  return <section class={s.execution} aria-label="チャット">
    <SectionHeader icon="conversations" title="チャット"/>
    <Show when={!props.ctx.online}><span role="status">オフラインのため、最新の状態を確認できません。</span></Show>
    <Show when={work.error()}>
      <div class={s.notice} role="alert">チャットを更新できません。
        <button type="button" disabled={work.loading() || !props.ctx.online} onClick={() => void work.reload()}>再試行</button>
      </div>
    </Show>
    <Show when={rows().length === 0 && !work.error() && !history.error() && props.ctx.online}>
      <span role="status">{work.loading() || history.busy() ? '読み込み中…' : 'チャットはありません。'}</span>
    </Show>
    <For each={rows().slice(0,limit())} keyed={row => row.id}>{row =>
      <ChatLine ctx={props.ctx} work={work} row={row()} detail={!!props.taskId}/>}
    </For>
    <Show when={rows().length || history.error()}><FetchState query={history}/></Show>
    <Show when={rows().length > limit() || history.data()}>
      <button type="button" disabled={history.busy()} onClick={() => {
        const next = history.data();
        if (next && limit() >= rows().length) setCursor(next);
        setLimit(value => value + step);
      }}>さらに表示</button>
    </Show>
  </section>;
}

function ChatLine(props: {ctx: Workspace; work: Work; row: ChatRow; detail: boolean}) {
  const {work,id} = untrack(() => ({work: props.work, id: props.row.id}));
  const last = useLoad(() => props.detail && props.ctx.online ? props.row.updated_at : '',
    async () => (await work.api.messages(id, {limit: 1})).messages.at(-1));
  const text = () => {
    const message = last.data();
    return message?.text ? message.handle + '　' + message.text : props.row.line;
  };
  const members = () => props.row.members?.map(member => member.handle).join('、') ?? '';
  return <>
    <button type="button" class={s.chatRow} onClick={() => props.ctx.navigate('work', props.row.id)}>
      <Show when={props.row.members?.[0]}>{member => <Face member={member()}/>}</Show>
      <span class={s.body}>
        <span class={s.line}><strong title={props.row.title}>{props.row.title}</strong><Status row={props.row}/></span>
        <span class={s.line}><span title={members()}>{members() || '担当未定'}</span><time datetime={props.row.updated_at}>{stamp(props.row.updated_at)}</time></span>
        <Show when={text() && text() !== props.row.title}><span title={text()}>{text()}</span></Show>
      </span>
    </button>
    <Show when={last.busy() && !text()}><span role="status">最後の発言を読み込み中…</span></Show>
    <Show when={last.error()}><div class={s.notice} role="alert">最後の発言を取得できません。
      <button type="button" disabled={last.busy()} onClick={last.reload}>再試行</button>
    </div></Show>
  </>;
}
