import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { Choice } from '../../Choice';
import { SingleDateField } from '../../DateField';
import { Icon } from '../../Icon';
import { trackDropdown } from '../../shell/layers';
import { CalendarWeek } from './CalendarWeek';
import { CalendarPicker } from './CalendarPicker';
import { useCalendarActions } from './CalendarActions';
import { periodQuery, usePeriodScope, type FixedScope } from './PeriodScope';
import { usePeriodPreferences } from './periodPreferences';
import css from './CalendarWeek.module.css';
import { usePeriodNavigation } from './periodNavigation';
import { taskOperation, taskPage, useCommand, useLoad, type Load } from './data';
import { api, ApiError, message } from '../../platform';
import {
  addDays, monday, monthStart, occursOn, shiftMonth, singleAppointment, today, validDay, weekday, writable,
  type Occurrence, type TaskDraft, type Workspace,
} from './model';
import { saveSchedule, scheduleModes } from './Occurrences';
import { TaskWindow } from './TaskDetail';
import { defaultTaskProject, resourceColor, pathId, schedule, scheduleDisplay, type TaskDetail } from './model';
import { TaskCreateWindow } from './TaskCreate';
import { japaneseHoliday } from './japaneseHolidays';
import s from './tasks.module.css';

// A non-recurring appointment belongs to the Task. It deliberately has no
// mirrored task_occurrences row. Existing mirrors from older imports lose
// to the Task row, and never cause an occurrence mutation on a one-off.
async function appointments(url: string, signal: AbortSignal) {
  const rows = new Map<string, Occurrence>();
  let offset = 0;
  let previousLast: string | undefined;
  for (;;) {
    const page = await taskPage(url + '&offset=' + offset, signal);
    for (const task of page.tasks) {
      const item = singleAppointment(task);
      if (item) rows.set(task.id, item);
    }
    if (!page.more) return rows;
    const last = page.tasks.at(-1)?.id;
    if (!last || last === previousLast) throw new ApiError(502, '予定の続きが取得できません。');
    previousLast = last;
    offset += page.tasks.length;
  }
}

/** Consecutive viewport dates, each with the ordered appointments that span it.
 * Look up the first day once per appointment instead of filtering the full history
 * once per day. The canonical midnight and skipped-occurrence rules stay in occursOn. */
export function indexAgenda(days: string[], tasks: Map<string,Occurrence> | undefined, slots: Occurrence[]) {
  const result = new Map<string,Occurrence[]>(days.map(day => [day,[]]));
  const first = days[0];
  if (!first) return result;
  const indexes = new Map(days.map((day,index) => [day,index]));
  const rows = [...(tasks?.values() ?? []), ...slots.filter(row => !tasks?.has(row.task_id))];
  rows.sort((a,b) => (a.start_at ?? a.end_at ?? '').localeCompare(b.start_at ?? b.end_at ?? ''));
  for (const row of rows) {
    const start = (row.start_at || row.end_at)?.slice(0,10);
    if (!start) continue;
    const index = start < first ? 0 : indexes.get(start);
    if (index === undefined) continue;
    for (let i = index; i < days.length; i++) {
      const day = days[i]!;
      if (!occursOn(row,day)) break;
      result.get(day)!.push(row);
    }
  }
  return result;
}

const CALENDAR_CACHE_LIMIT = 24;
type CalendarLoad<T> = Load<T> & { ready: () => boolean };

