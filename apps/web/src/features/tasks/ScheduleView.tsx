import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { DateRangeField } from '../../DateField';
import { useRemSize } from '../../shell/useRemSize';
import { ComboBox } from '../../shell/ComboBox';
import { api, ApiError, json, message } from '../../platform';
import { useCommand, useGuard, useLoad } from './data';
import {
  addDays, localDay, monthStart, pathId, person, priorities, schedule, scheduleDisplay, shiftMonth, statusLabel,
  validDay, writable, type Task, type TaskDetail, type Workspace,
} from './model';
import s from './ScheduleView.module.css';

function remote(item?: {id:string}) {
  return !!item && (item.id.startsWith('remote:') || ('source' in item && item.source === 'remote') ||
    ('remote_server_id' in item && !!item.remote_server_id));
}

interface Props {
  ctx: Workspace; tasks: Task[]; open: (id: string) => void; reload: () => void;
  closeGuard?: (guard: (() => boolean) | undefined) => void;
}
interface Phase {
  id: string; project_id: string; name: string; start_on: string; end_on: string;
  sort_order: number; updated_at: string | null;
}
interface Placement {
  task_id: string; phase_id: string | null; x_ratio: number; y: number; updated_at: string | null;
}
interface BoardData { project_id: string; phases: Phase[]; placements: Placement[] }
const cardWidth = 212;
const dayNumber = (date:string) => Date.parse(date + 'T00:00:00Z') / 86400000;
const clamp = (v:number, max = 1) => Math.max(0, Math.min(max, v));
const version = (stamp?:string|null) => stamp ? '?' + new URLSearchParams({expected_updated_at:stamp}) : '';

export function timeline(phases: Phase[], zoom: number) {
  let start = phases[0]?.start_on ?? localDay();
  let end = phases[0]?.end_on ?? start;
  for (const p of phases) {
    if (p.start_on < start) start = p.start_on;
    if (p.end_on > end) end = p.end_on;
  }
  const base = dayNumber(start) - 14;
  const span = dayNumber(end) + 15 - base;
  const width = Math.round(Math.max(1280, phases.length * 420) * zoom);
  const offset = (day:string) => (dayNumber(day) - base) / span * width;
  const ticks: {label:string; left:number}[] = [];
  const first = monthStart(addDays(start, -14));
  const increment = Math.max(1,Math.ceil(span / 30 / Math.max(1, Math.floor(width / 100))));
  for (let day = first; validDay(day) && offset(day) < width; day = shiftMonth(day,increment)) {
    if (offset(day) >= 0) ticks.push({label:day.slice(0,7).replace('-','/'), left:offset(day)});
  }
  const bounds = new Map(phases.map(p => {
    const left = offset(p.start_on);
    const length = (dayNumber(p.end_on) - dayNumber(p.start_on) + 1) * width / span;
    return [p.id, {left, width: Math.max(260, length)}];
  }));
  let extent = width;
  for (const bar of bounds.values()) extent = Math.max(extent,bar.left + bar.width + 12);
  return {bounds,ticks,extent,today:offset(localDay())};
}

export default function ScheduleView(props:Props) {
  const [chosen,setChosen] = createSignal<string>();
  const scope = () => props.ctx.route.sub ?? '';
  const projects = createMemo(() => props.ctx.projects.filter(p =>
    !scope() || p.id === scope() || scope() === 'space:' + p.space_id));
  const project = createMemo(() => {
    const list = projects();
    if (scope() && !scope().startsWith('space:')) return list.find(p => p.id === scope());
    if (chosen() === '' && list.length > 1) return;
    return list.find(p => p.id === chosen()) ?? list.find(p => p.id === props.ctx.projectId) ??
      (list.length === 1 ? list[0] : undefined);
  });
  const denied = createMemo(() => {
    const row = project();
    return !row || row.is_participating === false || ('can_write' in row && row.can_write === false);
  });
  const identity = createMemo(() => project() && JSON.stringify([props.ctx.user?.id,scope(),project()?.id]));
  return <Show when={identity()} keyed fallback={
    <div class={s.placeholder}>
      <strong>工程表</strong>
      <Show when={projects().length} fallback={<span>表示できるプロジェクトがありません。</span>}>
        <ComboBox label="工程表のプロジェクト" value="" placeholder="プロジェクトを選択"
          change={id=>setChosen(id)} options={projects().map(p=>({value:p.id,label:p.name}))}/>
      </Show>
    </div>
  }>{_identity =>
    <Show when={!remote(project())} fallback={<p class={s.placeholder}>リモートプロジェクトの工程表は未対応です。</p>}>
      <Board {...props} project={project()!.id} name={project()!.name}
        choose={projects().length > 1 ? () => setChosen('') : undefined}
        readOnly={!!scope().startsWith('space:') || denied() ||
          !writable(props.ctx,project()!.id)}/>
    </Show>}
  </Show>;
}

