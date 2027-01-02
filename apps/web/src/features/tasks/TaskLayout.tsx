import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json, type WorkspaceUser } from '../../platform';
import { Icon } from '../../Icon';
import { FormDialog } from './Controls';
import { useCommand, type Load, type TaskCounts } from './data';
import { resourceColor, allowed, pathId, type Workspace, type Space } from './model';
import s from './tasks.module.css';

export const columns = {
  taskName: {label:'Task Name',width:280,min:224,max:4096,visible:true},
  project: {label:'Project',width:112,min:112,max:480,visible:false},
  start: {label:'Start Date',width:212,min:208,max:480,visible:true},
  due: {label:'Due Date',width:212,min:208,max:480,visible:true},
  priority: {label:'Priority',width:108,min:80,max:320,visible:false},
  assignee: {label:'Assignee',width:144,min:96,max:480,visible:false},
  time: {label:'Time Tracked',width:124,min:96,max:360,visible:true},
};
export type Column = keyof typeof columns;
type Sizing = {left:Column;right:Column;leftWidth:number;rightWidth:number};
type Widths = Partial<Record<Column,number>> & {exact?:Column[]};
const keys = Object.keys(columns) as Column[];
export type View = 'list' | 'schedule';
interface Preferences {
  version:3; viewMode:View; columns:Partial<Record<Column,boolean>>;
  // Column widths are per browser, never per account: a width dragged on a
  // wide monitor must not push columns off-screen on another PC. They live in
  // localStorage (see localWidths) and are stripped from the server payload.
  columnWidths:Widths;
}
const defaults = ():Preferences => ({version:3,viewMode:'list',columns:{},columnWidths:{}});
const dragMin = (key:Column) => key === 'project' ? 80 : key === 'start' || key === 'due' ? 112 : columns[key].min;
function width(key:Column,value:number,minimum=columns[key].min) {
  return Math.max(minimum,Math.min(columns[key].max,Math.round(value)));
}

export function layoutFrom(value:unknown):Preferences | undefined {
  if (!value || typeof value !== 'object') return;
  const raw = value as Record<string,unknown>;
  if (![1,2,3].includes(Number(raw.version)) || !['list','schedule','timeline','dependency','tree'].includes(String(raw.viewMode))) return;
  const prefs = defaults();
  prefs.viewMode = raw.viewMode === 'list' ? 'list' : 'schedule';
  for (const key of keys) {
    const show = (raw.columns as Record<string,unknown>|undefined)?.[key];
    const size = (raw.columnWidths as Record<string,unknown>|undefined)?.[key];
    if (typeof show === 'boolean' && key !== 'taskName') prefs.columns[key] = show;
    if (typeof size === 'number' && Number.isFinite(size)) prefs.columnWidths[key] = width(key,size);
  }
  return prefs;
}

const legacy = 'tasks-view-preferences';
const localKey = (id:string) => 'tasks-column-widths:' + id;
function localWidths(id:string|undefined):Widths {
  if (!id) return {};
  try {
    const data = JSON.parse(localStorage.getItem(localKey(id)) || 'null');
    const widths:Widths = {};
    for (const key of keys) {
      // A saved title width used to leave an empty track after the last cell.
      if (key === 'taskName') continue;
      const size = data?.[key];
      if (typeof size !== 'number' || !Number.isFinite(size)) continue;
      // Old values were upper bounds, sometimes much larger than the screen.
      const exact = Array.isArray(data.exact) && data.exact.includes(key);
      if (exact) (widths.exact ??= []).push(key);
      widths[key] = width(key,size,exact ? dragMin(key) : columns[key].min);
    }
    return widths;
  } catch { return {}; }
}
function saveLocalWidths(id:string,widths:Widths) {
  try {
    if (Object.keys(widths).length) localStorage.setItem(localKey(id),JSON.stringify(widths));
    else localStorage.removeItem(localKey(id));
  } catch { /* Private storage unavailable: widths simply stay automatic. */ }
}
function legacyLayout(id:string) {
  try {
    if (localStorage.getItem(legacy + ':migrated:' + id) === '1') return;
    const data = JSON.parse(localStorage.getItem(legacy) || 'null');
    if ((data?.ownerUserId ?? data?.userId ?? localStorage.getItem(legacy + ':owner')) === id) return layoutFrom(data);
  } catch { /* Unavailable private storage is not a reason to block the list. */ }
}

