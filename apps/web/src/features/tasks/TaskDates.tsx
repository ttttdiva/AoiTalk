import { createEffect, createMemo, createSignal, createUniqueId, For, onSettled, Show, untrack } from 'solid-js';
import { Choice } from '../../Choice';
import { calendarGridEnd, dateChoices, datePresets as presets, MonthCalendar, readDateText as read } from '../../DateField';
import { Icon } from '../../Icon';
import { ApiError } from '../../platform';
import { trackDropdown } from '../../shell/layers';
import { taskOperation, useCommand, useLoad, type Load } from './data';
import { taskSnapshot, type ListActions } from './listActions';
import { recurrenceLabel, TaskRecurrence, type AnyRule, type RecurrenceDraft, type RecurrenceRule } from './TaskRecurrence';
import { saveSchedule, scheduleModes } from './Occurrences';
import { previewMarks, previewOccurrences, type PreviewRule } from './recurrencePreview';
import {
  addDays, localDay, localTime, pathId, scheduleDisplay, scheduleStamp, today, writable,
  type Occurrence, type Schedule, type Task, type TaskDetail, type Workspace,
} from './model';
import css from './TaskDates.module.css';

export { DateRangeField, MonthField, SingleDateField } from '../../DateField';

type Field = 'start_at' | 'end_at';
type DateIcon = 'dateStart' | 'dateEnd' | false;
type Anchor = { field:Field; anchor:HTMLButtonElement; repeat?:boolean };
export type DateTarget = Anchor & { task:Task; occurrence?:Occurrence };
const fields = ['start_at','end_at'] as const;
const names = {start_at:'Start Date',end_at:'Due Date'};

function hasSeries(task:Task) {
  return !!task.recurrence || ('recurrence_rule' in task && !!task.recurrence_rule);
}

function occurrenceStart(task:Task) {
  return task.recurrence?.current_occurrence_start_at || task.recurrence?.next_occurrence_at;
}

export function effectiveSchedule(task:Task):Schedule {
  const active=occurrenceStart(task);
  const slot=active && 'occurrences' in task ? (task as TaskDetail).occurrences?.find(row=>
    row.task_id===task.id && row.start_at===active && row.source_kind!=='recurrence_skip') : undefined;
  // Compact rows carry effective dates. The detail projection carries slots
  // instead. Never combine the next start with the original series deadline.
  const start=slot?.start_at ?? task.effective_start_at ?? active ?? task.start_at;
  const end=slot ? slot.end_at : task.effective_end_at ?? task.recurrence?.current_occurrence_end_at ??
    (start===task.start_at ? task.end_at : null);
  return {start_at:start,end_at:end,all_day:slot?.all_day ?? task.effective_all_day ?? task.all_day};
}

// Schedule values represent wall time, matching scheduleStamp and the date editor.
function boundary(value:string|null,allDay:boolean) {
  if (!value) return NaN;
  const day = value.slice(0,10);
  if (allDay || value.length === 10) return new Date(addDays(day,1)+'T00:00').getTime();
  const local = value.replace(' ','T').replace(/(Z|[+-]\d\d:?\d\d)$/,'');
  return Date.parse(local) + 1; // A timestamp equal to now is still current.
}

export function dateTone(value:Schedule,field:Field,now:number) {
  const date = value[field];
  if (!date) return;
  if (boundary(date,value.all_day) <= now) {
    return field==='end_at' || boundary(value.end_at,value.all_day)<=now ? 'overdue' : 'current';
  }
  return date.slice(0,10)===localDay(new Date(now)) ? 'current' : undefined;
}

// One timer for the entire list, including the midnight change of relative labels.
export function createListClock(tasks:()=>Task[]) {
  const [now,setNow] = createSignal(Date.now());
  createEffect(tasks, rows => {
    function refresh() {
      const time = Date.now();
      setNow(time);
      const tomorrow = new Date(time);
      tomorrow.setHours(24,0,0,0);
      let next = tomorrow.getTime();
      for (const row of rows) {
        const value = effectiveSchedule(row);
        for (const field of fields) {
          const at = boundary(value[field],value.all_day);
          if (at>time && at<next) next=at;
        }
      }
      clearTimeout(timer);
      timer = window.setTimeout(refresh,next-time);
    }
    let timer:number;
    refresh();
    document.addEventListener('visibilitychange',refresh);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange',refresh);
    };
  });
  return now;
}

function label(value:string|null,allDay:boolean) {
  return scheduleDisplay(value,allDay);
}

// The date fields themselves become the text inputs while the picker is open;
// the popup only carries presets, the calendar and repeat settings. The picker
// registers its editor here so the field cells (detail pair, list row, draft
// form) can render inputs bound to the same draft instead of the popup
// growing a second pair of inputs.
type DateEditor = {
  editorKey:string;
  active:()=>Field;
  text:(field:Field)=>string;
  busy:()=>boolean;
  register:(field:Field,input:HTMLInputElement)=>void;
  activate:(field:Field)=>void;
  blur:()=>void;
  input:(field:Field,event:InputEvent & {currentTarget:HTMLInputElement})=>void;
  handleKey:(event:KeyboardEvent)=>void;
  clear:(field:Field)=>void;
  options:(field:Field)=>string[];
  highlight:()=>number;
  choiceId:string;
};
export type DateEditing = {
  editor:()=>DateEditor|undefined;
  setEditor:(editor:DateEditor|undefined)=>void;
};
// One per surface that shows date fields plus their picker (detail modal,
// task list, draft form); pass it to both so they share the same draft.
export function useDateEditor():DateEditing {
  // The picker registers itself while mounting so the fields swap to inputs in the same commit.
  const [editor,setEditor] = createSignal<DateEditor|undefined>(undefined,{ownedWrite:true});
  return {editor,setEditor};
}

