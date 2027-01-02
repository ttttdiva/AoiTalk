import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { showContextMenu } from '../../shell/layers';
import { FetchState } from './Controls';
import { schedulePage, useCommand, useLoad } from './data';
import { addDays, duration, localDay, pathId, person, resourceColor, stamp, weekday, writable, type Task, type Workspace } from './model';
import { editDraft, type ReportDraft } from './ReportEditor';
import {
  canChange, clamp, clipToDay, clock, dayMinutes, daySegments, instant, minute, placement, snap, wallMinute,
  type Gesture, type Interval, type ReportEntry, type Segment,
} from './reportTime';
import css from './Reports.module.css';
import s from './tasks.module.css';

type Menu = { entry: ReportEntry; anchor: HTMLElement; x: number; y: number };
type Action = { label: string; key: string; disabled?: boolean; run: () => void };

function EntryMenu(props:{menu:Menu; actions:Action[]; close:()=>void}) {
  let panel!:HTMLDialogElement;
  onSettled(() => {
    const anchor = props.menu.anchor;
    const dismiss = showContextMenu(panel);
    const controller = new AbortController();
    const {signal} = controller;
    panel.style.left = clamp(props.menu.x,6,innerWidth-panel.offsetWidth-6) + 'px';
    panel.style.top = clamp(props.menu.y,6,innerHeight-panel.offsetHeight-6) + 'px';
    panel.querySelector<HTMLButtonElement>('button:enabled')?.focus({preventScroll:true});
    window.addEventListener('resize',() => props.close(),{signal});
    window.addEventListener('scroll',event => {
      if (!(event.target instanceof Element && panel.contains(event.target))) props.close();
    },{capture:true,signal});
    return () => {
      controller.abort();
      dismiss();
      if (anchor.isConnected && document.activeElement === document.body) anchor.focus({preventScroll:true});
    };
  });
  function keys(e:KeyboardEvent) {
    if (e.isComposing || e.keyCode===229 || e.altKey || e.ctrlKey || e.metaKey || e.defaultPrevented) return;
    const buttons = [...panel.querySelectorAll<HTMLButtonElement>('button:enabled')];
    if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      e.preventDefault();
      const at = buttons.findIndex(button => button === document.activeElement);
      buttons[(at+buttons.length+(e.key==='ArrowUp'?-1:1))%buttons.length]?.focus();
      return;
    }
    const button = buttons.find(b => b.dataset.key === e.key.toUpperCase());
    if (button) { e.preventDefault(); if (!e.repeat) button.click(); }
  }
  return <dialog class={css.menu} ref={panel} aria-label="作業記録の操作" onKeyDown={keys}
    onCancel={e=>{e.preventDefault(); props.close();}} onContextMenu={e=>e.preventDefault()}>
    <div role="menu"><For each={props.actions}>{action =>
      <button role="menuitem" data-key={action.key} aria-keyshortcuts={action.key}
        aria-label={action.label} disabled={action.disabled} onClick={() => { props.close(); action.run(); }}>
        {action.label}<kbd>{action.key}</kbd>
      </button>}
    </For></div>
  </dialog>;
}

function frame(task:Task, day:string) {
  const from = task.effective_start_at ?? task.start_at;
  const to = task.effective_end_at ?? task.end_at;
  const allDay = task.effective_all_day ?? task.all_day;
  if (!from || !to || allDay) return;
  return clipToDay({start:Date.parse(from),end:Date.parse(to)},day);
}

function box(part:{from:number;to:number}) {
  const min = 15;
  const top = clamp(part.from,0,dayMinutes - min);
  return {
    top: top / dayMinutes * 100 + '%',
    height: Math.max(min,part.to - top) / dayMinutes * 100 + '%',
  };
}

function entryTitle(item:Segment) {
  const {entry} = item;
  return [entry.task_title,entry.project_name,person(entry),stamp(entry.started_at) + ' 〜 ' +
    (stamp(entry.ended_at) || '計測中'),entry.note].filter(Boolean).join(' · ');
}

type Drag = {
  id: number; x: number; y: number; original: Gesture; moving: boolean; element: HTMLElement;
};

