import { createDragReorder } from '../operations/DragReorder';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, externalFiles, json, message, remoteAllowed, type ScreenProps } from '../../platform';
import { Feedback, Glyph, Modal, operations } from './Controls';
import { address, checkedApi, scopedPath, sourceRoot, locationFromRoute, parent,
  type Access, type Entry, type Project, type Root, type Source } from './locations';
import type { SidebarState } from './Explorer';
import { createTypeahead } from './typeahead';
import css from './files.module.css';
import tree from './BookmarkTree.module.css';

export function LocationsMenu(props: { nav: ScreenProps; close: () => void }) {
  const [projects, setProjects] = createSignal<Project[]>([]);
  const [roots, setRoots] = createSignal<Root[]>([]);
  const [profiles, setProfiles] = createSignal<{ name: string; id: string; enabled: boolean }[]>();
  const [remote, setRemote] = createSignal<{ id: string; projects: Project[] }>();
  const [filter, setFilter] = createSignal('');
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(true);
  const connections = operations();
  const matching = <T extends { name: string }>(entries: T[]) =>
    entries.filter(item => item.name.toLocaleLowerCase().includes(filter().trim().toLocaleLowerCase()));
  const open = (source?: Source) => {
    props.close();
    if(source?.kind==='workspace')props.nav.followProject?.(source.id);
    props.nav.navigate('files', source?.kind === 'host' ? '__drives__' : source && sourceRoot(source), source?.kind);
  };
  let generation: AbortController | undefined;
  function load() {
    generation?.abort();
    const controller = new AbortController();
    generation = controller;
    const { signal } = controller;
    setBusy(true);
    setError('');
    const failed = (reason: unknown) => { if (!signal.aborted) setError(message(reason)); };
    void Promise.all([
      api<{ projects: Project[] }>('/api/projects', { signal }).then(result => setProjects(result.projects)).catch(failed),
      api<{ roots: Root[] }>('/api/storage/roots', { signal }).then(result => setRoots(result.roots)).catch(failed),
    ]).finally(() => { if (!signal.aborted) setBusy(false); });
  }
  onSettled(() => {
    load();
    return () => generation?.abort();
  });
  return <Modal dropdown title="保存先" close={props.close}>
    <input type="search" aria-label="保存先で絞り込み" placeholder="保存先で絞り込み…" value={filter()}
      onInput={e => setFilter(e.currentTarget.value)}/>
    <div class={css.choices}>
      <button onClick={() => open()}><Glyph name="folder"/>マイファイル</button>
      <Show when={props.nav.user?.role === 'admin'}>
        <button onClick={() => open({ kind: 'root', id: 'workspace' })}><Glyph name="folder"/>ワークスペース</button>
        <button onClick={() => open({ kind: 'host', id: 'computer' })}><Glyph name="storage"/>サーバーのドライブ</button>
      </Show>
      <Show when={busy()}><p role="status">保存先を読み込み中…</p></Show>
      <Show when={error()}><p role="alert">{error()} <button onClick={load}>再試行</button></p></Show>
      <Show when={roots().length}>
        <h3>ストレージ</h3>
        <For each={matching(roots())}>{root =>
          <button disabled={!root.enabled} onClick={() => open({ kind: 'storage', id: root.id })}>
            <Glyph name="storage"/>{root.name}
            <small>{!root.enabled ? '無効' : root.read_only || !root.can_write ? '読み取り専用' : ''}</small>
          </button>}
        </For>
      </Show>
      <Show when={projects().length}>
        <h3>プロジェクト</h3>
        <For each={matching(projects())}>{project =>
          <button onClick={() => open({ kind: 'workspace', id: project.id })}><Glyph name="folder"/>{project.name}</button>}
        </For>
      </Show>
      <Show when={remoteAllowed(props.nav) && externalFiles}>{support => <>
        <h3>リモート</h3>
        <button disabled={connections.busy()} onClick={() => void connections.createOperation(async signal => {
          const result = await api<{ profiles: { name: string; id: string; enabled: boolean }[] }>(support().base, { signal });
          setProfiles(result.profiles);
          setRemote(undefined);
          return result.profiles.length ? undefined : '接続先は登録されていません。';
        })}><Glyph name="storage"/>接続先を取得</button>
        <Feedback state={connections}/>
        <For each={profiles() ?? []}>{profile => <>
          <button disabled={!profile.enabled || connections.busy()} onClick={() => void connections.createOperation(async signal => {
            const result = await api<{ data: Project[] | { projects: Project[] } }>(
              `${support().base}/${encodeURIComponent(profile.id)}/projects`, { signal });
            const items = Array.isArray(result.data) ? result.data : result.data.projects;
            setRemote({ id: profile.id, projects: items });
            return items.length ? undefined : '参照できるプロジェクトがありません。';
          })}><Glyph name="next"/>{profile.name}</button>
          <Show when={remote()?.id === profile.id}>
            <For each={matching(remote()?.projects ?? [])}>{project =>
              <button onClick={() => open({ kind: 'remote', id: project.id, profile: profile.id })}>
                <Glyph name="folder"/>{project.name}<small>読み取り専用</small>
              </button>}
            </For>
          </Show>
        </>}</For>
      </>}</Show>
    </div>
  </Modal>;
}

