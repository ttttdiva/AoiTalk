import { createEffect, createMemo, createSignal, For, onSettled, Show, type Accessor } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { choices } from '../../shell/ScopePicker';
import { lastProjects } from '../../shell/projectChoice';
import { rowActivation } from '../../shell/rowActivation';
import { AppMenu, type MenuItem } from '../apps/AppMenu';
import {
  boardDay, groupKey, joined, scopeConflicts, sorts, sortProjects, taskWhen, updatedLabel,
  type BoardSource, type Conflict, type Numbered, type Sort,
} from './boardData';
import { japaneseHoliday } from './japaneseHolidays';
import { addDays, allowed, resourceColor, type Project, type Space, type Workspace } from './model';
import { ConflictPanel, drawnLinks, LinkCells, LinkHeads, linkColumns, type Selection } from './ProjectConflicts';
import { BadgeList, NextWork, ProjectDot, PurposeField, type TaskOpen } from './ProjectFields';
import { ProjectMenu, SpaceMenu, type ProjectMenus, type SpaceMenuTarget } from './ProjectMenu';
import css from './ProjectBoard.module.css';

const weekdays = '日月火水木金土';
const dash = (id:string) => id ? 'space:'+id : undefined;

function spaceTarget(spaces: readonly Space[], id: string): SpaceMenuTarget {
  if (!id) return { kind: 'all' };
  if (id === 'none') return { kind: 'none' };
  if (id === 'shared') return { kind: 'shared' };
  const found = spaces.find(row => row.id === id);
  return found ? { kind: 'space', space: found } : { kind: 'none' };
}

/** Selecting a space moves the board and the header together. */
export function openSpace(ctx:Workspace, spaces:readonly Space[], id:string) {
  const group = choices(spaces.filter(space => space.id === id),ctx.projects,lastProjects(ctx.user?.id ?? ''))[0];
  if (group && ctx.chooseProject) ctx.chooseProject({space:group.space,project:group.selected,whole:true});
  else ctx.navigate('projects',undefined,dash(id));
}
export function openProject(ctx:Workspace, spaces:readonly Space[], project:Project) {
  const space = spaces.find(row => row.id === project.space_id);
  if (space && joined(project) && ctx.chooseProject) ctx.chooseProject({space,project});
  else ctx.navigate('projects',project.id);
}

export type ListedSpace = {id:string; name:string; color?:string|null|undefined; projects:number; conflicts:number};
type RailProps = {
  ctx:Workspace; board:BoardSource; spaces:readonly Space[]; spaceIds:ReadonlySet<string>|undefined;
  listed:readonly ListedSpace[]; scope:string; current:Project|undefined; menus:ProjectMenus;
};