function DateButton(props:{
  now?:number|undefined; closed?:boolean; editorKey:string; editing:DateEditing;
  value:Schedule; field:Field; disabled:boolean; expanded:boolean; icon?:DateIcon | undefined;
  open:(anchor:Anchor)=>void; clear?:()=>void;
}) {
  const date = () => props.value[props.field];
  const name = () => names[props.field];
  const display = () => label(date(),props.value.all_day);
  const tone = () => props.now===undefined || props.closed ? undefined : dateTone(props.value,props.field,props.now);
  const icon = () => props.icon !== false && <Icon name={props.icon ?? 'calendar'}/>;
  const editor = () => {
    const current = props.editing.editor();
    return current?.editorKey===props.editorKey ? current : undefined;
  };
  return <span class={[css.cell,editor() && css.editing]} data-task-date={props.field} data-filled={date() ? 'yes' : 'no'}
    data-tone={tone()} data-today={props.now===undefined && date()?.slice(0,10)===today() && props.field==='start_at' ? 'yes' : undefined}>
    <Show when={editor()} fallback={<>
      <button type="button" title={name()+'を変更'} disabled={props.disabled} aria-expanded={props.expanded?'true':'false'}
        aria-label={name()+'を変更 '+(display()||'未設定')}
        aria-description={tone()==='overdue' ? '期限超過' : tone()==='current' ? '当日または作業期間中' : undefined}
        onClick={e=>props.open({field:props.field,anchor:e.currentTarget})}>
        {icon()}<span>{display() || name()}</span>
      </button>
      <Show when={date() && !props.disabled && props.clear}>
        <button type="button" data-date-clear aria-label={name()+'を解除'} onClick={()=>props.clear?.()}>×</button>
      </Show>
    </>}>
      {/* Read the editor signal directly, not the Show accessor: handlers
          such as blur on unmount (Escape) would otherwise stale-read it. */}
      {icon()}
      <input ref={input=>editor()?.register(props.field,input)} aria-label={name()} autocomplete="off"
        aria-autocomplete="list" aria-controls={editor()?.options(props.field).length?editor()!.choiceId:undefined}
        aria-activedescendant={editor()?.options(props.field).length?editor()!.choiceId+'-'+editor()!.highlight():undefined}
        placeholder={name()} value={editor()?.text(props.field)} disabled={editor()?.busy()}
        onFocus={()=>editor()?.activate(props.field)} onBlur={()=>editor()?.blur()}
        onInput={event=>editor()?.input(props.field,event)}
        onChange={event=>event.stopPropagation()}
        onKeyDown={event=>editor()?.handleKey(event)}/>
      <Show when={editor()?.text(props.field) && !editor()?.busy() && props.clear}>
        <button type="button" data-date-clear aria-label={name()+'を解除'} onClick={()=>editor()?.clear(props.field)}>×</button>
      </Show>
    </Show>
  </span>;
}

export function TaskDateButton(props:{
  now?:number; editing:DateEditing; icon?:DateIcon | undefined;
  field:Field; task:Task; occurrence?:Occurrence|undefined; disabled:boolean; actions?:ListActions; onClear?:(field:Field)=>void; active:DateTarget|undefined;
  open:(target:DateTarget)=>void;
}) {
  const scheduleValue = ():Schedule => props.occurrence
    ? {start_at:props.occurrence.start_at,end_at:props.occurrence.end_at,all_day:props.occurrence.all_day}
    : effectiveSchedule(props.task);
  const editorKey = () => props.occurrence ? 'occ:'+props.occurrence.id : (props.task.id || 'draft');
  const canClear = () => props.occurrence ? props.occurrence.source_kind==='task' : !hasSeries(props.task);
  return <DateButton editing={props.editing} editorKey={editorKey()} field={props.field} value={scheduleValue()} disabled={props.disabled}
    now={props.now} closed={props.occurrence ? props.occurrence.status==='closed' : (props.task.effective_status ?? props.task.status)==='closed'}
    icon={props.icon}
    expanded={props.active?.task.id===props.task.id && props.active?.occurrence?.id===props.occurrence?.id && !props.active.repeat && props.active.field===props.field}
    open={anchor=>props.open({...anchor,task:props.task,...(props.occurrence && {occurrence:props.occurrence})})}
    {...(canClear() && {clear:()=>props.onClear ? props.onClear(props.field) : props.actions?.update([props.task],{[props.field]:null})})}/>;
}

export function TaskRepeatButton(props:{
  task:Task; occurrence?:Occurrence|undefined; rule?:RecurrenceDraft|null|undefined; disabled:boolean; active:DateTarget|undefined; open:(target:DateTarget)=>void;
}) {
  const rrule=()=>props.rule?.rrule ?? ('recurrence_rule' in props.task ? (props.task as TaskDetail).recurrence_rule?.rrule : undefined);
  const has=()=>!!props.rule || hasSeries(props.task);
  const summary=()=>recurrenceLabel(rrule(),has());
  const expanded=()=>props.active?.task.id===props.task.id && props.active?.occurrence?.id===props.occurrence?.id && !!props.active.repeat;
  return <button type="button" data-task-repeat class={[css.repeatTrigger, !has() && css.repeatUnset]}
    disabled={props.disabled} aria-expanded={expanded()?'true':'false'}
    aria-label={'系列の繰り返しを変更 '+summary()} title="系列の繰り返しを変更"
    onClick={e=>props.open({field:props.task.start_at?'end_at':'start_at',anchor:e.currentTarget,task:props.task,...(props.occurrence && {occurrence:props.occurrence}),repeat:true})}>
    <Icon name="repeat"/><span>{has()?summary():'繰り返しを設定'}</span>
  </button>;
}

