import { ComboBox } from '../../shell/ComboBox';
import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { hashFor } from '../../shell/routes';
import { loadPage, type Page } from '../../workspace';
import type { Library } from './Library';
import { root, search } from './api';
import { explicitBlank, label, type Doc, type Match, type Tag } from './model';
import { createRequest, type Tree } from './resources';
import s from './docs.module.css';

const glyphs = {
  fold: 'M9 6l6 6-6 6',
  open: 'M6 9l6 6 6-6',
  page: 'M6 3h8l5 5v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm7 0v6h6M9 13h6M9 17h5',
  home: 'M3 11l9-8 9 8M5 10v10h5v-7h4v7h5V10',
  edit: 'M4 20l1-5L16 4a2.8 2.8 0 0 1 4 4L9 19Zm10-14 4 4',
  add: 'M12 5v14M5 12h14',
  sidebar: 'M3 5h18v14H3zM9 5v14',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6',
  reload: 'M20 10a8 8 0 1 0-1 7m1-14v7h-7',
  close: 'M6 6l12 12M6 18 18 6',
  calendar: 'M4 5h16v16H4zM4 10h16M8 3v4m8-4v4M9 15h6',
  projects: 'M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10H3ZM3 11h18',
  archive: 'M3 4h18v5H3zM5 9v11h14V9M10 13h4',
  trash: 'M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6',
  move: 'M8 6H4v14h12v-4M11 10h10l-5-5m0 10 5-5',
  copy: 'M9 8h11v13H9zM5 16H3V3h12v2',
  history: 'M3 12a9 9 0 1 1 3 6.7M3 12H1m2 0 2-3M12 7v5l3 3',
};

export function Glyph(props: { name: keyof typeof glyphs }) {
  return <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24"
    fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
    <path d={glyphs[props.name]} />
  </svg>;
}

export type OpenPage = (id: string) => void;

