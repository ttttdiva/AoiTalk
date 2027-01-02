import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import css from '../features/today/today.module.css';
import { api } from '../platform';
import { useLoad } from '../features/tasks/data';
import { localDay, schedule, type Occurrence, type Task, type TimeEntry } from '../features/tasks/model';
import { Dialog } from './Tools';
import { RefreshOnReturn } from './RefreshOnReturn';
import styles from './Today.module.css';

type Summary = Pick<Task,'id'|'project_id'|'project_name'|'title'|'status'|'priority'|'start_at'|'end_at'|'all_day'|'parent_task_id'> & {
  running?: boolean; triage?: string;
  deleted_at?: string; project_deleted_at?: string; project_is_completed?: boolean;
  active_time_entry?: TimeEntry & {deleted_at?: string};
  effective_start_at?: string | null; effective_end_at?: string | null; effective_all_day?: boolean;
  metadata?: {agent_triage_status?: string};
};
type Data = {tasks: Summary[]; occurrences: (Occurrence & {deleted_at?:string})[]};
const priority:Record<string,number> = {urgent:40,high:28,medium:14,low:4};
const weight:Record<string,number> = {'期限超過':70,'計測中':58,'進行中':50,'今日':34,'高優先度':0};
const closed = (status:string) => ['closed','completed','cancelled','done'].includes(status);

export function planDay(data: Data, now: Date) {
  const day = localDay(now);
  const eligible = data.tasks.filter(t => !t.deleted_at && !t.project_deleted_at && !t.project_is_completed && !closed(t.status));
  const tasks = new Map(eligible.filter(t => !t.parent_task_id).map(t => [t.id, t]));
  const seen = new Set<string>();
  const entries: {task:Summary; title:string; reason:string; date:string; score:number}[] = [];
  function add(task: Summary, row?: Occurrence) {
    const timer = task.active_time_entry;
    const active = task.running || timer && timer.task_id === task.id && !timer.ended_at && !timer.deleted_at;
    const status = row?.status || task.status;
    const start = row ? row.start_at : task.effective_start_at ?? task.start_at;
    const end = row ? row.end_at : task.effective_end_at ?? task.end_at;
    const allDay = row?.all_day ?? task.effective_all_day ?? task.all_day;
    const overdue = end && (allDay || end.length === 10 ? end.slice(0,10) < day : Date.parse(end) < now.getTime());
    const scheduled = start?.slice(0,10) === day || end?.slice(0,10) === day ||
      start && end && start.slice(0,10) < day && end.slice(0,10) > day;
    const reason = active ? '計測中' : row ? (status === 'in_progress' ? '進行中' : '今日') :
      overdue ? '期限超過' : scheduled ? '今日' : status === 'in_progress' ? '進行中' :
      ['urgent','high'].includes(task.priority) ? '高優先度' : '';
    if (!reason) return;
    const score = (priority[task.priority] ?? 8) + (weight[reason] ?? 0) + (active ? 12 : 0) +
      (status === 'review' ? 10 : 0) + (['needs_user','ready'].includes(task.triage ?? task.metadata?.agent_triage_status ?? '') ? 8 : 0);
    entries.push({task, title:row?.title || task.title, reason, score,
      date:schedule({start_at:start,end_at:end,all_day:allDay})});
  }
  for (const row of data.occurrences) {
    const task = tasks.get(row.task_id);
    if (!task || row.deleted_at || row.source_kind === 'recurrence_skip' || closed(row.status)) continue;
    seen.add(task.id);
    add(task, row);
  }
  for (const task of tasks.values()) if (!seen.has(task.id)) add(task);
  entries.sort((a,b) => b.score - a.score || a.date.localeCompare(b.date) || a.title.localeCompare(b.title,'ja'));
  return {entries, count:tasks.size};
}

