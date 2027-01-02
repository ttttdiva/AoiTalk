import { brief } from '../work/brief';
import { ComboBox } from '../../shell/ComboBox';
import { copyWithFeedback, showFeedback, useFeedback } from '../../shell/copyFeedback';
import { createTaskIndicators, TaskIndicators, IndicatorNotice } from './TaskExecution';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { Icon } from '../../Icon';
import { priorityColors, statusColors } from './taskChoices';
import { BulkBar, projectDestinations, TaskMenu, TaskCommand, type MenuAnchor } from './TaskActions';
import type { ListActions } from './listActions';
import { createListClock, TaskDateButton, TaskDatePicker, useDateEditor, type DateTarget } from './TaskDates';
import { createTaskCompletion } from './TaskCompletion';
import inline from './RowTitle.module.css';
import { createRowGlide } from './rowGlide';
import { commandChanges, parseCommands, titleCommands } from './commands';
import { useCommand, taskOperation, taskUrl, schedulePage, useGuard } from './data';
import { canonicalStatus, duration, pathId, person, priorities, statusLabel, writable, type Space, type Tag, type Task, type TimeEntry, type Workspace } from './model';
import { TaskTags, TagOptions, type TagTarget } from './TaskTags';
import { ColumnHeader, type Layout } from './TaskLayout';
import s from './tasks.module.css';

// An ancestor may be on another page or excluded by the filter. Keep such
// children reachable, and never assume an imported parent graph is acyclic.
export function taskTree(tasks: Task[]) {
  const ids = new Set(tasks.map(t => t.id));
  const children = new Map<string,Task[]>();
  for (const task of tasks) if (task.parent_task_id && ids.has(task.parent_task_id)) {
    const siblings = children.get(task.parent_task_id) ?? [];
    siblings.push(task);
    children.set(task.parent_task_id,siblings);
  }
  const order: Task[] = [];
  const ancestors = new Map<string,string[]>();
  function visit(task:Task, parents:string[]) {
    if (ancestors.has(task.id)) return;
    order.push(task);
    ancestors.set(task.id,parents);
    for (const child of children.get(task.id) ?? []) visit(child,[...parents,task.id]);
  }
  for (const task of tasks) if (!task.parent_task_id || !ids.has(task.parent_task_id)) visit(task,[]);
  for (const task of tasks) visit(task,[]);
  return {order,ancestors,children};
}