export function SpaceRail(props:RailProps) {
  const active = () => props.ctx.projects.filter(row => joined(row) && !row.is_completed);
  const here = createMemo(() => scopeConflicts(props.board.data(),props.scope,props.ctx.projects,props.spaceIds).numbered);
  const name = () => props.listed.find(row => row.id === props.scope)?.name ?? 'すべてのスペース';
  return <nav class={css.rail} aria-label={props.current ? 'プロジェクト' : 'スペース'}>
    <Show when={props.current} fallback={<>
      {(() => {
        let allRow!: HTMLDivElement;
        return <div ref={allRow} class={[css.railRow,css.all]}>
          <button type="button" class={[css.railItem,css.railAll]} aria-current={props.scope ? undefined : 'page'} onClick={() => props.ctx.navigate('projects')}>
            <span class={css.railName}>すべてのスペース</span>
            <span class={css.railMeta}>
              <small class={css.railCount}>{active().length}件</small>
              <span aria-hidden="true"/>
            </span>
          </button>
          <SpaceMenu menus={props.menus} space={{kind:'all'}} label="すべてのスペース" target={() => allRow} class={css.rowMenu}/>
        </div>;
      })()}
      <h2 class={css.columns}><span>スペース</span><span>バッティング</span></h2>
      <For each={props.listed} keyed={space => space.id}>{space => {
        let rowEl!: HTMLDivElement;
        const summary = () => 'プロジェクト'+space().projects+'件、バッティング'+space().conflicts+'件';
        return <div ref={rowEl} class={css.railRow}>
          <button type="button" class={css.railItem} title={space().name} aria-current={props.scope === space().id ? 'page' : undefined}
            onClick={() => openSpace(props.ctx,props.spaces,space().id)}>
            <span class={css.dot} aria-hidden="true" style={{'background-color':resourceColor(space().color)}}/>
            <span class={css.railName}>{space().name}</span>
            <span class={css.railMeta} title={summary()}>
              <small class={css.railCount} aria-hidden="true">{space().projects}件</small>
              <Show when={space().conflicts} fallback={<span aria-hidden="true"/>}>
                <span class={css.railConflict} aria-hidden="true">{space().conflicts}</span>
              </Show>
              <span class={css.srOnly}>{summary()}</span>
            </span>
          </button>
          <SpaceMenu menus={props.menus} space={spaceTarget(props.spaces,space().id)} label={space().name} target={() => rowEl} class={css.rowMenu}/>
        </div>;
      }}</For>
    </>}>{current => <>
      <button type="button" class={[css.railItem,css.all]} onClick={() => openSpace(props.ctx,props.spaces,props.scope)}>
        <span/><span>← {name()}</span></button>
      <h2 class={css.columns}><span>プロジェクト</span><span>バッティング</span></h2>
      <For each={props.ctx.projects.filter(row => groupKey(row,props.spaceIds) === props.scope && (row.id === current().id || joined(row) && !row.is_completed))}
        keyed={project => project.id}>{project => {
        const count = () => here().project(project().id).length;
        let rowEl!: HTMLDivElement;
        return <div ref={rowEl} class={css.railRow}>
          <button type="button" class={css.railItem} title={project().name} aria-current={project().id === current().id ? 'page' : undefined}
            onClick={() => openProject(props.ctx,props.spaces,project())}>
            <ProjectDot project={project()}/><span>{project().name}</span>
            <small title={'バッティング'+count()+'件'}>{count() || ''}</small>
          </button>
          <ProjectMenu menus={props.menus} project={project()} target={() => rowEl} class={css.rowMenu}/>
        </div>;
      }}</For>
    </>}</Show>
  </nav>;
}

/** On a narrow screen: the way back, and the groups that are no space of one's own. The header holds the spaces. */
export function SpacePicker(props:Omit<RailProps,'menus'|'spaceIds'>) {
  const others = () => props.listed.filter(space => ['none','shared'].includes(space.id));
  return <Show when={props.current || others().length}><div class={css.picker}>
    <Show when={props.current}>
      <button type="button" class="outline" aria-label="スペースの一覧へ戻る" onClick={() => openSpace(props.ctx,props.spaces,props.scope)}>←</button></Show>
    <Show when={!props.current}><For each={others()}>{space =>
      <button type="button" class="outline" aria-pressed={props.scope === space.id ? 'true' : 'false'}
        onClick={() => props.scope === space.id ? props.ctx.navigate('projects') : openSpace(props.ctx,props.spaces,space.id)}>{space.name} {space.projects}</button>}
    </For></Show>
  </div></Show>;
}

export type BoardView = {
  query:Accessor<string>; setQuery:(text:string)=>void; sort:Accessor<Sort>; setSort:(sort:Sort)=>void;
  closed:Accessor<boolean>; setClosed:(value:boolean)=>void; reference:Accessor<boolean>; setReference:(value:boolean)=>void;
};
type BoardProps = {
  ctx:Workspace; board:BoardSource; spaces:readonly Space[]; spaceIds:ReadonlySet<string>|undefined;
  listed:readonly ListedSpace[]; scope:string; view:BoardView;
  menus:ProjectMenus; openTask:(target:TaskOpen)=>void;
  create:()=>void; manage:()=>void; refresh:()=>void;
};