const endpoint = '/api/users/me/settings';
type Reply = {settings?: {tasks_view_preferences?:unknown}};
export function useLayout(user:()=>WorkspaceUser|undefined, scope:()=>string, ready = () => true) {
  let latest:Preferences = {...defaults(),columnWidths:localWidths(untrack(user)?.id)};
  const [prefs,setPrefs] = createSignal(latest);
  const [problem,setProblem] = createSignal('');
  let loaded = false;
  let actor = '';
  let revision = 0;
  let saved = 0;
  let saving = false;
  let disposed = false;
  let reading = false;
  const allowed = () => !disposed && !!actor && user()?.id === actor;
  async function persist() {
    if (!allowed() || saving || !loaded || !ready()) return;
    saving = true;
    try {
      while (allowed() && revision !== saved) {
        const current = revision;
        const snapshot = latest;
        // The server merges nested objects recursively, so an empty object would keep the old
        // entries; send null to replace them (a reset must actually clear saved widths/columns).
        // Widths stay on this browser; null also clears widths an older
        // version saved to the account so other PCs start automatic again.
        const wire = {version:snapshot.version,viewMode:snapshot.viewMode,
          columns:Object.keys(snapshot.columns).length ? snapshot.columns : null,
          columnWidths:null,taskNameWidthFixed:false};
        const reply = await api<Reply>(endpoint,json('PATCH',{tasks_view_preferences:wire}));
        if (!allowed()) return;
        if (JSON.stringify(layoutFrom(reply?.settings?.tasks_view_preferences)) !==
            JSON.stringify(layoutFrom({...snapshot,columnWidths:{}})))
          throw new Error('not confirmed');
        saved = current;
        setProblem('');
        try { localStorage.setItem(legacy + ':migrated:' + actor,'1'); } catch { /* optional */ }
      }
    } catch { if (allowed()) setProblem('表示設定を保存できませんでした。'); }
    finally { saving = false; }
  }
  function change(next:Preferences) {
    latest = next;
    setPrefs(next);
    revision++;
    void persist();
  }
  async function load() {
    if (reading || !allowed()) return;
    reading = true;
    try {
      const result = await api<Reply>(endpoint,{cache:'no-store'});
      if (!allowed()) return;
      if (!result?.settings || typeof result.settings !== 'object') throw new Error('unreadable preferences');
      const raw = result.settings.tasks_view_preferences;
      const remote = layoutFrom(raw);
      if (raw != null && !remote) throw new Error('unsupported layout');
      setProblem('');
      loaded = true;
      if (!revision) {
        const existing = remote || legacyLayout(actor);
        if (existing) {
          if (!remote && !Object.keys(latest.columnWidths).length && Object.keys(existing.columnWidths).length) {
            delete existing.columnWidths.taskName;
            saveLocalWidths(actor,existing.columnWidths);
          }
          const widths = Object.keys(latest.columnWidths).length ? latest.columnWidths : localWidths(actor);
          latest = {...existing,columnWidths:widths};
          setPrefs(latest);
        }
        if (existing && (!remote || (raw as {version:number}).version !== 3 ||
            Object.keys(remote.columnWidths).length)) revision++;
      }
      if (revision) void persist();
    } catch { if (allowed()) setProblem('表示設定を取得できませんでした。'); }
    finally { reading = false; }
  }
  // A legacy migration must not write until the project read has succeeded.
  createEffect(ready, permitted => { if (permitted && revision > saved) void persist(); });
  onSettled(() => {
    actor = user()?.id ?? '';
    if (actor && !Object.keys(latest.columnWidths).length) {
      const widths = localWidths(actor);
      if (Object.keys(widths).length) { latest={...latest,columnWidths:widths}; setPrefs(latest); }
    }
    void load();
    const retry = () => { if (problem()) void (loaded ? persist() : load()); };
    window.addEventListener('online',retry);
    return () => { disposed = true; window.removeEventListener('online',retry); };
  });
  const fixed = (key:Column) => key === 'taskName' || (key === 'project' && (!scope() || scope().startsWith('space:')));
  const visible = (key:Column) => fixed(key) || (prefs().columns[key] ?? columns[key].visible);
  const shown = createMemo(() => keys.filter(visible));
  // Task Name fills the space left by real columns, including after a reload.
  // A drag transfers width between the two cells sharing that separator.
  const [sizing,setSizing] = createSignal<Sizing|undefined>(() => { scope(); return undefined; });
  const refit = () => setSizing(undefined);
  const neighbor = (key:Column) => shown()[shown().indexOf(key)+1];
  const manual = (key:Column) => {
    const preview = sizing();
    if (preview?.left === key) return preview.leftWidth;
    if (preview?.right === key) return preview.rightWidth;
    return prefs().columnWidths.exact?.includes(key) ? prefs().columnWidths[key] : undefined;
  };
  const size = (key:Column) => manual(key) ?? prefs().columnWidths[key] ?? columns[key].width;
  const template = createMemo(() => '24px 24px 24px ' + shown().map(key => {
    if (key==='taskName') return 'minmax(224px, 1fr)';
    const pixels = manual(key);
    if (pixels !== undefined) return pixels+'px';
    if (key==='project' && !prefs().columnWidths.project) return 'fit-content(22rem)';
    return 'minmax('+columns[key].min+'px, '+size(key)+'px)';
  }).join(' '));
  // Match the named task-surface container query tiers in tasks.module.css:
  // 57.5rem (920px), 62.5rem (1000px), 63.5rem (1016px), 68.5rem (1096px).
  const tableTiers = [920, 1000, 1016, 1096] as const;
  const minimum = createMemo(() => {
    const required = 72 + shown().reduce((sum, key) => sum + columns[key].min, 0);
    return tableTiers.find(tier => required <= tier) ?? tableTiers.at(-1)!;
  });
  function setWidths(widths:Widths) {
    latest = {...latest,columnWidths:widths};
    setPrefs(latest);
    if (actor) saveLocalWidths(actor,widths);
  }
  function resize({left,right,leftWidth,rightWidth}:Sizing) {
    const widths = {...latest.columnWidths,[right]:rightWidth};
    if (left !== 'taskName') widths[left] = leftWidth;
    widths.exact = [...new Set([...(widths.exact ?? []),left,right])].filter(key => key !== 'taskName');
    setWidths(widths);
    refit();
  }
  const gridWidth = createMemo(() => {
    let total = 72;
    for (const key of shown()) total += key === 'taskName' ? columns.taskName.min : manual(key) ?? columns[key].min;
    return Math.max(minimum(),total);
  });
  return {prefs,shown,fixed,visible,template,minimum,gridWidth,size,manual,neighbor,resize,sizing,setSizing,refit,problem,
    retry:()=>loaded ? persist() : load(),
    resetWidth:(key:Column) => {
      refit();
      const widths = {...latest.columnWidths};
      delete widths[key];
      const right = neighbor(key);
      if (right) delete widths[right];
      if (widths.exact) {
        widths.exact = widths.exact.filter(name => name !== key && name !== right);
        if (!widths.exact.length) delete widths.exact;
      }
      setWidths(widths);
    },
    switchTo:(viewMode:View) => change({...latest,viewMode}),
    toggle:(key:Column) => { refit(); change({...latest,columns:{...latest.columns,[key]:!visible(key)}}); },
    reset:()=>{ refit(); setWidths({}); change({...defaults(),viewMode:latest.viewMode}); },
  };
}
export type Layout = ReturnType<typeof useLayout>;