export function TaskDatePair(props:{
  task:Task; occurrence?:Occurrence|undefined; disabled:boolean; actions?:ListActions; onClear?:(field:Field)=>void; active:DateTarget|undefined; open:(target:DateTarget)=>void;
  editing:DateEditing;
  plain?:boolean;
  repeat?:boolean | { rule?:RecurrenceDraft|null|undefined } | undefined;
}) {
  return <div class={[css.pair,css.detail]} data-date-pair>
    <TaskDateButton {...props} field="start_at" icon={props.plain ? false : 'dateStart'}/>
    <Show when={!props.plain}><span class={css.pairArrow} aria-hidden="true"><Icon name="arrow"/></span></Show>
    <TaskDateButton {...props} field="end_at" icon={props.plain ? false : 'dateEnd'}/>
    <Show when={props.repeat}>
      <TaskRepeatButton task={props.task} occurrence={props.occurrence} rule={typeof props.repeat==='object'?props.repeat.rule:undefined}
        disabled={props.disabled} active={props.active} open={props.open}/>
    </Show>
  </div>;
}

export function TaskDatePicker(props:{
  ctx:Workspace; target:DateTarget; actions?:ListActions; close:()=>void; reload?:()=>void; editing:DateEditing;
  draft?:{ apply:(next:Schedule)=>void; rule:RecurrenceDraft|null; saveRule:(rule:RecurrenceDraft|null)=>void };
}) {
  const [savingRule,setSavingRule]=createSignal(false);
  const [repeat,setRepeat]=createSignal(()=>!!props.target.repeat);
  const action = useCommand(()=>props.ctx);
  const task = () => props.target.task;
  const occurrence = () => props.target.occurrence;
  const recurring = () => {
    if (props.draft) return false;
    const occ = occurrence();
    return occ ? occ.source_kind!=='task' : hasSeries(task());
  };
  const hasRule = () => props.draft ? !!props.draft.rule : recurring();
  const initial = createMemo<Schedule>(()=>{
    const occ = occurrence();
    return occ ? {start_at:occ.start_at,end_at:occ.end_at,all_day:occ.all_day} : effectiveSchedule(task());
  });

  // Load recurrence rule when opening repeat panel OR when opening picker on a recurring task
  // whose row doesn't carry recurrence_rule (e.g. TaskRows compact list).
  const rulePath = () => {
    if (props.draft) return '';
    if (repeat()) return '/api/tasks/' + pathId(task().id) + '/recurrence';
    if (hasSeries(task()) && !('recurrence_rule' in task() && (task() as TaskDetail).recurrence_rule)) {
      return '/api/tasks/' + pathId(task().id) + '/recurrence';
    }
    return '';
  };
  const ruleQuery = useLoad<RecurrenceRule|null>(rulePath);
  const loadedRule = ():AnyRule|null|undefined => {
    if (props.draft) return props.draft.rule;
    const fetched = ruleQuery.data();
    if (fetched !== undefined) return fetched;
    if (!repeat() && 'recurrence_rule' in task()) return (task() as TaskDetail).recurrence_rule ?? undefined;
    return undefined;
  };
  const displayRrule = () => {
    const r = loadedRule();
    if (r && 'rrule' in r && r.rrule) return r.rrule;
    if ('recurrence_rule' in task()) return (task() as TaskDetail).recurrence_rule?.rrule;
    return undefined;
  };

  const commit = taskOperation();
  function apply(next:Schedule,mode:'single'|'future') {
    if (props.draft) {
      props.draft.apply(next);
      props.close();
      return;
    }
    const original = task();
    const occ = occurrence();
    if (savingRule() || !props.ctx.online || !writable(props.ctx,original.project_id) || props.actions?.locked() || action.busy()) return;
    const before = initial();
    const changes:Record<string,unknown> = {};
    if (before.all_day!==next.all_day) changes.all_day=next.all_day;
    for (const field of fields) {
      if (before.all_day!==next.all_day || scheduleStamp(before[field],before.all_day)!==scheduleStamp(next[field],next.all_day))
        changes[field]=next[field];
    }
    if (!Object.keys(changes).length) {props.close();return;}
    if (occ) {
      if (occ.source_kind==='task') {
        props.actions?.update([original],changes);
        props.close();
        return;
      }
      void action.createRequest(async()=>{
        await saveSchedule(occ,{
          start_at:changes.start_at??occ.start_at,end_at:changes.end_at??occ.end_at,all_day:next.all_day,
          mode,original_start_at:occ.original_start_at??occ.start_at,
        },commit);
      },()=>{props.close();props.reload?.();});
      return;
    }
    if (!hasSeries(original)) {
      props.actions?.update([original],changes);
      props.close();
      return;
    }
    // Resolve the exact displayed occurrence at its original revision. A recurring
    // task must never silently fall through to changing the series template.
    void action.createRequest(async()=>{
      const snapshot = await taskSnapshot(original);
      const active=occurrenceStart(original);
      if(!active || occurrenceStart(snapshot)!==active)
        throw new ApiError(409,'対象の予定が変わりました。一覧を更新してください。');
      const rows = snapshot.occurrences.filter(row=>row.task_id===original.id && row.source_kind!=='recurrence_skip' &&
        row.start_at===active && row.start_at===before.start_at && row.end_at===before.end_at && row.all_day===before.all_day);
      const row = rows[0];
      if (!row || rows.length!==1) throw new ApiError(409,'対象の予定を特定できません。一覧を更新してください。');
      await saveSchedule(row,{
        start_at:changes.start_at??row.start_at,end_at:changes.end_at??row.end_at,all_day:next.all_day,
        mode,original_start_at:row.original_start_at??row.start_at,
      },commit);
    },()=>{props.close();props.reload?.();});
  }

  const needsDetail = () => !props.draft && hasSeries(task()) && !('occurrences' in task());
  const detailPath = () => needsDetail() ? '/api/tasks/' + pathId(task().id) : '';
  const detailQuery = useLoad<TaskDetail>(detailPath);
  const detailPending = () => needsDetail() && detailQuery.busy();
  const detailError = () => needsDetail() && !detailQuery.busy() ? detailQuery.error() : '';
  const detail = () => detailQuery.data();
  const occurrences = () => {
    if ('occurrences' in task()) return (task() as TaskDetail).occurrences;
    return detail()?.occurrences;
  };
  const seriesStartAt = () => detail()?.start_at ?? task().start_at ?? undefined;
  const savedPreview = createMemo(() => {
    if (props.draft || !hasSeries(task())) return undefined;
    const rule = loadedRule();
    const start = seriesStartAt();
    if (!rule?.rrule || !start) return undefined;
    return {
      start_at: start,
      rule: {
        rrule: rule.rrule,
        recur_forever: rule.recur_forever ?? null,
        end_count: rule.end_count ?? null,
        end_date: rule.end_date ?? null,
        skip_weekend: rule.skip_weekend ?? null,
        skip_holiday: rule.skip_holiday ?? null,
        skip_mode: rule.skip_mode ?? null,
      },
    };
  });
  const originalStartAt = createMemo(() => {
    const occ = occurrence();
    if (occ) return (occ.original_start_at ?? occ.start_at) || undefined;
    const list = occurrences();
    const active = occurrenceStart(task());
    const before = initial();
    if (list && active) {
      const rows = list.filter(row =>
        row.task_id === task().id &&
        row.source_kind !== 'recurrence_skip' &&
        row.start_at === active &&
        row.start_at === before.start_at &&
        row.end_at === before.end_at &&
        row.all_day === before.all_day,
      );
      if (rows.length === 1) return (rows[0]!.original_start_at ?? rows[0]!.start_at) || undefined;
    }
    return before.start_at ?? undefined;
  });

  return <DatePicker editing={props.editing} editorKey={occurrence() ? 'occ:'+occurrence()!.id : (task().id || 'draft')}
    target={props.target} value={initial()} recurring={recurring()} hasRule={hasRule()}
    repeat={repeat()} setRepeat={setRepeat}
    displayRrule={displayRrule()}
    occurrences={occurrences()}
    seriesStartAt={seriesStartAt()}
    detailPending={detailPending()}
    detailError={detailError()}
    retryDetail={() => detailQuery.reload()}
    savedPreview={savedPreview()}
    originalStartAt={originalStartAt()}
    apply={apply} close={props.close} reload={props.reload}
    rule={{
      ctx:props.ctx, task:task(), occurrence:occurrence(),
      loadedRule:loadedRule(), ruleQuery:props.draft ? undefined : ruleQuery,
      saving:setSavingRule, done:()=>{props.close();props.reload?.();},
      ...(props.draft && {draft:{
        value:props.draft.rule,
        save:(rule:RecurrenceDraft|null, nextSchedule?:Schedule)=>{
          if (nextSchedule) props.draft!.apply(nextSchedule);
          props.draft!.saveRule(rule);
        },
      }}),
    }}
    busy={action.busy() || savingRule()}
    disabled={(!props.draft && !props.ctx.online) || !writable(props.ctx,task().project_id) || !!props.actions?.locked()}
    error={action.error()}/>;
}