export function ReportTimeline(props: {
  ctx:Workspace; readOnly:boolean; previewTask:(id:string)=>void; from:string; scope:string; entries:ReportEntry[]; now:number; frames:boolean;
  edit:(draft:ReportDraft)=>void; draft:ReportDraft|undefined; saved:()=>void; lock:(enabled:boolean)=>void;
}) {
  const command = useCommand(() => props.ctx);
  const [menu,setMenu] = createSignal<Menu>();
  const [preview,setPreview] = createSignal<Interval>();
  const [dragging,setDragging] = createSignal<string>();
  const days = createMemo(() => Array.from({length:7},(_,i) => addDays(props.from,i)));
  const columns = createMemo(() => days().map(day => daySegments(day,props.entries,props.now)));
  const schedules = useLoad(() => {
    if (props.readOnly || !props.frames || !props.scope || props.scope.startsWith('space:')) return '';
    const params = new URLSearchParams({project_id:props.scope,projection:'compact',filter_fields:'true',
      schedule_from:props.from+'T00:00:00',schedule_to:addDays(props.from,6)+'T23:59:59.999999'});
    return '/api/tasks?' + params;
  },schedulePage);
  const writableScope = createMemo(() => !props.readOnly && props.ctx.projects.some(p => !p.is_completed && p.is_participating !== false &&
    (!props.scope || props.scope===p.id || props.scope==='space:'+p.space_id) && writable(props.ctx,p.id)));
  const busy = () => !!props.draft || command.busy() || !props.ctx.online;
  const canWrite = (row:ReportEntry) => !busy() && !props.readOnly && canChange(props.ctx,row);
  const open = (row:ReportEntry) => props.readOnly ? props.previewTask(row.task_id) : props.ctx.navigate('tasks', row.task_id, row.project_id);
  const edit = (row:ReportEntry) => {
    if (busy()) return;
    if (canWrite(row)) props.edit(editDraft(row));
    else open(row);
  };
  function run(operation:()=>Promise<unknown>) {
    if (busy()) return;
    props.lock(true);
    void command.createRequest(operation, () => {
      props.saved();
      window.dispatchEvent(new Event('aoitalk-timer-updated'));
    }).finally(() => props.lock(false));
  }
  function actions(entry:ReportEntry):Action[] {
    const editable = canWrite(entry);
    const list:Action[] = [];
    if (editable) list.push({key:'E',label:'編集',run:()=>edit(entry)});
    list.push({key:'O',label:'タスク詳細を開く',run:()=>open(entry)});
    if (!editable) return list;
    list.push({key:'M',label:'タスクの移動',run:()=>{
      if (canWrite(entry)) props.edit({...editDraft(entry),moveTask:true});
    }});
    list.push({key:'U',label:'複製',disabled:!entry.ended_at,run:()=> {
      if (!canWrite(entry) || !entry.ended_at) return;
      run(() => api('/api/time-entries/log',json('POST',{task_id:entry.task_id,
        started_at:new Date(entry.started_at).toISOString(),ended_at:new Date(entry.ended_at!).toISOString(),note:entry.note ?? ''})));
    }});
    const actor = props.ctx.user?.id;
    if (entry.ended_at || entry.user_id===actor) list.push({
      key:'T',label:entry.ended_at?'タイマーを開始':'タイマーを停止',run:()=>{
        if (!canWrite(entry)) return;
        run(async () => {
          const active = await api<ReportEntry|null>('/api/time-entries/active',{cache:'no-store'});
          if (!entry.ended_at) {
            if (active?.id !== entry.id || active.user_id !== actor) throw new ApiError(409,'計測状態が変わりました。更新してください。');
            return api('/api/time-entries/stop',json('POST',{time_entry_id:entry.id}));
          }
          if (active?.task_id===entry.task_id) return;
          if (active && !window.confirm('「'+active.task_title+'」の計測を停止して切り替えますか？')) return;
          return api('/api/time-entries/start',json('POST',{task_id:entry.task_id}));
        });
      },
    });
    list.push({key:'D',label:'削除',run:()=>{
      if (!canWrite(entry) || !window.confirm('「'+entry.task_title+'」の '+stamp(entry.started_at)+' の作業記録を削除しますか？')) return;
      run(() => api('/api/time-entries/'+pathId(entry.id),{method:'DELETE'}));
    }});
    return list;
  }

  let grid!: HTMLDivElement, scroll!: HTMLDivElement;
  let drag: Drag | undefined;
  function coords(e:PointerEvent) {
    const rect=grid.getBoundingClientRect();
    const index=clamp(Math.floor((e.clientX-rect.left)*7/rect.width),0,6);
    return {day:days()[index]!,clock:clamp(snap((e.clientY-rect.top)*dayMinutes/rect.height),0,dayMinutes)};
  }
  function start(e:PointerEvent & {currentTarget:HTMLElement}, day:string, row?:Segment) {
    if (drag || busy() || e.button!==0 || e.isPrimary===false) return;
    if (!row && (!writableScope() || (e.target instanceof Element && e.target.closest('[data-entry]')))) return;
    if (row && !canWrite(row.entry)) return;
    const grab=coords(e).clock;
    const edge=e.target instanceof HTMLElement ? e.target.dataset.edge : undefined;
    const original:Gesture = row
      ? {kind:edge==='start'||edge==='end'?edge:'move',day,grab,entry:row.entry}
      : {kind:'create',day,grab};
    e.preventDefault();
    if (row) e.currentTarget.focus({preventScroll:true});
    drag={id:e.pointerId,x:e.clientX,y:e.clientY,original,moving:false,element:e.currentTarget};
    props.lock(true);
    e.currentTarget.setPointerCapture?.(e.pointerId);
  }
  function update(e:PointerEvent) {
    if (!drag || drag.id!==e.pointerId) return;
    if (!drag.moving && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<4) return;
    const source=drag.original;
    if (source.kind!=='create' && !source.entry.ended_at) return;
    drag.moving=true;
    const point=coords(e);
    const target=placement(source,point.day,point.clock);
    setPreview(target);
    setDragging(source.kind!=='create' && target ? source.entry.id : undefined);
  }
  function cancel() {
    const active=drag;
    drag=undefined;
    if (!active) return;
    if (active.element.hasPointerCapture?.(active.id)) active.element.releasePointerCapture(active.id);
    setPreview();
    setDragging();
    props.lock(false);
  }
  function finish(e:PointerEvent) {
    if (!drag || drag.id!==e.pointerId) return;
    update(e);
    const source=drag.original;
    const moved=drag.moving;
    const point=coords(e);
    cancel();
    if (busy()) return;
    if (source.kind==='create' && !writableScope()) return;
    if (source.kind!=='create' && !canWrite(source.entry)) return;
    if (!moved) {
      if (source.kind!=='create') edit(source.entry);
      return;
    }
    const target=placement(source,point.day,point.clock);
    if (!target) return;
    if (source.kind==='create') { props.edit(target); return; }
    const entry=source.entry;
    const patch:Record<string,string>={};
    if (target.start!==Date.parse(entry.started_at)) patch.started_at=new Date(target.start).toISOString();
    if (target.end!==Date.parse(entry.ended_at!)) patch.ended_at=new Date(target.end).toISOString();
    if (Object.keys(patch).length) run(() => api('/api/time-entries/'+pathId(entry.id),json('PATCH',patch)));
  }
  onSettled(() => {
    const controller=new AbortController();
    const {signal}=controller;
    window.addEventListener('keydown',e=>{
      if (e.key==='Escape' && drag && !(e.isComposing || e.keyCode === 229)) {e.preventDefault();cancel();}
    },{signal});
    window.addEventListener('pointermove',update,{signal});
    window.addEventListener('pointerup',finish,{signal});
    window.addEventListener('pointercancel',e=>{if (drag?.id===e.pointerId) cancel();},{signal});
    window.addEventListener('blur',cancel,{signal});
    const first = Math.min(...columns().flat().map(part => part.from),9*60);
    scroll.scrollTop = Math.max(0, Math.floor(first / 60 - 1) * 60 - 10) * grid.clientHeight / dayMinutes;
    return () => {controller.abort();cancel();};
  });
  function add() {
    if (!writableScope() || busy()) return;
    const current = localDay(new Date(props.now));
    const day = days().includes(current) ? current : props.from;
    const start = instant(day,9*60);
    props.edit({start,end:start+60*minute});
  }
  return <section class={css.timeline} aria-label="週間タイムライン">
    <div class={s.bar}>
      <div class={s.row}>
        <Show when={writableScope()} fallback={<span class={s.meta}>読み取り専用</span>}>
          <button class="outline" disabled={busy()} onClick={add}>作業時間を記録</button>
        </Show>
      </div>
      <span class={s.meta}>15分単位</span>
    </div>
    <FetchState query={schedules}/>
    <Show when={command.error()}><p role="alert" class={s.notice}>{command.error()}</p></Show>
    <div class={css.viewport} ref={scroll} aria-label="週間タイムラインの時間軸" role="region" tabindex="0">
      <div class={css.canvas}>
        <div class={css.header}>
          <span>時刻</span>
          <For each={days()}>{(day,index)=>
            <div data-today={day===localDay(new Date(props.now))?'true':undefined}>
              <span>{weekday(day)}　{Number(day.slice(5,7))}/{Number(day.slice(8))}</span>
              <strong>{duration((columns()[index()] ?? []).reduce((sum,row)=>sum+row.end-row.start,0)/1000)}</strong>
            </div>}
          </For>
        </div>
        <div class={css.body}>
          <div class={css.hours} aria-hidden="true">
            <For each={Array.from({length:25},(_,i)=>i)}>{hour =>
              <span style={{top:hour/24*100+'%'}}>{hour}:00</span>}
            </For>
          </div>
          <div class={css.week} ref={grid}>
            <For each={days()}>{(day,index)=>{
              const today=()=>day===localDay(new Date(props.now));
              const selection=()=>preview() ?? (!props.draft?.entry ? props.draft : undefined);
              const frames=createMemo(()=>schedules.data()?.tasks.flatMap(task=>{
                const part=frame(task,day);
                return part?[{task,part}]:[];
              }));
              return <div class={css.day} data-day={day} data-today={today()?'true':undefined}
                data-create={!busy() && writableScope()?'true':undefined}
                onPointerDown={event=>start(event,day)}>
                <For each={frames()}>{({task,part})=>
                  <div class={css.frame} style={box(part)}><span>{task.title}</span></div>}
                </For>
                <For each={columns()[index()]} keyed={part=>part.entry.id}>{segment=>{
                  const row=()=>segment().entry;
                  const available=()=>canWrite(row());
                  function context(anchor:HTMLElement,x:number,y:number) {
                    if (!busy()) setMenu({entry:row(),anchor,x,y});
                  }
                  return <button type="button" data-entry={row().id} class={css.block}
                    title={entryTitle(segment())} aria-label={entryTitle(segment())}
                    aria-haspopup="menu" data-running={!row().ended_at?'true':undefined}
                    data-move={available() && row().ended_at?'true':undefined}
                    data-dragging={dragging()===row().id?'true':undefined}
                    style={{...box(segment()),left:100*segment().column/segment().columns+'%',
                      width:100/segment().columns+'%','--entry':resourceColor(row().project_color) ?? 'var(--primary)'}}
                    onPointerDown={event=>start(event,day,segment())}
                    onClick={event=>{ if (!available() && !busy()) open(row()); else if (!event.detail) edit(row()); }}
                    onContextMenu={event=>{event.preventDefault();context(event.currentTarget,event.clientX,event.clientY);}}
                    onKeyDown={event=>{
                      if (event.isComposing || event.keyCode===229 || event.repeat) return;
                      if (event.key==='ContextMenu' || (event.shiftKey && event.key==='F10')) {
                        event.preventDefault();
                        const rect=event.currentTarget.getBoundingClientRect();
                        context(event.currentTarget,rect.left,rect.bottom);
                      }
                    }}>
                    <strong>{row().task_title}</strong>
                    <span>{row().project_name}</span>
                    <span>{clock(segment().from)}<span> 〜 {clock(segment().to)}</span><span> · {row().ended_at?duration((segment().end-segment().start)/1000):'計測中'}</span></span>
                    <Show when={available() && row().ended_at}>
                      <Show when={segment().first}><span class={css.edge} data-edge="start" title="開始時刻を変更"/></Show>
                      <Show when={segment().last}><span class={css.edge} data-edge="end" title="終了時刻を変更"/></Show>
                    </Show>
                  </button>;
                }}</For>
                <Show when={selection() && clipToDay(selection()!,day)}>{part =>
                  <div class={css.preview} style={box(part())}>{clock(part().from)} 〜 {clock(part().to)}</div>}
                </Show>
                <Show when={today()}><span class={css.now} style={{top:wallMinute(new Date(props.now))/dayMinutes*100+'%'}} /></Show>
              </div>;
            }}</For>
          </div>
        </div>
      </div>
    </div>
    <Show when={menu()} keyed>{target =>
      <EntryMenu menu={target} actions={actions(target.entry)} close={()=>setMenu()}/>}
    </Show>
  </section>;
}
