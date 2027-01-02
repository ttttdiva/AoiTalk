import { createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { DateRangeField } from '../../DateField';
import { FetchState } from './Controls';
import { periodQuery, usePeriodScope, type FixedScope } from './PeriodScope';
import { useLoad } from './data';
import {
  duration, scheduleDisplay, validDay, weekday, type Workspace,
} from './model';
import { Entries } from './Time';
import { ReportEditor, editDraft, type ReportDraft } from './ReportEditor';
import { ReportTimeline } from './ReportTimeline';
import { reportRange, useReportView, type Range, type ReportSelection } from './reportView';
import { usePeriodNavigation } from './periodNavigation';
import type { ReportEntry } from './reportTime';
import css from './Reports.module.css';
import s from './tasks.module.css';

interface Bucket { key: string; label: string; seconds: number; entries: number; project_name?: string }
const groupNames = {
  by_project: 'プロジェクト別', by_task: 'タスク別', by_user: '担当者別', by_day: '日別',
};
type Group = keyof typeof groupNames;
type Report = Record<Group, Bucket[]> & {
  summary: { total_seconds: number; entry_count: number; active_entries: number };
};
const groups = Object.keys(groupNames) as Group[];
export function reportQuery(span: Range, scope: string) {
  if (!validDay(span.from) || !validDay(span.to) || span.from > span.to) return '';
  const params = periodQuery(scope);
  // Reports clip entries to the date range. Their time axis can differ
  // from the local browser's zone. Pass absolute endpoints, never UTC days.
  params.set('date_from', new Date(span.from + 'T00:00:00').toISOString());
  params.set('date_to', new Date(span.to + 'T23:59:59.999').toISOString());
  return params.toString();
}


function displayBucketLabel(label: string) {
  return validDay(label) ? scheduleDisplay(label, true) : label;
}

function DailyBars(props:{data:Bucket[]}) {
  const max = createMemo(() => props.data.reduce((n,item)=>Math.max(n,item.seconds),1));
  return <section class={css.chart} aria-label="日別の作業時間">
    <div class={s.bar}><h3>日別の作業時間</h3><span class={s.meta}>最長 {duration(max())}</span></div>
    <div class={css.columns}>
      <For each={props.data}>{day =>
        <div title={displayBucketLabel(day.label)+' · '+duration(day.seconds)+' · '+day.entries+'件'}>
          <div class={css.axis}>
            <span style={{height:(day.seconds / max() * 100)+'%'}}><strong>{duration(day.seconds)}</strong></span>
          </div>
          <span>{validDay(day.key) ? day.key.slice(5).replace('-','/')+' '+weekday(day.key) : day.label}</span>
        </div>}
      </For>
    </div>
  </section>;
}

export function createReportFilters(fixed=false) {
  const selection:ReportSelection = {};
  const [group,setGroup] = createSignal<Group>(fixed ? 'by_task' : 'by_project');
  const [descending,setDescending] = createSignal(true);
  return {selection,group,setGroup,descending,setDescending};
}

export function Reports(props: {ctx: Workspace; fixed?: FixedScope; onRefresh?: () => void; filters?:ReturnType<typeof createReportFilters>}) {
  const {selection,group,setGroup,descending,setDescending} = untrack(() => props.filters ?? createReportFilters(!!props.fixed));
  const {display,change,warning} = useReportView(() => props.ctx,selection);
  const [draft,setDraft] = createSignal<ReportDraft>();
  const [locked,lock] = createSignal(false);
  const [now,tick] = createSignal(Date.now());
  const busy = () => locked() || !!draft();
  const access = usePeriodScope(() => props.ctx, () => props.fixed);
  const visibleGroups = () => props.fixed ? groups.filter(key => key !== 'by_project') : groups;
  const scope = access.value;
  const view = () => display().view;
  const range = createMemo(() => reportRange(display()));
  const params = createMemo(() => reportQuery(range(), scope()));
  const report = useLoad<Report>(() => params() && '/api/reports/time?' + params());
  const summary = () => report.data()?.summary;
  const entries = useLoad<ReportEntry[]>(() =>
    params() && (view() !== 'summary' || summary()?.active_entries) ? '/api/time-entries?' + params() : '');
  const rows = createMemo(() => {
    const name = group();
    const values = report.data()?.[name] ?? [];
    const direction = descending() ? -1 : 1;
    return [...values].sort((a, b) => direction * (name === 'by_day'
      ? a.key.localeCompare(b.key) : a.seconds - b.seconds));
  });
  function reload() {
    report.reload();
    entries.reload();
    props.onRefresh?.();
  }
  onSettled(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible' || busy()) return;
      tick(Date.now());
      if (props.ctx.online && summary()?.active_entries && !report.busy() && !entries.busy()) reload();
    },60000);
    const update = () => { if (!busy()) reload(); };
    window.addEventListener('aoitalk-timer-updated',update);
    return () => { clearInterval(timer); window.removeEventListener('aoitalk-timer-updated',update); };
  });
  function openTask(id:string) {
    if (access.readOnly()) access.pick(id);
    else props.ctx.navigate('tasks',id,access.normal() || undefined);
  }
  function choose(value: Group) {
    setDescending(value !== 'by_day');
    setGroup(value);
  }
  function shift(delta: number) {
    if (busy()) return;
    const offset = Math.min(0,display().offset + delta);
    if (offset !== display().offset) change({offset});
  }
  function period(value:'week'|'month'|'today'|'custom', custom?:Range) {
    if (busy()) return;
    change({period:value,offset:0,custom:custom ?? display().custom,
      view: view()==='timeline' && value!=='week' ? 'summary' : view()});
  }
  usePeriodNavigation(() => display().period === 'week' && !busy(),shift);
  return <>
    <fieldset class={[s.toolbar,css.controls]} disabled={busy()}>
      <access.Selector />
      <div class={s.spacer} />
      <div class={css.switcher} role="group" aria-label="レポートのビュー">
        <button aria-pressed={view()==='summary'?'true':'false'} onClick={()=>change({view:'summary'})}>サマリー</button>
        <button aria-pressed={view()==='timeline'?'true':'false'} onClick={()=>change({view:'timeline',period:'week'})}>タイムライン</button>
        <button aria-pressed={view()==='entries'?'true':'false'} onClick={()=>change({view:'entries'})}>記録一覧</button>
      </div>

    </fieldset>
    <div class={[s.report,css.report]} data-view={view()}>
      <fieldset class={[s.row,css.controls]} disabled={busy()}>
        <div class={css.switcher} role="group" aria-label="レポートの期間">
          <button aria-pressed={display().period==='today'?'true':'false'} onClick={()=>period('today')}>今日</button>
          <button aria-pressed={display().period==='week'?'true':'false'} onClick={()=>period('week')}>今週</button>
          <button aria-pressed={display().period==='month'?'true':'false'} onClick={()=>period('month')}>今月</button>
          <button aria-pressed={display().period==='custom'?'true':'false'} onClick={()=>period('custom',range())}>カスタム</button>
        </div>
        <div class={css.range}>
          <Show when={display().period==='week'}>
            <button title="前の週（←）" aria-label="前の週" onClick={()=>shift(-1)}>‹</button>
          </Show>
          <DateRangeField
            from={range().from}
            to={range().to}
            fromLabel="集計開始日"
            toLabel="集計終了日"
            clearable={false}
            disabled={busy()}
            onChange={next => period('custom', next)}
          />
          <Show when={display().period==='week'}>
            <button title="次の週（→）" aria-label="次の週" disabled={!display().offset} onClick={()=>shift(1)}>›</button>
          </Show>
        </div>
        <Show when={display().period==='week' && display().offset}><button class={s.link} onClick={()=>shift(-display().offset)}>今週に戻す</button></Show>
        <Show when={view()==='timeline' && !access.readOnly() && scope() && !scope().startsWith('space:')}>
          <label class={s.inline}><input type="checkbox" checked={display().frames}
            onChange={e=>change({frames:e.currentTarget.checked})}/>予定時間の枠を表示</label>
        </Show>
      </fieldset>
      <access.Preview/>
      <Show when={warning()}><p class={s.notice} role="status">{warning()}</p></Show>
      <Show when={params()} fallback={<p role="alert">集計期間が無効です。</p>}>
        <Show when={report.error() || !report.data()}><FetchState query={report}/></Show>
        <Show when={summary()}>{total =>
          <dl class={css.summary}>
            <div><dt>合計時間</dt><dd>{duration(total().total_seconds)}</dd></div>
            <div><dt>記録数</dt><dd>{total().entry_count}件</dd></div>
            <div><dt>計測中</dt><dd>{total().active_entries}件</dd></div>
          </dl>}
        </Show>
        <Show when={draft()} keyed>{editing =>
          <ReportEditor ctx={props.ctx} scope={scope()} draft={editing} saved={reload} close={()=>setDraft()}/>}
        </Show>
        <Show when={entries.error() || !entries.data()}><FetchState query={entries}/></Show>
        <Show when={view()==='timeline' && entries.data()}>{data =>
          <ReportTimeline ctx={props.ctx} scope={scope()} readOnly={access.readOnly()} previewTask={access.pick} from={range().from} now={now()} entries={data()}
            edit={setDraft} draft={draft()} lock={lock} saved={reload} frames={display().frames}/>}
        </Show>
        <Show when={view()==='entries' && entries.data()}>{data =>
          <Entries ctx={props.ctx} entries={data()} saved={reload} showTask editing={entry=>setDraft(editDraft(entry))} locked={busy()} preview={access.readOnly()?access.pick:undefined}/>}
        </Show>
        <Show when={view()==='summary' && report.data()}>{data => <>
          <div class={css.breakdown}>
            <div class={css.buckets}>
              <div class={s.tabs} role="group" aria-label="集計単位">
                <For each={visibleGroups()}>{key =>
                  <button aria-pressed={group() === key ? 'true' : 'false'} onClick={() => choose(key)}>{groupNames[key]}</button>
                }</For>
              </div>
            <table class={s.table}>
              <thead><tr>
                <th scope="col" aria-sort={group() === 'by_day' ? (descending() ? 'descending' : 'ascending') : undefined}>
                  <Show when={group() === 'by_day'} fallback="対象">
                    <button onClick={() => setDescending(!descending())}>開始日 {descending() ? '↓' : '↑'}</button>
                  </Show>
                </th>
                <th scope="col">記録数</th>
                <th scope="col" aria-sort={group() !== 'by_day' ? (descending() ? 'descending' : 'ascending') : undefined}>
                  <Show when={group() !== 'by_day'} fallback="作業時間">
                    <button onClick={() => setDescending(!descending())}>作業時間 {descending() ? '↓' : '↑'}</button>
                  </Show>
                </th>
                <th scope="col">構成比</th>
              </tr></thead>
              <tbody>
                <For each={rows()} fallback={<tr><td colspan={4}>期間内に作業記録はありません。</td></tr>}>{bucket => {
                  const text = () => displayBucketLabel(bucket.label);
                  return <tr>
                    <th scope="row">
                      <Show when={group() === 'by_project' && !access.readOnly() || group() === 'by_task'} fallback={text()}>
                        <button class={s.link} onClick={() =>
                          group() === 'by_task' ? openTask(bucket.key) : props.ctx.navigate('projects',bucket.key)}>{text()}</button>
                        <Show when={group() === 'by_task'}><div class={s.meta}>{bucket.project_name}</div></Show>
                      </Show>
                    </th>
                    <td>{bucket.entries}件</td>
                    <td>{duration(bucket.seconds)}</td>
                    <td><div class={s.proportion}>
                      <meter aria-label={text() + 'の構成比'} value={bucket.seconds} min={0} max={summary()?.total_seconds || 1} />
                      {(100 * bucket.seconds / (summary()?.total_seconds || 1)).toFixed(1)}%
                    </div></td>
                  </tr>;
                }}</For>
              </tbody>
            </table>
            </div>
            <Show when={data().by_day.length}><DailyBars data={data().by_day}/></Show>
          </div>
          <Show when={summary()?.active_entries && entries.data()}>
            <section class={css.active}>
              <h3>計測中の作業</h3>
              <For each={entries.data()?.filter(row=>!row.ended_at)} fallback={<p class={s.meta}>期間内に開始した計測はありません。</p>}>{row =>
                <div class={s.row}>
                  <button class={s.link} onClick={()=>access.readOnly()?access.pick(row.task_id):props.ctx.navigate('tasks',row.task_id,row.project_id)}>{row.task_title}</button>
                  <span class={s.meta}>{row.project_name}</span><time>{duration((now()-Date.parse(row.started_at))/1000)}</time>
                </div>}
              </For>
            </section>
          </Show>
          <Show when={group()!=='by_task' && data().by_task.length}>
            <section class={css.tasks}>
              <h3>タスク別工数</h3>
              <For each={data().by_task}>{bucket =>
                <button onClick={()=>openTask(bucket.key)}>
                  <strong>{bucket.label}</strong><span class={s.meta}>{bucket.project_name}</span>
                  <meter min={0} max={data().by_task[0]?.seconds || 1} value={bucket.seconds} aria-label={bucket.label+'の作業時間'}/>
                  <span>{duration(bucket.seconds)}（{bucket.entries}件）</span>
                </button>}
              </For>
            </section>
          </Show>
        </>}</Show>
      </Show>
    </div>
  </>;
}