export function follow(event: MouseEvent, id: string, open: OpenPage) {
  if (event.defaultPrevented || event.button !== 0 || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
  event.preventDefault();
  open(id);
}

export function More(props: { tree: Tree; parent: string }) {
  const state = createMemo(() => props.tree.status(props.parent));
  return <>
    <Show when={state()?.loading}><p role="status" class={s.small}>読み込み中…</p></Show>
    <Show when={state()?.error}>
      <div class={s.retry}>
        <p role="alert">{state()?.error}</p>
        <button class="outline" onClick={() => void props.tree.load(props.parent, 'refresh')}>再試行</button>
      </div>
    </Show>
    <Show when={state()?.page?.next_cursor && !state()?.loading}>
      <button class={s.more} onClick={() => void props.tree.load(props.parent, 'more')}>続きを表示</button>
    </Show>
  </>;
}

type SidebarMenu = (event:MouseEvent, node:Doc, parent:string) => void;

interface TreeProps {
  menu: SidebarMenu;
  tree: Tree;
  selected: string;
  open: OpenPage;
  parent: string;
  trail: string[];
}

function TreeList(props: TreeProps) {
  const page = createMemo(() => props.tree.status(props.parent)?.page);
  const hasChildrenSet = createMemo(() => new Set(page()?.has_children_ids ?? []));
  const visible = createMemo(() => page()?.nodes.filter((node) => !explicitBlank(node) && !props.trail.includes(node.id)).toSorted((left,right) =>
    Number(right.display_props?.pinned_sidebar === true) - Number(left.display_props?.pinned_sidebar === true)));
  function expand(id:string, value:boolean) {
    props.tree.expandSidebar(id,value);
  }
  return <>
    <ul class={s.tree}>
      <For each={visible()}>{(node) => {
        const name = () => label(node, page()?.parent);
        const children = () => hasChildrenSet().has(node.id);
        const isOpen = () => props.tree.sidebar().has(node.id);
        function onKey(event: KeyboardEvent) {
          if (event.key === 'ArrowRight' && children() && !isOpen()) {
            event.preventDefault();
            expand(node.id, true);
          }
          if (event.key === 'ArrowLeft' && isOpen()) {
            event.preventDefault();
            expand(node.id, false);
          }
        }
        return <li>
          <div class={s.treeRow} data-selected={props.selected === node.id ? 'yes' : 'no'}>
            <Show when={children()} fallback={<span class={s.spacer} />}>
              <button aria-expanded={isOpen() ? 'true' : 'false'} aria-label={name() + (isOpen() ? 'を折りたたむ' : 'を展開')}
                onPointerEnter={() => props.tree.schedulePrefetch(node.id)}
                onPointerLeave={() => props.tree.cancelPrefetch(node.id)}
                onFocus={() => props.tree.schedulePrefetch(node.id)}
                onBlur={() => props.tree.cancelPrefetch(node.id)}
                onClick={() => expand(node.id, !isOpen())}>
                <Glyph name={isOpen() ? 'open' : 'fold'} />
              </button>
            </Show>
            <a href={hashFor('docs', node.id)} onContextMenu={event => props.menu(event,node,props.parent)}
              data-sidebar-node={node.id} aria-current={props.selected === node.id ? 'page' : undefined}
              onClick={(event) => follow(event, node.id, props.open)} onKeyDown={onKey} title={name()}>
              <Glyph name={node.system_key === 'home' ? 'home' : node.node_type === 'search' ? 'search'
                : node.system_key === 'project_information_root' ? 'projects' : 'page'} />
              <span>{name()}</span>
              <Show when={node.display_props?.pinned_sidebar === true}><small>固定</small></Show>
            </a>
          </div>
          <Show when={isOpen() && children()}>
            <TreeList menu={props.menu} tree={props.tree} parent={node.id} selected={props.selected} open={props.open}
              trail={[...props.trail, node.id]} />
          </Show>
        </li>;
      }}</For>
    </ul>
    <More tree={props.tree} parent={props.parent} />
    <Show when={page() && !visible()?.length && !page()?.next_cursor}>
      <p class={s.small}>{props.parent ? '子ページはありません。' : 'まだページがありません。'}</p>
    </Show>
  </>;
}

export function Finder(props: {
  library?: Library;
  reveal?: () => void;
  choose: OpenPage;
  inputLabel: string;
  project: string | null;
  tags?: Tag[];
  fixedScope?: boolean;
  suggest?: boolean;
  selected?: string;
  reset?: () => void;
  fallback?: import('@solidjs/web').JSX.Element;
}) {
  const [localQuery, setQuery] = createSignal('');
  const query = () => props.library?.input() ?? localQuery();
  const memories = createRequest<Page>();
  const [tag, setTag] = createSignal('');
  const [local, setLocal] = createSignal(false);
  const result = createRequest<Match[]>();
  const [active,setActive] = createSignal(0);
  let list: HTMLUListElement | undefined;
  function searchKeys(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    if (!props.fixedScope) {
      if (event.key === 'Escape') { event.preventDefault(); clear(); }
      return;
    }
    const rows = result.state().value;
    if (!rows?.length || submitted()?.q !== query().trim() || result.state().loading) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      const index = (active() + rows.length + (event.key === 'ArrowDown' ? 1 : -1)) % rows.length;
      setActive(index);
      list?.querySelectorAll('button')[index]?.scrollIntoView?.({block:'nearest'});
    } else if (event.key === 'Enter') {
      const item = rows[active()];
      if (item && !event.repeat) props.choose(item.id);
    } else return;
    event.preventDefault();
    event.stopPropagation();
  }
  const [submitted, setSubmitted] = createSignal<{ q: string; tag: string; project: string | null; limit: number } | null>(null);
  function find(args: NonNullable<ReturnType<typeof submitted>>) {
    setActive(0);
    setSubmitted(args);
    if (props.library?.screen.user && args.q && !args.tag && !args.project)
      void memories.run(signal=>loadPage('memories',args.q,5,signal));
    else memories.clear();
    void result.run((signal) => search(args.q, args.tag, args.project, args.limit, signal));
  }
  createEffect(()=>props.suggest ? {q:query().trim(),project:props.project} : null,term=>{
    if(!term)return;
    props.reset?.();
    result.clear();
    const timeout=window.setTimeout(()=>find({...term,tag:'',limit:12}),term.q?160:0);
    return ()=>clearTimeout(timeout);
  });
  function clear() {
    setQuery('');
    memories.clear();
    setTag('');
    result.clear();
    setSubmitted(null);
    props.reset?.();
  }
  function input(value: string) {
    setQuery(value);
    // Emptying the box ends the text search at once; a chosen tag keeps
    // applying on its own (as on mobile), otherwise back to the tree.
    if (props.suggest || value.trim() || !submitted()?.q) return;
    if (tag()) { props.reset?.(); find({ q: '', tag: tag(), project: (props.fixedScope || local()) ? props.project : null, limit: 40 }); }
    else { result.clear(); setSubmitted(null); props.reset?.(); }
  }
  function submit(selectedTag = tag(), inProject = local()) {
    if (!query().trim() && !selectedTag) { clear(); return; }
    props.reset?.();
    find({ q: query().trim(), tag: selectedTag, project: (props.fixedScope || inProject) ? props.project : null, limit: 40 });
  }
  createEffect(()=>props.library?.request(), (request, previous)=>{
    if (!request || (!previous && !request.text)) return;
    untrack(()=>{ if (request.text && (previous || !props.library?.screen.route.id)) props.reveal?.(); submit(); });
  });
  return <>
    <form class={s.search} role={props.library ? undefined : "search"} aria-label={props.library ? "検索の絞り込み" : props.inputLabel} onSubmit={(event) => {
      event.preventDefault();
      submit();
    }}>
      <Show when={!props.library}><div class={s.searchLine}>
        <input type="search" name="q" autocomplete="off" aria-label={props.inputLabel} placeholder={props.inputLabel + '…'}
          value={query()} onInput={(event) => input(event.currentTarget.value)}
          onKeyDown={searchKeys}
          aria-controls={props.fixedScope && result.state().value ? 'docs-destinations' : undefined}
          aria-activedescendant={props.fixedScope && result.state().value?.[active()] ? 'docs-destination-' + active() : undefined} />
        <button type="submit" aria-label="検索" title="検索"><Glyph name="search" /></button>
      </div></Show>
      <Show when={props.tags?.length}>
        <ComboBox name="tag" label="検索するタグ" value={tag()}
          options={[{value:'',label:'すべてのタグ'}, ...(props.tags ?? []).map(item => ({value:item.name,label:item.name}))]}
          change={value => {setTag(value);submit(value);}}/>
      </Show>
      <Show when={props.project && !props.fixedScope}>
        <label class={s.check}><input type="checkbox" checked={local()} onChange={(event) => {
          setLocal(event.currentTarget.checked);
          if (submitted()) submit(tag(),event.currentTarget.checked);
        }} />このプロジェクト内</label>
      </Show>
    </form>
    <Show when={submitted()} fallback={props.fallback}>{(args) => <>
      <Show when={memories.state().loading}><p role="status" class={s.small}>記憶を検索中…</p></Show>
      <Show when={memories.state().error}><p class={s.small} role="alert">記憶を検索できませんでした。</p>
        <button class="outline" onClick={()=>find(args())}>再検索</button>
      </Show>
      <Show when={memories.state().value?.items.length}>
        <div class={s.searchStatus}>記憶</div>
        <ul class={s.hits}><For each={memories.state().value?.items}>{item=>
          <li><button onClick={()=>props.library?.screen.navigate('memories',item.id)}>
            <strong>{item.title || '無題'}</strong><small>{item.body.slice(0,70)}</small>
          </button></li>}
        </For></ul>
      </Show>
      <div class={s.searchStatus}>
        <span>{args().project ? 'プロジェクト内' : '検索結果'} {result.state().value?.length}</span>
      </div>
      <Show when={result.state().loading}><p role="status" class={s.small}>検索中…</p></Show>
      <Show when={result.state().error}>
        <div class={s.retry}><p role="alert">{result.state().error}</p>
          <button class="outline" onClick={() => find(args())}>再検索</button></div>
      </Show>
      <Show when={result.state().value}>{(items) => <>
        <ul class={s.hits} ref={el => { list = el; }} id={props.fixedScope ? 'docs-destinations' : undefined}>
          <For each={items()} fallback={<li class={s.small}>該当するページがありません。</li>}>{(item,i) =>
            <li><button aria-pressed={item.id === props.selected ? 'true' : 'false'}
              id={props.fixedScope ? 'docs-destination-' + i() : undefined}
              data-active={props.fixedScope && active() === i() ? 'true' : undefined}
              onClick={() => { setActive(i()); props.choose(item.id); }}>
              <strong>{item.title}</strong>
              <Show when={item.parent_title}><small>{item.parent_title}</small></Show>
              <Show when={item.tags?.length}><small>{item.tags?.join(' ・ ')}</small></Show>
            </button></li>
          }</For>
        </ul>
        <Show when={items().length === args().limit}>
          <Show when={args().limit < 100} fallback={<p class={s.small}>上位100件</p>}>
            <button class={s.more} onClick={() => find({ ...args(), limit: Math.min(100,args().limit + 40) })}>さらに検索</button>
          </Show>
        </Show>
      </>}</Show>
    </>}</Show>
  </>;
}