// Keeps calendar months cached per instance and revalidates in the background
// so month navigation never blanks the grid or inserts layout-shifting loading banners.
// Switching scope clears the previous fallback immediately to avoid cross-scope bleed.
function useCalendarLoad<T>(
  path: () => string,
  scopeKey: () => string,
  fetcher = (url: string, signal: AbortSignal) => api<T>(url, { signal }),
): CalendarLoad<T> {
  const url = createMemo(path);
  const cache = new Map<string, T>();
  const [revision, bump] = createSignal(0);
  const [cacheGen, bumpCache] = createSignal(0);
  const [answer, setAnswer] = createSignal<{
    url: string; revision: number; value?: T; error?: string;
  }>();
  const [fallback, setFallback] = createSignal<T | undefined>(() => {
    scopeKey();
    return undefined;
  });
  createEffect(() => ({ url: url(), revision: revision() }), key => {
    if (!key.url) return;
    const cached = cache.get(key.url);
    if (cached !== undefined) {
      cache.delete(key.url);
      cache.set(key.url, cached);
    }
    const job = new AbortController();
    void fetcher(key.url, job.signal).then(value => {
      if (job.signal.aborted) return;
      cache.delete(key.url);
      cache.set(key.url, value);
      if (cache.size > CALENDAR_CACHE_LIMIT) {
        const oldest = cache.keys().next().value;
        if (oldest !== undefined) cache.delete(oldest);
      }
      bumpCache(n => n + 1);
      setFallback(() => value);
      setAnswer({ url: key.url, revision: key.revision, value });
    }, error => {
      if (!job.signal.aborted) setAnswer({ url: key.url, revision: key.revision, error: message(error) });
    });
    return () => job.abort();
  });
  const current = createMemo(() => answer()?.url === url() ? answer() : undefined);
  return {
    data: () => {
      const target = url();
      cacheGen();
      if (!target) return undefined;
      const cur = current();
      if (cur?.value !== undefined) return cur.value;
      const cached = cache.get(target);
      if (cached !== undefined) return cached;
      return fallback();
    },
    ready: () => {
      const target = url();
      cacheGen();
      if (!target) return false;
      return current()?.value !== undefined || cache.has(target);
    },
    busy: () => !!url() && current()?.revision !== revision(),
    error: () => current()?.error ?? '',
    reload: () => {
      cache.clear();
      bumpCache(n => n + 1);
      bump(n => n + 1);
    },
  };
}

type ViewName='dayGridMonth'|'timeGridWeek'|'listWeek';
type CalendarSettings={
  current_view?:ViewName; current_date?:string; show_closed?:boolean; hide_recurring?:boolean;
  expanded_week_key?:string|null; start_monday?:boolean; list_month?:boolean; show_docs?:boolean;
};
const views={month:'dayGridMonth',week:'timeGridWeek',list:'listWeek'} as const;

export function createCalendarFilters() {
  const [expanded,setExpanded] = createSignal('');
  const [storedDay,setStoredDay] = createSignal('');
  const [listMonth,setListMonth] = createSignal(false);
  const [mode,setMode] = createSignal<keyof typeof views>('month');
  const [hideRecurring,setHideRecurring] = createSignal(false);
  const [includeClosed,setIncludeClosed] = createSignal(false);
  const [docsLayer,setDocsLayer] = createSignal(false);
  const [startMonday,setStartMonday] = createSignal(false);
  return {expanded,setExpanded,storedDay,setStoredDay,listMonth,setListMonth,mode,setMode,
    hideRecurring,setHideRecurring,includeClosed,setIncludeClosed,docsLayer,setDocsLayer,startMonday,setStartMonday,changed:false};
}