export type Bookmark = { sort_order?:number; parent_id?: string | null; id: string; name: string; path: string; kind?: 'bookmark' | 'folder' };

export const isFolder = (item: Bookmark) => item.kind === 'folder' || item.path.startsWith('aoitalk-bookmark-folder:');

export function bookmarkTree(items: Bookmark[]): Map<string,Bookmark[]> {
  const folders = new Set(items.filter(isFolder).map(item => item.id));
  const groups = new Map<string,Bookmark[]>();
  for (const item of items) {
    const key = item.parent_id && folders.has(item.parent_id) ? item.parent_id : '';
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key,[item]);
  }
  for (const group of groups.values()) group.sort((a,b) =>
    (a.sort_order ?? Number.MAX_SAFE_INTEGER) - (b.sort_order ?? Number.MAX_SAFE_INTEGER));
  return groups;
}

function members(items: Bookmark[], root: Bookmark) {
  const children = new Map<string, Bookmark[]>();
  for (const item of items) if (item.parent_id) {
    const list = children.get(item.parent_id) ?? [];
    list.push(item);
    children.set(item.parent_id, list);
  }
  const rows = [root];
  const seen = new Set([root.id]);
  for (const row of rows) for (const child of children.get(row.id) ?? []) {
    if (!seen.has(child.id)) { rows.push(child); seen.add(child.id); }
  }
  return rows;
}

export function bookmarkUrl(source: Source, access: Access, launchers = false) {
  const base = source.kind === 'workspace' && access.space ? '/api/spaces/' + encodeURIComponent(access.space) : '/api';
  return base + (launchers ? '/explorer/launchers' : '/explorer/bookmarks');
}

export function navigateBookmark(props:{
  nav:ScreenProps; source:Source; detached:boolean;
  visit:(path:string,file?:Entry)=>void; focusCanvas:()=>void;
}, item:Bookmark,directory:boolean,name:string) {
  const path=item.path.replaceAll('\\','/');
  const root=sourceRoot(props.source);
  if(!props.detached && (path===root || path.startsWith(root+'/'))){
    const relative=scopedPath(props.source,path);
    if(directory)props.visit(relative);
    else props.visit(parent(relative),{name,path:relative,directory:false,shortcut:false});
    props.focusCanvas();
    return;
  }
  if(directory && props.nav.user?.role==='admin' && path.startsWith('_apps/')) {
    const location=locationFromRoute({section:'files',id:path,sub:'root'},props.nav.user);
    const changed:unknown=props.nav.navigate('files',location.path,'root');
    return changed!==false;
  }
  const parsed=locationFromRoute({section:'files',id:path},props.nav.user);
  const dest=sourceRoot(parsed.source);
  if(!path.startsWith(dest+'/') && path!==dest)
    throw new ApiError(400,'登録先のパスを確認してください。');
  const changed:unknown=props.nav.navigate('files',path,directory?parsed.source.kind:'open');
  if(changed===false)return false;
  if(parsed.source.kind==='workspace')props.nav.followProject?.(parsed.source.id);
}

export type BookmarkPanel = {
  url: string;
  rows: Bookmark[];
  replace: (next: Bookmark[]) => void;
};