function Board(props:Props & {project:string; name:string; readOnly:boolean; choose:(()=>void)|undefined}) {
  const [board,setBoard] = createSignal<BoardData>();
  const [loading,setLoading] = createSignal(false);
  const [problem,setProblem] = createSignal('');
  const [editing,setEditing] = createSignal<Phase>();
  const [selected,setSelected] = createSignal('');
  const [expanded,setExpanded] = createSignal(false);
  const rem = useRemSize();
  const rowHeight = () => Math.ceil(3.5 * rem());
  const [top,setTop] = createSignal(0);
  const [zoom,setZoom] = createSignal(1);
  const [startOn,setStartOn] = createSignal('');
  const [endOn,setEndOn] = createSignal('');
  const write = useCommand(() => props.ctx);
  const path = () => '/api/projects/' + pathId(props.project) + '/schedule';
  const locked = () => props.readOnly || !props.ctx.online || write.busy() || !board();
  let pending: AbortController | undefined;
  let form!: HTMLFormElement;
  let shelf!: HTMLDivElement;
  let canvas!: HTMLDivElement;
  let dragging = '';
  let dirty = false;
  let pan: {x:number; y:number; left:number; top:number} | undefined;
  const allow = () => !dirty || window.confirm('入力中の工程を破棄しますか？');
  useGuard(() => props.ctx,allow,() => dirty);
  const phases = createMemo(() => board()?.phases ?? []);
  const geometry = createMemo(() => timeline(phases(),zoom()));
  const tasks = createMemo(() => props.tasks.filter(t => t.project_id === props.project));
  const taskById = createMemo(() => new Map(tasks().map(t => [t.id,t])));
  const current = createMemo(() => taskById().get(selected()));
  const detail = useLoad<TaskDetail>(() => current() && current()?.tracked_seconds === undefined ? '/api/tasks/' + pathId(current()!.id) : '');
  const tracked = createMemo(() => {
    const total = current()?.tracked_seconds;
    if (total !== undefined) return Math.round(total/60) + ' 分';
    const task = detail.data();
    if (task?.id !== current()?.id || task?.project_id !== props.project || !Array.isArray(task?.time_entries)) return '—';
    return Math.round(task.time_entries.reduce((sum,x) => sum + (x.duration_seconds ?? 0),0)/60) + ' 分';
  });
  const places = createMemo(() => new Map((board()?.placements ?? []).map(p => [p.task_id,p])));
  const groups = createMemo(() => {
    const phaseIds = new Set(phases().map(p => p.id));
    const map = new Map<string,Task[]>();
    for (const task of tasks()) {
      const phase = places().get(task.id)?.phase_id;
      const id = phase && phaseIds.has(phase) ? phase : '';
      const group = map.get(id) ?? [];
      group.push(task);
      map.set(id,group);
    }
    return map;
  });
  const compare = {equals: (a:Task[],b:Task[]) => a.length === b.length && a.every((t,i) => t === b[i])};
  const unplaced = createMemo<Task[]>(() => board() ? groups().get('') ?? [] : [], compare);
  const count = () => expanded() ? unplaced().length : Math.min(8,unplaced().length);
  const first = () => Math.max(0,Math.min(count()-10,Math.floor(top()/rowHeight())-3));
  const visible = createMemo(() => unplaced().slice(first(),Math.min(first()+14,count())),compare);

  function reveal(rows:Phase[],id:string) {
    const bounds = timeline(rows,zoom()).bounds.get(id);
    if (!bounds) return;
    const index = rows.findIndex(row => row.id === id);
    onSettled(() => {
      canvas.scrollLeft = Math.max(0,bounds.left - 24);
      const lane = canvas.querySelectorAll<HTMLElement>('section')[index];
      if (lane) canvas.scrollTop = Math.max(0,lane.offsetTop - 60);
    });
  }
  function cancelRead() {
    pending?.abort();
    pending = undefined;
    setLoading(false);
  }
  async function load() {
    cancelRead();
    const controller = new AbortController();
    pending = controller;
    setLoading(true);
    setProblem('');
    try {
      const data = await api<BoardData>(path(),{signal:controller.signal});
      if (controller.signal.aborted) return;
      if (data.project_id !== props.project || !Array.isArray(data.phases) || !Array.isArray(data.placements) ||
        data.phases.some(p => p.project_id !== props.project || !validDay(p.start_on) || !validDay(p.end_on) || p.end_on < p.start_on))
        throw new ApiError(502,'このプロジェクトの工程表を確認できませんでした。');
      const firstPhase = !board()?.phases.length && data.phases[0];
      setBoard(data);
      if (firstPhase) reveal(data.phases,firstPhase.id);
    } catch (error) {
      if (!controller.signal.aborted) { setBoard(undefined); setProblem(message(error)); }
    } finally { if (pending === controller) cancelRead(); }
  }
  onSettled(() => {
    props.closeGuard?.(() => !write.busy() && allow());
    void load();
    return () => { props.closeGuard?.(undefined); pending?.abort(); };
  });

  function createChange<T>(request:()=>Promise<T>, apply:(saved:T)=>void) {
    if (locked()) return;
    cancelRead();
    void write.createRequest(request,apply);
  }
  function resetEditor() {
    form.reset();
    setStartOn('');
    setEndOn('');
    dirty = false;
    setEditing(undefined);
  }
  function edit(phase:Phase) {
    if (locked() || !allow()) return;
    setEditing(phase);
    reveal(phases(),phase.id);
    (form.elements.namedItem('name') as HTMLInputElement).value = phase.name;
    setStartOn(phase.start_on);
    setEndOn(phase.end_on);
    dirty = false;
    (form.elements.namedItem('name') as HTMLInputElement).select();
  }
  function savePhase() {
    const data = new FormData(form);
    const name = String(data.get('name') ?? '').trim();
    const start_on = String(data.get('start_on'));
    const end_on = String(data.get('end_on'));
    const phase = editing();
    if (!name || !validDay(start_on) || !validDay(end_on) || start_on > end_on) {
      setProblem('工程名と開始日・終了日を確認してください。');
      return;
    }
    setProblem('');
    const target = path() + (phase ? '/phases/' + pathId(phase.id) + version(phase.updated_at) : '');
    createChange(async () => {
      const saved = await api<Phase>(target,json(phase ? 'PATCH' : 'POST',{name,start_on,end_on}));
      if (saved.project_id !== props.project || !saved.id || (phase && saved.id !== phase.id))
        throw new ApiError(502,'工程の反映結果を確認できません。更新してください。');
      return saved;
    }, saved => {
      const data = board()!;
      const next = phase ? data.phases.map(p => p.id === phase.id ? saved : p) : [...data.phases,saved];
      setBoard({...data,phases:next.sort((a,b) => a.sort_order - b.sort_order || a.start_on.localeCompare(b.start_on))});
      reveal(next,saved.id);
      resetEditor();
    });
  }
  function remove(phase:Phase) {
    if (locked() || !window.confirm('工程「' + phase.name + '」を削除しますか？ 配置されたタスクは未配置に戻ります。')) return;
    const url = path() + '/phases/' + pathId(phase.id) + version(phase.updated_at);
    createChange(() => api(url,{method:'DELETE'}),() => {
      const data = board()!;
      setBoard({...data, phases:data.phases.filter(p => p.id !== phase.id),
        placements:data.placements.filter(p => p.phase_id !== phase.id)});
      if (editing()?.id === phase.id) resetEditor();
      void load();
    });
  }
  function place(task:Task,phaseId:string,x?:number,y=60) {
    if (locked() || remote(task) || !taskById().has(task.id) || (phaseId && !geometry().bounds.has(phaseId))) return;
    const previous = places().get(task.id);
    if (!phaseId && !previous?.phase_id) return;
    const url = path() + '/placements/' + pathId(task.id) + version(previous ? previous.updated_at : 'new');
    const initial = board()!;
    const width = geometry().bounds.get(phaseId)?.width ?? cardWidth;
    const offset = ((groups().get(phaseId)?.length ?? 0) * (cardWidth + 8)) / Math.max(1,width-cardWidth);
    const ratio = x ?? (offset <= 1 ? offset : offset%1);
    const next: Placement = {task_id:task.id,phase_id:phaseId || null,x_ratio:clamp(ratio),y:clamp(y,100000),updated_at:null};
    const withPlacement = (p?:Placement) => ({...initial,placements:[
      ...initial.placements.filter(row => row.task_id !== task.id), ...(p ? [p] : []),
    ]});
    setSelected(task.id);
    setBoard(withPlacement(phaseId ? next : undefined));
    createChange(async () => {
      try {
        if (!phaseId) { await api(url,{method:'DELETE'}); return undefined; }
        const saved = await api<Placement>(url,json('PUT',{phase_id:phaseId,x_ratio:next.x_ratio,y:next.y}));
        if (saved.task_id !== task.id || saved.phase_id !== phaseId)
          throw new ApiError(502,'配置結果を確認できません。更新してください。');
        return saved;
      } catch (error) {
        setBoard(initial);
        throw error;
      }
    },saved => setBoard(withPlacement(saved)));
  }
  function moveShelf(event:KeyboardEvent) {
    if ((event.isComposing || event.keyCode === 229) || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
    const button = event.target;
    if (!(button instanceof HTMLElement)) return;
    const row = button.closest<HTMLElement>('[data-shelf-row]');
    if (!row) return;
    const from = Number(row.dataset.shelfRow);
    const page = Math.max(1, Math.floor(shelf.clientHeight / rowHeight()));
    const to = event.key === 'Home' ? 0 : event.key === 'End' ? count()-1 :
      event.key === 'ArrowDown' ? from+1 : event.key === 'ArrowUp' ? from-1 :
      event.key === 'PageUp' ? from-page : event.key === 'PageDown' ? from+page : undefined;
    if (to === undefined) return;
    event.preventDefault();
    const index = clamp(to,count()-1);
    const offset = index*rowHeight();
    const scroll = Math.max(0,offset+rowHeight()-shelf.clientHeight, Math.min(offset,shelf.scrollTop));
    shelf.scrollTop = scroll;
    setTop(scroll);
    onSettled(() => shelf.querySelector<HTMLButtonElement>('[data-shelf-row="'+index+'"] button')?.focus({preventScroll:true}));
  }
  function begin(event:DragEvent,task:Task) {
    if (locked() || remote(task) || !event.dataTransfer) { event.preventDefault(); return; }
    dragging = task.id;
    event.dataTransfer.setData('text/task-id',task.id);
    event.dataTransfer.effectAllowed = 'move';
  }
  function accept(event:DragEvent) {
    if (!locked() && dragging) event.preventDefault();
  }
  function drop(event:DragEvent,phase?:Phase) {
    event.preventDefault();
    const task = taskById().get(dragging);
    dragging = '';
    if (locked() || !task || event.dataTransfer?.getData('text/task-id') !== task.id) return;
    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    place(task,phase?.id ?? '',(event.clientX - rect.left) / Math.max(1,rect.width - cardWidth),event.clientY - rect.top);
  }
  function zoomBy(delta:number) {
    const before = zoom();
    const next = Math.max(.25,Math.min(1.5,Math.round((before+delta)*100)/100));
    const center = canvas.scrollLeft + canvas.clientWidth/2;
    setZoom(next);
    onSettled(() => { canvas.scrollLeft = center * next / before - canvas.clientWidth/2; });
  }
  function open(task:Task) {
    setSelected(task.id);
    props.open(task.id);
  }
  function item(task:Task,card:boolean) {
    return <button type="button" class={card ? s.card : s.task} title={task.title}
      data-testid={'schedule-task-' + task.id} aria-current={selected() === task.id ? 'true' : undefined}
      draggable={locked() || remote(task) ? "false" : "true"} onDragStart={event => begin(event,task)} onDragEnd={() => { dragging = ''; }}
      onFocus={() => setSelected(task.id)} onClick={() => open(task)}>
      <strong>{task.title}</strong>
      <small>{statusLabel(task.effective_status ?? task.status)}
        {task.tags?.slice(0,2).map(tag => '  #' + tag.name).join('')}
        {task.assignees?.[0] ? '  ' + person(task.assignees[0]) : ''}{task.recurrence ? '  ↻' : ''}</small>
    </button>;
  }
  return <section class={s.board} data-testid="task-schedule-view" aria-label="工程表">
    <aside class={s.sidebar}>
      <header><strong>{props.name}</strong><small>工程管理　{phases().length}</small></header>
      <For each={phases()}>{phase =>
        <>
        <div class={s.phaseItem}>
          <button type="button" title={phase.name} aria-label={phase.name + 'を編集'} disabled={locked()}
            onClick={() => edit(phase)}>{phase.name}</button>
          <button type="button" aria-label={phase.name + 'を削除'} disabled={locked()} onClick={() => remove(phase)}>×</button>
        </div>
        <Show when={groups().get(phase.id)?.length}>
          <details class={s.members}>
            <summary>{phase.name}のタスク　{groups().get(phase.id)?.length}件</summary>
            <For each={groups().get(phase.id)}>{entry =>
              <button title={entry.title} aria-current={selected() === entry.id ? 'true' : undefined}
                onClick={() => setSelected(entry.id)}>{entry.title}</button>}
            </For>
          </details>
        </Show>
        </>}
      </For>
      <Show when={props.choose}>{choose => <button type="button" onClick={() => { if (allow()) choose()(); }}>プロジェクトを変更</button>}</Show>
    </aside>
    <div class={s.center}>
      <header class={s.header}>
        <h2>工程表</h2>
        <Show when={props.readOnly}><span>読み取り専用</span></Show>
        <RefreshOnReturn blocked={loading() || write.busy()} run={()=>{if (!dirty && !editing()) {void load();props.reload();}}}/>
        <button type="button" aria-label="縮小" disabled={zoom() <= .25} onClick={() => zoomBy(-.1)}>−</button>
        <button type="button" title="等倍に戻す" onClick={() => zoomBy(1-zoom())}>{Math.round(zoom()*100)}%</button>
        <button type="button" aria-label="拡大" disabled={zoom() >= 1.5} onClick={() => zoomBy(.1)}>＋</button>
      </header>
      <form class={s.editor} ref={form} onInput={() => {dirty = true;}} onSubmit={event => {event.preventDefault(); savePhase();}}>
        <input name="name" onKeyDown={e=>{
          if(e.key==='Enter' && (e.isComposing || e.keyCode===229 || e.repeat))e.preventDefault();
        }} aria-label="工程名" placeholder="工程名" required maxlength={255} disabled={locked()}/>
        <DateRangeField from={startOn()} to={endOn()} fromLabel="工程開始日" toLabel="工程終了日"
          fromName="start_on" toName="end_on" required disabled={locked()}
          onChange={next => { setStartOn(next.from); setEndOn(next.to); dirty = true; }}/>
        <button type="submit" disabled={locked()} class="primary">{editing() ? '変更を保存' : '工程を追加'}</button>
        <Show when={editing()}><button type="button" disabled={write.busy()} onClick={resetEditor}>キャンセル</button></Show>
      </form>
      <Show when={problem() || write.error()}>{error => <p role="alert" class={s.error}>{error()}</p>}</Show>
      <Show when={loading()}><span role="status">工程表を読み込み中…</span></Show>
      <div class={s.viewport} ref={canvas} data-testid="task-schedule-canvas" aria-label="工程表" tabindex="0"
        onPointerDown={event => {
          if (event.button !== 0 || (event.target as Element).closest('button')) return;
          pan = {x:event.clientX,y:event.clientY,left:canvas.scrollLeft,top:canvas.scrollTop};
          canvas.setPointerCapture(event.pointerId);
        }}
        onPointerMove={event => {
          if (!pan) return;
          canvas.scrollLeft = pan.left - event.clientX + pan.x;
          canvas.scrollTop = pan.top - event.clientY + pan.y;
        }} onLostPointerCapture={() => {pan = undefined;}}
        onWheel={event => {
          if (event.ctrlKey || event.shiftKey || !event.deltaY) return;
          event.preventDefault(); zoomBy(event.deltaY < 0 ? .08 : -.08);
        }}>
        <Show when={board() && !phases().length}><p class={s.placeholder}>工程がありません。</p></Show>
        <Show when={phases().length}>
          <div class={s.plane} style={{width:geometry().extent + 'px'}}>
            <div class={s.axis}>
              <For each={geometry().ticks}>{tick => <span style={{left:tick.left+'px'}}>{tick.label}</span>}</For>
            </div>
            <Show when={geometry().today >= 0 && geometry().today <= geometry().extent}>
              <div aria-label="今日" class={s.today} style={{left:geometry().today+'px'}}/>
            </Show>
            <For each={phases()}>{phase => {
              const bar = () => geometry().bounds.get(phase.id)!;
              const rows = () => groups().get(phase.id) ?? [];
              return <section class={s.lane} data-testid={'schedule-phase-'+phase.id}
                style={{'margin-left':bar().left+'px',width:bar().width+'px'}}
                onDragOver={accept} onDrop={event => drop(event,phase)}>
                <div class={s.caption}>
                  <strong>{phase.name}</strong>
                  <span>{rows().length}件</span>
                  <small>{scheduleDisplay(phase.start_on, true)} ～ {scheduleDisplay(phase.end_on, true)}</small>
                </div>
                <Show when={zoom() >= .55}>
                  <For each={rows()} fallback={<small>未配置</small>}>{task => {
                    const point = () => places().get(task.id);
                    return <div class={s.position} style={{
                      left:clamp(point()?.x_ratio ?? 0) * Math.max(0,bar().width-cardWidth) + 'px',
                      top:Math.max(50,clamp(point()?.y ?? 60,68))+'px',
                    }}>{item(task,true)}</div>;
                  }}</For>
                </Show>
              </section>;
            }}</For>
          </div>
        </Show>
      </div>
      <section class={s.shelf} data-testid="task-schedule-unplaced" onDragOver={accept} onDrop={event => drop(event)}>
        <button class={s.toggle} aria-expanded={expanded() ? 'true' : 'false'} onClick={() => {
          shelf.scrollTop = 0; setTop(0); setExpanded(!expanded());
        }}><strong>未配置タスク {unplaced().length}件</strong><span>{expanded() ? '折りたたむ' : '展開'}</span></button>
        <div ref={shelf} class={s.tray} onKeyDown={moveShelf} onScroll={event => setTop(event.currentTarget.scrollTop)}>
          <div style={{height:count()*rowHeight()+'px',position:'relative'}}>
            <For each={visible()}>{(task,index) =>
              <div class={s.line} data-shelf-row={first()+index()} style={{top: (first()+index()) * rowHeight()+'px'}}>
                {item(task,false)}
                <button type="button" title="工程を選択" aria-label={task.title+' の配置先を選択'} disabled={locked() || remote(task)}
                  onClick={() => setSelected(task.id)}>配置</button>
              </div>}
            </For>
          </div>
        </div>
      </section>
    </div>
    <aside class={s.inspector}>
      <header><strong>タスク詳細</strong></header>
      <Show when={current()} fallback={<p>未選択</p>}>{row =>
        <div class={s.context}>
          <h3>{row().title}</h3><small>{props.name}</small>
          <dl>
            <dt>状態</dt><dd>{statusLabel(row().effective_status ?? row().status)}</dd>
            <dt>優先度</dt><dd>{priorities[row().priority] ?? row().priority}</dd>
            <dt>担当</dt><dd>{row().assignees?.map(person).join('、') || '—'}</dd>
            <dt>日程</dt><dd>{schedule(row()) || '—'}</dd>
            <dt>作業時間</dt><dd>{tracked()}</dd>
          </dl>
          <label>配置先
            <select aria-label="配置先" disabled={locked() || remote(row())} value={places().get(row().id)?.phase_id ?? ''}
              onChange={event => place(row(),event.currentTarget.value)}>
              <option value="">未配置</option>
              <For each={phases()}>{p => <option value={p.id}>{p.name}</option>}</For>
            </select>
          </label>
          <button type="button" class="outline" onClick={() => open(row())}>詳細を開く</button>
        </div>}
      </Show>
    </aside>
  </section>;
}