export function Navigation(props: {
  library: Library;
  reveal: () => void;
  catalog:()=>void;
  menu: SidebarMenu;
  tree: Tree;
  selected: string;
  current: Doc | null;
  open: OpenPage;
  create: () => void;
  today: () => void;
  loading: boolean;
  online: boolean;
  back: () => void;
}) {
  const roots = createMemo(() => props.tree.status(root)?.page);
  return <nav class={s.navigation} aria-label="Docsのページ">
    <header class={s.navTitle}>
      <h1>Docs</h1>
      <button disabled={!props.online} title="Supertag アプリ" onClick={()=>props.catalog()}>アプリ</button>
      <button class="icon" title="今日のノートを開く" aria-label="今日のノートを開く"
        disabled={!props.online || props.loading} onClick={() => props.today()}><Glyph name="calendar" /></button>
      <Show when={roots()?.can_create_root === true}>
        <button title="新規ページ" aria-label="新規ページ" class="icon" disabled={!props.online} onClick={() => props.create()}><Glyph name="add" /></button>
      </Show>
      <button class={s.closeNav} aria-label="一覧を閉じる" onClick={() => props.back()}><Glyph name="close" /></button>
    </header>
    <div class={s.navigationBody}>
      <Finder library={props.library} reveal={props.reveal} choose={props.open} inputLabel="Docsを検索" project={props.current?.project_id ?? props.library.screen.projectId ?? null}
        tags={roots()?.supertags ?? []} selected={props.selected}
        fallback={<TreeList menu={props.menu} tree={props.tree} parent={root} open={props.open} trail={[]} selected={props.selected} />} />
    </div>
  </nav>;
}
