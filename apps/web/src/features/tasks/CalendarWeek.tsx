import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { addDays, localDay, pad, schedule, scheduleDisplay, weekday, type Occurrence } from './model';
import { assignColumns, clamp, clock, dayMinutes, minute, wallMinute } from './reportTime';
import { japaneseHoliday } from './japaneseHolidays';
import css from './CalendarWeek.module.css';

type Slot = {row:Occurrence; from:number; to:number; column:number; columns:number};
type Move = {row:Occurrence; start:string|null; end:string|null};
type Pointer = {id:number; row:Occurrence; grab:number; resize:boolean; x:number; y:number; index:number};
const unit=30;

function minuteOf(value:string) {
  return Number(value.slice(11,13))*60 + Number(value.slice(14,16));
}

// Task dates are local wall times, so moving by a day preserves the clock,
// including on DST transitions. Do not parse them as absolute timer stamps.
function shift(value:string|null, delta:number) {
  if (!value) return null;
  const total=minuteOf(value)+delta;
  const offset=Math.floor(total/dayMinutes);
  return addDays(value.slice(0,10),offset)+'T'+clock(total-offset*dayMinutes)+(value.slice(16) || ':00');
}

function wholeDay(row:Occurrence) {
  return row.all_day || !!row.docsNodeId || !(row.start_at || row.end_at)?.includes('T');
}

export function calendarSlots(day:string, appointments:Occurrence[]) {
  const slots:Slot[]=[];
  for (const row of appointments) {
    if (wholeDay(row)) continue;
    const a=row.start_at,b=row.end_at;
    const stop=b ? (b.slice(0,10)>day ? dayMinutes : minuteOf(b)) : undefined;
    const start=a ? (a.slice(0,10)<day ? 0 : minuteOf(a)) : undefined;
    const from=start ?? Math.max(0,(stop ?? unit)-unit);
    const to=stop ?? Math.min(dayMinutes,from+unit);
    if (!Number.isFinite(from) || !Number.isFinite(to)) continue;
    slots.push({row,from,to:Math.max(from,to),column:0,columns:1});
  }
  return assignColumns(slots);
}

export function shiftAppointment(row:Occurrence, delta:number, resize:boolean):Move | undefined {
  if (!delta || wholeDay(row)) return;
  const start=resize ? row.start_at : shift(row.start_at,delta);
  const end=shift(row.end_at,delta);
  if (resize && !end || start && end && start>=end) return;
  return {row,start,end};
}

function interval(day:string, offset:number) {
  const start = day+'T'+clock(offset);
  return {start,end:shift(start,60)!.slice(0,16)};
}