function ScopeFacts(props:{
  active:number; reference:boolean; outsideActive:number; ready:boolean; due:number; waiting:number; conflicts:number;
}) {
  return <>
    <span>進行中 <b>{props.active}</b></span>
    <Show when={props.reference}><span>参照 <b>{props.outsideActive}</b></span></Show>
    <Show when={props.ready}>
      <span>7日以内のDue Date <b>{props.due}</b></span>
      <span>待ち <b>{props.waiting}</b></span>
      <span>バッティング <b>{props.conflicts}</b></span>
    </Show>
  </>;
}

function useNarrow() {
  const query = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(max-width: 860px)')
    : undefined;
  const [narrow, setNarrow] = createSignal(query?.matches ?? false);
  onSettled(() => {
    if (!query) return;
    const update = () => setNarrow(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  });
  return narrow;
}

function Frame(props:BoardProps & {title?:JSX.Element; spaceMenuTarget:SpaceMenuTarget; spaceMenuLabel:string; facts:JSX.Element; numbered:Numbered; own:Conflict[]; cross:Conflict[]; compared:number;
  selection:Selection; focusRequest?:Accessor<{key:string; seq:number}|undefined>|undefined; children:JSX.Element}) {
  let titleEl!: HTMLDivElement;
  const narrow = useNarrow();
  const toolsItems = () => {
    const baseSpace: MenuItem[] = [
      {label:'スペースとタグを管理',run:() => props.manage()},
      {label:'参加していないプロジェクトも含める',checked:props.view.reference(),run:() => props.view.setReference(!props.view.reference())},
      {label:'更新',run:() => props.refresh()},
    ];
    const extra = narrow() ? props.menus.spaceItems(props.spaceMenuTarget) : [];
    const seen = new Set<string>();
    const spaceSection = [...extra, ...baseSpace].filter(item => {
      if (!('label' in item)) return true;
      if (seen.has(item.label)) return false;
      seen.add(item.label);
      return true;
    });
    return [
      {head:'並び順'},
      ...sorts.map(([value,label]) => ({label,group:true,checked:props.view.sort() === value,run:() => props.view.setSort(value)})),
      {head:'スペース'},
      ...spaceSection,
    ];
  };
  return <main class={css.main} aria-label="プロジェクトの一覧">
    <div class={css.bar}>
      <Show when={props.scope}><div ref={titleEl} class={css.titleWrap}>
        <h1>{props.title}</h1>
        <Show when={!narrow()}>
          <SpaceMenu menus={props.menus} space={props.spaceMenuTarget} label={props.spaceMenuLabel} target={() => titleEl} class={css.rowMenu}/>
        </Show>
      </div></Show>
      <div class={css.facts}>{props.facts}</div>
      <div class={css.tools}>
        <input type="search" aria-label="プロジェクトを検索" placeholder="プロジェクト・作業を検索" value={props.view.query()}
          onInput={event => props.view.setQuery(event.currentTarget.value)}/>
        <button type="button" class="primary" disabled={!props.ctx.online} onClick={() => props.create()}>追加</button>
        <AppMenu wide class={[css.more,'outline']} title="並び順とスペースの操作" items={toolsItems()}>•••</AppMenu>
      </div>
    </div>
    <Show when={props.menus.error()}>{err => <p class={css.failed} role="alert">{err()}</p>}</Show>
    <Show when={props.board.failed()}>{failed =>
      <p class={css.failed} role="alert">{props.board.data() ? '更新できませんでした。前回の内容を表示しています。' : failed().text}
        <button type="button" class={css.link} onClick={() => props.board.reload()}>再試行</button></p>}
    </Show>
    <div class={css.content}>
      {props.children}
      <ConflictPanel ctx={props.ctx} board={props.board} numbered={props.numbered} own={props.own} cross={props.cross}
        selection={props.selection} compared={props.compared} all={!props.scope} open={project => openProject(props.ctx,props.spaces,project)}
        openTask={props.openTask} focusRequest={props.focusRequest}
        spaceName={id => props.listed.find(row => row.id === id)?.name ?? ''}/>
    </div>
  </main>;
}

/** Everything both views derive from the projects of the scope and the board. */
function useScope(props:BoardProps) {
  const scoped = createMemo(() => scopeConflicts(props.board.data(),props.scope,props.ctx.projects,props.spaceIds));
  const own = () => scoped().own;
  const cross = () => scoped().cross;
  const numbered = () => scoped().numbered;
  const [chosen,setChosen] = createSignal('');
  const on = () => numbered().rows.some(row => row.key === chosen()) ? chosen() : '';
  const selection:Selection = {on,pick:key => setChosen(on() === key ? '' : key)};
  createEffect(on,key => {
    if (!key) return;
    const release = (event:KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing && event.keyCode !== 229) setChosen('');
    };
    window.addEventListener('keydown',release);
    return () => window.removeEventListener('keydown',release);
  });
  const inside = createMemo(() => props.ctx.projects.filter(row => !props.scope || groupKey(row,props.spaceIds) === props.scope));
  const known = createMemo(() => inside().filter(row => joined(row) || props.view.reference()));
  const active = createMemo(() => known().filter(row => joined(row) && !row.is_completed));
  const totals = createMemo(() => {
    const rows = active().flatMap(row => props.board.project(row.id)?.progress ?? []);
    return {due:rows.reduce((all,row) => all + row.due_7d,0),waiting:rows.reduce((all,row) => all + row.waiting,0)};
  });
  const term = () => props.view.query().normalize('NFKC').trim().toLocaleLowerCase();
  const shown = createMemo(() => {
    const words = term();
    const rows = known().filter(row => (!row.is_completed || props.view.closed() || !!words) && (!words || [
      row.name,row.description,...row.aliases ?? [],props.listed.find(space => space.id === groupKey(row,props.spaceIds))?.name,
      props.board.project(row.id)?.purpose.text,...props.board.project(row.id)?.next.map(task => task.title) ?? [],
    ].some(text => text?.normalize('NFKC').toLocaleLowerCase().includes(words))));
    return sortProjects(rows,props.view.sort(),props.board.project,numbered());
  });
  const focus = createMemo(() => numbered().rows.find(row => row.key === on()));
  return {
    own,cross,numbered,selection,active,totals,shown,focus,
    conflictTotal:() => own().length + cross().length,
    completed:() => known().filter(row => row.is_completed).length,
    outside:() => inside().filter(row => !joined(row)).length,
    outsideActive:() => inside().filter(row => !joined(row) && !row.is_completed).length,
    empty:() => term() ? '該当するプロジェクトはありません。' : '進行中のプロジェクトはありません。',
    hit:(id:string) => focus()?.members.some(member => member.project_id === id) ? 'true' : undefined,
  };
}

