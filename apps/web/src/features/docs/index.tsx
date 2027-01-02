import { createEffect, createMemo, createSignal, For, lazy, Loading, Match, onSettled, Show, Switch, untrack, type Component } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';
import { PanelSplit } from '../../shell/PanelSplit';
import { hashFor } from '../../shell/routes';
import { describe, root, today, type Change } from './api';
import { Archive } from './Archive';
import { createLibrary, LibraryBar, type Library } from './Library';
import layout from './library.module.css';
import { ClipPanel } from './ClipPanel';
import { createPage, EditorDialog, type Editor } from './editor';
import { Find, createReplacements } from './Find';
import { MeetingImport, meetingFiles } from './MeetingImport';
import { createLines } from './inline';
import { Attributes, Past } from './inspector';
import { allowed, explicitBlank, formatTime, label, type Crumb, type Doc, type Tag } from './model';
import { follow, Glyph, More, Navigation } from './navigation';
import { Outline, Title } from './outline';
import { RowMenu, type MenuPosition } from './RowMenu';
import { PageHeading, Records } from './TableViews';
import { createPropertiesCache, SupertagAppPanel } from './AppPanel';
import { createTree } from './resources';
import s from './docs.module.css';

let Benchmark: Component<any> | undefined;
// edition:personal begin personal
if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') Benchmark = lazy(() => import('./Benchmark'));
// edition:personal end personal
const Catalog = lazy(() => import('./Catalog'));
const noAncestors: Crumb[] = [];
// タブは廃止。タグ・属性・添付は本文に埋め込み、履歴はアイコンから開く。
// records（レコード定義）と history だけが Supertag 側の画面として残る。
const sections = ['records', 'history'] as const;

export default function Screen(props: ScreenProps) {
  const library = createLibrary(props);
  return <div class={layout.library}>
    <LibraryBar library={library}/>
    <Show when={library.tab()==='docs'} fallback={<Archive library={library}/>}>
      <Pages {...props} library={library}/>
    </Show>
  </div>;
}