export function CalendarWeek(props:{
  days:string[]; agenda:Map<string,Occurrence[]>; selected:string; canCreate:boolean;
  card:(row:Occurrence,day:string,timed:boolean)=>JSX.Element;
  editable:(row:Occurrence)=>boolean; move:(time:Move)=>void; select:(day:string)=>void;
  create:(day:string,interval?:{start:string;end:string})=>void;
  drop:(event:DragEvent,date:string)=>void;
  changing:(value:boolean)=>void;
}) {
  let pane!:HTMLDivElement, grid!:HTMLDivElement, allDayRow!:HTMLDivElement;
  let gesture:Pointer|undefined;
  let moved=false;
  const [preview,setPreview] = createSignal<Move>();
  // The all-day row always reserves its scrollbar gutter (0 with overlay scrollbars);
  // the header and time grid pad by the same width so the day columns line up.
  const measureGutter = () => pane.style.setProperty('--all-day-gutter',
    Math.max(0,allDayRow.offsetWidth-allDayRow.clientWidth)+'px');
  const [now,setNow] = createSignal(()=>new Date());
  const rows = (day:string) => props.agenda.get(day) ?? [];
  const allDay = createMemo(() => props.days.map(day=>rows(day).filter(wholeDay)));
  const slots = createMemo(() => props.days.map(day=>calendarSlots(day,rows(day))));
  // Give busy days enough width to show names, including several parallel
  // appointments. Keep the header and all-day row on this same grid.
  const widths=createMemo(()=>slots().map(items=>{
    const count=items.reduce((n,item)=>Math.max(n,item.columns),1);
    return 'minmax(0,'+clamp(count*.72,1,3)+'fr)';
  }).join(' '));
  const draft = createMemo(() => {
    const update=preview();
    if (!update) return [];
    return props.days.map(day=>{
      if (day<(update.start || update.end)!.slice(0,10) || day>(update.end || update.start)!.slice(0,10)) return;
      if (update.end?.slice(0,10)===day && minuteOf(update.end)===0 && update.start?.slice(0,10)!==day) return;
      return calendarSlots(day,[{...update.row,start_at:update.start,end_at:update.end}])[0];
    });
  });
  const top = (minute:number) => (minute/dayMinutes*100)+'%';
  const box = (part:Slot) => ({
    top:top(Math.min(part.from,dayMinutes-20)),height:top(Math.max(20,part.to-part.from)),
    left:part.column/part.columns*100+'%',width:100/part.columns+'%',
  });
  function minuteAt(y:number) {
    const r=grid.getBoundingClientRect();
    return clamp(Math.round((y-r.top)/r.height*dayMinutes/unit)*unit,0,dayMinutes);
  }
  function begin(event:PointerEvent, slot:Slot, index:number) {
    if (event.button!==0 || event.isPrimary===false || gesture || !props.editable(slot.row)) return;
    moved=false;
    gesture={id:event.pointerId,row:slot.row,grab:minuteAt(event.clientY),index,
      x:event.clientX,y:event.clientY,resize:event.target instanceof HTMLElement && !!event.target.dataset.end};
  }
  function drag(event:PointerEvent) {
    if (!gesture || gesture.id!==event.pointerId) return;
    const {x,y,grab,index,row,resize}=gesture;
    if (!moved && Math.hypot(event.clientX-x,event.clientY-y)<4) return;
    if (!moved) {
      moved=true;
      props.changing(true);
      if (event.type==='pointermove') grid.setPointerCapture?.(event.pointerId);
    }
    const hit=[...grid.children].findIndex(column=>event.clientX<column.getBoundingClientRect().right);
    const target=hit<0 ? 6 : hit;
    const change=shiftAppointment(row,(target-index)*dayMinutes+minuteAt(event.clientY)-grab,resize);
    setPreview(change);
    return change;
  }
  function cancel() {
    if (!gesture) return;
    if (grid.hasPointerCapture?.(gesture.id)) grid.releasePointerCapture(gesture.id);
    gesture=undefined;
    setPreview();
    props.changing(false);
  }
  function release(event:PointerEvent) {
    if (!gesture || gesture.id!==event.pointerId) return;
    const value=drag(event);
    cancel();
    if (value && props.editable(value.row)) props.move(value);
  }
  onSettled(()=>{
    const controller = new AbortController();
    const {signal}=controller;
    const timer=window.setInterval(()=>setNow(new Date()),minute);
    const earliest=Math.min(6*60,...slots().flat().map(s=>Math.max(0,s.from-30)));
    pane.scrollTop=grid.clientHeight*Math.max(0,earliest-10)/dayMinutes;
    measureGutter();
    window.addEventListener('resize',measureGutter,{signal});
    window.addEventListener('pointerdown',()=>{if (!gesture) moved=false;},{signal,capture:true});
    window.addEventListener('pointermove',drag,{signal});
    window.addEventListener('pointerup',release,{signal});
    window.addEventListener('pointercancel',e=>{if(e.pointerId===gesture?.id)cancel();},{signal});
    window.addEventListener('blur',cancel,{signal});
    window.addEventListener('keydown',e=>{
      if (e.key==='Escape' && gesture) {e.preventDefault();cancel();}
    },{signal});
    grid.addEventListener('click',e=>{
      if (moved && e.detail) { e.preventDefault();e.stopPropagation();moved=false; }
    },{signal,capture:true});
    return ()=>{controller.abort();clearInterval(timer);cancel();};
  });
  return <div class={css.pane} role="region" aria-label="週の時間割" ref={pane}>
    <div class={css.canvas} style={{'--days':widths()}}>
      <div class={css.sticky}>
        <div class={css.header}>
          <span/>
          <For each={props.days}>{day => {
            const holiday = japaneseHoliday(day);
            return <button id={'schedule-day-'+day} aria-pressed={day===props.selected?'true':'false'}
              aria-current={day===localDay(now())?'date':undefined}
              data-holiday={holiday ? 'true' : undefined}
              aria-label={scheduleDisplay(day, true)+' '+weekday(day)+'曜日'+(holiday ? ' '+holiday : '')+' '+rows(day).length+'件'}
              onClick={()=>props.select(day)}>
              <span>{weekday(day)}　{Number(day.slice(5,7))}/{Number(day.slice(8))}</span>
              <Show when={holiday}>{name => <span class={css.holidayLabel} title={name()}>{name()}</span>}</Show>
            </button>;
          }}</For>
        </div>
        <div class={css.allDay} ref={allDayRow}>
          <span aria-hidden="true"/>
          <For each={props.days}>{(day,i)=>
            <div data-today={day===localDay(now())?'yes':undefined}
              onDragOver={e=>e.preventDefault()} onDrop={e=>props.drop(e,day)}>
              <button class={css.empty} title={scheduleDisplay(day, true)+' 終日'} aria-label={scheduleDisplay(day, true)+' 終日の予定を作成'}
                disabled={!props.canCreate} onClick={()=>props.create(day)}/>
              <For each={allDay()[i()]}>{row=>props.card(row,day,false)}</For>
            </div>}
          </For>
        </div>
      </div>
      <div class={css.body}>
        <div class={css.hours} aria-hidden="true">
          <For each={Array.from({length:25},(_,i)=>i)}>{hour=>
            <span style={{top:top(hour*60)}}>{pad(hour)}:00</span>}
          </For>
        </div>
        <div class={css.grid} ref={grid}>
          <For each={props.days}>{(day,i)=>
            <div class={css.day} data-today={day===localDay(now())?'yes':undefined}
              onDragOver={e=>e.preventDefault()} onDrop={e=>props.drop(e,day)}>
              <button class={css.empty} aria-label={scheduleDisplay(day, true)+' 時間指定の予定を作成'}
                disabled={!props.canCreate} onClick={event=>{
                  const r=event.currentTarget.getBoundingClientRect();
                  const time=event.detail ? clamp(Math.floor((event.clientY-r.top)/r.height*dayMinutes/unit)*unit,0,dayMinutes-unit) : 9*60;
                  props.create(day,interval(day,time));
                }}/>
              <For each={slots()[i()]}>{slot =>
                <div class={css.slot} data-drag={props.editable(slot.row)?'yes':undefined} data-parallel={slot.columns>1?'yes':undefined}
                  data-moving={preview()?.row.id===slot.row.id?'yes':undefined}
                  style={box(slot)} onPointerDown={event=>begin(event,slot,i())}>
                  {props.card(slot.row,day,true)}
                  <Show when={props.editable(slot.row) && slot.row.end_at?.slice(0,10)===day}>
                    <span data-end="yes" class={css.resize} title="Due Dateの時刻を変更"/>
                  </Show>
                </div>}
              </For>
              <Show when={draft()[i()]}>{slot=>
                <div class={css.preview} style={box(slot())}>{schedule({start_at:preview()!.start,end_at:preview()!.end,all_day:false})}</div>}
              </Show>
              <Show when={day===localDay(now())}><div class={css.now} style={{top:top(wallMinute(now()))}}/></Show>
            </div>}
          </For>
        </div>
      </div>
    </div>
  </div>;
}
