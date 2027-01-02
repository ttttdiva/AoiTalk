import { createEffect, createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { api, ApiError, json } from '../../platform';
import { useCommand, useLoad } from './data';
import { FetchState, FormDialog } from './Controls';
import { canChange } from './reportTime';
import { Icon } from '../../Icon';
import { duration, field, localDay, localTime, pathId, person, stamp, type Task, type TimeEntry, type Workspace } from './model';
import s from './tasks.module.css';
import detailCss from './TaskDetail.module.css';

function Elapsed(props: { since: string }) {
  const [clock, tick] = createSignal(Date.now());
  onSettled(() => {
    const handle = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(handle);
  });
  return <time class={s.elapsed}>{duration((clock() - new Date(props.since).getTime()) / 1000)}</time>;
}

type TimeProps = { ctx: Workspace; saved: () => void };

export function Timer(props: TimeProps & { task: Task }) {
  const active = useLoad<TimeEntry | null>(() => '/api/time-entries/active');
  const command = useCommand(() => props.ctx);
  onSettled(() => {
    const reload = () => { active.reload(); props.saved(); };
    window.addEventListener('aoitalk-timer-updated', reload);
    return () => window.removeEventListener('aoitalk-timer-updated', reload);
  });
  const running = () => active.data()?.task_id === props.task.id;
  function submit() {
    const current = active.data();
    if (current === undefined) return;
    const stop = current?.task_id === props.task.id;
    if (!stop && current && !window.confirm(`「${current.task_title}」の計測を停止し、このタスクの計測を始めますか？`)) return;
    const body = stop ? { time_entry_id: current.id } : { task_id: props.task.id };
    void command.createRequest(() => api('/api/time-entries/' + (stop ? 'stop' : 'start'), json('POST', body)), () => {
      active.reload();
      props.saved();
    });
  }
  return <>
    <button type="button" onClick={submit} data-task-timer aria-keyshortcuts="Alt+s"
      aria-label={running() ? '計測を停止' : '計測を開始'}
      title={(running() ? '計測を停止' : '計測を開始')+'（Alt＋S）'}
      disabled={active.data() === undefined || active.busy() || command.busy() || !props.ctx.online}>
      <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
        <path d={running() ? 'M3 3h10v10H3z' : 'M4 2l10 6-10 6z'}/>
      </svg>
    </button>
    <Show when={active.error()}><FetchState query={active}/></Show>
    <Show when={active.data()}>{current =>
      <button type="button" class={s.link} title={'計測中　'+current().task_title}
        aria-label={'計測中のタスクを開く　'+current().task_title}
        onClick={() => props.ctx.navigate('tasks', current().task_id)}>
        <Show when={!running()}>別タスク</Show>
        <Elapsed since={current().started_at}/>
      </button>
    }</Show>
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
  </>;
}

function timeInput(value: string | undefined, fallback: number) {
  const time = value ? new Date(value) : new Date(fallback);
  return `${localDay(time)}T${localTime(time)}`;
}

export function EntryEditor(props: TimeProps & {
  taskId: string; entry?: TimeEntry; close: () => void;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const command = useCommand(() => props.ctx);
  const now = Date.now();
  function submit(data: FormData, committed: () => void) {
    const entry = props.entry;
    void command.createRequest(async () => {
      const from = field(data, 'start');
      const to = field(data, 'end');
      if (!from || !to || from >= to) throw new ApiError(400, '終了時刻を開始時刻より後にしてください。');
      const values: Record<string, string> = { note: field(data, 'note') };
      if (!entry || timeInput(entry.started_at, now) !== from) values.started_at = new Date(from).toISOString();
      if (!entry?.ended_at || timeInput(entry.ended_at, now) !== to) values.ended_at = new Date(to).toISOString();
      if (entry) return api('/api/time-entries/' + pathId(entry.id), json('PATCH', values));
      return api('/api/time-entries/log', json('POST', { task_id: props.taskId, ...values }));
    }, () => {
      committed();
      props.close();
      props.saved();
    });
  }
  return <FormDialog inline ctx={props.ctx} title={props.entry ? '作業記録を編集' : '作業時間を記録'}
    close={props.close} save={submit} submit="記録を保存" busy={command.busy()} error={command.error()}
    onDirtyChange={props.onDirtyChange} onBusyChange={props.onBusyChange}>
    <div class={s.columns}>
      <label>作業開始<SingleDateField label="作業開始" name="start" withTime required defaultValue={timeInput(props.entry?.started_at, now - 3600000)} /></label>
      <label>作業終了<SingleDateField label="作業終了" name="end" withTime required defaultValue={timeInput(props.entry?.ended_at ?? undefined, now)} /></label>
    </div>
    <label>メモ<textarea name="note" rows={3} defaultValue={props.entry?.note ?? ''} /></label>
  </FormDialog>;
}

export function Entries(props: TimeProps & {
  entries: TimeEntry[];
  showTask?: boolean;
  editing?: (entry: TimeEntry) => void;
  locked?: boolean;
  preview?: ((id: string) => void) | undefined;
  iconActions?: boolean;
  emptyText?: string | null;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const [edit, setEdit] = createSignal<TimeEntry>();
  const [editBusy, setEditBusy] = createSignal(false);
  const command = useCommand(() => props.ctx);
  createEffect(() => command.busy() || editBusy(), busy => { props.onBusyChange?.(busy); });
  onSettled(() => () => {
    props.onDirtyChange?.(false);
    props.onBusyChange?.(false);
  });
  function remove(row: TimeEntry) {
    if (props.locked || props.preview || !canChange(props.ctx, row)) return;
    if (!window.confirm(`${stamp(row.started_at)} の作業記録を削除しますか？`)) return;
    void command.createRequest(() => api('/api/time-entries/' + pathId(row.id), { method: 'DELETE' }), props.saved);
  }
  const emptyFallback = () => {
    if (props.emptyText === null) return null;
    if (props.emptyText !== undefined) return <p class={detailCss.emptyHint}>{props.emptyText}</p>;
    return <p class={s.empty}>作業記録はありません。</p>;
  };
  return <>
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    <For each={props.entries} fallback={emptyFallback()}>{entry =>
      <div class={s.entry}>
        <div>
          <Show when={props.showTask}>
            <button class={s.link} onClick={() => props.preview ? props.preview(entry.task_id) : props.ctx.navigate('tasks', entry.task_id)}>{entry.task_title}</button>
          </Show>
          <div class={s.meta}>{person(entry)}　{stamp(entry.started_at)} 〜 {stamp(entry.ended_at) || '計測中'}</div>
          <Show when={entry.note}><p class={s.copy}>{entry.note}</p></Show>
        </div>
        <strong class={s.elapsed}>{entry.duration_seconds != null ? duration(entry.duration_seconds) : '計測中'}</strong>
        <Show when={!props.preview && entry.ended_at && canChange(props.ctx, entry)}>
          <div class={s.row}>
            <Show when={props.iconActions} fallback={<>
              <button disabled={props.locked || !!edit() || command.busy() || !props.ctx.online} onClick={() => props.editing ? props.editing(entry) : setEdit(entry)}>編集</button>
              <button class={s.remove} disabled={props.locked || !!edit() || command.busy() || !props.ctx.online} onClick={() => remove(entry)}>削除</button>
            </>}>
              <button type="button" class={detailCss.iconBtn} aria-label="編集" title="作業記録を編集"
                disabled={props.locked || !!edit() || command.busy() || !props.ctx.online}
                onClick={() => props.editing ? props.editing(entry) : setEdit(entry)}>
                <Icon name="edit"/>
              </button>
              <button type="button" class={[detailCss.iconBtn, detailCss.iconBtnDanger]} aria-label="削除" title="作業記録を削除"
                disabled={props.locked || !!edit() || command.busy() || !props.ctx.online}
                onClick={() => remove(entry)}>
                <Icon name="remove"/>
              </button>
            </Show>
          </div>
        </Show>
      </div>
    }</For>
    <Show when={edit()} keyed>{entry =>
      <EntryEditor ctx={props.ctx} saved={props.saved} entry={entry} taskId={entry.task_id}
        onDirtyChange={props.onDirtyChange} onBusyChange={setEditBusy}
        close={() => setEdit()} />
    }</Show>
  </>;
}