export function ColumnSettings(props:{layout:Layout}) {
  return <details data-dropdown="" class={s.filterBox}>
    <summary title="表示列">表示列</summary>
    <div class={s.columnOptions}>
      <For each={keys}>{key =>
        <label class={s.inline}><input type="checkbox" checked={props.layout.visible(key)} disabled={props.layout.fixed(key)}
          onChange={() => props.layout.toggle(key)}/>{columns[key].label}</label>}
      </For>
      <button onClick={() => props.layout.reset()}>列幅と表示を初期化</button>
    </div>
  </details>;
}

export function ColumnHeader(props:{layout:Layout;name:Column}) {
  let element!:HTMLDivElement;
  const key = () => props.name;
  const [actual,setActual] = createSignal<number>();
  onSettled(() => {
    if (!window.ResizeObserver) return;
    const observer = new ResizeObserver(() => setActual(element.offsetWidth));
    observer.observe(element);
    return () => observer.disconnect();
  });
  function measure() {
    const initialLeft = key();
    const initialRight = props.layout.neighbor(initialLeft)!;
    const leftWidth = element.getBoundingClientRect().width || props.layout.size(initialLeft);
    const rightWidth = element.nextElementSibling!.getBoundingClientRect().width || props.layout.size(initialRight);
    const minDelta = Math.max(dragMin(initialLeft)-leftWidth,rightWidth-columns[initialRight].max);
    const maxDelta = Math.min(columns[initialLeft].max-leftWidth,rightWidth-dragMin(initialRight));
    return (delta:number):Sizing|undefined => {
      const change = Math.max(minDelta,Math.min(maxDelta,Math.round(delta)));
      if (!change) return;
      return {left:initialLeft,right:initialRight,leftWidth:leftWidth+change,rightWidth:rightWidth-change};
    };
  }
  let start:{id:number;x:number;at:ReturnType<typeof measure>;previous:Sizing|undefined} | undefined;
  function cancel(event:PointerEvent) {
    if (start?.id !== event.pointerId) return;
    props.layout.setSizing(start.previous);
    start = undefined;
  }
  function reset() { props.layout.resetWidth(key()); }
  return <div class={s.columnHeading} ref={element} role="columnheader" data-column={key()} aria-label={columns[key()].label}
    data-auto-project={key()==='project' && props.layout.manual('project')===undefined ? '' : undefined}>
    {columns[key()].label}
    <Show when={props.layout.neighbor(key())}>
    <span class={s.resize} role="separator" aria-orientation="vertical" tabindex="0"
      aria-valuemin={dragMin(key())} aria-valuemax={columns[key()].max} aria-valuenow={actual() || props.layout.size(key())}
      aria-label={columns[key()].label + ' の列幅'}
      onPointerDown={event => {
        if (start || event.button !== 0) return;
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
        start = {id:event.pointerId,x:event.clientX,at:measure(),previous:props.layout.sizing()};
      }}
      onPointerMove={event => {
        if (start?.id === event.pointerId) props.layout.setSizing(start.at(event.clientX-start.x) ?? start.previous);
      }}
      onPointerUp={event => {
        if (start?.id !== event.pointerId) return;
        const next = start.at(event.clientX-start.x);
        if (!next) return cancel(event);
        props.layout.resize(next);
        start = undefined;
      }}
      onPointerCancel={cancel}
      onLostPointerCapture={cancel}
      onDblClick={reset}
      onKeyDown={event => {
        if (event.key === 'Enter') reset();
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          const next = measure()(event.key === 'ArrowRight' ? 16 : -16);
          if (next) props.layout.resize(next);
        } else return;
        event.preventDefault();
      }}/>
    </Show>
  </div>;
}