export function Calendar(props: {ctx: Workspace; fixed?: FixedScope; onRefresh?: () => void; filters?: ReturnType<typeof createCalendarFilters>}) {
  const access=usePeriodScope(()=>props.ctx, ()=>props.fixed);
  const scope=access.value;
  const filters = untrack(() => props.filters) ?? createCalendarFilters();
  const {expanded,setExpanded,storedDay,setStoredDay,listMonth,setListMonth,mode,setMode,
    hideRecurring,setHideRecurring,includeClosed,setIncludeClosed,docsLayer,setDocsLayer,startMonday,setStartMonday} = filters;
  const [changing,setChanging]=createSignal(false);
  const [settingsOpen,setSettingsOpen]=createSignal(false);
  let panel!:HTMLDivElement;
  let settings!:HTMLDetailsElement;
  createEffect(()=>settings,()=>{
    const controller=new AbortController();
    const {signal}=controller;
    document.addEventListener('pointerdown',e=>{
      if(settings.open && !e.composedPath().includes(settings))settings.open=false;
    },{signal,capture:true});
    document.addEventListener('keydown',e=>{
      if(settings.open && e.key==='Escape' && !(e.isComposing || e.keyCode === 229)){
        settings.open=false;
        settings.querySelector('summary')?.focus();
        e.preventDefault();
        e.stopPropagation();
      }
    },{signal,capture:true});
    return ()=>controller.abort();
  });
  const [selection,select]=createSignal<Occurrence>();
  const detail=useLoad<TaskDetail>(()=>selection()?'/api/tasks/'+pathId(selection()!.task_id)+'?projection=panel':'');
  const [dateError,setDateError]=createSignal('');
  const [dropTarget,setDropTarget]=createSignal('');

  let drag:{row:Occurrence;date:string;resize:boolean;scope:string}|undefined;
  type Change={scope:string;row:Occurrence;start:string|null;end:string|null};
  const [pending,setPending]=createSignal<Change|undefined>(() => { scope(); return undefined; });
  const [moveMode,setMoveMode]=createSignal(()=>{ pending(); return 'single'; });
  const reschedule=useCommand(()=>props.ctx);
  const commit=taskOperation();
  const [showDay,setShowDay]=createSignal(false);
  const weekly=()=>mode()==='week' || mode()==='list' && !listMonth();
  const prefs = usePeriodPreferences<CalendarSettings>(()=>props.ctx,'calendar_view',saved=>{
    if (filters.changed) return;
    if(saved.current_view==='timeGridWeek') setMode('week');
    if(saved.current_view==='listWeek') setMode('list');
    if(validDay(saved.current_date?.slice(0,10))) setStoredDay(saved.current_date!.slice(0,10));
    if(validDay(saved.expanded_week_key ?? '')) setExpanded(saved.expanded_week_key!);
    setHideRecurring(saved.hide_recurring===true);
    setIncludeClosed(saved.show_closed===true);
    setStartMonday(saved.start_monday===true);
    setListMonth(saved.list_month===true);
    setDocsLayer(saved.show_docs===true);
  });
  function save(patch:CalendarSettings) {
    filters.changed = true;
    prefs.save(patch);
  }
  function changeMode(value:keyof typeof views) {
    setMode(value);
    setShowDay(false);
    save({current_view:views[value]});
  }
  createEffect(settingsOpen,visible=>{
    if(!visible) return;
    const controller=new AbortController();
    trackDropdown(panel,settings.querySelector('summary')!,'bottom',controller.signal);
    return ()=>controller.abort();
  });
  const [draft, setDraft] = createSignal<TaskDraft>();
  const day = createMemo(() => {
    const value = props.ctx.route.id;
    return validDay(value) ? value : storedDay() || today();
  });
  const first = createMemo(() => {
    const date=weekly()?day():monthStart(day());
    return startMonday()?monday(date):addDays(date,-new Date(date+'T12:00').getDay());
  });
  const days = createMemo(() => Array.from({length: weekly() ? 7 : 42}, (_, n) => addDays(first(), n)));
  const query = useCalendarLoad<Occurrence[]>(() => {
    const params = periodQuery(scope());
    params.set('start_from', first() + 'T00:00:00');
    params.set('end_to', addDays(first(), days().length - 1) + 'T23:59:59.999999');
    return '/api/task-occurrences?' + params;
  }, scope);
  const single = useCalendarLoad(() => {
    const params = periodQuery(scope());
    params.set('projection','compact');
    params.set('limit','100');
    params.set('schedule_from', first() + 'T00:00:00');
    params.set('schedule_to', addDays(first(), days().length - 1) + 'T23:59:59.999999');
    return '/api/tasks?' + params;
  }, scope, appointments);
  type DatedNode={id:string;node:{id:string;title:string;project_id?:string};field:{name:string};start:string;end:string};
  const docs=useCalendarLoad<{items:DatedNode[]}>(()=>{
    if(!docsLayer() || access.readOnly())return '';
    const params=periodQuery(scope());
    params.set('start',first()+'T00:00:00');
    params.set('end',days().at(-1)+'T23:59:59.999999');
    return '/api/docs/calendar-items?'+params;
  }, scope);
  function refresh() {
    if(docsLayer())docs.reload();
    single.reload();
    query.reload();
    props.onRefresh?.();
  }
  const agenda=createMemo(()=>{
    const slots=hideRecurring()?[]:[...(query.data()??[])];
    for(const item of docs.data()?.items??[])slots.push({
      id:item.id,task_id:'docs:'+item.id,docsNodeId:item.node.id,title:item.node.title+'（'+item.field.name+'）',
      project_id:item.node.project_id??'',project_name:'Docs',project_color:'#0ea5e9',status:'docs',
      all_day:true,start_at:item.start,end_at:item.end,source_kind:'docs',is_generated:false,
    });
    const indexed=indexAgenda(days(),single.data(),slots);
    if(!includeClosed())for(const [d,rows] of indexed)indexed.set(d,rows.filter(r=>!['closed','cancelled'].includes(r.status)));
    return indexed;
  });
  const ready = createMemo(() => query.ready() && single.ready());
  const visibleDays=createMemo(()=>days().filter(d=>(weekly() || d.slice(0,7)===day().slice(0,7)) && (agenda().get(d)?.length || japaneseHoliday(d))));
  const weekKey=(date:string)=>startMonday()?monday(date):addDays(date,-new Date(date+'T12:00').getDay());
  function expand(date:string) {
    const value=expanded()===weekKey(date)?'':weekKey(date);
    setExpanded(value); save({expanded_week_key:value||null});
  }
  const caption=()=>weekly()?scheduleDisplay(first(), true)+' 〜 '+scheduleDisplay(days()[6], true) :
    day().slice(0,4)+'年'+Number(day().slice(5,7))+'月';
  const target = () => access.readOnly() ? undefined : defaultTaskProject(props.ctx,scope());
  const commands=useCalendarActions(()=>props.ctx,scope,
    ()=>access.readOnly() || !!selection() || !!pending() || !!draft() || reschedule.busy(),openRow,refresh);
  function selectDay(value:string) { move(value); setShowDay(true); }
  function create(value:string,interval?:{start:string;end:string}) {
    const project=target();
    if (!props.ctx.online || !project) { selectDay(value); return; }
    setDraft({projectId:project.id,...(interval?{interval}:{day:value})});
  }
  function openRow(row:Occurrence) {
    if(access.readOnly()){access.pick(row.task_id);return;}
    if(row.docsNodeId){props.ctx.navigate('docs',row.docsNodeId);return;}
    setDraft(undefined);select(row);
  }
  function drop(event:DragEvent,date:string) {
    const source=drag;
    drag=undefined;setDropTarget('');
    if(access.readOnly() || !source || source.scope !== scope() || pending() || reschedule.busy() || !props.ctx.online || !writable(props.ctx,source.row.project_id))return;
    event.preventDefault();
    const {row,resize}=source;
    const delta=(Date.parse(date)-Date.parse(source.date))/86400000;
    if(!delta)return;
    const shift=(value:string|null)=>value?addDays(value.slice(0,10),delta)+value.slice(10):null;
    const start=resize?row.start_at:shift(row.start_at);
    const end=shift(row.end_at);
    if(start && end && end<start){setDateError('Due DateはStart Date以降にしてください。');return;}
    setDateError('');setPending({scope:scope(),row,start,end});
  }
  function confirmMove() {
    const movement=pending();if(access.readOnly() || !movement || movement.scope !== scope() || reschedule.busy() || !props.ctx.online || !writable(props.ctx,movement.row.project_id))return;
    const {row,start,end}=movement;
    const values={start_at:start,end_at:end,all_day:row.all_day,...(row.source_kind!=='task'&&{
      mode:moveMode(),original_start_at:row.original_start_at??row.start_at,
    })};
    void reschedule.createRequest(()=>saveSchedule(row,values,commit),()=>{setPending(undefined);refresh();});
  }
  const projectColors=createMemo(()=>new Map(props.ctx.projects.map(p=>[p.id,p.color??p.metadata?.color])));
  const editable=(row:Occurrence)=>!access.readOnly() && !pending() && !reschedule.busy() &&
    !commands.locked() && !row.docsNodeId && props.ctx.online && writable(props.ctx,row.project_id);
  function card(row:Occurrence,date:string,full=false,timed=false) {
    const draggable=()=>!timed && editable(row);
    const project=()=>resourceColor(row.project_color)??resourceColor(projectColors().get(row.project_id))??'var(--primary)';
    const singleTag=row.tags?.length===1?resourceColor(row.tags[0]?.color):undefined;
    const time=row.all_day?'':row.start_at?.slice(0,10)===date?row.start_at.slice(11,16):'';
    const label=timed ? time || '00:00' : time;
    const end=timed && row.end_at ? (row.end_at.slice(0,10)===date ? row.end_at.slice(11,16) : '24:00') : '';
    const description=[row.project_name,row.title,schedule(row),...(row.tags??[]).map(t=>'#'+t.name)].filter(Boolean).join(' · ');
    return <button class={s.slot} type="button" data-event={row.id} title={description} aria-label={description}
      aria-haspopup={editable(row)?'menu':undefined}
      onContextMenu={event=>{
        if (!editable(row)) return;
        event.preventDefault();
        commands.show(row,event.currentTarget,event.clientX,event.clientY);
      }}
      onKeyDown={event=>{
        if (!editable(row) || event.isComposing || event.keyCode===229 || event.repeat) return;
        if (event.key==='ContextMenu' || (event.shiftKey && event.key==='F10')) {
          event.preventDefault(); commands.show(row,event.currentTarget);
        }
      }}
      data-closed={['closed','cancelled'].includes(row.status)?'true':undefined}
      style={{'--project-color':project(),'--event-color':singleTag??project()}}
      draggable={draggable() && !full?'true':'false'}
      onDragStart={event=>{
        if(!draggable() || full){event.preventDefault();return;}
        drag={scope:scope(),row,date,resize:event.target instanceof Element && !!event.target.closest('[data-resize]')};
        event.dataTransfer?.setData('application/x-aoitalk-calendar',row.id);
      }}
      onDragEnd={()=>{drag=undefined;setDropTarget('');}}
      onClick={()=>openRow(row)}>
      <span class={s.eventTitle}><Show when={label && !full}><time>{label}<Show when={end}><span> 〜 {end}</span></Show></time></Show>{row.title}</span>
      <span class={s.eventMeta}><span class={s.projectLabel}>{row.project_name}</span>
        <For each={row.tags}>{tag=><span class={s.tagLabel} style={{'--tag-color':resourceColor(tag.color)??'var(--muted-foreground)'}}>#{tag.name}</span>}</For>
      </span>
      <Show when={!full && draggable() && row.end_at?.startsWith(date)}>
        <span data-resize="" class={s.resizeEvent} draggable="true" title="Due Dateを変更"/>
      </Show>
      <Show when={full}><small>{schedule(row)}</small></Show>
    </button>;
  }
  function move(value: string) {
    props.ctx.navigate('calendar',value,access.normal() || undefined);
    setStoredDay(value);
    save({current_date:value});
  }
  function offset(n: number) {
    move(weekly() ? addDays(day(), n * 7) : shiftMonth(day(), n));
  }
  usePeriodNavigation(() => !settings.open && !pending() && !selection() && !draft() && !drag && !changing() && !commands.open(), offset);
  return <>
    <div class={s.toolbar}>
      <access.Selector/>
      <div class={s.spacer} />
      <RefreshOnReturn blocked={query.busy() || single.busy()} run={refresh}/>
      <button class="primary" disabled={!props.ctx.online || !target()}
        onClick={() => setDraft({projectId: target()?.id ?? '', day: day()})}><Icon name="add"/>予定を作成</button>
    </div>
    <Show when={prefs.warning()}><p class={s.notice} role="status">{prefs.warning()}</p></Show>
    <commands.Controls/>
    <access.Preview/>
    <Show when={pending()} keyed>{value=>
      <form class={s.notice} aria-label="移動する予定" onSubmit={e=>{e.preventDefault();confirmMove();}}>
        <strong>{value.row.title}</strong>
        <span>{schedule(value.row)} → {schedule({start_at:value.start,end_at:value.end,all_day:value.row.all_day})}</span>
        <Show when={value.row.source_kind!=='task'}>
          <Choice label="日程の変更範囲" disabled={reschedule.busy()} value={moveMode()} options={scheduleModes} onChange={setMoveMode}/>
        </Show>
        <button class="primary" type="submit" disabled={reschedule.busy() || !props.ctx.online || !writable(props.ctx,value.row.project_id)}>
          {reschedule.busy()?'保存中…':'変更を保存'}</button>
        <button type="button" disabled={reschedule.busy()} onClick={()=>setPending()}>取消</button>
        <Show when={reschedule.error()}><span role="alert">{reschedule.error()}</span></Show>
      </form>}
    </Show>
    <div class={[s.calendar,css.calendar]} data-panel={showDay()?'yes':'no'} data-week={weekly() ? 'true' : 'false'}>
      <div class={[s.calendarBody,css.calendarBody]} aria-busy={query.busy() || single.busy() ? 'true' : undefined}>
        <div class={s.bar}>
          <div class={[s.row,css.navigation]}>
            <button onClick={() => offset(-1)} aria-label={weekly() ? '前の週' : '前の月'}>‹</button>
            <button onClick={() => move(today())}>今日</button>
            <button onClick={() => offset(1)} aria-label={weekly() ? '次の週' : '次の月'}>›</button>
            <details ref={settings} class={s.filterBox} onToggle={e=>setSettingsOpen(e.currentTarget.open)}>
              <summary class={css.dateTitle} title="日付・表示設定" aria-label={'日付・表示設定 '+caption()}>
                <Icon name="calendar"/>{caption()}
              </summary>
              <div ref={panel} class={[s.displaySettings,css.menu]}>
                <Show when={settingsOpen()}><CalendarPicker day={day()} startMonday={startMonday()} choose={value=>{
                  move(value); settings.open=false; settings.querySelector('summary')?.focus();
                }}/></Show>
                <SingleDateField label="表示日" value={day()} clearable={false}
                  onChange={value => { if (validDay(value)) move(value); }} />
                <div class={css.setting}>
                  週の開始曜日
                  <div class={css.viewSwitch} role="group" aria-label="週の開始曜日">
                    <For each={[false,true]}>{mondayFirst=>
                      <button type="button" aria-pressed={startMonday()===mondayFirst?'true':'false'}
                        onClick={()=>{setStartMonday(mondayFirst);save({start_monday:mondayFirst});}}>
                        {mondayFirst?'月曜':'日曜'}
                      </button>}
                    </For>
                  </div>
                </div>
                <label><input type="checkbox" disabled={access.readOnly()} checked={!access.readOnly() && docsLayer()}
                  onChange={e=>{const value=e.currentTarget.checked; setDocsLayer(value);save({show_docs:value});}}/>Docsの日付を表示</label>
                <label><input type="checkbox" checked={hideRecurring()}
                  onChange={e=>{const value=e.currentTarget.checked; setHideRecurring(value);save({hide_recurring:value});}}/>繰り返しを隠す</label>
                <label><input type="checkbox" checked={includeClosed()}
                  onChange={e=>{const value=e.currentTarget.checked; setIncludeClosed(value);save({show_closed:value});}}/>完了済みを表示</label>
              </div>
            </details>
          </div>
          <div class={s.row}>
            <div class={css.viewSwitch} role="group" aria-label="表示単位">
              <button aria-pressed={mode()==='month'?'true':'false'} onClick={()=>changeMode('month')}>月</button>
              <button aria-pressed={mode()==='week'?'true':'false'} onClick={()=>changeMode('week')}>週</button>
              <button aria-pressed={mode()==='list'?'true':'false'} onClick={()=>changeMode('list')}>リスト</button>
            </div>
            <Show when={mode()==='list'}>
              <Choice label="リストの期間" value={listMonth()?'month':'week'}
                options={[{value:'week',label:'週単位'},{value:'month',label:'月単位'}]}
                onChange={key=>{const value=key==='month';setListMonth(value);save({list_month:value});}}/>
            </Show>
          </div>
        </div>
        <For each={[query, single, docs]}>{load =>
          <Show when={load.error()}>
            <div role="alert" class={s.notice}>{load.error()}
              <button class="outline" type="button" onClick={() => load.reload()}>再試行</button>
            </div>
          </Show>
        }</For>
        <Show when={dateError()}><p role="alert">{dateError()}</p></Show>
        <Show when={reschedule.error() && !pending()}><p role="alert">{reschedule.error()}</p></Show>
        <Show when={mode()!=='list'} fallback={
          <div class={s.agendaList}>
            <For each={visibleDays()} fallback={<Show when={ready()}><p class={s.empty}>この期間の予定はありません。</p></Show>}>{d=>{
              const holiday = japaneseHoliday(d);
              return <section>
                <h3 class={s.dayHeading} data-holiday={holiday ? 'true' : undefined}>
                  <span>{scheduleDisplay(d, true)}（{weekday(d)}）</span>
                  <Show when={holiday}>{name => <span class={s.holidayBadge}>{name()}</span>}</Show>
                </h3>
                <For each={agenda().get(d)}>{item=>card(item,d,true)}</For>
              </section>;
            }}</For>
          </div>}>
        <Show when={mode()!=='week'} fallback={
          <CalendarWeek days={days()} selected={day()} agenda={agenda()} canCreate={!!target() && props.ctx.online}
            card={(row,d,timed)=>card(row,d,false,timed)} editable={editable}
            move={value=>{setDateError('');setPending({scope:scope(),...value});}}
            changing={setChanging} select={selectDay} create={create} drop={drop}/>
        }>
        <div class={s.grid} role="group" aria-label="カレンダーの日付">
          <For each={Array.from(startMonday()?'月火水木金土日':'日月火水木金土')}>{label => <span class={s.weekday}>{label}</span>}</For>
          <For each={days()}>{d => {
            const holiday = japaneseHoliday(d);
            return <div class={[s.day,css.monthDay]} data-expanded={expanded()===weekKey(d)?'yes':undefined} data-drop={dropTarget()===d?'yes':undefined}
              data-holiday={holiday ? 'true' : undefined}
              onDragOver={e=>{if(drag){e.preventDefault();setDropTarget(d);}}}
              onDrop={event=>drop(event,d)} data-selected={d===day()?'true':undefined}
              data-other={!weekly() && d.slice(0,7)!==day().slice(0,7)?'true':'false'}>
              <button class={s.dayPick} id={'schedule-day-'+d} aria-pressed={d===day()?'true':'false'}
                aria-label={scheduleDisplay(d, true)+' '+weekday(d)+'曜日'+(holiday ? ' '+holiday : '')+' '+(agenda().get(d)?.length??0)+'件'}
                aria-current={d===today()?'date':undefined} onClick={e=>{
                  if(e.target===e.currentTarget && e.detail) create(d);
                  else selectDay(d);
                }}>
                <span class={s.dayNumber}>{Number(d.slice(-2))}</span>
                <Show when={holiday}>{name => <span class={s.holidayName} title={name()}>{name()}</span>}</Show>
              </button>
              <For each={expanded()===weekKey(d)?agenda().get(d):agenda().get(d)?.slice(0,3)}>{row=>card(row,d)}</For>
              <Show when={(agenda().get(d)?.length??0)>3}>
                <button class={[s.moreEvents,css.more]} aria-expanded={expanded()===weekKey(d)?'true':'false'} onClick={()=>expand(d)}>
                  {expanded()===weekKey(d)?'折り畳む':'ほか '+((agenda().get(d)?.length??0)-3)+'件'}
                </button>
              </Show>
            </div>;
          }}</For>
        </div>
        </Show>
        </Show>
      </div>
      <Show when={showDay()}><div class={s.detail}>
        <div class={s.bar}>
          <h2 class={s.dayHeading} data-holiday={japaneseHoliday(day()) ? 'true' : undefined}>
            <span>{scheduleDisplay(day(), true)}（{weekday(day())}）</span>
            <Show when={japaneseHoliday(day())}>{name => <span class={s.holidayBadge}>{name()}</span>}</Show>
          </h2>
          <button class="icon" aria-label="日別一覧を閉じる" onClick={()=>setShowDay(false)}>×</button>
        </div>
        <Show when={ready()}>
          <For each={agenda().get(day())} fallback={<p class={s.empty}>予定はありません。</p>}>
            {row=>card(row,'',true)}
          </For>
        </Show>
      </div></Show>
    </div>
    <Show when={selection()} keyed>{row=>
      <TaskWindow ctx={props.ctx} id={row.task_id} preview={row} request={detail} occurrence={row}
        close={()=>select(undefined)} deleted={()=>{select(undefined);refresh();}}
        reload={()=>{detail.reload();refresh();}}/>}
    </Show>
    <Show when={draft()} keyed>{value =>
      <TaskCreateWindow ctx={props.ctx} draft={value} close={() => setDraft()} saved={()=>{setDraft();select(undefined);refresh();}} />
    }</Show>
  </>;
}