// Date-only deadlines on the start day inherit a one-hour slot. An explicit
// midnight is already a time and must not be adjusted.
function rangeValues(data:Record<Field,string>,base:Schedule) {
  const start_at=read(data.start_at,base.start_at);
  let end_at=read(data.end_at,base.end_at || start_at || null);
  if (start_at && start_at.length>10 && end_at===start_at.slice(0,10)) {
    const end=new Date(start_at);
    end.setHours(end.getHours()+1);
    end_at=localDay(end)+'T'+localTime(end);
  }
  return {start_at,end_at};
}

function DatePicker(props:{
  rule?:{
    ctx:Workspace; task:Task; occurrence?:Occurrence|undefined;
    loadedRule:AnyRule|null|undefined; ruleQuery?:Load<RecurrenceRule|null>|undefined;
    saving:(busy:boolean)=>void; done:()=>void;
    draft?:{ value:RecurrenceDraft|null; save:(rule:RecurrenceDraft|null, nextSchedule?:Schedule)=>void };
  };
  editorKey:string; editing:DateEditing;
  target:Anchor; value:Schedule; recurring?:boolean; hasRule?:boolean; busy?:boolean; disabled?:boolean; error?:string;
  repeat:boolean; setRepeat:(next:boolean)=>void;
  displayRrule?:string|undefined;
  occurrences?:Occurrence[]|undefined;
  seriesStartAt?:string|undefined;
  detailPending?:boolean|undefined;
  detailError?:string|undefined;
  retryDetail?:(()=>void)|undefined;
  savedPreview?:{start_at:string;rule:PreviewRule}|undefined;
  originalStartAt?:string|undefined;
  apply:(next:Schedule,mode:'single'|'future')=>void; close:()=>void; reload?:(()=>void)|undefined;
}) {
  // Capture the field cell before registering the editor replaces the clicked
  // button with an input; the cell stays mounted and anchors the popup.
  const anchor = untrack(()=>props.target.anchor);
  const anchorCell = anchor.closest<HTMLElement>('[data-task-date]');
  const pair = anchor.closest('[data-date-pair],[role="row"]');
  const editingContext = untrack(()=>props.editing);
  let panel!:HTMLDivElement;
  let dirtyReload = false;
  const inputs:Partial<Record<Field,HTMLInputElement>>={};
  const repeat = () => props.repeat;
  const setRepeat = (next:boolean) => props.setRepeat(next);
  const [active,setActive]=createSignal(()=>props.target.field);
  const [text,setText]=createSignal(()=>({
    start_at:scheduleDisplay(props.value.start_at,props.value.all_day),
    end_at:scheduleDisplay(props.value.end_at,props.value.all_day),
  }));
  const [mode,setMode]=createSignal<'single'|'future'>('single');
  const [error,setError]=createSignal('');
  const [previewAccessor,setPreviewAccessor]=createSignal<(() => PreviewRule | undefined) | undefined>(undefined,{ownedWrite:true});
  const values=createMemo(()=>rangeValues(text(),props.value));
  const choiceId=createUniqueId();
  const [editing,setEditing]=createSignal<Field>();
  const [highlight,setHighlight]=createSignal(0);
  const options=createMemo(()=>{
    const field=editing();
    return field && field===active()?dateChoices(text()[field],field,values().start_at):[];
  });
  const scheduleChanged = createMemo(() => {
    const v = values();
    if (v.start_at === undefined || v.end_at === undefined) return false;
    const nextAllDay = (v.start_at || v.end_at)
      ? (v.start_at?.length ?? 0) <= 10 && (v.end_at?.length ?? 0) <= 10
      : props.value.all_day;
    return props.value.all_day !== nextAllDay ||
      scheduleStamp(props.value.start_at, props.value.all_day) !== scheduleStamp(v.start_at, nextAllDay) ||
      scheduleStamp(props.value.end_at, props.value.all_day) !== scheduleStamp(v.end_at, nextAllDay);
  });

  // Suggestions sit under the field being typed in, at that field's width,
  // not stretched across the whole popup.
  const [suggestionBox,setSuggestionBox]=createSignal<{left:number;width:number}>();
  createEffect(()=>({count:options().length,field:active()}),({count,field})=>{
    if(!count || !panel) return;
    const cell=inputs[field]?.closest('[data-task-date]');
    if(!cell) return;
    const panelRect=panel.getBoundingClientRect();
    const cellRect=cell.getBoundingClientRect();
    setSuggestionBox({left:Math.max(0,cellRect.left-panelRect.left),width:cellRect.width});
  });
  function complete(field:Field,choice:string) {
    const value=choice+(/\d\d:\d\d$/.test(choice)?'':' ');
    setText(prev=>({...prev,[field]:value}));
    setEditing();
    clearError();
    const day=read(value,props.value[field]);
    if(day)setCursor(day.slice(0,10));
    onSettled(()=>{
      inputs[field]?.focus({preventScroll:true});
      inputs[field]?.setSelectionRange(value.length,value.length);
    });
  }
  const allDay=()=>!fields.some(field=>(values()[field]?.length??0)>10);
  const selected=()=>values()[active()]?.slice(0,10);
  const [cursor,setCursor]=createSignal(()=>selected() || values().start_at?.slice(0,10) || values().end_at?.slice(0,10) || today());
  const choices=presets(today());

  const ruleLoading = () => !props.rule?.draft && !!props.rule?.ruleQuery?.busy();
  const ruleError = () => !props.rule?.draft && !props.rule?.ruleQuery?.busy() ? (props.rule?.ruleQuery?.error() || '') : '';
  const previewLoading = () => !!props.detailPending || ruleLoading();
  const previewError = () => props.detailError || ruleError();

  const previewDays = createMemo<string[]|undefined>(() => {
    if (!repeat()) return undefined;
    if (previewLoading() || previewError()) return [];
    const rule = previewAccessor()?.();
    if (!rule) return [];
    const v = values();
    const startDay = v.start_at?.slice(0, 10) || v.end_at?.slice(0, 10) || '';
    const seriesStart = props.recurring
      ? (props.seriesStartAt || props.rule?.task.start_at || startDay)
      : (v.start_at || v.end_at || '');
    if (!seriesStart) return [];
    const move = props.recurring && scheduleChanged() && v.start_at
      ? { original_start_at: props.originalStartAt || props.value.start_at || v.start_at, start_at: v.start_at, mode: mode() }
      : undefined;
    return previewOccurrences({
      start_at: seriesStart,
      rule,
      through: calendarGridEnd(cursor()),
      ...(props.occurrences && { occurrences: props.occurrences }),
      saved: props.savedPreview,
      move,
    });
  });

  const calendarSelected = () => {
    if (!repeat()) return selected();
    return values().start_at?.slice(0, 10) || selected();
  };
  const calendarDue = () => {
    if (!repeat() || active() !== 'end_at') return undefined;
    const end = values().end_at?.slice(0, 10);
    const start = values().start_at?.slice(0, 10);
    return end && end !== start ? end : undefined;
  };

  const marks = createMemo<Map<string,'next'|'later'>|undefined>(() => {
    if (!repeat()) return undefined;
    const v = values();
    const startDay = v.start_at?.slice(0, 10) || v.end_at?.slice(0, 10) || '';
    return previewMarks(previewDays(), startDay, today());
  });

  function focus(field:Field) {
    setActive(field);
    const day=values()[field]?.slice(0,10);
    if(day)setCursor(day);
    const input=inputs[field];
    if(input) { input.focus({preventScroll:true}); input.select(); }
    else onSettled(()=>{ inputs[field]?.focus({preventScroll:true}); inputs[field]?.select(); });
  }
  function restoreFocus() {
    if(anchor.isConnected) { anchor.focus({preventScroll:true}); return; }
    // The clicked button returns once the editor unregisters on close.
    onSettled(()=>anchorCell?.querySelector<HTMLButtonElement>('button')?.focus({preventScroll:true}));
  }
  function close(restore=true) {
    if(props.busy)return;
    const needReload = dirtyReload;
    dirtyReload = false;
    props.close();
    if(needReload) props.reload?.();
    if(restore)restoreFocus();
  }
  function invalid(field:Field,reason:string) {
    setError(reason);
    // The picker can be inside the new-task form. Do not let an invalid
    // draft submit the last valid hidden range when Apply was skipped.
    inputs[field]?.setCustomValidity(reason);
    focus(field);
  }
  function clearError() {
    setError('');
    for(const field of fields)inputs[field]?.setCustomValidity('');
  }
  function resolveRepeatSchedule(): Schedule | null {
    const computed = rangeValues(text(), props.value);
    if (computed.start_at === undefined || computed.end_at === undefined) {
      invalid(computed.start_at === undefined ? 'start_at' : 'end_at', '日付または時刻を確認してください。');
      return null;
    }
    let a = computed.start_at;
    let b = computed.end_at;
    if (!a && !b) {
      invalid('start_at', 'カレンダーでStart Dateを選んでください。');
      return null;
    }
    if (a && !b) {
      if (a.length <= 10) {
        b = a;
      } else {
        const end = new Date(a);
        end.setHours(end.getHours() + 1);
        b = localDay(end) + 'T' + localTime(end);
      }
    } else if (!a && b) {
      if (b.length <= 10) {
        a = b;
      } else {
        a = b.slice(0, 10) + 'T00:00';
        if (b.slice(11, 16) === '00:00') {
          b = b.slice(0, 10) + 'T01:00';
        }
      }
    }
    const all_day = (a!.length <= 10) && (b!.length <= 10);
    const start_at = !all_day && a!.length === 10 ? a! + 'T00:00' : a!;
    const end_at = !all_day && b!.length === 10 ? b! + 'T00:00' : b!;
    if (start_at > end_at) {
      invalid('end_at', 'Due DateはStart Date以降に指定してください。');
      return null;
    }
    if (!all_day && start_at === end_at) {
      invalid('end_at', '繰り返しにはStart DateとDue Dateの両方を指定してください。');
      return null;
    }
    clearError();
    return { start_at, end_at, all_day };
  }
  function submit(data=text(),restore=true) {
    if(props.busy || props.disabled)return;
    const {start_at:a,end_at:b}=rangeValues(data,props.value);
    if(a===undefined || b===undefined) {
      invalid(a===undefined?'start_at':'end_at','日付または時刻を確認してください。');
      return;
    }
    const all_day=(a||b) ? (a?.length??0)<=10 && (b?.length??0)<=10 : props.value.all_day;
    const start_at=a && !all_day && a.length===10 ? a+'T00:00' : a;
    const end_at=b && !all_day && b.length===10 ? b+'T00:00' : b;
    if((props.recurring || props.hasRule) && (!start_at || !end_at || (!all_day && start_at===end_at))) {
      setError('繰り返しにはStart DateとDue Dateの両方を指定してください。');
      return;
    }
    if(start_at && end_at && start_at>end_at) {
      invalid('end_at','Due DateはStart Date以降に指定してください。');
      return;
    }
    clearError();
    if(restore)restoreFocus();
    props.apply({start_at,end_at,all_day},mode());
  }
  function choose(day:string) {
    const field=active();
    const time=values()[field]?.slice(11,16);
    const displayDay=day.replaceAll('-','/');
    const next={...text(),[field]:displayDay+(time?' '+time:'')};
    clearError();
    setText(next);
    setCursor(day);
    if(field==='start_at')advance(next);
    else if(!props.recurring && !repeat())submit(next);
  }
  function advance(next=text()) {
    const computed=rangeValues(next,props.value);
    if (computed.start_at===undefined) {
      invalid('start_at','Start Dateを確認してください。');
      return;
    }
    if (computed.end_at && computed.end_at.length>10 && read(next.end_at,props.value.end_at)?.length===10)
      setText({...next,end_at:scheduleDisplay(computed.end_at,false)});
    focus('end_at');
  }
  const times:Partial<Record<Field,string>>={};
  function changeAll(all:boolean) {
    clearError();
    const next={...text()};
    for(const field of fields) {
      const value=values()[field];
      if(!value)continue;
      if(value.length>10)times[field]=value.slice(11,16);
      const displayDay=value.slice(0,10).replaceAll('-','/');
      next[field]=all?displayDay:displayDay+' '+(times[field]||'00:00');
    }
    setText(next);
  }
  function key(event:KeyboardEvent) {
    if(event.defaultPrevented || event.isComposing || event.keyCode===229)return;
    const list=options();
    if(list.length && !event.ctrlKey && !event.metaKey && !event.altKey &&
      event.target===inputs[active()] && ['ArrowDown','ArrowUp','Enter'].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      if(event.key==='Enter') {
        if(!event.repeat)complete(active(),list[highlight()]!);
      } else setHighlight(i=>Math.max(0,Math.min(list.length-1,i+(event.key==='ArrowDown'?1:-1))));
      return;
    }
    if(event.key==='Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (repeat() && !props.target.repeat && !props.busy){setRepeat(false);onSettled(()=>focus(active()));}
      else close();
    }
    if(repeat()) {
      if(event.key==='Enter' && event.target instanceof HTMLInputElement && Object.values(inputs).includes(event.target)) {
        event.preventDefault();
        if(active()==='start_at' && !event.ctrlKey && !event.metaKey)advance();
      }
      return;
    }
    if(event.key==='Enter' && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      if(active()==='start_at' && !event.ctrlKey && !event.metaKey)advance();
      else submit();
    }
  }
  const editor:DateEditor = {
    editorKey:untrack(()=>props.editorKey),
    active,
    text:field=>text()[field],
    busy:()=>!!props.busy,
    register:(field,input)=>{ inputs[field]=input; },
    activate:field=>{
      setActive(field);
      const day=values()[field]?.slice(0,10);
      if(day)setCursor(day);
    },
    blur:()=>{ if(panel.isConnected)setEditing(); },
    input:(field,event)=>{
      event.stopPropagation();
      const raw=event.currentTarget.value;
      setEditing(event.isComposing?undefined:field);
      setHighlight(0);
      clearError();
      setText(prev=>({...prev,[field]:raw}));
      const next=read(raw,props.value[field]);
      if(next)setCursor(next.slice(0,10));
    },
    handleKey:key,
    clear:field=>{
      clearError();
      setText(prev=>({...prev,[field]:''}));
      focus(field);
    },
    options:field=>editing()===field && active()===field ? options() : [],
    highlight,
    choiceId,
  };
  editingContext.setEditor(editor);
  onSettled(()=>()=>{ if(editingContext.editor()===editor)editingContext.setEditor(undefined); });
  onSettled(()=>{
    const controller=new AbortController();
    const {signal}=controller;
    // The trigger focus settles before the top layer is measured. Guard
    // against dismissal or a rapid route change during the same turn.
    queueMicrotask(()=>{
      if(signal.aborted || !panel.isConnected)return;
      if(typeof panel.showPopover==='function') {
        panel.popover='manual';
        panel.showPopover();
      }
      // Anchor to the pair (or the row's first date cell), left-aligned, so
      // the popup lands in the same place whichever field was clicked.
      const popupAnchor = (pair?.hasAttribute('data-date-pair') ? pair
        : pair?.querySelector('[data-task-date]')) as HTMLElement | null;
      const targetAnchor = popupAnchor ?? anchorCell ?? anchor;
      const updateBounds = () => {
        const rect = targetAnchor.getBoundingClientRect();
        const below = window.innerHeight - rect.bottom - 13;
        const above = rect.top - 13;
        const space = Math.max(below, above);
        if (space > 0) panel.style.maxHeight = Math.max(140, Math.floor(space)) + 'px';
      };
      updateBounds();
      window.addEventListener('resize', updateBounds, { signal });
      window.addEventListener('scroll', updateBounds, { signal, capture: true });
      trackDropdown(panel, targetAnchor, 'bottom', signal);
      if(repeat()) panel.querySelector<HTMLButtonElement>('button')?.focus({preventScroll:true});
      else if(!panel.contains(document.activeElement))focus(props.target.field);
    });
    function adjacent(node:EventTarget|null) {
      return node instanceof Element && pair?.contains(node) ? node.closest<HTMLElement>('[data-task-date]') : null;
    }
    function repeatBtn(node:EventTarget|null) {
      return node instanceof Element && pair?.contains(node) ? node.closest<HTMLElement>('[data-task-repeat]') : null;
    }
    // Both triggers share one transaction. Do not flush the old range just
    // before a click on its other endpoint, the repeat trigger, or clear.
    document.addEventListener('click',e=>{
      const rep = repeatBtn(e.target);
      if (rep || (props.target.repeat && e.target instanceof Node && anchor.contains(e.target))) {
        e.preventDefault();
        e.stopPropagation();
        if (props.busy) return;
        if (!repeat() && props.rule) {
          clearError();
          setRepeat(true);
          onSettled(()=>panel.querySelector<HTMLButtonElement>('button')?.focus({preventScroll:true}));
        } else {
          close();
        }
        return;
      }
      const cell=adjacent(e.target);
      const field=cell?.dataset.taskDate;
      if((field!=='start_at' && field!=='end_at') || !(e.target instanceof Element))return;
      // The in-place input keeps normal cursor placement; its own clear
      // button and the suggestion list handle their clicks.
      if(e.target instanceof HTMLInputElement || e.target.closest('[data-date-clear],[role="listbox"]'))return;
      e.preventDefault();
      e.stopPropagation();
      if(props.busy)return;
      clearError();
      focus(field);
    },{signal,capture:true});
    function outside(e:Event) {
      if(!(e.target instanceof Node) || panel.contains(e.target) || adjacent(e.target) ||
          repeatBtn(e.target) ||
          Object.values(inputs).some(input=>input===e.target) ||
          (props.target.repeat && anchor.contains(e.target)))return;
      if(props.disabled)close(false);
      else submit(text(),false);
    }
    document.addEventListener('pointerdown',outside,{signal,capture:true});
    document.addEventListener('focusin',outside,{signal,capture:true});
    return ()=>controller.abort();
  });

  const presetRepeatText = () => {
    const has = props.hasRule ?? props.recurring;
    if (!has) return '繰り返しを設定';
    return recurrenceLabel(props.displayRrule, true);
  };

  return <div ref={panel} class={css.panel} tabindex={-1} data-repeat={repeat() ? 'yes' : undefined}
    role="group" aria-label={repeat()?"繰り返しを選択":"日時を選択"} onKeyDown={key}
    onInput={e=>e.stopPropagation()} onChange={e=>e.stopPropagation()}>
    <Show when={options().length}>
      <div class={css.suggestions} id={choiceId} role="listbox" aria-label={names[active()]+'の候補'}
        style={suggestionBox() ? {'margin-left':suggestionBox()!.left+'px',width:suggestionBox()!.width+'px'} : undefined}>
        <For each={options()}>{(choice,index)=>
          <button type="button" tabindex={-1} role="option" id={choiceId+'-'+index()}
            aria-selected={highlight()===index()?'true':'false'}
            onMouseDown={e=>e.preventDefault()} onMouseEnter={()=>setHighlight(index())}
            onClick={()=>complete(active(),choice)}>{choice}</button>}
        </For>
      </div>
    </Show>
    <div class={css.body} data-repeat={repeat() ? 'yes' : undefined}>
      <Show when={repeat() && props.rule} fallback={
        <div class={css.presets}>
          <For each={choices}>{([name,day])=>
            <button type="button" disabled={props.busy} onClick={()=>choose(day)}>{name}<small>{day.replaceAll('-','/')}</small></button>}
          </For>
          <label class={css.allDayLabel}>
            <input type="checkbox" checked={allDay()} disabled={props.busy || (!values().start_at && !values().end_at)}
              onChange={e=>changeAll(e.currentTarget.checked)}/>
            <span>終日</span>
          </label>
          <Show when={props.rule}>
            <button type="button" class={css.presetRepeat} disabled={props.busy || props.disabled} onClick={()=>{
              clearError();
              setRepeat(true);
              onSettled(()=>panel.querySelector<HTMLButtonElement>('button')?.focus({preventScroll:true}));
            }}>
              <Icon name="repeat"/>
              <span>{presetRepeatText()}</span>
            </button>
          </Show>
        </div>
      }>{rule=>
        <TaskRecurrence
          ctx={rule().ctx}
          task={rule().task}
          occurrence={rule().occurrence}
          initialSchedule={props.value}
          hasSeries={!!props.recurring}
          rule={rule().loadedRule}
          ruleQuery={rule().ruleQuery}
          scheduleChanged={scheduleChanged()}
          mode={mode()}
          setMode={setMode}
          resolveSchedule={resolveRepeatSchedule}
          registerPreview={accessor => setPreviewAccessor(() => accessor)}
          onScheduleSaved={() => { dirtyReload = true; }}
          done={rule().done}
          saving={rule().saving}
          disabled={!!props.disabled || !!props.busy}
          draft={rule().draft}
          back={()=>{setRepeat(false);onSettled(()=>focus(active()));}}/>
      }</Show>
      <div class={css.calendarPane}>
        <MonthCalendar cursor={cursor()} setCursor={setCursor} selected={calendarSelected()} dueSelected={calendarDue()} disabled={props.busy}
          range={repeat() ? undefined : {start:values().start_at,end:values().end_at}}
          marks={marks()}
          onChoose={choose}/>
        <Show when={repeat()}>
          <div class={css.legend}>
            <Show when={!previewLoading()} fallback={
              <span role="status" class={css.legendNote}>予定を読み込み中…</span>
            }>
              <Show when={!previewError()} fallback={
                <>
                  <span role={ruleError() ? undefined : 'alert'} class={css.legendError}>予定を読み込めませんでした</span>
                  <Show when={props.detailError && props.retryDetail}>
                    <button type="button" class={css.legendRetry} onClick={() => props.retryDetail?.()}>再試行</button>
                  </Show>
                </>
              }>
                <Show when={previewDays() !== undefined} fallback={
                  <span class={css.legendNote}>この規則の予定日は、保存後に表示されます</span>
                }>
                  <span class={css.legendItem}><i class={css.swatchNext} aria-hidden="true"/>次回作成日</span>
                  <span class={css.legendItem}><i class={css.swatchLater} aria-hidden="true"/>以降の予定</span>
                </Show>
              </Show>
            </Show>
          </div>
        </Show>
      </div>
    </div>
    <Show when={error() || props.error}><p role="alert">{error() || props.error}</p></Show>
    <Show when={!repeat()}>
      <div class={css.foot}>
        <Show when={props.recurring} fallback={<span>例　明日 14:00</span>}>
          <Choice label="日程の変更範囲" value={mode()} disabled={!!props.busy}
            options={scheduleModes} onChange={value=>setMode(value==='future'?'future':'single')}/>
        </Show>
        <button type="button" disabled={props.busy} onClick={()=>close()}>取消</button>
        <button type="button" class="primary" disabled={props.busy || props.disabled} onClick={()=>submit()}>
          {props.busy?'保存中…':'適用'}
        </button>
      </div>
    </Show>
  </div>;
}