export type ColorTarget = {kind:'projects'|'spaces';id:string;name:string;color?:string|null|undefined;anchor:HTMLButtonElement};
export const palette = ['#0E7490','#0F766E','#047857','#2563EB','#4F46E5','#7C3AED',
  '#C026D3','#DB2777','#BE123C','#C2410C','#A16207','#475569'];
export function ColorEditor(props:{ctx:Workspace;target:ColorTarget;close:()=>void;reload:()=>void}) {
  const save = useCommand(() => props.ctx);
  const [color,setColor] = createSignal(() => resourceColor(props.target.color) || '');
  return <FormDialog anchor={props.target.anchor} title={props.target.name + ' の色'} submit="色を保存" busy={save.busy()} error={save.error()}
    ctx={props.ctx} close={props.close} save={(_,commit) => {
      const {kind,id} = props.target;
      const value = color() || null;
      void save.createRequest(async () => {
        const patch = kind === 'projects' ? {project_metadata:{color:value}} : {color:value};
        const result = await api<{success:boolean;project?:{id:string};space?:{id:string}}>(
          '/api/'+kind+'/'+pathId(id),json('PATCH',patch));
        if (!result.success || (kind === 'projects' ? result.project?.id : result.space?.id) !== id)
          throw new ApiError(502,'色の保存を確認できません。再読み込みしてください。');
      }, () => { commit();props.close();props.reload(); });
    }}>
    <div class={s.palette}>
      <For each={palette}>{item =>
        <button type="button" aria-label={item} class={s.swatch} style={{'background-color':item}}
          aria-pressed={item === color().toUpperCase() ? 'true' : 'false'} onClick={() => setColor(item)}/>}
      </For>
    </div>
    <label class={s.inline}><input type="color" aria-label="カスタムカラー" value={color() || palette[0]} onInput={e => setColor(e.currentTarget.value)}/>
      {color() || '既定の色'}</label>
    <button type="button" class={s.link} onClick={() => setColor('')}>色指定を解除</button>
  </FormDialog>;
}
function ScopeCount(props:{value:number|undefined;busy:boolean}) {
  const label = () => props.busy ? '件数を取得中' : props.value === undefined ? '件数を取得できません' : props.value+'件';
  return <small title={label()} aria-label={label()}>{props.busy ? '…' : props.value ?? '—'}</small>;
}