const standing = (ctx:Workspace, project:Project) => !joined(project) ? '参照先' : allowed(project,ctx.user) ? '' : '読み取り専用';

function Rest(props:{view:BoardView; completed:number; outside:number}) {
  return <Show when={props.completed || props.outside}><p class={css.restRows}>
    <Show when={props.completed}><button type="button" class={css.link} onClick={() => props.view.setClosed(!props.view.closed())}>
      {props.view.closed() ? '完了したプロジェクトを隠す' : '完了したプロジェクト '+props.completed+'件を表示'}</button></Show>
    <Show when={props.outside}><button type="button" class={css.link} onClick={() => props.view.setReference(!props.view.reference())}>
      {props.view.reference() ? '参加していないプロジェクトを隠す' : '参加していないプロジェクト '+props.outside+'件を表示'}</button></Show>
  </p></Show>;
}

function Days(props:{board:BoardSource; project:Project; days:readonly string[]; numbered:Numbered; on:string|undefined}) {
  const plan = createMemo(() => {
    const row = props.board.project(props.project.id);
    const mine = props.numbered.project(props.project.id);
    const names = new Map([...row?.next.map(task => [task.task_id,task.title] as const) ?? [],
      ...mine.flatMap(item => item.members.flatMap(member => member.task_id ? [[member.task_id,member.title] as const] : []))]);
    return new Map(row?.schedule.map(day => {
      const known = day.task_ids.flatMap(id => names.get(id) ?? []);
      const level = mine.find(item => item.date === day.date && item.members.some(member => member.task_id && day.task_ids.includes(member.task_id)))?.level;
      const others = day.task_ids.length - known.length;
      return [day.date,{timed:day.timed,level,text:[...known,...others ? [(known.length ? 'ほか' : 'タスク')+others+'件'] : []].join('、')}] as const;
    }));
  });
  const short = (day:string) => Number(day.slice(5,7))+'/'+Number(day.slice(8));
  return <div class={css.days} role="img" aria-label={'2週間の予定：'+([...plan()].map(([day,item]) => short(day)+' '+item.text).join('、') || 'Due Dateなし')}>
    <For each={props.days}>{day =>
      <span data-off={dayOff(day) ? 'true' : undefined} data-on={props.on === day ? 'true' : undefined}
        title={plan().get(day) && short(day)+' '+plan().get(day)!.text}>
        <Show when={plan().get(day)}>{item => <i data-timed={item().timed ? 'true' : undefined} data-level={item().level}/>}</Show>
      </span>}
    </For>
  </div>;
}
function dayOff(day:string) {
  return [0,6].includes(new Date(day+'T12:00').getDay()) || !!japaneseHoliday(day);
}

