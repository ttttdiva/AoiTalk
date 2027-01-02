import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { FetchState, Status } from './Controls';
import { schedulePage, useLoad } from './data';
import { duration, pathId, scheduleDisplay, type Project, type Task, type Workspace } from './model';
import css from './ProjectProgress.module.css';

const status = (row: Task) => row.effective_status ?? row.status;
const done = (row: Task) => ['closed', 'done', 'completed', 'complete'].includes(status(row));
const deadline = (row: Task) => row.effective_end_at ?? row.end_at;
const allDay = (row: Task) => row.effective_all_day ?? row.all_day;

function late(row: Task, now: number) {
  const end = deadline(row);
  if (!end || done(row) || ['waiting_next_occurrence', 'cancelled', 'canceled'].includes(status(row))) return false;
  // Task schedules are Tokyo wall times. An all-day task is due through the end of its date.
  if (allDay(row)) return Date.parse(end.slice(0, 10) + 'T00:00:00+09:00') + 86400000 <= now;
  return Date.parse(/[Zz]|[+-]\d\d:\d\d$/.test(end) ? end : end + '+09:00') < now;
}

function summarize(tasks: Task[], now: number) {
  const roots = tasks.filter(row => !row.parent_task_id);
  const finished = roots.filter(done);
  const overdue = roots.filter(row => late(row, now));
  const active = roots.filter(row => status(row) === 'in_progress');
  const logged = tasks.filter(row => (row.tracked_seconds ?? 0) > 0)
    .sort((a,b) => b.tracked_seconds! - a.tracked_seconds!);
  const elapsed = duration(logged.reduce((sum,row) => sum + row.tracked_seconds!, 0));
  return {roots, finished, overdue, active, logged, elapsed};
}

export function ProjectProgress(props: {project: Project; ctx: Workspace; openTask?: (task: Task) => void; revision?: number}) {
  // A project the user only browses is read through its own scope, never mixed into participation.
  const query = useLoad(() => '/api/tasks?projection=compact&timing=true&filter_fields=true&'
    + (props.project.is_participating === false ? 'browse_project_id=' : 'project_id=') + pathId(props.project.id),
    async (url, signal) => (await schedulePage(url, signal)).tasks);
  createEffect(() => props.revision, (now, before) => {
    if (before !== undefined && now !== before) query.reload();
  });
  const summary = createMemo(() => summarize((query.data() ?? []).filter(row => row.project_id === props.project.id), Date.now()));
  const total = () => summary().roots.length;
  const finished = () => summary().finished.length;
  const lateCount = () => summary().overdue.length;
  const [group, setGroup] = createSignal(() => { void props.project.id; return ''; });
  const groups = createMemo(() => {
    const rows = summary();
    return [
      {label:'総タスク', rows:rows.roots},
      {label:'完了', rows:rows.finished},
      {label:'進行中', rows:rows.active},
      {label:'遅延', rows:rows.overdue},
      {label:'合計時間', rows:rows.logged},
    ];
  });
  return (
    <section aria-label="タスク集計" class={css.detail}>
      <FetchState query={query}/>
      <Show when={query.data()}>
        <div class={css.meter}>
          <Show when={total()} fallback={<span>タスクなし</span>}>
            <span class={css.count}>親タスクの完了 {finished()}/{total()}</span>
            <strong>{Math.floor(finished()*100/total())}%</strong>
            <span aria-hidden="true" class={css.track}><span style={{width: (100*finished()/total())+'%'}}/></span>
          </Show>
        </div>
        <div class={css.metrics}>
          <For each={groups()} keyed={item => item.label}>{item =>
            <button aria-expanded={group()===item().label?'true':'false'}
              onClick={() => setGroup(value => value===item().label ? '' : item().label)}>
              {item().label==='合計時間' ? '自分の合計時間' : item().label==='総タスク' ? '親タスク数' : '親タスクの'+item().label}
              <strong class={item().label==='遅延' && lateCount() ? css.late : undefined}>
                {item().label==='合計時間' ? summary().elapsed : item().rows.length+'件'}
              </strong>
            </button>}
          </For>
        </div>
        <Show when={groups().find(item => item.label===group())}>{item =>
          <div class={css.activity}>
            <For each={item().rows} keyed={task => task.id} fallback={<span class="muted">該当するタスクはありません。</span>}>{task =>
              <button disabled={props.project.is_participating===false}
                onClick={() => props.openTask ? props.openTask(task()) : props.ctx.navigate('tasks',task().id,props.project.id)}>
                <span>{task().title}</span>
                <Show when={item().label==='遅延'}><span class={css.late}>{scheduleDisplay(deadline(task()),allDay(task()))}</span></Show>
                <Show when={item().label==='合計時間'} fallback={<Status value={status(task())}/>}>
                  {duration(task().tracked_seconds ?? 0)}
                </Show>
              </button>}
            </For>
          </div>}
        </Show>
      </Show>
    </section>
  );
}