export function TaskSidebar(props:{ctx:Workspace;spaces:Load<{spaces:Space[]}>;scope:string;select:(id:string)=>void;counts:Load<TaskCounts>}) {
  const [editor,setEditor] = createSignal<ColorTarget>();
  function edit(target:ColorTarget) {
    const current=editor();
    if(current) {
      const panel=current.anchor.closest('aside')?.querySelector('dialog[data-dropdown]');
      panel?.dispatchEvent(new Event('cancel',{cancelable:true}));
      if(editor() || current.anchor===target.anchor)return;
    }
    setEditor(target);
  }
  function count(kind:'projects'|'spaces',id:string) {
    if (props.counts.busy()) return;
    const values=props.counts.data()?.[kind];
    if (!values) return;
    return Object.hasOwn(values,id) ? values[id] : 0;
  }
  const [closed,setClosed] = createSignal(new Set<string>());
  const projects = createMemo(() => props.ctx.projects.filter(p => !p.is_completed && p.is_participating !== false));
  const groups = createMemo(() => {
    const spaces = props.spaces.data()?.spaces;
    const groups = (spaces ?? []).map(space => ({
      id:space.id,space:true,name:space.name,color:space.color,editable:space.can_write,projects:projects().filter(p => p.space_id === space.id),
    })).filter(group => group.projects.length > 0);
    const other = (id:string,name:string,rest:ReturnType<typeof projects>) => {
      if (rest.length) groups.push({id,space:false,name,projects:rest,color:undefined,editable:false});
    };
    other('none','未所属',projects().filter(p => !p.space_id));
    // 一覧に出ないスペース（他の人の Inbox など）のプロジェクトは、未所属と混ぜない。
    if (spaces) other('shared','共有',projects().filter(p => p.space_id && !spaces.some(space => space.id === p.space_id)));
    return groups;
  });
  // スペースではないまとまりには件数の集計が無いので、配下を足す。
  function total(rows:ReturnType<typeof projects>) {
    let sum=0;
    for (const row of rows) {
      const value=count('projects',row.id);
      if (value === undefined) return;
      sum+=value;
    }
    return sum;
  }
  function selectScope(id:string) {
    const project=projects().find(item=>item.id===id);
    const space=project && props.spaces.data()?.spaces.find(row=>row.id===project.space_id);
    if(project && space && props.ctx.chooseProject)props.ctx.chooseProject({space,project});
    else props.select(id);
  }
  function toggle(id:string) {
    setClosed(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }
  return <aside class={s.taskSidebar} aria-label="タスクのプロジェクト">
    <Show when={props.spaces.error()}><button onClick={() => props.spaces.reload()}>スペースを再取得</button></Show>
    <For each={groups()}>{group =>
      <div class={s.spaceGroup}>
        <div>
          <button aria-label={group.name + 'のプロジェクトを' + (closed().has(group.id) ? '展開' : '格納')}
            aria-expanded={closed().has(group.id) ? 'false' : 'true'} onClick={() => toggle(group.id)}>
            {closed().has(group.id) ? '▸' : '▾'}
          </button>
          <button title={group.name} aria-current={group.space && props.scope === 'space:' + group.id ? 'page' : undefined}
            aria-expanded={group.space ? undefined : closed().has(group.id) ? 'false' : 'true'}
            onClick={() => { if (group.space) props.select('space:' + group.id); else toggle(group.id); }}>
            <span style={{color:resourceColor(group.color)}}>{group.name}</span>
            <ScopeCount busy={props.counts.busy()} value={group.space ? count('spaces',group.id) : total(group.projects)}/>
          </button>
          <Show when={group.editable}>
            <button class={s.colorPick} title={group.name+' の色を変更'} aria-label={group.name+' の色を変更'}
              aria-haspopup="dialog" aria-expanded={editor()?.kind==='spaces' && editor()?.id===group.id?'true':'false'}
              onClick={e => edit({kind:'spaces',id:group.id,name:group.name,color:group.color,anchor:e.currentTarget})}>
              <span style={{'background-color':resourceColor(group.color) || 'var(--input)'}}/>
            </button>
          </Show>
        </div>
        <For each={group.projects}>{p =>
          <Show when={!closed().has(group.id) || props.scope === p.id}>
            <div class={s.projectItem}>
              <button title={p.name} aria-current={props.scope === p.id ? 'page' : undefined} onClick={()=>selectScope(p.id)}>
                <span class={s.projectIcon} style={{color:resourceColor(p.color ?? p.metadata?.color) || 'var(--primary)'}}><Icon name="projects"/></span>
                <span>{p.name}</span>
                <ScopeCount busy={props.counts.busy()} value={count('projects',p.id)}/>
              </button>
              <Show when={p.can_manage_settings ?? allowed(p,props.ctx.user,'manage_settings')}>
                <button class={s.colorPick} title={p.name+' の色を変更'} aria-label={p.name+' の色を変更'}
                  aria-haspopup="dialog" aria-expanded={editor()?.kind==='projects' && editor()?.id===p.id?'true':'false'}
                  onClick={e => edit({kind:'projects',id:p.id,name:p.name,color:p.color ?? p.metadata?.color,anchor:e.currentTarget})}>
                  <span style={{'background-color':resourceColor(p.color ?? p.metadata?.color) || 'var(--input)'}}/>
                </button>
              </Show>
            </div>
          </Show>}
        </For>
      </div>}
    </For>
    <Show when={editor()} keyed>{target =>
      <ColorEditor ctx={props.ctx} target={target} close={() => setEditor()} reload={() => {
        props.ctx.refreshProjects(); props.spaces.reload(); props.ctx.refreshScopes?.();
      }}/>}
    </Show>
  </aside>;
}