export function ProjectBoard(props:BoardProps) {
  const data = useScope(props);
  const space = () => props.listed.find(row => row.id === props.scope);
  const today = () => boardDay(props.board.data());
  const days = createMemo(() => Array.from({length:14},(_,index) => addDays(today(),index)));
  const order = createMemo(() => data.shown().map(row => row.id));
  const [focusRequest,setFocusRequest] = createSignal<{key:string; seq:number}>();
  let focusSeq = 0;
  function focusNinth() {
    const ninth = data.own()[drawnLinks];
    if (ninth) setFocusRequest({key:ninth.key,seq:++focusSeq});
  }
  return <Frame {...props} numbered={data.numbered()} own={data.own()} cross={data.cross()} selection={data.selection} compared={data.active().length}
    focusRequest={focusRequest}
    spaceMenuTarget={spaceTarget(props.spaces,props.scope)} spaceMenuLabel={space()?.name ?? 'スペース'}
    title={<><span class={css.dot} aria-hidden="true" style={{'background-color':resourceColor(space()?.color)}}/>{space()?.name}</>}
    facts={<ScopeFacts active={data.active().length} reference={props.view.reference()} outsideActive={data.outsideActive()}
      ready={!!props.board.data()} due={data.totals().due} waiting={data.totals().waiting} conflicts={data.conflictTotal()}/>}>
    <section class={css.board} style={{'--n':linkColumns(data.own())}} aria-label={space()?.name}>
      <Show when={data.shown().length} fallback={<p class={css.empty}>{data.empty()}
        <Show when={!props.view.query().trim() && props.ctx.online}><button type="button" class={css.link} onClick={() => props.create()}>プロジェクトを追加</button></Show></p>}>
        <div class={css.head}>
          <span>プロジェクト</span><span class={css.goalHead}>目的</span><span>直近でやること</span>
          <div class={css.days} aria-hidden="true"><For each={days()}>{(day,index) =>
            <span data-off={dayOff(day) ? 'true' : undefined} data-today={index() ? undefined : 'true'}>
              <Show when={day.endsWith('-01')}><em class={css.monthMark}>{Number(day.slice(5,7))}月</em></Show>
              {Number(day.slice(8))}<br/>{weekdays[new Date(day+'T12:00').getDay()]}</span>}
          </For></div>
          <LinkHeads rows={data.own()} numbered={data.numbered()} selection={data.selection} onMore={focusNinth}/>
        </div>
        <For each={data.shown()} keyed={row => row.id}>{project => {
          const row = () => props.board.project(project().id);
          let rowEl!: HTMLDivElement;
          return <div ref={rowEl} class={css.row} role="group" aria-label={project().name} data-hit={data.hit(project().id)}>
            <div class={css.id}>
              <button type="button" class={css.name} onClick={() => openProject(props.ctx,props.spaces,project())}><ProjectDot project={project()}/>{project().name}</button>
              <Show when={row()?.progress}>{progress => <div class={css.track} aria-hidden="true">
                <i style={{width:(progress().total ? 100*progress().done/progress().total : 0)+'%'}}/></div>}</Show>
              <div class={css.idMeta}>
                <p>{project().is_completed ? '完了済み' : row() ? row()!.progress.total ? '完了 '+row()!.progress.done+'/'+row()!.progress.total : 'タスクなし' : ''}
                  {'　'}更新 {updatedLabel(row()?.updated_at ?? project().updated_at,today())}
                  <Show when={standing(props.ctx,project())}>{text => <>{'　'}<span class={css.standing}>{text()}</span></>}</Show></p>
                <ProjectMenu menus={props.menus} project={project()} target={() => rowEl} class={css.rowMenu}/>
              </div>
            </div>
            <PurposeField ctx={props.ctx} board={props.board} project={project()} compact/>
            <NextWork ctx={props.ctx} board={props.board} project={project()} numbered={data.numbered()} openTask={props.openTask}/>
            <Days board={props.board} project={project()} days={days()} numbered={data.numbered()} on={data.focus()?.date ?? undefined}/>
            <LinkCells rows={data.own()} numbered={data.numbered()} selection={data.selection} project={project()} order={order()}/>
          </div>;
        }}</For>
      </Show>
      <Rest view={props.view} completed={data.completed()} outside={data.outside()}/>
    </section>
  </Frame>;
}