export async function loadDay(signal?: AbortSignal): Promise<Data> {
  const day = localDay(), init = {...(signal && {signal}), cache:'no-store' as const};
  const query = new URLSearchParams({start_from:day+'T00:00:00', end_to:day+'T23:59:59.999999'});
  const [tasks,occurrences] = await Promise.all([api<Summary[]>('/api/tasks?projection=today',init),
    api<Occurrence[]>('/api/task-occurrences?' + query,init)]);
  return {tasks,occurrences};
}

type PlanProps={open:(id:string,project:string)=>void};

function useDay() {
  const [day,setDay]=createSignal(localDay());
  onSettled(()=>{
    const timer=setInterval(()=>setDay(localDay()),30000);
    return ()=>clearInterval(timer);
  });
  const result=useLoad<Data>(day,(_day,signal)=>loadDay(signal));
  const view=createMemo(()=>planDay(result.data()??{tasks:[],occurrences:[]},new Date()));
  return {result,view};
}

export function Schedule(props:PlanProps & {online:boolean; taskRevision:number}) {
  const {result,view}=useDay();
  const [expanded,setExpanded]=createSignal(false);
  let previous:number|undefined;
  createEffect(()=>props.online?props.taskRevision:-1,revision=>{
    if (revision>=0 && previous!==undefined) result.reload();
    previous=revision;
  });
  const entries=createMemo(()=>view().entries.filter(e=>e.reason!=='高優先度').slice(0,4));
  function when(row:ReturnType<typeof entries>[number]) {
    if (row.reason!=='今日') return row.reason;
    const stamp=localDay().replaceAll('-','/');
    return row.date.replace(stamp+' ','').replace(stamp,'終日')
      .replace(/\b0(\d):/g,'$1:') || row.reason;
  }
  return <section>
    <header><h2>予定と期限</h2>
      <button class={css.quiet} aria-haspopup="dialog" onClick={()=>setExpanded(true)}>一日の計画を立てる</button>
    </header>
    <Show when={result.busy()}><p role="status">読み込み中…</p></Show>
    <Show when={result.error()}><p role="alert">{result.error()} <button onClick={result.reload}>再試行</button></p></Show>
    <Show when={result.data()}>
      <For each={entries()} fallback={<p class={css.empty}>今日の予定はありません。</p>}>{row=>
        <button class={css.line} onClick={()=>props.open(row.task.id,row.task.project_id)}>
          <span>{when(row)}</span><span>{row.title}</span>
        </button>}
      </For>
    </Show>
    <Show when={expanded()}><Dialog name="一日の計画" close={()=>{setExpanded(false);result.reload();}}>
      <DayPlan open={(id,project)=>{setExpanded(false);props.open(id,project);}}/>
    </Dialog></Show>
  </section>;
}

export function DayPlan(props:PlanProps) {
  const {result,view}=useDay();
  return <div class={styles.daily}>
      <div class={styles.overview}>
        <time>{localDay()}</time>
        <RefreshOnReturn blocked={result.busy()} run={result.reload}/>
      </div>
      <Show when={result.busy()}><p role="status">読み込み中…</p></Show>
      <Show when={result.error()}><p role="alert">{result.error()}</p></Show>
      <Show when={result.data()}>
        <div class={styles.stats}>
          <span>未完了 <strong>{view().count}</strong></span>
          <span>計測中 <strong>{view().entries.filter(x => x.reason === '計測中').length}</strong></span>
          <span>期限超過 <strong>{view().entries.filter(x => x.reason === '期限超過').length}</strong></span>
        </div>
        <For each={view().entries} fallback={<p>今日の予定はありません。</p>}>{row =>
          <button class={styles.hit} onClick={() => props.open(row.task.id,row.task.project_id)}>
            <strong>{row.title}</strong>
            <span><span data-reason={row.reason}>{row.reason}</span>　{row.task.project_name}　{row.date}</span>
          </button>}
        </For>
      </Show>
    </div>;
}