export function Bookmarks(props: {
  bindPanel?: (read: () => BookmarkPanel | undefined) => () => void;
  nav:ScreenProps; detached:boolean; sidebar:SidebarState;
  launchers: boolean; revision: number; focusOnMount:()=>boolean;
  change: (tab:'bookmarks'|'launchers') => void;
  takeDragged: () => Entry[];
  focusCanvas: () => void;
  source?: Source | undefined; access?: Access | undefined; path: string; close: () => void;
  visit: (path: string, file?: Entry) => void; online: boolean;
}) {
  const [items, setItems] = createSignal<Bookmark[]>([]);
  const [chosen,setChosen] = createSignal('');
  const [loading, setLoading] = createSignal(true);
  const [loadedUrl, setLoadedUrl] = createSignal('');
  const task = operations();
  const url = createMemo(() => props.source && props.access ? bookmarkUrl(props.source, props.access, props.launchers) : '');
  const [folderId, setFolderId] = createSignal<string>();
  const [menu, setMenu] = createSignal<Bookmark>();
  const [pending, setPending] = createSignal<Bookmark>();
  const [renaming, setRenaming] = createSignal<Bookmark>();
  const [newName, setNewName] = createSignal('');
  let list!: HTMLDivElement;
  let folderInput!: HTMLInputElement;
  let renameInput!: HTMLInputElement;
  let dragBookmark: Bookmark | undefined;
  const [folderName, setFolderName] = createSignal('');
  const folder = createMemo(() => items().find(row => row.id === folderId()));
  const visible = (item: Bookmark) => {
    const currentSource = props.source;
    const currentAccess = props.access;
    if (!currentSource || !currentAccess) return false;
    const root = sourceRoot(currentSource);
    // The Space endpoint already checks each destination for this actor.
    return isFolder(item) || (currentSource.kind==='workspace' && !!currentAccess.space) ||
      item.path === root || item.path.startsWith(root + '/');
  };
  const [collapsed, setCollapsed] = createSignal(new Set<string>());
  const [creating,setCreating] = createSignal(false);
  const groups = createMemo(() => bookmarkTree(items().filter(visible)));
  const layout = createMemo(() => {
    const result: Bookmark[] = [];
    const depths = new Map<string,number>();
    const stack = (groups().get('') ?? []).map(item => ({item, depth:0})).reverse();
    while (stack.length) {
      const {item, depth} = stack.pop()!;
      if (depths.has(item.id)) continue;
      result.push(item);
      depths.set(item.id,depth);
      if (!isFolder(item) || collapsed().has(item.id)) continue;
      const children = groups().get(item.id) ?? [];
      for (let i = children.length - 1; i >= 0; i--) stack.push({item:children[i]!,depth:depth+1});
    }
    return {result,depths};
  });
  const rows = () => layout().result;
  const siblings = createMemo(() => {
    const item = rows().find(row=>row.id===chosen());
    return item ? groups().get(item.parent_id || '') ?? groups().get('') ?? [] : [];
  });
  const selectedIndex = createMemo(()=>siblings().findIndex(row=>row.id===chosen()));
  function expand(item:Bookmark,open:boolean) {
    setCollapsed(previous => {
      const next = new Set(previous);
      if (open) next.delete(item.id); else next.add(item.id);
      return next;
    });
  }
  function newFolder(parentId?:string) {
    setRenaming(undefined);
    setFolderId(parentId);
    setCreating(true);
    onSettled(() => folderInput?.focus());
  }
  function cancelFolder() {
    setCreating(false);
    setFolderName('');
    list.focus();
  }
  const read = async (signal: AbortSignal, requested = untrack(url), launchers = untrack(() => props.launchers)) => {
    if (!requested) return [];
    const data = await checkedApi<{ bookmarks: Bookmark[]; launchers: Bookmark[] }>(requested, { signal });
    const result = launchers ? data.launchers : data.bookmarks;
    if (!Array.isArray(result)) throw new ApiError(502,'登録一覧を取得できません。');
    return result;
  };
  const reload = async (signal: AbortSignal, requested = untrack(url), launchers = untrack(() => props.launchers)) => {
    if (!requested) return;
    const data = await read(signal, requested, launchers);
    if (signal.aborted || requested !== untrack(url)) return;
    setLoadedUrl(requested);
    setItems(data);
    setLoading(false);
    props.sidebar.cache?.set(requested, data);
    if (!untrack(chosen) && data.length) setChosen(bookmarkTree(data.filter(visible)).get('')?.[0]?.id ?? '');
    if (!untrack(creating) && !data.some(row => row.id === untrack(folderId))) setFolderId(undefined);
  };
  const signature = (list: Bookmark[]) => JSON.stringify(list.map(row =>
    [row.id, row.parent_id, row.name, row.kind, row.path]).sort());
  function confirmRemoval(item: Bookmark) {
    setMenu(undefined);
    if (!members(items(), item).every(visible)) {
      task.setError('別の保存先の項目を含むため、この画面からは削除できません。');
      return;
    }
    setPending(item);
  }
  function invalidateCache(status: number, currentUrl: string) {
    if (status === 401) {
      props.sidebar.cache?.clear();
      return;
    }
    if (status === 403) {
      const base = currentUrl.replace(/\/(?:bookmarks|launchers)$/, '');
      props.sidebar.cache?.delete(`${base}/bookmarks`);
      props.sidebar.cache?.delete(`${base}/launchers`);
    }
  }
  function remove(item: Bookmark) {
    const targetUrl = untrack(url);
    const isLaunchers = untrack(() => props.launchers);
    if (!targetUrl) return;
    void task.createOperation(async signal => {
      const before = signature(members(items(), item));
      const latest = await read(signal, targetUrl, isLaunchers);
      if (signal.aborted || untrack(url) !== targetUrl) return;
      const found = latest.find(row => row.id === item.id);
      setPending(undefined);
      if (!found || signature(members(latest, found)) !== before) {
        setItems(latest);
        props.sidebar.cache?.set(targetUrl, latest);
        throw new ApiError(409, '確認中に登録内容が変わりました。');
      }
      await checkedApi(targetUrl + '/' + encodeURIComponent(item.id), { method: 'DELETE', signal });
      await reload(signal, targetUrl, isLaunchers);
    });
  }
  const buttons = () => Array.from(list.querySelectorAll<HTMLButtonElement>('[data-bookmark]'));
  function focus(index:number) {
    const available = buttons();
    available[Math.min(available.length-1,Math.max(0,index))]?.focus();
  }
  const search = createTypeahead(rows,() => rows()[buttons().findIndex(b => b === document.activeElement)],
    focus, () => list.contains(document.activeElement) && !menu() && !pending());
  function execute(item:Bookmark) {
    search.reset();
    if (isFolder(item)) {
      setChosen(item.id);
      expand(item, collapsed().has(item.id));
      return;
    }
    const currentSource = props.source;
    if (!currentSource) return;
    void task.createOperation(async signal => {
      const info = await checkedApi<{is_directory:boolean; name:string}>(
        '/api/explorer/info?path=' + encodeURIComponent(item.path),{signal});
      if (signal.aborted) return;
      navigateBookmark({ ...props, source: currentSource },item,info.is_directory,info.name);
    });
  }
  function reorder(delta:number, focused?:Bookmark) {
    const peers=focused ? groups().get(focused.parent_id || '') ?? groups().get('') ?? [] : siblings();
    const current=focused ? peers.indexOf(focused) : selectedIndex(), target=current+delta;
    const item=peers[current], adjacent=peers[target];
    if (!item || !adjacent || !props.online || task.busy()) return;
    const direction = Math.sign(delta);
    const neighbor=peers[target+direction];
    const order=adjacent.sort_order??target;
    const next=neighbor ? (order+(neighbor.sort_order??target+direction))/2 : order+direction;
    if (next===order || next===neighbor?.sort_order || !Number.isFinite(next)) {
      task.setError('並び順が重なっています。');
      return;
    }
    const targetUrl = untrack(url);
    const isLaunchers = untrack(() => props.launchers);
    if (!targetUrl) return;
    void task.createOperation(async signal=>{
      await checkedApi(targetUrl+'/'+encodeURIComponent(item.id),{...json('PATCH',{sort_order:next}),signal});
      await reload(signal, targetUrl, isLaunchers);
    }).then(() => {
      // The rows are disabled during the refresh. Wait for the DOM update,
      // and don't steal focus from a control chosen while the PATCH was in flight.
      onSettled(() => {
        if (!list.isConnected || untrack(url) !== targetUrl || (document.activeElement !== document.body && !list.contains(document.activeElement))) return;
        const index = rows().findIndex(row => row.id === item.id);
        if (index >= 0) focus(index);
      });
    });
  }
  const reorderRows = createDragReorder({
    count: () => rows().length, disabled: () => task.busy() || !props.online,
    nativeMouse: () => !props.launchers,
    allowStart: (target,row) => row.contains(target),
    canMove: (from,to) => !!rows()[from] && !!rows()[to] && rows()[from]?.parent_id === rows()[to]?.parent_id,
    move: (from,to) => {
      const a=rows()[from], b=rows()[to]; if(!a || !b || a.parent_id !== b.parent_id) return;
      const peers=groups().get(a.parent_id || '') ?? [];
      reorder(peers.findIndex(item=>item.id===b.id)-peers.findIndex(item=>item.id===a.id),a);
    },
  });
  function keys(e: KeyboardEvent) {
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || task.busy() || menu() || pending() || renaming()) return;
    if (e.repeat && (e.key === 'Enter' || e.key === 'Delete' || (e.shiftKey && ['ArrowUp','ArrowDown'].includes(e.key)))) {
      e.preventDefault();
      return;
    }
    const index = buttons().findIndex(b => b === document.activeElement);
    const item = rows()[index];
    if (e.ctrlKey || e.metaKey) {
      if (e.key.toLowerCase() === 'j' && !e.shiftKey && !e.altKey && search.next()) e.preventDefault();
      return;
    }
    if (e.altKey) {
      if (e.key.toLowerCase() === 'j' && props.launchers && item && props.source) {
        e.preventDefault();
        try {navigateBookmark({ ...props, source: props.source },{...item,path:parent(item.path)},true,item.name);}
        catch(reason){task.setError(message(reason));}
      }
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const direction=e.key==='ArrowDown'?1:-1;
      if(e.shiftKey) reorder(direction,item);
      else focus(index+direction);
    }
    else if (e.key === 'Home' || e.key === 'End') focus(e.key === 'Home' ? 0 : rows().length-1);
    else if (item && (e.key === 'ArrowLeft' || e.key === 'Backspace')) {
      if (isFolder(item) && !collapsed().has(item.id) && e.key === 'ArrowLeft') expand(item,false);
      else if (item.parent_id) focus(rows().findIndex(row => row.id === item.parent_id));
      search.reset();
    }
    else if (item && e.key === 'ArrowRight' && isFolder(item)) {
      if (collapsed().has(item.id)) expand(item,true);
      else if (rows()[index+1]?.parent_id === item.id) focus(index+1);
    }
    else if (item && e.key === 'Enter') execute(item);
    else if (item && e.key === 'Delete' && props.online) confirmRemoval(item);
    else if (e.key === 'Escape' || (e.key === 'Tab' && !e.shiftKey)) props.focusCanvas();
    else if (e.key.length === 1) search.append(e.key);
    else return;
    e.preventDefault();
  }
  function drop(event: DragEvent, parentId?: string) {
    event.preventDefault();
    event.stopPropagation();
    const currentSource = props.source;
    if (!currentSource || !url() || props.detached || !props.online || task.busy()) return;
    const bookmark = dragBookmark;
    dragBookmark = undefined;
    const entries = props.takeDragged();
    if (!bookmark && !entries.length) return;
    const targetUrl = untrack(url);
    const isLaunchers = untrack(() => props.launchers);
    if (!targetUrl) return;
    void task.createOperation(async signal => {
      const currentRows = await read(signal, targetUrl, isLaunchers);
      if (signal.aborted || untrack(url) !== targetUrl) return;
      if (parentId && !currentRows.some(row => row.id === parentId && isFolder(row))) {
        throw new ApiError(409,'登録先のフォルダが変わりました。');
      }
      if (bookmark) {
        if (isLaunchers || !currentRows.some(row => row.id === bookmark.id && row.path === bookmark.path) ||
          members(currentRows,bookmark).some(child => child.id === parentId)) return;
        await checkedApi(targetUrl + '/' + encodeURIComponent(bookmark.id),
          {...json('PATCH',{parent_id:parentId || null}),signal});
      } else {
        const known = new Set(currentRows.map(row => row.path));
        for (const entry of entries) {
          if (entry.shortcut || entry.recordTable || (isLaunchers && entry.directory)) continue;
          const path = address(currentSource,entry.path);
          if (known.has(path)) continue;
          const body = {name:entry.name,path,...(!isLaunchers && {kind:'bookmark',parent_id:parentId})};
          await checkedApi(targetUrl,{...json('POST',body),signal});
          known.add(path);
        }
      }
      await reload(signal, targetUrl, isLaunchers);
    });
  }
  createEffect(() => [props.revision, url(), props.launchers] as const, ([, currentUrl, launchers]) => {
    if (!currentUrl) {
      setLoading(true);
      setLoadedUrl('');
      setItems([]);
      return;
    }
    const cached = props.sidebar.cache?.get(currentUrl);
    setItems(cached ?? []);
    setLoading(true);
    task.setError('');
    const controller = new AbortController();
    const { signal } = controller;
    void reload(signal, currentUrl, launchers).catch(reason => {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
        setItems([]);
        invalidateCache(reason.status, currentUrl);
      }
      task.setError(message(reason));
      setLoading(false);
    });
    return () => controller.abort();
  });
  createEffect(() => props.launchers, () => {
    setCreating(false);
    setFolderName('');
    setRenaming(undefined);
    setMenu(undefined);
    setPending(undefined);
    setChosen('');
    search.reset();
    if (props.focusOnMount()) {
      onSettled(() => { if (list.isConnected) { list.focus(); focus(0); } });
    }
  }, { defer: true });
  const panel = createMemo<BookmarkPanel | undefined>(() => {
    const initialUrl = url();
    if (!initialUrl || props.launchers || !props.online || loading() || task.busy() || task.error() || loadedUrl() !== initialUrl) return;
    const initialRows = items();
    return { url: initialUrl, rows: initialRows, replace(next) {
      if (list.isConnected && !loading() && !task.busy() && url() === initialUrl && items() === initialRows) {
        setItems(next);
        props.sidebar.cache?.set(initialUrl, next);
      }
    }};
  });
  onSettled(() => props.bindPanel?.(panel));
  createEffect(() => !loading() && !task.busy() && rows().length > 0, ready => {
    if (ready) onSettled(() => { if (document.activeElement === list) focus(0); });
  });
  onSettled(() => {
    if (props.focusOnMount()) { list.focus(); focus(0); }
    return () => search.reset();
  });
  const shared = () => props.source?.kind === 'workspace' && !!props.access?.space ? '（スペースで共有）' : '';
  return <aside class={tree.panel} data-files-sidebar aria-label={props.launchers ? 'ランチャー' : 'ブックマーク'}
    onDragOver={e => { if (dragBookmark || e.dataTransfer?.types.includes('application/x-aoitalk-file-selection')) e.preventDefault(); }}
    onDrop={e => drop(e)}>
    <div class={tree.tabs}>
      <button aria-pressed={!props.launchers ? 'true':'false'} title={'ブックマーク（Alt＋Q）'+shared()} onClick={() => props.change('bookmarks')}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><path d="M3 2h10v12L8 11l-5 3Z"/></svg>
        ブックマーク
      </button>
      <button aria-pressed={props.launchers ? 'true':'false'} title={'ランチャー（Alt＋E）'+shared()} onClick={() => props.change('launchers')}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><path d="M3 2l10 6-10 6Z"/></svg>
        ランチャー
      </button>
    </div>
    <Feedback state={task}/>
    <div class={tree.list} tabindex="-1" data-bookmark-list="" ref={list} onKeyDown={keys} aria-busy={loading() ? 'true' : 'false'}>
      <Show when={loading() && !rows().length}>
        <div class={tree.placeholder} aria-hidden="true"/>
      </Show>
      <For each={rows()} fallback={<Show when={!loading() && !!url() && !task.busy()}>
        <small>{props.launchers ? 'ランチャーはありません' : 'ブックマークはありません'}</small>
      </Show>}>{item =>
        <button class={tree.row} data-bookmark {...reorderRows.row(() => rows().findIndex(row=>row.id===item.id))} onFocus={()=>setChosen(item.id)}
          style={{'padding-left':(4+Math.min(5,layout().depths.get(item.id) ?? 0)*16)+'px'}}
          aria-expanded={isFolder(item) ? !collapsed().has(item.id) ? 'true' : 'false' : undefined}
          aria-pressed={chosen()===item.id?'true':'false'} draggable={props.launchers ? "false" : "true"}
          onDragOver={event => {
            const active=dragBookmark; if(!active || active.parent_id!==item.parent_id || active.id===item.id) return;
            const bounds=event.currentTarget.getBoundingClientRect();
            if(isFolder(item) && event.clientY > bounds.top+bounds.height*.3 && event.clientY < bounds.bottom-bounds.height*.3){reorderRows.nativeEnd(); return;}
            if(reorderRows.nativeOver(rows().findIndex(row=>row.id===active.id),event)) event.stopPropagation();
          }}
          onDrop={event => {
            if(dragBookmark && reorderRows.nativeDrop(event)) { event.stopPropagation(); return; }
            if (isFolder(item)) drop(event,item.id);
          }}
          onDragStart={e => { dragBookmark = item; e.dataTransfer?.setData('application/x-aoitalk-bookmark','bookmark'); }}
          onDragEnd={() => { dragBookmark = undefined; reorderRows.nativeEnd(); }}
          title={(isFolder(item) ? item.name : item.path)+shared()} disabled={task.busy()}
          onContextMenu={event => { event.preventDefault(); event.currentTarget.focus(); setMenu(item); }}
          onClick={() => execute(item)}>
          <Show when={isFolder(item)}>
            <span class={tree.arrow}><Glyph size={12} name="next"/></span>
          </Show>
          <span class={tree.glyph} data-folder={isFolder(item) || !props.launchers && !/\.[^./]+$/.test(item.path) ? 'yes' : undefined}>
            <Glyph size={15} name={isFolder(item) || !props.launchers && !/\.[^./]+$/.test(item.path) ? 'folder' : 'file'}/>
          </span>
          <span class={tree.name}>{item.name}</span>
        </button>}
      </For>
    </div>
    <Show when={renaming()}>{item =>
      <form class={tree.create} onSubmit={event => {
        event.preventDefault();
        const target = item();
        const name = newName().trim();
        if (!name || !props.online || task.busy()) return;
        const targetUrl = untrack(url);
        const isLaunchers = untrack(() => props.launchers);
        if (!targetUrl) return;
        void task.createOperation(async signal => {
          await checkedApi(targetUrl + '/' + encodeURIComponent(target.id),{...json('PATCH',{name}),signal});
          setRenaming(undefined);
          await reload(signal, targetUrl, isLaunchers);
        });
      }}>
        <input ref={renameInput} aria-label="新しい表示名" maxlength={200} value={newName()}
          onInput={e => setNewName(e.currentTarget.value)}
          onKeyDown={e => {
            if (e.isComposing || e.keyCode === 229) return;
            if (e.key === 'Enter' && e.repeat) e.preventDefault();
            if (e.key === 'Escape' && !task.busy()) {
              e.preventDefault(); e.stopPropagation(); setRenaming(undefined); list.focus();
            }
          }}/>
        <button disabled={task.busy() || !newName().trim() || !props.online}>変更</button>
        <button type="button" aria-label="名前変更を中止" disabled={task.busy()}
          onClick={() => {setRenaming(undefined); list.focus();}}><Glyph name="close" size={14}/></button>
      </form>}
    </Show>
    <Show when={creating()}>
      <form class={tree.create} onSubmit={event => {
        event.preventDefault();
        const name = folderName().trim();
        if (!name || !props.online || task.busy()) return;
        const requested=folderId();
        const targetUrl = untrack(url);
        const isLaunchers = untrack(() => props.launchers);
        if (!targetUrl) return;
        void task.createOperation(async signal => {
          if (requested && !(await read(signal, targetUrl, isLaunchers)).some(row=>row.id===requested && isFolder(row))) {
            throw new ApiError(409,'登録先のフォルダが変わりました。');
          }
          if (signal.aborted || untrack(url) !== targetUrl) return;
          await checkedApi(targetUrl, { ...json('POST', { kind: 'folder', name, parent_id: requested }), signal });
          const parent = folder();
          if (parent) expand(parent,true);
          cancelFolder();
          await reload(signal, targetUrl, isLaunchers);
        });
      }}>
        <input ref={folderInput} placeholder={folder() ? folder()!.name + ' 内に作成' : 'フォルダ名'} aria-label="ブックマークフォルダ名" maxlength={200} value={folderName()}
          onKeyDown={e => {
            if (e.isComposing || e.keyCode === 229) return;
            if (e.key === 'Enter' && e.repeat) e.preventDefault();
            if (e.key === 'Escape') {
              e.preventDefault(); e.stopPropagation();
              if (!task.busy()) cancelFolder();
            }
          }} onInput={e => setFolderName(e.currentTarget.value)}/>
        <button disabled={!props.online || task.busy() || !folderName().trim()}>作成</button>
        <button type="button" aria-label="作成を中止" disabled={task.busy()} onClick={cancelFolder}><Glyph name="close" size={14}/></button>
      </form>
    </Show>
    <div class={tree.footer}>
      <Show when={!props.launchers && !props.detached}>
        <button aria-label="フォルダ作成" title={'ブックマークフォルダを作成'+shared()}
          disabled={!url() || !props.online || task.busy()} onClick={()=>newFolder()}><Glyph name="folder" size={15}/><Glyph name="add" size={12}/></button>
      </Show>
      <span class={tree.fill}/>
      <button aria-label="サイドバーを閉じる" title="サイドバーを閉じる" onClick={()=>props.close()}><Glyph name="close" size={14}/></button>
    </div>
    <Show when={menu()}>{item =>
      <Modal dropdown title={item().name} close={() => setMenu(undefined)} keys={event => {
        if (!event.isComposing && event.keyCode !== 229 && !event.ctrlKey && !event.metaKey && !event.altKey) {
          if (event.repeat && event.key.toLowerCase() === 'd') { event.preventDefault(); event.stopPropagation(); return; }
          if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setMenu(undefined); return; }
        }
        if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.repeat ||
          event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || !(event.target instanceof Element) ||
          event.target.closest('input,textarea,[contenteditable]')) return;
        const dialog = event.target.closest('dialog');
        if (!dialog) return;
        const actions = Array.from(dialog.querySelectorAll<HTMLButtonElement>('button[data-action]:enabled'));
        const currentIndex = actions.findIndex(b => b === document.activeElement);
        if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
          event.preventDefault();
          const next = event.key === 'ArrowUp' ? (currentIndex <= 0 ? actions.length-1 : currentIndex-1) : (currentIndex+1)%actions.length;
          actions[next]?.focus();
          return;
        }
        const match = actions.find(b => b.dataset.action === event.key.toLowerCase());
        if (match) { event.preventDefault(); match.click(); }
      }}>
        <Show when={!props.launchers && !props.detached}>
          <button data-action="n" onClick={() => { const target = item(); setMenu(undefined); newFolder(isFolder(target) ? target.id : target.parent_id ?? undefined); }}>フォルダを作成 (N)</button>
        </Show>
        <button data-action="r" disabled={!props.online || task.busy()} onClick={() => {
          setCreating(false); setFolderName('');
          setNewName(item().name); setRenaming(item()); setMenu(undefined);
          onSettled(() => { renameInput?.focus(); renameInput?.select(); });
        }}>名前変更 (R)</button>
        <button data-action="d" disabled={!props.online || task.busy()} onClick={() => confirmRemoval(item())}>削除 (D)</button>
        <button data-action="c" onClick={() => setMenu(undefined)}>閉じる (C)</button>
      </Modal>}
    </Show>
    <Show when={pending()}>{item =>
      <Modal title={isFolder(item()) ? 'ブックマークフォルダの削除' : '登録の解除'}
        close={() => { if (!task.busy()) setPending(undefined); }}>
        <p>「{item().name}」{isFolder(item()) ? 'と配下の ' + (members(items(), item()).length - 1) + ' 件' : ''}を削除しますか？</p>
        <p>元のファイルは残ります。</p>
        <div class={css.buttons}>
          <button disabled={task.busy()} onClick={() => setPending(undefined)}>キャンセル</button>
          <button class={css.danger} disabled={task.busy() || !props.online} onClick={() => remove(item())}>削除</button>
        </div>
      </Modal>}
    </Show>
  </aside>;
}