export function AllSpaces(props:BoardProps) {
  const data = useScope(props);
  const today = () => boardDay(props.board.data());
  const spacesOf = (row:Conflict) => new Set(row.members.map(member => {
    const project = props.ctx.projects.find(item => item.id === member.project_id);
    return project ? groupKey(project,props.spaceIds) : 'none';
  }));
  const groups = createMemo(() => props.listed.map(space => {
    const related = data.numbered().rows.filter(row => spacesOf(row).has(space.id));
    return {...space,rows:data.shown().filter(project => groupKey(project,props.spaceIds) === space.id),
      own:related.filter(row => !row.cross_space).length,cross:related.filter(row => row.cross_space).length};
  }).filter(group => group.rows.length));
  return <Frame {...props} numbered={data.numbered()} own={data.own()} cross={data.cross()} selection={data.selection} compared={data.active().length}
    spaceMenuTarget={{kind:'all'}} spaceMenuLabel="すべてのスペース"
    facts={<ScopeFacts active={data.active().length} reference={props.view.reference()} outsideActive={data.outsideActive()}
      ready={!!props.board.data()} due={data.totals().due} waiting={data.totals().waiting} conflicts={data.conflictTotal()}/>}>
    <section class={css.board} aria-label="すべてのスペース">
      <Show when={groups().length}>
        <div class={css.allHead}>
          <span>プロジェクト</span>
          <span class={css.allGoalHead}>目的</span>
          <span>直近でやること</span>
          <span>Due Date</span>
          <span>バッティング</span>
          <span aria-hidden="true"/>
        </div>
      </Show>
      <For each={groups()} keyed={group => group.id} fallback={<p class={css.empty}>{data.empty()}</p>}>{group => {
        let headEl!: HTMLDivElement;
        return <section class={css.group} aria-label={group().name}>
          <div ref={headEl} class={css.groupHead}>
            <button type="button" class={css.groupOpen} onClick={() => openSpace(props.ctx,props.spaces,group().id)}>
              <strong><span class={css.dot} aria-hidden="true" style={{'background-color':resourceColor(group().color)}}/>{group().name}</strong>
              <span class={css.quiet}>{group().rows.length}件</span>
              <Show when={props.board.data()}>
                <Show when={group().own} fallback={<Show when={!group().cross}><span class={css.quiet}>バッティングなし</span></Show>}>
                  <span data-level="act">バッティング {group().own}件</span></Show>
                <Show when={group().cross}><span data-level="warn">ほかのスペースと {group().cross}件</span></Show>
              </Show>
              <em>このスペースを見る</em>
            </button>
            <SpaceMenu menus={props.menus} space={spaceTarget(props.spaces,group().id)} label={group().name} target={() => headEl} class={css.rowMenu}/>
          </div>
          <For each={group().rows} keyed={project => project.id}>{project => {
            const row = () => props.board.project(project().id);
            const next = () => row()?.next[0];
            const when = () => { const task = next(); return task && taskWhen(task,today(),props.board.data()?.generated_at.slice(0,19) ?? ''); };
            const activation = rowActivation();
            let lineEl!: HTMLDivElement;
            return <div ref={lineEl} class={css.line} data-hit={data.hit(project().id)}
              onPointerDown={activation.down}
              onClick={event => {
                if (event.defaultPrevented || event.button !== 0 || !(event.target instanceof Element) ||
                  event.target.closest('button, a, input, select, textarea, [contenteditable]')) return;
                if (activation.activate(event)) openProject(props.ctx,props.spaces,project());
              }}>
              <div class={css.lineId}>
                <button type="button" class={css.lineName} onClick={() => openProject(props.ctx,props.spaces,project())}>
                  <ProjectDot project={project()}/><span>{project().name}</span>
                </button>
                <Show when={row()?.progress}>{progress => <div class={css.track} aria-hidden="true">
                  <i style={{width:(progress().total ? 100*progress().done/progress().total : 0)+'%'}}/></div>}</Show>
                <Show when={project().is_completed || row() || standing(props.ctx,project())}>
                  <p class={css.lineMeta}>
                    {project().is_completed ? '完了済み' : row() ? row()!.progress.total ? '完了 '+row()!.progress.done+'/'+row()!.progress.total : 'タスクなし' : ''}
                    <Show when={standing(props.ctx,project())}>{text => <>{(project().is_completed || row()) ? '　' : ''}<span class={css.standing}>{text()}</span></>}</Show>
                  </p>
                </Show>
              </div>
              <span class={css.lineGoal}>{row()?.purpose.text || (row() ? '目的が未記入' : '…')}</span>
              <span class={css.lineNext} data-missing={next() ? undefined : 'true'}>{next()?.title ?? (project().is_completed ? '完了済み' : row() ? '次にやることが未定' : '…')}</span>
              <span class={css.lineWhen}>
                <Show when={when()?.text}><span data-late={when()?.late ? 'true' : undefined}>{when()!.text}</span></Show>
                <Show when={(row()?.progress.due_7d ?? 0) > 0}><small class={css.dueSoon}>7日以内 {row()!.progress.due_7d}件</small></Show>
              </span>
              <span class={css.lineLinks}><BadgeList rows={data.numbered().project(project().id)} numbered={data.numbered()}/></span>
              <ProjectMenu menus={props.menus} project={project()} target={() => lineEl} class={css.rowMenu}/>
            </div>;
          }}</For>
        </section>;
      }}</For>
      <Rest view={props.view} completed={data.completed()} outside={data.outside()}/>
    </section>
  </Frame>;
}