export function TaskRows(props:{
  layout:Layout; tasks: Task[]; ctx: Workspace; scope: string; open:(id:string)=>void;reload:()=>void;
  switchProject:(id:string)=>void; actions:ListActions;
  spaces:Space[]; filterTag:(name:string)=>void;
}) {
  const tree = createMemo(() => taskTree(props.tasks));
  const now = createListClock(() => props.tasks);
  const indicators = createTaskIndicators(() => props.ctx, () => props.tasks);
  const [pendingGroup,setPendingGroup] = createSignal<string>();
  const [collapsed,setCollapsed] = createSignal(new Set<string>());
  const newSelection = () => { void props.tasks; return new Set<string>(); };
  const [selection,setSelection] = createSignal(newSelection);
  const [range,setRange] = createSignal(newSelection);
  const [menu,setMenu] = createSignal<MenuAnchor>();
  const [slash,setSlash] = createSignal<Task>();
  const [dates,setDates] = createSignal<DateTarget>();
  const dateEditing = useDateEditor();
  const [tagTarget,setTagTarget] = createSignal<TagTarget>();
  const [drag,setDrag] = createSignal<Task[]>([]);
  const [child,setChild] = createSignal<Task>();
  const [title,setTitle] = createSignal('');
  const [editing,setEditing] = createSignal<Task>();
  const [draft,setDraft] = createSignal('');
  const changed = () => !!editing() && draft() !== editing()?.title;
  const rename = taskOperation();
  const completion = createTaskCompletion({
    ctx:()=>props.ctx, project:()=>editing()?.project_id ?? '', spaces:()=>props.spaces,
    selected:()=>editing()?.tags?.map(tag=>tag.id) ?? [],
  });
  useGuard(()=>props.ctx, () => !changed() || window.confirm('編集中のタスク名を破棄しますか？'), changed);
  function editTitle(task:Task) {
    if (!editable(task) || command.busy() || (editing()?.id !== task.id && changed() &&
        !window.confirm('編集中のタスク名を破棄しますか？'))) return;
    setEditing(task);
    setDraft(task.title);
    onSettled(()=>{
      const field=pane.querySelector<HTMLInputElement>('[data-row-title-editor]');
      field?.focus();
      field?.setSelectionRange(field.value.length,field.value.length);
    });
  }
  function endEdit(restoreFocus=true) {
    const id = editing()?.id;
    completion.close();
    setEditing();
    setDraft('');
    if (restoreFocus) onSettled(()=>{
      const index=rows().findIndex(row=>row.id===id);
      pane.querySelectorAll<HTMLButtonElement>('[data-task-row]')[index]?.focus({preventScroll:true});
    });
  }
  function saveTitle() {
    const task=editing(), value=draft().trim();
    if (!task || !value || !editable(task) || command.busy()) return;
    if (value===task.title) {endEdit();return;}
    const suffix=titleCommands(value);
    completion.close();
    void command.createRequest(async()=>{
      const expected=task.updated_at;
      if (!expected || !props.tasks.some(row=>row.id===task.id && row.updated_at===expected && row.project_id===task.project_id))
        throw new ApiError(409,'一覧が更新されました。タスク名を控えてから再確認してください。');
      const changes:Record<string,unknown>={title:suffix ? suffix.title || task.title : value};
      if (suffix) {
        const tags=/(?:^|\s)\/t\s/i.test(suffix.commands) ?
          await api<Tag[]>('/api/projects/'+pathId(task.project_id)+'/tags') : [];
        const parsed=await commandChanges(suffix.commands,task,props.ctx,tags);
        if ('status' in parsed && task.recurrence)
          throw new ApiError(400,'繰り返しの状態はステータス欄で変更してください。');
        Object.assign(changes,parsed);
      }
      return rename({action:'update',task_id:task.id,expected_updated_at:expected,changes});
    },()=>{endEdit();props.reload();});
  }

  const childCompletion = createTaskCompletion({
    ctx:()=>props.ctx, project:()=>child()?.project_id ?? '', selected:()=>[], move:()=>false,
  });
  const [direction,setDirection] = createSignal<'before'|'after'|'childBefore'|'childAfter'>('after');
  const create = taskOperation();
  const [over,setOver] = createSignal('');
  const changeable = (task:Task) => props.ctx.online && !!writable(props.ctx,task.project_id);
  const editable = (task:Task) => changeable(task) && !props.actions.locked();
  // What a row looks like. A short save only holds its actions back; locking the
  // looks of every row for it made the whole list blink.
  const enabled = (task:Task) => changeable(task) && !props.actions.retry();
  const statusOf = (task:Task) => canonicalStatus(props.actions.statusOf(task) ?? task.effective_status ?? task.status);
  const destinations = createMemo(() => projectDestinations(props.ctx,props.spaces));
  const has = (key:Parameters<Layout['visible']>[0]) => props.layout.visible(key);
  const clipIds = createMemo(() => {
    const clip = props.actions.clip();
    return new Set(clip?.cut ? clip.items.map(item => item.id) : []);
  });
  const command = useCommand(() => props.ctx);
  useFeedback(() => command.error() && {text:command.error(),alert:true});
  const rows = createMemo(() => tree().order.filter(t =>
    !tree().ancestors.get(t.id)?.some(id => collapsed().has(id))));
  const treeMeta = createMemo(() => {
    const visible = rows();
    const ancestors = tree().ancestors;
    const lastChildIndex = new Map<string,number>();
    visible.forEach((row,index) => {
      const parents = ancestors.get(row.id);
      if (parents?.length) lastChildIndex.set(parents[parents.length - 1]!,index);
    });
    const meta = new Map<string,{depth:number; isLast:boolean; guides:boolean[]}>();
    visible.forEach((row,index) => {
      const parents = ancestors.get(row.id) ?? [];
      const depth = parents.length;
      const visualDepth = Math.min(depth,5);
      const guides:boolean[] = [];
      for (let level = 0; level < Math.max(visualDepth - 1,0); level++) {
        guides.push((lastChildIndex.get(parents[level]!) ?? -1) > index);
      }
      meta.set(row.id,{
        depth,
        isLast: depth > 0 && lastChildIndex.get(parents[depth - 1]!) === index,
        guides,
      });
    });
    return meta;
  });
  // Keep the keyboard target independent of DOM focus and bulk selection.
  // When its row leaves the list, the row that takes the place gets it.
  let order:string[] = [];
  const [cursor,setCursor] = createSignal<string | undefined>(previous => {
    const place = previous === undefined ? 0 : order.indexOf(previous);
    order = rows().map(task => task.id);
    return previous !== undefined && order.includes(previous) ? previous : order[Math.min(Math.max(place,0),order.length - 1)];
  });
  const selected = createMemo(() => rows().filter(t => selection().has(t.id)));
  let anchor: string | undefined;
  let pane!: HTMLDivElement;
  let all!: HTMLInputElement;
  createRowGlide(() => props.tasks, () => pane);
  const selectable = createMemo(() => rows().filter(t => writable(props.ctx,t.project_id)));
  createEffect(() => [selected().length,selectable().length], ([count,total]) => {
    if (all) all.indeterminate = !!count && count !== total;
  });
  createEffect(() => props.tasks, () => { anchor=undefined; }, {defer:true});
  useGuard(() => props.ctx,
    () => !title().trim() || window.confirm('入力中のサブタスク名を破棄しますか？'),
    () => !!title().trim());
  function beginChild(task:Task) {
    if (!editable(task) || (child() && child()?.id !== task.id && title().trim() && !window.confirm('サブタスク名を破棄しますか？'))) return;
    if (task.id !== child()?.id) setTitle('');
    setChild(task);
    expand(task.id,true);
    onSettled(() => pane.querySelector<HTMLInputElement>('[data-child-input]')?.focus());
  }
  function createChild(task:Task) {
    const value = title().trim();
    if (!value || !editable(task) || child()?.id !== task.id || command.busy()) return;
    void command.createRequest(async () => {
      const suffix = titleCommands(value);
      const payload:Record<string,unknown> = {title:suffix?.title ?? value,project_id:task.project_id,parent_task_id:task.id};
      if (suffix) {
        if (!suffix.title) throw new ApiError(400,'サブタスク名を入力してください。');
        const tags = /(?:^|\s)\/t\s/i.test(suffix.commands) ?
          await api<Tag[]>('/api/projects/' + pathId(task.project_id) + '/tags') : [];
        const {changes,toggled} = parseCommands(suffix.commands,{
          project_id:task.project_id,start_at:null,end_at:null,all_day:false,
        },props.ctx,tags);
        if ('project_id' in changes) throw new ApiError(400,'サブタスクは親と同じプロジェクトに作成してください。');
        Object.assign(payload,changes);
        if (toggled.length) {
          const ids = new Set<string>();
          for (const id of toggled) if (ids.has(id)) ids.delete(id); else ids.add(id);
          payload.tag_ids = [...ids];
        }
      }
      return create({action:'create',payload});
    }, () => {
      setTitle('');
      setChild();
      window.dispatchEvent(new Event('aoitalk-task-created'));
    });
  }
  function region(row:Task,event:DragEvent,element:HTMLElement) {
    const rect = element.getBoundingClientRect();
    const before = event.clientY < rect.top + rect.height / 2;
    const inside = event.clientX > rect.left + rect.width / 4 && drag().every(item => item.project_id === row.project_id);
    return inside ? before ? 'childBefore' : 'childAfter' : before ? 'before' : 'after';
  }
  async function reorderGlobal(tasks:Task[],target:Task,before:boolean) {
    const full = await schedulePage(taskUrl('', '', '', 0) + '#schedule', new AbortController().signal);
    const ids = new Set(tasks.map(item => item.id));
    const roots = full.tasks.filter(t => !t.parent_task_id && writable(props.ctx,t.project_id));
    for (const task of [...tasks,target]) {
      if (!roots.some(t => t.id === task.id && t.updated_at === task.updated_at && t.project_id === task.project_id))
        throw new ApiError(409,'タスクの位置が変更されました。一覧を更新してください。');
    }
    const order = roots.map(t => t.id).filter(id => !ids.has(id));
    order.splice(order.indexOf(target.id) + (before ? 0 : 1),0,...ids);
    await api('/api/tasks/reorder',json('POST',{task_ids:order}));
  }
  function drop(row:Task,mode:ReturnType<typeof region>) {
    const moving = drag();
    const ids = new Set(moving.map(t => t.id));
    setDrag([]); setOver('');
    if (!moving.length || ids.has(row.id) || !editable(row) || moving.some(t => !editable(t))) return;
    if (tree().ancestors.get(row.id)?.some(id => ids.has(id))) {
      showFeedback('子タスクの配下には移動できません。',{alert:true});
      return;
    }
    const before = mode === 'before' || mode === 'childBefore';
    const roots = tree().order.filter(t => !t.parent_task_id && t.project_id === row.project_id);
    const root = roots.find(t => t.id === (row.parent_task_id || row.id));
    if (!root) { showFeedback('親タスクが表示される範囲に切り替えてください。',{alert:true}); return; }
    if (moving.some(t => t.project_id !== root.project_id)) {
      if (moving.some(t => t.parent_task_id)) {
        showFeedback('プロジェクトをまたぐサブタスクの移動には切り取りと貼り付けを使ってください。',{alert:true});
        return;
      }
      void command.createRequest(() => reorderGlobal(moving,root,before),
        () => window.dispatchEvent(new Event('aoitalk-task-created')));
      return;
    }
    if (mode === 'childBefore' || mode === 'childAfter') {
      const parent = mode === 'childBefore' ? roots[roots.indexOf(root)-1] : root;
      if (parent && !ids.has(parent.id)) {
        expand(parent.id,true);
        props.actions.update(moving,{parent_task_id:parent.id});
        return;
      }
    }
    props.actions.insert(moving,true,root,undefined,before);
  }
  function resetRange() { anchor = undefined; setRange(new Set<string>()); }
  function clear() { resetRange(); setSelection(new Set<string>()); }
  function expand(id:string, show:boolean) {
    const next = new Set(collapsed());
    if (show) next.delete(id); else next.add(id);
    setCollapsed(next);
    resetRange();
  }
  function choose(ids:string[]) {
    const next = new Set(selection());
    const remove = ids.every(id => next.has(id));
    for (const id of ids) if (remove) next.delete(id); else next.add(id);
    setSelection(next);
    resetRange();
  }
  function extend(from:number,to:number) {
    anchor ??= rows()[from]?.id;
    const start = rows().findIndex(t => t.id === anchor);
    if (start >= 0) setRange(new Set(rows().slice(Math.min(start,to),Math.max(start,to)+1).map(t => t.id)));
  }
  function activateRow(event:MouseEvent, row:HTMLElement, task:Task, index:number) {
    // The title button is also the keyboard target. Let every other control
    // own its clicks, including clicks on its icon, label or editor padding.
    if (event.defaultPrevented || event.button !== 0 || !(event.target instanceof Element) ||
      event.target.closest('button:not([data-task-row]), input, select, textarea, label, a, form, [contenteditable]')) return;
    row.querySelector<HTMLButtonElement>('[data-task-row]')?.focus({preventScroll:true});
    if (event.shiftKey) {
      const first = anchor ? rows().findIndex(item => item.id === anchor) : -1;
      const from = first < 0 ? index : first;
      choose(rows().slice(Math.min(from,index),Math.max(from,index)+1).map(item => item.id));
      anchor = rows()[from]?.id;
    } else if (event.ctrlKey || event.metaKey) {
      choose([task.id]);
      anchor = task.id;
    } else props.open(task.id);
  }
  function copyNames(tasks:Task[]) {
    void copyWithFeedback(tasks.map(t => t.title).join('\n'),tasks.length + '件のタイトルをコピーしました。',
      'クリップボードにコピーできませんでした。');
  }
  function start(task:Task, toggle=false) {
    if (!writable(props.ctx,task.project_id) || !props.ctx.online) return;
    void command.createRequest(async () => {
      const active = await api<TimeEntry | null>('/api/time-entries/active',{cache:'no-store'});
      if (active && active.task_id === task.id) {
        if (!toggle) return 'すでに計測中です。';
        if (active.user_id !== props.ctx.user?.id || active.ended_at) return '計測状態が変わりました。';
        await api('/api/time-entries/stop',json('POST',{time_entry_id:active.id}));
        return '「' + task.title + '」の計測を停止しました。';
      }
      if (active && !window.confirm('「' + active.task_title + '」の計測を停止して「' + task.title + '」の計測を始めますか？')) return '';
      await api('/api/time-entries/start',json('POST',{task_id:task.id}));
      return '「' + task.title + '」を計測中です。';
    }, result => {
      if (result) showFeedback(result);
      if (result && result !== 'すでに計測中です。') window.dispatchEvent(new Event('aoitalk-timer-updated'));
    });
  }
  function showActions(task:Task,element:HTMLElement,x?:number,y?:number,initial?:'status'|'priority') {
    if (props.actions.locked() || command.busy()) return;
    const row = initial==='status'
      ? element.closest('[role=row]')?.querySelector<HTMLButtonElement>('[data-task-row]') : null;
    (row ?? element).focus({preventScroll:true});
    const rect = element.getBoundingClientRect();
    setMenu({task,x:x || rect.left,y:y || rect.bottom,...(initial && {initial})});
  }
  function keydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
      document.querySelector('dialog[open]') || command.busy() || props.actions.locked()) return;
    if (event.target instanceof Element && event.target.closest('input,select,textarea,[contenteditable]')) return;
    const mod = event.ctrlKey || event.metaKey;
    const key = event.key;
    if (mod && !event.altKey && event.shiftKey && (key === 'ArrowLeft' || key === 'ArrowRight')) {
      const projects = props.ctx.projects.filter(p => p.is_participating !== false && !p.is_completed);
      if (!projects.length) return;
      const at = projects.findIndex(p => p.id === props.scope);
      const right = key === 'ArrowRight';
      const next = at < 0 ? (right ? 0 : projects.length - 1) : (at + (right ? 1 : -1) + projects.length) % projects.length;
      event.preventDefault();
      props.switchProject(projects[next]!.id);
      return;
    }
    if (key === 'Escape' && (selection().size || range().size)) { event.preventDefault(); clear(); return; }
    if (key === 'Escape' && props.actions.clip()?.cut) { event.preventDefault(); props.actions.clearClip(); return; }
    const buttons = Array.from(pane.querySelectorAll<HTMLButtonElement>('[data-task-row]'));
    const active = document.activeElement;
    const direct = buttons.findIndex(button => button === active);
    if (direct < 0 && (!active?.contains(pane) || pane.closest('[inert]') || window.getSelection()?.toString() ||
      document.querySelector(':is([role="dialog"],[role="menu"]):not(dialog,[hidden],[popover],[inert] *),[popover]:popover-open:not([inert])'))) return;
    const at = direct >= 0 ? direct : rows().findIndex(row => row.id === cursor());
    const task = rows()[at];
    if (!task || !buttons[at]) return;
    if (key === 'Enter' && !mod && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      if (!event.repeat) {
        buttons[at].focus({preventScroll:true});
        props.open(task.id);
      }
      return;
    }
    const targets = range().size ? rows().filter(row => range().has(row.id)) :
      selected().length ? selected() : [task];
    if (mod && !event.shiftKey && !event.altKey && ['c','x','v'].includes(key.toLowerCase())) {
      const action = key.toLowerCase();
      if ((action === 'v' && !props.actions.clip()) ||
        (action !== 'v' && window.getSelection()?.toString())) return;
      event.preventDefault();
      if (event.repeat) return;
      if (action === 'v') props.actions.paste(task);
      else props.actions.copy(targets,action === 'x');
      return;
    }
    if (!mod && !event.altKey && !event.shiftKey && key === 'Delete') {
      event.preventDefault();
      if (!event.repeat) props.actions.deleteItems(targets);
      return;
    }
    if (!mod && !event.altKey && !event.shiftKey && key === '/' && writable(props.ctx,task.project_id)) {
      event.preventDefault();
      if (!event.repeat) {
        buttons[at].focus({preventScroll:true});
        setSlash(task);
      }
      return;
    }
    if (key === 'F2' && !mod && !event.altKey && !event.shiftKey && editable(task)) {
      event.preventDefault();
      if (!event.repeat) editTitle(task);
      return;
    }
    if (key === 'ContextMenu' || (event.shiftKey && key === 'F10')) {
      event.preventDefault();
      showActions(task,buttons[at]!);
      return;
    }
    if (mod && !event.shiftKey && !event.altKey && (event.code === 'Space' || key === ' ')) {
      event.preventDefault();
      if (!event.repeat) choose(range().size ? [...range()] : [task.id]);
      return;
    }
    if (event.altKey && !mod && !event.shiftKey && key.toLowerCase() === 's') {
      event.preventDefault();
      if (!event.repeat) start(task);
      return;
    }
    if (mod || event.altKey) return;
    if (!event.shiftKey && (key === 'ArrowLeft' || key === 'ArrowRight') && tree().children.has(task.id)) {
      event.preventDefault();
      expand(task.id,key === 'ArrowRight');
      return;
    }
    const next = key === 'ArrowDown' ? Math.min(at + 1,buttons.length - 1) : key === 'ArrowUp' ? Math.max(0,at - 1) :
      key === 'Home' ? 0 : key === 'End' ? buttons.length - 1 : -1;
    if (next < 0) return;
    event.preventDefault();
    if (event.shiftKey) extend(at,next);
    else resetRange();
    buttons[next]?.focus();
  }
  onSettled(() => {
    let available = pane.clientWidth;
    const observer = window.ResizeObserver && new ResizeObserver(() => {
      if (pane.clientWidth === available) return;
      available = pane.clientWidth;
      props.layout.refit();
    });
    observer?.observe(pane);
    window.addEventListener('keydown',keydown);
    return () => {
      observer?.disconnect();
      window.removeEventListener('keydown',keydown);
    };
  });
  return <>
    <Show when={selected().length}>
      <BulkBar ctx={props.ctx} items={selected()} spaces={props.spaces} actions={props.actions} clear={clear}
        copyNames={() => copyNames(selected())} />
    </Show>
    <IndicatorNotice source={indicators}/>
    <div class={s.taskTable} aria-label="タスク一覧" role="region" ref={pane}>
      <div role="table" aria-label="タスク" class={s.taskGrid} style={{'--task-columns':props.layout.template(),'--task-width':props.layout.gridWidth()+'px'}}>
        <div class={s.tableHead} role="row">
          <div role="columnheader"><input type="checkbox" title="全選択" aria-label="全選択" ref={all}
            disabled={!selectable().length} checked={!!selectable().length && selectable().every(task => selection().has(task.id))}
            onChange={event => {
              setSelection(new Set(event.currentTarget.checked ? selectable().map(t => t.id) : []));
              resetRange();
            }}/></div>
          <div role="columnheader"/>
          <div role="columnheader"/>
          <For each={props.layout.shown()}>{key => <ColumnHeader name={key} layout={props.layout}/>}</For>
        </div>
        <For each={rows()} keyed={item => item.id} fallback={<p class={s.empty}>該当するタスクはありません。</p>}>{(task,index) => {
          const rowTree = () => treeMeta().get(task().id) ?? {depth:0,isLast:false,guides:[]};
          return <>
          <div role="row" class={s.taskRow} data-cut={clipIds().has(task().id) ? 'yes' : undefined}
            data-focused={cursor() === task().id ? 'yes' : undefined}
            data-depth={rowTree().depth ? Math.min(rowTree().depth,5) : undefined}
            data-subtask={rowTree().depth ? 'yes' : undefined}
            data-has-children={tree().children.has(task().id) ? 'yes' : undefined}
            data-expanded={tree().children.has(task().id) && !collapsed().has(task().id) ? 'yes' : undefined}
            onPointerDown={() => setCursor(task().id)}
            onClick={event => activateRow(event,event.currentTarget,task(),index())}
            data-range={range().has(task().id) || selection().has(task().id) ? 'yes' : undefined}
            data-drop={over() === task().id ? direction() : undefined}
            onContextMenu={event => {
              if (event.target instanceof Element && event.target.closest('input,[role=listbox],[popover]')) return;
              event.preventDefault();
              const row = event.currentTarget.querySelector<HTMLButtonElement>('[data-task-row]');
              if (row) showActions(task(),row,event.clientX,event.clientY);
            }}
            onDragOver={event => {
              if (drag().length && editable(task()) && !drag().includes(task())) {
                event.preventDefault();
                setDirection(region(task(),event,event.currentTarget));
                setOver(task().id);
              }
            }}
            onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node|null)) setOver(''); }}
            onDrop={event => { if (drag().length) {event.preventDefault();drop(task(),region(task(),event,event.currentTarget));} }}>
            <div role="cell">
              <label class={s.rowCheck}>
                <input type="checkbox" aria-label={brief(task().title) + ' を選択'} checked={selection().has(task().id)}
                  onChange={() => { choose([task().id]); anchor = task().id; }}/>
              </label>
            </div>
            <div role="cell">
              <Show when={tree().children.has(task().id)}>
                <button aria-expanded={collapsed().has(task().id) ? 'false' : 'true'} aria-label={brief(task().title) + ' のサブタスク'}
                  onClick={() => expand(task().id,collapsed().has(task().id))}>{collapsed().has(task().id) ? '▸' : '▾'}</button>
              </Show>
            </div>
            <div role="cell">
              <button class={s.statusDot} data-status={statusOf(task())} title={statusLabel(statusOf(task()))}
                style={{'--status-color':statusColors[statusOf(task())]}}
                disabled={!enabled(task())} aria-label="ステータス変更" aria-haspopup="dialog"
                aria-expanded={menu()?.initial === 'status' && menu()?.task.id === task().id ? 'true' : 'false'}
                onClick={event => showActions(task(),event.currentTarget,undefined,undefined,'status')}>
                <span class={s.srOnly}>{statusLabel(statusOf(task()))}</span>
              </button>
            </div>
            <div role="cell" class={s.taskNameCell}>
              <Show when={rowTree().depth > 0}>
                <span class={s.treeGuides} aria-hidden="true">
                  <For each={rowTree().guides}>{keep => <span class={s.treeGuide} data-line={keep ? 'yes' : undefined}/>}</For>
                  <span class={s.treeBranch} data-last={rowTree().isLast ? 'yes' : undefined}/>
                </span>
              </Show>
              <Show when={editing()?.id===task().id}>
                <form class={inline.editor} onSubmit={e=>{e.preventDefault();saveTitle();}}>
                  <input data-row-title-editor aria-label="タスク名を編集" required maxlength={255}
                    value={draft()} disabled={command.busy() || !editable(task())}
                    onInput={e=>{setDraft(e.currentTarget.value);completion.input(e.currentTarget);}}
                    onBlur={()=>{completion.close();if (!changed() && !command.busy())endEdit(false);}}
                    onKeyDown={e=>{
                      if (e.isComposing || e.keyCode===229 || e.repeat) {
                        if(e.key==='Enter')e.preventDefault();
                        return;
                      }
                      if (completion.key(e)) return;
                      if (e.key==='Escape'){e.preventDefault();e.stopPropagation();endEdit();}
                    }}/>
                  {completion.menu()}
                  <button type="submit" title="保存（Enter）" aria-label="タスク名を保存"
                    disabled={!draft().trim() || command.busy() || !editable(task())}>✓</button>
                  <button type="button" title="キャンセル（Esc）" aria-label="タスク名の編集を取り消す"
                    disabled={command.busy()} onClick={()=>endEdit()}>×</button>
                </form>
              </Show>
              <button data-task-row tabindex={cursor() === task().id ? 0 : -1} onFocus={() => setCursor(task().id)} class={s.taskName} style={{display:editing()?.id===task().id?'none':undefined}} aria-current={props.ctx.route.id === task().id ? 'true' : undefined}
                title={brief(task().title)} draggable={enabled(task()) ? 'true' : 'false'}
                onDragStart={event => {
                  if (!editable(task())) { event.preventDefault();return; }
                  const group = selection().has(task().id) ? selected() : [task()];
                  if (group.some(t => !editable(t))) {event.preventDefault();return;}
                  setDrag(group);
                  event.dataTransfer?.setData('text/plain',group.map(t => t.title).join('\n'));
                }}
                onDragEnd={() => {setDrag([]);setOver('');}}>
                <span class={s.taskTitle}>{brief(task().title)}</span>
                <TaskIndicators task={task()} source={indicators} separatePending/>
                <Show when={!has('priority') && task().priority !== 'medium' && task().priority !== 'none'}>
                  <span class={s.priorityFlag} data-priority={task().priority} style={{color:priorityColors[task().priority]}}
                    title={priorities[task().priority]}><Icon name="flag"/></span>
                </Show>
              </button>
              <Show when={indicators.children().get(task().id)?.pending}>{count=>
                <button class={s.pendingChildren} aria-expanded={pendingGroup()===task().id?'true':'false'}
                  onClick={()=>setPendingGroup(group=>group===task().id?undefined:task().id)}>
                  子の承認待ち {count()}
                </button>}
              </Show>
              <Show when={task().tags?.length}>
                <TaskTags task={task()} active={tagTarget()} open={setTagTarget}/>
              </Show>
              <Show when={enabled(task()) && editing()?.id !== task().id}>
                <button class={s.actionButton} title="タスク名を編集（F2）" aria-label={brief(task().title) + ' の名前を編集'}
                  disabled={command.busy()} onClick={() => editTitle(task())}><Icon name="edit"/></button>
              </Show>
              <Show when={!task().parent_task_id && enabled(task())}>
                <button class={s.actionButton} title="サブタスクを追加" aria-label="サブタスクを追加"
                  onClick={() => beginChild(task())}>＋</button>
              </Show>
              <button class={s.actionButton} aria-haspopup="dialog" aria-label="行の操作" title="タスクの操作（Shift＋F10）"
                onClick={event => showActions(task(),event.currentTarget)}>…</button>
            </div>
            <Show when={has('project')}>
              <div role="cell">
                <ComboBox label="プロジェクト移動" searchLabel="移動先のプロジェクトを検索" class={s.projectChoice} value={task().project_id}
                  placeholder={task().project_name || '移動先を選択'} options={destinations()}
                  disabled={!enabled(task())} change={dest => {
                    const target=destinations().find(p=>p.value===dest);
                    if (target && window.confirm('「' + brief(task().title) + '」を「'+target.label+'」へ移動しますか？'))
                      props.actions.insert([task()],true,undefined,dest);
                  }}/>
              </div>
            </Show>
            <Show when={has('start')}>
              <div role="cell"><TaskDateButton editing={dateEditing} field="start_at" now={now()} task={task()} disabled={!enabled(task())}
                actions={props.actions} active={dates()} open={setDates}/></div>
            </Show>
            <Show when={has('due')}>
              <div role="cell"><TaskDateButton editing={dateEditing} field="end_at" now={now()} task={task()} disabled={!enabled(task())}
                actions={props.actions} active={dates()} open={setDates}/></div>
            </Show>
            <Show when={has('priority')}>
              <div role="cell"><button disabled={!enabled(task())} title="優先度変更" data-priority={task().priority}
                aria-haspopup="dialog" aria-expanded={menu()?.initial === 'priority' && menu()?.task.id === task().id ? 'true' : 'false'}
                onClick={event => showActions(task(),event.currentTarget,undefined,undefined,'priority')}>
                <span class={s.priorityFlag} style={{color:priorityColors[task().priority]}}><Icon name="flag"/></span>
                {priorities[task().priority] ?? task().priority}
              </button></div>
            </Show>
            <Show when={has('assignee')}>
              <div role="cell"><button title="担当者" onClick={() => props.open(task().id)}>
                {task().assignees?.map(person).join('、') || '—'}
              </button></div>
            </Show>
            <Show when={has('time')}>
              <div role="cell"><Tracked task={task()} disabled={!enabled(task()) || command.busy()} toggle={() => start(task(),true)}/></div>
            </Show>
          </div>
          <Show when={pendingGroup()===task().id && indicators.children().get(task().id)?.pending}>
            <div class={s.pendingList} role="group" aria-label="承認待ちの子タスク">
              <For each={tree().children.get(task().id)?.filter(child=>indicators.proposals.data()?.get(child.id))}>{child=>
                <button onClick={()=>props.open(child.id)}>{child.title}　{indicators.proposals.data()?.get(child.id)}件</button>}
              </For>
            </div>
          </Show>
          <Show when={slash()?.id === task().id}>
            <TaskCommand ctx={props.ctx} task={task()} actions={props.actions} close={() => setSlash()}/>
          </Show>
          <Show when={child()?.id === task().id}>
            <form class={s.childInput} onSubmit={event => {event.preventDefault();createChild(task());}}>
              <span>↳</span>
              <input data-child-input aria-label="サブタスク名" value={title()} maxlength={255} required
                disabled={command.busy()} placeholder="サブタスク名を入力...（Enterで作成）"
                onInput={event => {setTitle(event.currentTarget.value);childCompletion.input(event.currentTarget);}}
                onBlur={childCompletion.close} onKeyDown={event => {
                  if (event.isComposing || event.keyCode === 229 || event.repeat) {
                    if(event.key==='Enter')event.preventDefault();
                    return;
                  }
                  if (childCompletion.key(event)) return;
                  if (event.key === 'Escape') {event.preventDefault();setChild();setTitle('');}
                }}/>
              {childCompletion.menu()}
              <button type="submit" disabled={command.busy() || !title().trim()}>追加</button>
              <button type="button" disabled={command.busy()} onClick={() => {setChild();setTitle('');}}>キャンセル</button>
            </form>
          </Show></>;
        }}
        </For>
      </div>
    </div>
    <Show when={tagTarget()} keyed>{target =>
      <TagOptions ctx={props.ctx} target={target} spaces={props.spaces} editable={editable(target.task)}
        close={() => setTagTarget()} reload={props.reload} filter={props.filterTag}/>
    }</Show>
    <Show when={dates()} keyed>{target =>
      <TaskDatePicker editing={dateEditing} ctx={props.ctx} target={target} actions={props.actions} close={()=>setDates()} reload={props.reload}/>}
    </Show>
    <Show when={menu()} keyed>{target =>
      <TaskMenu ctx={props.ctx} anchor={target} actions={props.actions} close={() => setMenu()}
        timer={() => start(target.task,true)} slash={() => setSlash(target.task)} open={() => props.open(target.task.id)}/>}
    </Show>
  </>;
}

function Tracked(props:{task:Task;disabled:boolean;toggle:()=>void}) {
  const [now,setNow] = createSignal(Date.now());
  const active = () => props.task.active_time_entry;
  createEffect(active, item => {
    if (!item || item.ended_at) return;
    const timer = window.setInterval(() => setNow(Date.now()),1000);
    return () => clearInterval(timer);
  });
  const extra = () => active() && !active()?.ended_at ? Math.max(0,now()-Date.parse(active()!.started_at))/1000 : 0;
  return <button class={s.tracked} onClick={() => props.toggle()} title={active() ? 'タイマー停止' : 'タイマー開始'} disabled={props.disabled}>
    <span>{active() ? '■' : '▷'}</span>{duration((props.task.tracked_seconds ?? 0) + (extra() || 0))}
  </button>;
}