function Pages(props:ScreenProps & {library:Library}) {
  const tree = createTree();
  const tablePropertiesCache = createPropertiesCache();
  const [meeting,setMeeting] = createSignal<File>();
  const [jump,setJump]=createSignal<{node:string;field:string}>();
  const [recordTag,setRecordTag]=createSignal<Tag>();
  const [hiddenIds,setHiddenIds]=createSignal<ReadonlySet<string>>(new Set());
  const [wideTable,setWideTable]=createSignal(false);
  const [catalog,setCatalog] = createSignal(false);
  const [clip, setClip] = createSignal(false);
  const [editor, setEditor] = createSignal<Editor | null>(null);
  const [error, setError] = createSignal('');
  const [daily, setDaily] = createSignal(false);
  const [menu, setMenu] = createSignal(false);
  const roots = createMemo(() => tree.status(root)?.page);
  const selected = createMemo(() => props.route.id || roots()?.nodes.find((node) => node.system_key === 'home')?.id || root);
  const tab = createMemo(() => sections.find((key) => key === props.route.sub) ?? 'body');
  // A cached tree row can never authorize a freshly opened page. A new visit
  // synchronously hides the previous projection until the owner has rechecked it.
  const visit = createMemo(() => ({ id: selected() }));
  const [ready, setReady] = createSignal<ReturnType<typeof visit> | null>(null);
  const entering = () => !!visit().id && ready() !== visit();
  const page = createMemo(() => entering() ? undefined : tree.status(selected())?.page);
  const current = createMemo(() => page()?.parent ?? null);
  const projectRoot = createMemo(() => roots()?.nodes.find((node) => node.system_key === 'project_information_root'));
  const ancestors = createMemo(() => {
    const trail = page()?.ancestors;
    return trail?.length ? trail : noAncestors;
  });
  createEffect(() => current()?.project_id, project => { if (project) props.followProject?.(project); });
  const heading = createMemo(() => {
    const node = current();
    return node ? label(node, ancestors().at(-1)) : 'ページ一覧';
  });
  const [sidebarMenu,setSidebarMenu] = createSignal<MenuPosition & {parent:string}>();
  const [secondary, setSecondary] = createSignal('');
  const secondaryPage = createMemo(() => secondary() ? tree.status(secondary())?.page : undefined);
  const [find,setFind] = createSignal<{panel:typeof lines;replace:boolean}>();
  const replacements = createReplacements(props,tree);
  const openTag = (id:string,tag:Tag) => { setRecordTag(tag); open(id,'records'); };
  const lines = createLines(props,open,selected,openPanel,secondary,openTag);
  const secondLines = createLines(props,openPanel,secondary,openPanel,secondary,openTag);
  let mainTitle:HTMLElement|undefined, sideTitle:HTMLElement|undefined;
  function trackHeading(panel:typeof lines,container:()=>HTMLElement|undefined) {
    createEffect(()=>panel.marks(),marks=>{
      if(!marks || marks.hits[marks.index]?.id!==null)return;
      const heading=container()?.querySelector('h2');
      if(!heading)return;
      heading.classList.add('doc-match-current');
      heading.scrollIntoView?.({block:'nearest'});
      return ()=>heading.classList.remove('doc-match-current');
    });
  }

  trackHeading(lines,()=>mainTitle);
  trackHeading(secondLines,()=>sideTitle);
  let companion: HTMLElement | undefined;
  let returnFocus:HTMLElement | undefined;
  let returnScroll=0;
  function showFind(panel:typeof lines,replace:boolean) {
    if(!panel.pageId())return;
    if(find()?.panel!==panel) {
      returnFocus=document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
      returnScroll=(panel===lines ? reader : companion)?.scrollTop ?? 0;
    }
    panel.following(()=>setFind({panel,replace}));
  }
  function closeFind() {
    const panel=find()?.panel;
    if (!panel) return;
    const container=panel===lines ? reader : companion;
    panel.following(()=>untrack(()=>{
      if(find()?.panel!==panel)return;
      setFind(undefined);
      returnFocus?.focus({preventScroll:true});
      if(container)container.scrollTop=returnScroll;
    }));
  }
  function changePanel(id:string) {
    if(find()?.panel===secondLines)setFind(undefined);
    secondLines.clear();
    setSecondary(id);
    if (id) void tree.load(id);
    if (companion) companion.scrollTop = 0;
  }
  function openPanel(id:string) {
    if (id === secondary()) return;
    secondLines.following(changePanel.bind(null,id));
  }
  function showMenu(event:MouseEvent,node:Doc,parent:string) {
    event.preventDefault();
    const trigger = event.currentTarget as HTMLElement;
    const rect = trigger.getBoundingClientRect();
    const x = event.clientX || rect.left;
    const y = event.clientY || rect.bottom;
    function show() {
      const saved = tree.status(parent)?.page?.nodes.find(row => row.id === node.id);
      if (saved) setSidebarMenu({node:saved,trigger,x,y,parent});
    }
    lines.following(show);
  }
  function cleaned(node:Doc,ids:string[],warning?:string) {
    tree.invalidate(ids);
    void tree.load(node.parent_id ?? root,'refresh');
    if (ids.includes(secondary())) changePanel('');
    if (ids.includes(selected())) open(node.parent_id ?? root);
    if (warning) showFeedback('古い案件情報を整理しましたが、タスクの連携解除に失敗しました。' + warning,{alert:true});
    else showFeedback('古い案件情報をクリーンアップしました。');
  }
  let reader!: HTMLDivElement;
  let dayRequest: AbortController | undefined;
  type Visit = {id:string; tab:string; split:string; scroll:number; right:number};
  const visits:Visit[] = [];
  let cursor = -1;
  let restoring:Visit | undefined;
  function rememberPosition() {
    const old = visits[cursor];
    if (old) {
      old.scroll = reader.scrollTop;
      old.split = secondary();
      old.right = companion?.scrollTop ?? 0;
    }
  }
  function travel(direction:number) {
    const next = visits[cursor+direction];
    if (!next) return;
    rememberPosition();
    restoring = next;
    open(next.id,next.tab === 'body' ? undefined : next.tab);
  }


  createEffect(visit, (entry) => {
    setFind(undefined);
    setHiddenIds(new Set<string>());
    setWideTable(false);
    let disposed = false;
    if (entry.id) void tree.load(entry.id, 'refresh').then(() => {
      if (!disposed) setReady(entry);
    });
    if (dayRequest) {
      dayRequest.abort();
      dayRequest = undefined;
      setDaily(false);
    }
    return () => { disposed = true; };
  });
  createEffect(() => ({id:selected(),section:tab()}),({id,section}) => {
    const target = restoring;
    restoring = undefined;
    if (target && target.id === id && target.tab === section) {
      cursor = visits.indexOf(target);
      untrack(() => changePanel(target.split));
      return;
    }
    visits.splice(cursor+1);
    visits.push({id, tab:section, split:'', scroll:0, right:0});
    if (visits.length > 100) visits.shift();
    cursor = visits.length-1;
    reader.scrollTop = 0;
  });
  createEffect(() => ({id:page()?.parent?.id, section:tab()}), ({id,section}) => {
    const entry = visits[cursor];
    if (id && entry?.id === id && entry.tab === section) reader.scrollTop = entry.scroll;
  });
  createEffect(() => secondaryPage()?.parent?.id, id => {
    const entry = visits[cursor];
    if (id && entry?.split === id && companion) companion.scrollTop = entry.right;
  });
  onSettled(() => () => dayRequest?.abort());
  onSettled(() => {
    function dailySaved(event:Event) {
      const detail=(event as CustomEvent<{dayNodeId?:unknown;nodeId?:unknown}>).detail;
      const dayNodeId=typeof detail?.dayNodeId==='string' ? detail.dayNodeId : '';
      if (!dayNodeId) return;
      const refreshDay=() => {
        tree.invalidate([dayNodeId]);
        void tree.load(dayNodeId,'refresh');
        if (selected()===root) void tree.load(root,'refresh');
      };
      // Wait for any unsaved outline edit to settle before replacing the
      // Day branch, so the new memo row appears without clobbering it.
      if (selected()===dayNodeId) lines.following(refreshDay);
      else if (secondary()===dayNodeId) secondLines.following(refreshDay);
      else refreshDay();
    }
    window.addEventListener('aoitalk:daily-capture-saved',dailySaved);
    return () => window.removeEventListener('aoitalk:daily-capture-saved',dailySaved);
  });

  function open(id: string, section?: string) {
    setError('');
    setMenu(false);
    setFind(undefined);
    if (!restoring) rememberPosition();
    lines.following(()=>secondLines.following(()=>untrack(()=>props.navigate('docs', id || undefined, section))));
  }

  function projects() {
    const node = projectRoot();
    if (node) open(node.id);
    else props.navigate('projects');
  }

  async function openDay(date?:string) {
    if (dayRequest || !props.online) return;
    const controller = new AbortController();
    dayRequest = controller;
    setDaily(true);
    setError('');
    try {
      const node = await today(controller.signal,date);
      if (!controller.signal.aborted) {
        tree.invalidate([node.parent_id ?? root]);
        void tree.load(node.parent_id ?? root, 'refresh');
        if (selected() === node.id) {
          await tree.load(node.id,'refresh');
          if (!controller.signal.aborted && tab() !== 'body') open(node.id);
        } else open(node.id);
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(describe(reason));
    } finally {
      if (dayRequest === controller) {
        dayRequest = undefined;
        setDaily(false);
      }
    }
  }

  onSettled(() => {
    function shortcut(event:KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
          event.getModifierState('AltGraph') || document.querySelector('dialog[open]')) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      if (target && !target.closest('[data-docs-workspace]') && target.closest('button,input,textarea,select,a,[contenteditable],[role=button]')) return;
      if ((target ?? document.activeElement)?.closest('[data-memo-pad],[data-daily-capture],[role="dialog"]')) return;
      const editing = !!target?.closest('input,textarea,select,[contenteditable],[aria-haspopup=listbox],[role=listbox]');
      const outline = !!target?.closest('[data-outline-root] [contenteditable]');
      if (outline && event.altKey && !event.ctrlKey && !event.metaKey && event.key.startsWith('Arrow')) return;
      if (editing && !outline && !event.ctrlKey && !event.metaKey) return;
      const mod = event.ctrlKey || event.metaKey;
      const key = event.key;
      const parent = current()?.parent_id;
      const togglePage = !event.shiftKey && !event.metaKey && !event.ctrlKey && event.altKey;
      const lower = key.toLowerCase();
      const focusedPanel = target?.closest('[data-docs-find]') ? find()?.panel ?? lines :
        target?.closest('aside') ? secondLines : lines;
      if (mod && !event.altKey && !event.shiftKey && (lower === 'f' || lower === 'r')) {
        event.preventDefault();
        if (!event.repeat) showFind(focusedPanel,lower === 'r');
        return;
      }
      if (!editing && mod && !event.altKey && (lower === 'z' || lower === 'y')) {
        const direction = lower === 'y' || event.shiftKey ? 'redo' : 'undo';
        const changes = replacements[direction]();
        if (changes) {
          event.preventDefault();
          if (!event.repeat) void replacements.apply(changes,direction);
        }
        return;
      }
      let action: (()=>void) | undefined;
      if (event.ctrlKey && !event.metaKey && event.shiftKey && !event.altKey && key.toLowerCase() === 'd')
        action = openDay;
      else if (event.ctrlKey && !event.metaKey && event.altKey && !event.shiftKey && key.toLowerCase() === 'i' && props.user?.id)
        action = () => setClip(true);
      else if (parent && ((togglePage && key === 'ArrowUp') || (mod && !event.altKey && !event.shiftKey && key === ',')))
        action = open.bind(null,parent);
      else if (togglePage && (key === 'ArrowLeft' || key === 'ArrowRight'))
        action = travel.bind(null,key === 'ArrowLeft' ? -1 : 1);
      else if (mod && !event.altKey && !event.shiftKey && key === '\\') {
        const id = target?.closest<HTMLElement>('[data-sidebar-node]')?.dataset.sidebarNode ||
          target?.closest<HTMLElement>('[data-outline-line]')?.dataset.outlineLine || focusedPanel.current() || selected();
        if (id) action = tree.expandSidebar.bind(null,id,!tree.sidebar().has(id));
      }
      else if (event.ctrlKey && event.altKey && !event.metaKey && !event.shiftKey &&
               !editing && (key === 'ArrowLeft' || key === 'ArrowRight') && current()?.day_date) {
        const date = new Date(current()!.day_date! + 'T00:00:00Z');
        if (Number.isFinite(date.getTime())) {
          date.setUTCDate(date.getUTCDate() + (key === 'ArrowRight' ? 1 : -1));
          action = openDay.bind(null,date.toISOString().slice(0,10));
        }
      }
      if (!action) return;
      event.preventDefault();
      if (!event.repeat) (target?.closest('aside') ? secondLines : lines).following(action);
    }
    window.addEventListener('keydown',shortcut,true);
    return () => window.removeEventListener('keydown',shortcut,true);
  });

  function refresh() {
    setError('');
    tablePropertiesCache.clear();
    void tree.load(selected(), 'refresh');
  }

  function saved(change: Change, id: string,nextField?:string) {
    setEditor(null);
    const active = selected();
    if(change.kind==='field' && nextField && active===id)setJump({node:id,field:nextField});
    const parents = new Set<string>();
    if (change.kind === 'create') {
      parents.add(change.data.parent_id ?? root);
    } else {
      parents.add(change.node.parent_id ?? root);
      if (change.kind === 'move') parents.add(change.data.new_parent_id);
      if (change.kind === 'add') parents.add(root);
      tree.invalidate([id]);
    }
    for (const parent of parents) {
      if (parent === root || parent === active || tree.status(parent)) void tree.load(parent, 'refresh');
    }
    if (change.kind === 'delete') {
      if (secondary() === id) changePanel('');
      if (active === id) open(change.node.parent_id ?? root);
      showFeedback('ページを削除しました。');
    } else if (change.kind === 'create') {
      if (!change.data.parent_id) open(id);
      showFeedback(change.data.parent_id ? '段落を追加しました。' : 'ページを作成しました。');
    } else {
      if (active === id || secondary() === id) void tree.load(id, 'refresh');
      showFeedback(change.kind === 'move' ? 'ページを移動しました。' : '変更を保存しました。');
    }
  }

  return <div class={s.frame} data-docs-workspace=""
    onDragOver={event => {
      if (event.dataTransfer?.types.includes('Files')) event.preventDefault();
    }}
    onDrop={event => {
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      if (!props.online || !props.user?.id || document.querySelector('dialog[open]')) return;
      const files = meetingFiles(event.dataTransfer.files);
      if (files.length !== 1) { showFeedback('議事録の取り込みは.mdまたは.txtの1ファイルずつです。',{alert:true}); return; }
      setMeeting(files[0]);
    }} data-split={secondary() ? 'yes' : undefined} data-menu={menu() ? 'visible' : 'hidden'}>
    <Navigation library={props.library} reveal={()=>setMenu(true)} catalog={() => setCatalog(true)} menu={showMenu} tree={tree} open={open} selected={selected()} current={current()} online={props.online}
      today={() => void openDay()} loading={daily()} create={() => setEditor(createPage(null))}
      back={() => setMenu(false)} />
    <PanelSplit class={s.treeHandle} storageKey="aoitalk:panel-width:docs-tree" label="Docsのページ一覧の幅"
      variable="--docs-tree-width" min={184} max={520} reserve={secondary() ? 640 : 420} />
    <div class={s.work}>
      <div class={s.top}>
        <button class={s.openNav} onClick={() => setMenu(true)} aria-label="ページ一覧を開く"><Glyph name="sidebar" /></button>
        <nav class={s.trail} aria-label="Docsの現在位置">
          <a href={hashFor('docs')} onClick={(event) => follow(event, root, open)}>Docs</a>
          <For each={ancestors()}>{(crumb) =>
            <><Glyph name="fold" /><a title={label(crumb)} href={hashFor('docs', crumb.id)}
              onClick={(event) => follow(event, crumb.id, open)}>{label(crumb)}</a></>
          }</For>
        </nav>
        <button class="icon" title="ページ内検索（Ctrl＋F）" aria-label="ページ内検索"
          onClick={() => showFind(lines,false)}><Glyph name="search"/></button>
        <Show when={props.user?.id && current() && allowed(current()!, 'child', ancestors())}>
          <button class="outline" disabled={!props.online} onClick={() => setClip(true)}>ここに取り込む</button>
        </Show>

      </div>
      <Show when={find()?.panel} keyed>{panel =>
        <Find tree={tree} rootId={panel.pageId()} lines={panel} hidden={panel===lines ? hiddenIds() : undefined}
          replace={!!find()?.replace} history={replacements} online={props.online} close={closeFind}/>}
      </Show>
      <Show when={replacements.error()}><p role="alert" class={s.message}>{replacements.error()}</p></Show>
      <Show when={error()}><p class={s.message} role="alert">{error()}</p></Show>
      <div class={s.reader} ref={reader}>
        <article class={(wideTable() || current()?.display_props?.supertag_app === 'model_benchmark' || /\[\d{14}-[a-f0-9]{8}\]$/.test(current()?.title ?? '')) ? `${s.paper} ${s.paperWide}` : s.paper}>
          <Show when={page()} fallback={<Show when={entering()} fallback={<More tree={tree} parent={selected()} />}>
            <p role="status" class={s.small}>読み込み中…</p>
          </Show>}>{(data) => <>
            <div class={s.title} ref={el=>{mainTitle=el;}}>
              <Show when={current() && allowed(current()!,'title',ancestors()) &&
                !explicitBlank(current()!) && !heading().includes('[[') && current()}
                fallback={<h2><Title value={heading()} open={open} /></h2>}>{node=>
                <PageHeading node={node()} path={ancestors()} tree={tree} lines={lines} online={props.online}
                  edit={setEditor} open={open} tag={tag=>{setRecordTag(tag);open(node().id,'records');}}/>}
              </Show>
              <Show when={current()}>{(node) =>
                <div class={s.actions}>
                  <button class="icon" aria-label="履歴" title="履歴" onClick={() => open(node().id, 'history')}>
                    <Glyph name="history"/>
                  </button>
                  <button class="icon" aria-label="分割表示" title="分割表示" onClick={() => openPanel(node().id)}>
                    <Glyph name="sidebar"/>
                  </button>
                  <Show when={allowed(node(), 'title', ancestors())}>
                    <button class="outline" aria-label="編集" title="ページ名と属性を編集" disabled={!props.online} onClick={() => lines.following(()=>setEditor({ type: 'edit', node: node() }))}>
                      <Glyph name="edit" />ページ設定
                    </button>
                  </Show>
                  <Show when={allowed(node(), 'move', ancestors())}>
                    <button class="icon" title="移動" aria-label="ページを移動" disabled={!props.online}
                      onClick={() => setEditor({ type: 'move', node: node() })}><Glyph name="move" /></button>
                  </Show>
                  <Show when={allowed(node(), 'delete', ancestors())}>
                    <button class="icon" title="削除" aria-label="ページを削除" disabled={!props.online}
                      onClick={() => setEditor({ type: 'delete', node: node() })}><Glyph name="trash" /></button>
                  </Show>
                </div>
              }</Show>
            </div>
            <Show when={current()} fallback={
              <div class={s.start}>
                <Show when={data().can_create_root === true}>
                  <button class="primary" disabled={!props.online} onClick={() => setEditor(createPage(null))}>
                    <Glyph name="add" />新しいページ
                  </button>
                </Show>
                <For each={data().nodes.filter((item) => !explicitBlank(item))}
                  fallback={<p class={s.empty}>表示できるページがありません。</p>}>{(node) =>
                    <a href={hashFor('docs', node.id)} onClick={(event) => follow(event, node.id, open)}>
                      <Glyph name="page" /><span>{label(node)}</span><time datetime={node.updated_at}>{formatTime(node.updated_at)}</time>
                    </a>
                }</For>
                <More tree={tree} parent={root} />
              </div>
            }>{(node) => <>
              <div class={s.meta}>
                <Show when={node().updated_at}><time datetime={node().updated_at}>{formatTime(node().updated_at)} 更新</time></Show>
                <Show when={!allowed(node(), 'title', ancestors())}>
                  <span>{node().permission === 'read' || !node().permission || node().read_only ? '閲覧のみ' : allowed(node(),'query',ancestors()) ? '検索ページ' : '管理ページ'}</span>
                </Show>
                <Show when={allowed(node(),'title',ancestors()) && !node().system_key && !explicitBlank(node())}>
                  <button disabled={!props.online} onClick={() => setEditor({type:'aliases',node:node()})}>
                    エイリアス{node().aliases?.length ? ' ' + node().aliases!.length : ''}
                  </button>
                </Show>
                <button onClick={() => open(node().id, 'records')}>レコード定義</button>
                <Show when={node().project_id}>{(project) =>
                  <button onClick={() => props.navigate('projects', project())}><Glyph name="projects" />プロジェクトを開く</button>
                }</Show>
              </div>
              <Show when={node().id} keyed>{(_id) =>
                <Switch fallback={<>
                  <Show when={props.user?.role === 'admin' && props.capabilities?.profile === 'personal' &&
                    (node().display_props?.supertag_app === 'model_benchmark' || /\[\d{14}-[a-f0-9]{8}\]$/.test(node().title)) && Benchmark} keyed>
                    {Panel => <Panel screen={props} view={props.route.sub ?? 'result'} nodeId={node().id} />}
                  </Show>
                  <SupertagAppPanel node={node()} page={data()} rootTags={roots()?.supertags} cache={tablePropertiesCache} online={props.online} open={open}
                    onWide={setWideTable}
                    onHidden={(ids) => setHiddenIds((current) => {
                      const next = new Set(ids);
                      return current.size === next.size && [...next].every((id) => current.has(id)) ? current : next;
                    })} />
                  {/* 属性はページ詳細として本文の前に置く。添付は各ノード行の下にインライン表示する */}
                  <Attributes embedded node={node()} jump={jump()?.node===node().id?jump()?.field??'':''} handled={()=>setJump()}
                    screen={props} ancestors={ancestors()} edit={setEditor} open={open} />
                  <div class={s.body} data-outline-root="">
                    <Outline cleaned={cleaned} lines={lines} page={data()} tree={tree} edit={setEditor} open={open} projects={projects}
                      online={props.online} hiddenIds={hiddenIds()} />
                  </div>
                  <Show when={node().description}>{description =>
                    <section class={s.description}><h3>説明</h3><p>{description()}</p></section>
                  }</Show>
                </>}>
                  <Match when={tab() === 'records'}>
                    <button class="outline" onClick={() => open(node().id)}>本文に戻る</button>
                    <Records tree={tree} lines={lines} online={props.online} open={open} parent={node()}
                      selected={recordTag()} choose={setRecordTag}/>
                  </Match>
                  <Match when={tab() === 'history'}>
                    <button class="outline" onClick={() => open(node().id)}>本文に戻る</button>
                    <Past node={node()} screen={props} ancestors={ancestors()} edit={setEditor} open={open} />
                  </Match>
                </Switch>
              }</Show>
            </>}</Show>
          </>}</Show>
        </article>
      </div>
    </div>
    <Show when={secondary()} keyed>{id =>
      <aside class={s.companion} aria-label="右パネル" ref={element => { companion = element; }}>
        <header class={s.dialogHeader}>
          <button class="outline" onClick={() => open(id)}>ページとして開く</button>
          <button class="icon" aria-label="分割表示を閉じる" title="分割表示を閉じる" onClick={() => openPanel('')}><Glyph name="close"/></button>
        </header>
        <Show when={secondaryPage()} fallback={<More parent={id} tree={tree}/>}>{branch =>
          <Show when={branch().parent}>{node =>
            <div class={s.body} data-outline-root="" ref={el=>{sideTitle=el;}}>
              <h2>{label(node())}</h2>
              <Outline cleaned={cleaned} page={branch()} tree={tree} edit={setEditor} open={openPanel} projects={projects}
                online={props.online} lines={secondLines}/>
            </div>}
          </Show>}
        </Show>
      </aside>}
    </Show>
    <Show when={sidebarMenu()} keyed>{position =>
      <Show when={tree.status(position.parent)?.page}>{branch =>
        <RowMenu position={position} page={branch()} tree={tree} lines={lines} edit={setEditor} sidebar
          online={props.online} close={() => setSidebarMenu(undefined)} cleaned={cleaned}/>}
      </Show>}
    </Show>
    <Show when={meeting()} keyed>{source =>
      <MeetingImport screen={props} initial={source} close={() => setMeeting(undefined)} done={(id,duplicate) => {
        setMeeting(undefined);
        void tree.load(root,'refresh');
        if (selected() === id) refresh();
        else open(id);
        showFeedback(duplicate ? '同じ議事録は既にDocsに保存されています。' : '議事録を取り込みました。');
      }}/>}
    </Show>
    <Show when={catalog()}>
      <Loading fallback={<span role="status">読み込み中…</span>}>
        <Catalog screen={props} project={current()?.project_id || null} close={() => setCatalog(false)}
          open={id => { open(id); if (props.route.id === id) setCatalog(false); }}/>
      </Loading>
    </Show>
    <Show when={clip() && props.user?.id} keyed>{(actor) =>
      <ClipPanel actor={actor} screen={props} target={current() && allowed(current()!, 'child', ancestors()) ? current() : null}
        close={() => setClip(false)} open={(id) => { if (id === selected()) refresh(); else open(id); }} />
    }</Show>
    <Show when={editor()} keyed>{(active) =>
      <EditorDialog editor={active} tags={roots()?.supertags ?? []} screen={props} saved={saved} close={() => setEditor(null)} />
    }</Show>
  </div>;
}
