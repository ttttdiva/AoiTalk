import { Choice } from '../../Choice';
import { copyWithFeedback, useFeedback } from '../../shell/copyFeedback';
import { createEffect, createMemo, untrack, createSignal, For, lazy, Loading, onSettled, Show } from 'solid-js';
import { ApiError, json, message, type ScreenProps } from '../../platform';
import { Glyph, Modal, operations, WindowList } from './Controls';
import { QuickBookmarks } from "./QuickBookmarks";
import { bookmarkUrl, Bookmarks, isFolder, navigateBookmark, type Bookmark, type BookmarkPanel } from './LocationsMenu';
import { captureDrop } from './uploadSelection';
import { UploadButton, useUploads } from './Uploads';
import { useDownloads } from './Downloads';
import { FileViewer } from './Viewer';
import {
  access, address, systemPath, editorWritable, mutableEntry, writableFolder, checkedApi, sourceRoot, group, join, list, createMediaUrl, mediaRequest, orderEntries, parent, scopedPath, segment, size, when,
  type Access, type Entry, type Folder, type Group, type Location, type Order, type Search, type Source,
} from './locations';
import { archive, createText, mkdir, remove, rename, transfer, type Undo } from './mutations';
import { ReplaceNames } from './ReplaceNames';
import type { Change } from './replacement';
import Meaning from './Meaning';
import { ItemMenu, Properties, type Action, type Context } from './ItemMenu';
import { fileAction } from '../work/side/resourcePoint';
import { createTypeahead } from './typeahead';
import { PanelSplit } from '../../shell/PanelSplit';
import css from './files.module.css';
import treeStyle from './BookmarkTree.module.css';

const Records = lazy(() => import('./Records'));
type Command = 'folder' | 'file' | 'rename' | 'path';
type Selection = 'all' | Group;
const labels: Record<Selection, string> = {
  all: 'すべて', folder: 'フォルダ', image: '画像', video: '動画', audio: '音声',
  text: 'テキスト', archive: '圧縮ファイル', file: 'その他',
};

function NameField(props: { command: Command; initial: string; selectStem?: boolean; submit: (name: string) => void | Promise<void>; close: () => void }) {
  const [value, setValue] = createSignal(() => props.initial);
  const [error, setError] = createSignal('');
  const title = { folder: '新しいフォルダ', file: '新しいテキスト', rename: '名前の変更', path: 'フォルダへ移動' };
  const creating = untrack(() => props.command === 'folder' || props.command === 'file');
  const [pending, setPending] = createSignal(false);
  const close = () => { if (!pending()) props.close(); };
  let composing = false;
  let field!: HTMLInputElement;
  onSettled(()=>{
    if (creating) return;
    const previous=document.activeElement;
    field.focus({preventScroll:true});
    const dot = props.selectStem ? field.value.lastIndexOf('.') : -1;
    field.setSelectionRange(0, dot > 0 ? dot : field.value.length);
    return ()=>{ if (previous instanceof HTMLElement && previous.isConnected) previous.focus({preventScroll:true}); };
  });
  const inline = untrack(() => props.command === 'rename');
  const form = <form class={inline ? css.renameForm : creating ? css.createForm : css.nameField}
    onClick={e => e.stopPropagation()} onDblClick={e => e.stopPropagation()} onContextMenu={e => e.stopPropagation()} aria-label={title[props.command]} aria-busy={pending() ? 'true' : 'false'} onKeyDown={e=>{
      if (e.key==='Escape' && !composing && !e.isComposing && e.keyCode!==229) {
        e.preventDefault(); e.stopPropagation(); close();
      }
    }} onSubmit={async event => {
      event.preventDefault();
      if (pending() || composing) return;
      if (inline && value() === props.initial) {
        close();
        return;
      }
      setPending(true);
      setError('');
      try {
        await props.submit(props.command === 'path' ? value().trim() : segment(value()));
      } catch (reason) {
        setError(message(reason));
        field.focus({preventScroll:true});
      } finally {
        setPending(false);
      }
    }}>
      <label>{inline ? null : creating ? '名前' : title[props.command]}
        <input aria-label={props.command === 'path' ? 'フォルダのパス' : '名前'} data-initial-field ref={field} value={value()} required={props.command !== 'path'} autocomplete="off"
          readonly={pending()} aria-invalid={error() ? 'true' : 'false'}
          onCompositionStart={()=>{composing=true;}} onCompositionEnd={()=>{composing=false;}}
          onInput={e => { setValue(e.currentTarget.value); setError(''); }}
          onKeyDown={e => {
            if (composing || e.isComposing || e.keyCode === 229 || pending()) return;
            if (e.key === 'Enter' && e.repeat) e.preventDefault();
            if ((props.command === 'file' || props.command === 'folder') && e.altKey && !e.ctrlKey &&
                !e.metaKey && !e.shiftKey && e.code === 'KeyD') {
              e.preventDefault();
              e.stopPropagation();
              if (e.repeat) return;
              const day = new Date();
              const date = [day.getFullYear(),day.getMonth()+1,day.getDate()].map(n => String(n).padStart(2,'0')).join('');
              field.setRangeText(date, field.selectionStart ?? field.value.length, field.selectionEnd ?? field.value.length, 'end');
              setValue(field.value);
            }
          }}/>
      </label>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Show when={inline} fallback={<div class={css.buttons}>
        <button type="button" disabled={pending()} onClick={close}>キャンセル</button>
        <button class="primary" disabled={pending()}>{props.command === 'path' ? '移動' : pending() ? '作成中…' : '作成'}</button>
      </div>}>
        <button type="submit" class="icon primary" aria-label="変更" title="変更 (Enter)" disabled={pending()}><Glyph name="check"/></button>
        <button type="button" class="icon" aria-label="キャンセル" title="キャンセル (Esc)" disabled={pending()} onClick={close}><Glyph name="close"/></button>
      </Show>
    </form>;
  return <Show when={creating} fallback={form}><Modal title={title[props.command]} close={close}>{form}</Modal></Show>;
}

function Thumbnail(props: { source: Source; entry: Entry; tile: boolean }) {
  const [missing, setMissing] = createSignal(false);
  const {url} = createMediaUrl(() => mediaRequest(props.source, props.entry, true));
  return <Show when={!missing() && url()} fallback={<Glyph size={props.tile ? 46 : 21} name={group(props.entry)}/>}>
      {thumbnail => <img alt="" width="256" height="256" loading="lazy" decoding="async"
        src={thumbnail()} onError={() => setMissing(true)}/>}
    </Show>;
}

type SidebarTab = 'bookmarks'|'launchers';
export interface SidebarState {
  actor?:string;
  project?:string;
  tab?:SidebarTab|null;
  wide?:boolean;
  folder?:{scope:string;id:string}|undefined;
  cache?:Map<string,Bookmark[]>;
}
export default function Explorer(props: { sidebar:SidebarState; nav: ScreenProps; location: Location; returnHome:()=>void }) {
  let searchField!: HTMLInputElement;
  let inputCheck!: HTMLInputElement;
  const [grant, setGrant] = createSignal<Access>();
  const [folder, setFolder] = createSignal<Folder>();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [filter, setFilter] = createSignal<Selection>('all');
  const [phrase, setPhrase] = createSignal('');
  const [mode, setMode] = createSignal<'filter' | 'name' | 'content'>('filter');
  const [regex, setRegex] = createSignal(false);
  const [search, setSearch] = createSignal<Search>();
  const [order, setOrder] = createSignal<Order>('name');
  const [descending, setDescending] = createSignal(false);
  const [tile, setTile] = createSignal(false);
  const [view, setView] = createSignal<Entry>();
  const reading = createMemo(() => !!view() && group(view()!) === 'text');
  let closeViewer: (()=>boolean)|undefined;
  const [newTable, setNewTable] = createSignal(false);
  type TableKey = {project:string; revision:number};
  const [tableReply,setTableReply] = createSignal<{key:TableKey; rows:Entry[]; error?:string}>();
  const [tableRevision, refreshTables] = createSignal(0);
  const tableId = () => props.nav.route.sub === 'records' ? props.nav.route.id?.split('/')[1] : undefined;
  function showTable(id: string) {
    if (source().kind !== 'workspace') return;
    props.nav.navigate('files',source().id + '/' + id,'records');
  }
  function closeTable() {
    const workspace = source();
    if (workspace.kind === 'workspace') props.nav.navigate('files',address(workspace,''),'workspace');
  }
  const [replacing,setReplacing] = createSignal(false);
  const [meaning, setMeaning] = createSignal(false);
  type NameTarget = {kind:Command; root:string; path?:string; initial:string};
  const [command, changeCommand] = createSignal<NameTarget>();
  function setCommand(next?:Command, target?:Entry) {
    if (!next) { changeCommand(undefined); return; }
    const item=target ?? single();
    const root=address(source(),directory());
    const initial=next==='rename'?item?.name??'':next==='path'?root:next==='file'?'新規.md':'';
    changeCommand({kind:next,root,initial,...(next==='rename' && item && {path:item.path})});
  }
  const sidebar=untrack(()=>props.sidebar);
  const actor=untrack(()=>props.nav.user?.id??'');
  const preference='aoitalk-files-sidebar:'+actor;
  if(sidebar.actor!==actor){
    delete sidebar.project;delete sidebar.tab;delete sidebar.folder;delete sidebar.cache;
    sidebar.actor=actor;
    if(actor) {
      sidebar.cache=new Map();
      try {
        const tab=localStorage.getItem(preference);
        if(tab==='bookmarks' || tab==='launchers') sidebar.tab=tab;
        if(tab==='closed') sidebar.tab=null;
        const project=localStorage.getItem(preference+':project');
        if(project && /^[a-zA-Z0-9_-]+$/.test(project)) sidebar.project=project;
      } catch { /* Storage can be disabled. Keep in-screen navigation working. */ }
    }
  } else if (actor && !sidebar.cache) {
    sidebar.cache=new Map();
  }
  const resolvePinned = (wide: boolean): SidebarTab | undefined =>
    sidebar.tab === null ? undefined : sidebar.tab ?? (wide ? 'bookmarks' : undefined);
  const [pinned,setPinned] = createSignal<SidebarTab | undefined>(
    sidebar.wide ? resolvePinned(true) : undefined
  );
  const [quick,setQuick] = createSignal(false);
  let origin: HTMLElement | undefined;
  const [findOpen,setFindOpen] = createSignal(false);
  function openSearch() {
    setFindOpen(true);
    onSettled(()=>{searchField.focus();searchField.select();});
  }
  function closeSearch() { resetSearch(); setFindOpen(false); focusCanvas(); }
  function dismissQuick() {
    const target=origin;
    origin=undefined;
    setQuick(false);
    onSettled(()=>{
      if(target?.isConnected)target.focus({preventScroll:true});
      else (shell.querySelector<HTMLElement>('[data-bookmark-list]') ?? canvas).focus({preventScroll:true});
    });
  }
  let focusSidebar = false;
  let shell!:HTMLDivElement;
  function selectTab(tab:SidebarTab|null) {
    sidebar.tab=tab;
    setPinned(tab??undefined);
    if(actor) try { localStorage.setItem(preference,tab??'closed'); } catch { /* memory only */ }
  }
  function rememberProject(id?:string) {
    if(!actor || sidebar.project===id)return;
    if(id) sidebar.project=id;
    else delete sidebar.project;
    try {
      if(id) localStorage.setItem(preference+':project',id);
      else localStorage.removeItem(preference+':project');
    } catch { /* memory only */ }
  }
  function showSidebar(mode:SidebarTab) {
    if (pinned()===mode) {
      (shell.querySelector<HTMLElement>('[data-bookmark]') ?? shell.querySelector<HTMLElement>('[data-bookmark-list]'))?.focus();
      return;
    }
    focusSidebar=true;
    selectTab(mode);
  }
  function closeSidebar() {
    selectTab(null);
    focusSidebar=false;
    focusCanvas();
  }
  onSettled(()=>{
    let lastWide:boolean|undefined=sidebar.wide;
    const layout=()=>{
      const width=shell.clientWidth;
      if(!width)return;
      const wide=width>864;
      sidebar.wide=wide;
      if(wide===lastWide)return;
      // Only a transition to narrow mode dismisses the overlay temporarily.
      if(lastWide===undefined || wide) setPinned(resolvePinned(wide));
      else setPinned(undefined);
      lastWide=wide;
    };
    layout();
    if (typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(layout);
    observer.observe(shell);
    return ()=>observer.disconnect();
  });
  const [revision, setRevision] = createSignal(0);
  let dragged: Entry[] = [];
  const [dropTarget, setDropTarget] = createSignal('');
  function canDrop(target:Entry) {
    return target.directory && writable() && writableFolder(source(), target.path) && available().includes(target) && !!dragged.length &&
      dragged.every(item => mutableEntry(source(), item.path) && available().includes(item) && item !== target && parent(item.path) !== target.path &&
        (!item.directory || !target.path.startsWith(item.path + '/')));
  }
  let canvas!: HTMLDivElement;
  function focusCanvas() {
    canvas.focus({preventScroll:true});
    const path = active()?.path;
    if (!path) return;
    const index = entries().findIndex(item => item.path === path);
    if (index >= 0) focusRow?.(index);
    // The list remounts while a folder loads, so its cursor binding and row
    // DOM may not exist yet when this runs. Retry briefly until the row
    // actually takes focus, unless focus has deliberately moved elsewhere.
    let attempts = 0;
    const retry = () => {
      if (!canvas.isConnected || ++attempts > 20) return;
      const current = entries().findIndex(item => item.path === path);
      if (current < 0) return;
      const row = canvas.querySelector<HTMLElement>(`[data-position="${current}"] [data-open]`);
      if (row && document.activeElement === row) return;
      if (document.activeElement !== canvas && document.activeElement !== document.body) return;
      focusRow?.(current);
      requestAnimationFrame(retry);
    };
    requestAnimationFrame(retry);
  };
  const [clipboard, setClipboard] = createSignal<{ items: Entry[]; action: 'move' | 'copy' }>();
  const cutPaths = createMemo(() => {
    const clip = clipboard();
    return clip?.action === 'move' ? new Set(clip.items.map(item => item.path)) : undefined;
  });
  const [redo, setRedo] = createSignal<Undo[]>([]);
  const [undo, setUndo] = createSignal<Undo[]>([]);
  let uploaded: Location | undefined;
  function refreshUploaded() {
    if (!uploaded || request) return;
    const target = uploaded;
    uploaded = undefined;
    if (target.path === directory() && sourceRoot(target.source) === sourceRoot(source()) && folder()) {
      refresh(true, true);
    }
  }
  const uploads = useUploads(target => {
    if (typeof target === 'string') return;
    uploaded = target;
    refreshUploaded();
  });
  const setUploads = (items: File[], folder: boolean) => uploads.start({ items, folder, target: props.location });
  const downloads = useDownloads();
  const [selection, setSelection] = createSignal(new Set<string>());
  const [dragging, setDragging] = createSignal(false);
  const [trail, setTrail] = createSignal<string[]>([]);
  const [cursor, setCursor] = createSignal(0);
  let anchor = '';
  let request: AbortController | undefined;
  let visited: string | undefined;
  // Per-folder cursor memory: leaving a folder records its focused row, and
  // coming back (Alt+Up, Alt+Left/Right, breadcrumb, browser back) restores
  // that row instead of resetting focus to the top of the list.
  const focusMemory = new Map<string, string>();
  let visitedLocation: { source: Source; path: string } | undefined;
  const focusKey = (target: Source, path: string) => sourceRoot(target) + '\0' + path;
  let opened: string | undefined;
  let lastFailed: (() => void) | undefined;
  const task = operations();
  // Status text never takes space above the column labels. It appears as a
  // bottom-left toast so the list keeps its height and position.
  useFeedback(() => task.busy() && { text: '処理中…', persist: true, busy: true });
  useFeedback(() => task.notice() && { text: task.notice() });
  useFeedback(() => task.error() && { text: task.error(), alert: true });
  const source = createMemo(() => props.location.source);
  const directory = createMemo(() => props.location.path);
  const writable = createMemo(() => props.nav.online && !busy() && !!grant()?.write && !task.busy() && directory() !== '__drives__');
  const removable = createMemo(() => props.nav.online && !busy() && !!grant()?.remove && !task.busy() && directory() !== '__drives__');
  const canArchive = createMemo(() => !['storage', 'remote'].includes(source().kind));
  const canCreate = createMemo(() => writable() && !search());
  // Keep the trigger mounted during a failed submission so the modal can restore focus.
  const showCreateTools = createMemo(() => canCreate() || command()?.kind === 'file' || command()?.kind === 'folder');
  const capable = createMemo(() => source().kind === 'user' || (source().kind === 'workspace' && !!grant()?.space));
  const detachedKind = createMemo(() => {
    const kind = source().kind;
    return kind === 'root' || kind === 'host' || kind === 'storage';
  });
  // A direct link to a parent, drive or mount has no collection of its own.
  // Recheck the remembered project before requesting any Space records.
  const [detached,setDetached]=createSignal<{source:Source;access:Access}|null|undefined>(undefined);
  createEffect(() => !!actor && !!grant() && detachedKind(), enabled => {
    setDetached(undefined);
    if(!enabled)return;
    const controller=new AbortController();
    const {signal}=controller;
    const project=sidebar.project;
    async function restore() {
      try {
        if(project) {
          const target:Source={kind:'workspace',id:project};
          const info=await access(target,signal).catch(()=>undefined);
          if(signal.aborted)return;
          if(info?.space) {
            setDetached({source:target,access:info});
            return;
          }
        }
        const target:Source={kind:'user',id:actor};
        const info=await access(target,signal);
        if(!signal.aborted)setDetached({source:target,access:info});
      } catch {
        if(!signal.aborted)setDetached(null);
      }
    }
    void restore();
    return ()=>controller.abort();
  });
  const collection=createMemo(()=>{
    const target=source(), info=grant();
    if(capable() && info) return {source:target,access:info};
    if(info && detachedKind()) return detached() ?? undefined;
    return undefined;
  });
  const mayHaveCollection=createMemo(()=>{
    const kind=source().kind;
    return kind==='user' || kind==='workspace' || (!!actor && detachedKind());
  });
  const collectionPending=createMemo(()=>{
    if(!mayHaveCollection() || error()) return false;
    if(!grant()) return true;
    if(detachedKind()) return detached()===undefined;
    return false;
  });
  const showCollectionChrome=createMemo(()=>!!collection() || collectionPending());
  const crumbs = createMemo(() => {
    const parts = directory().split('/').filter(Boolean);
    if (directory() === '__drives__') return [];
    return parts.map((name, index) => {
      const path = (directory().startsWith('/') ? '/' : '') + parts.slice(0, index + 1).join('/');
      return { name, path: /^[A-Za-z]:$/.test(path) ? path + '/' : path };
    });
  });
  const tableKey = createMemo(():TableKey|undefined =>
    source().kind === 'workspace' && !directory() && !search() && grant() && props.nav.online ?
      {project:source().id,revision:tableRevision()} : undefined);
  const tableState = createMemo(() => tableReply()?.key === tableKey() ? tableReply() : undefined);
  const tables = () => tableState()?.rows ?? [];
  const tableError = () => tableState()?.error;
  useFeedback(() => error() && { text: error(), alert: true, actions: [{ label: '再試行', run: () => lastFailed?.() }] });
  useFeedback(() => tableError() && { text: tableError()!, alert: true, actions: [{ label: '表を再読込', run: () => refreshTables(v => v + 1) }] });
  createEffect(tableKey, key => {
    if (!key) return;
    const {project} = key;
    const controller = new AbortController();
    const signal = controller.signal;
    void checkedApi<{tables:{id:string;name:string;updated_at?:string;row_count?:number}[]}>(
      '/api/projects/' + encodeURIComponent(project) + '/records', {signal,cache:'no-store'}
    ).then(data => {
      if (signal.aborted) return;
      if (!Array.isArray(data.tables)) throw new ApiError(502,'レコード表を取得できません。');
      setTableReply({key,rows:data.tables.filter(row => /^[a-zA-Z0-9_-]+$/.test(row.id)).map(row => ({
        name:row.name + '.dbtable', directory:false, shortcut:false, recordTable:row.id,
        path:'aoitalk-record-table:' + project + ':' + row.id,
        ...(row.updated_at && {modified:row.updated_at}), count:row.row_count ?? 0,
      }))});
    }).catch(error => { if (!signal.aborted) setTableReply({key,rows:[],error:message(error)}); });
    return () => controller.abort();
  });

  const entries = createMemo(() => {
    const query = mode() === 'filter' ? phrase().toLocaleLowerCase().trim() : '';
    const items = tables().length && folder() ? [...tables(),...folder()!.entries] : folder()?.entries ?? [];
    return orderEntries(items.filter(item => (filter() === 'all' || group(item) === filter()) &&
      (!query || item.name.toLocaleLowerCase().includes(query))), order(), descending());
  });
  const available = createMemo(() => entries().filter(item => !item.shortcut && !item.recordTable && directory() !== '__drives__'));
  const emptySelection: Entry[] = [];
  const selected = createMemo(() => {
    const paths = selection();
    return paths.size ? available().filter(item => paths.has(item.path)) : emptySelection;
  });
  const mutableSelection = createMemo(() => selected().length > 0 && selected().every(item => mutableEntry(source(), item.path)));
  const single = createMemo(() => selected().length === 1 ? selected()[0] : undefined);
  // Keyboard commands act on the checked rows, or else on the row that has focus.
  function keyTargets(target: EventTarget | null): Entry[] {
    if (selected().length) return selected();
    if (!(target instanceof Element) || !canvas.contains(target)) return emptySelection;
    const cell = target.closest<HTMLElement>('[data-position]');
    const row = cell ? entries()[Number(cell.dataset.position)] : undefined;
    return row && available().includes(row) ? [row] : emptySelection;
  }
  const last = createMemo(() => undo().at(-1));

  const [activePath, setActivePath] = createSignal('');
  const active = createMemo(() => entries().find(item => item.path === activePath()));
  let focusRow: ((index:number) => void) | undefined;
  let pageRows = () => 1;
  function focusIndex(index: number, extend = false) {
    const rows = entries();
    const position = Math.max(0,Math.min(rows.length - 1,index));
    const row = rows[position];
    if (!row) return;
    if (extend && !anchor) anchor = active()?.path || rows[0]!.path;
    setActivePath(row.path);
    if (extend) selectItem(row,true);
    else anchor = row.path;
    focusRow?.(position);
  }
  const incremental = createTypeahead(entries,active,focusIndex,() =>
    !busy() && !task.busy() && !document.querySelector('dialog[open]') &&
    !document.activeElement?.closest('input,select,textarea,[contenteditable]'));
  function clearSelection(keepCursor = false) {
    incremental.reset();
    if (!keepCursor) setActivePath('');
    setSelection(new Set<string>());
    anchor = '';
  }
  const [folderDetails, setFolderDetails] = createSignal(new Map<Entry, Entry>());
  let enrichment: AbortController | undefined;
  function loadDetails(location: Location, data: Folder) {
    if (!data.entries.some(entry => entry.directory && entry.count === undefined)) return;
    const controller = new AbortController();
    enrichment = controller;
    const { signal } = controller;
    // Skip intermediate folders during rapid keyboard navigation.
    const timer = setTimeout(async () => {
      try {
        const full = await list(location, signal);
        // Navigation aborts this request. A creation only appends to the same rows.
        if (signal.aborted || !folder()) return;
        const details = new Map(full.entries.filter(item => item.directory).map(item => [item.path, item]));
        // Keep row identity stable while the user focuses or double-clicks it.
        const updates = new Map<Entry, Entry>();
        for (const item of data.entries) {
          const extra = item.directory && details.get(item.path);
          if (extra && extra.modified === item.modified) updates.set(item, extra);
        }
        setFolderDetails(updates);
      } catch (reason) {
        if (signal.aborted || !folder()) return;
        if (reason instanceof ApiError && [401, 403].includes(reason.status)) {
          setFolder(undefined);
          setGrant(undefined);
          setView(undefined);
          clearSelection();
          setError(message(reason));
        }
      }
    }, 120);
    signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  }
  async function browse(path: string, options: { navigate?: boolean; position?: number; search?: Search; focus?: Pick<Entry,'path'>; silent?: boolean; keepSelection?: boolean; restoreRow?: string } = {}, target = source()) {
    incremental.reset();
    const leaving = visitedLocation && (visitedLocation.path !== path ||
      sourceRoot(visitedLocation.source) !== sourceRoot(target)) ? visitedLocation : undefined;
    // Search results are not rows of the folder being left, so they must not
    // overwrite that folder's remembered row.
    if (leaving && !untrack(search)) {
      const focused = untrack(activePath);
      if (focused) focusMemory.set(focusKey(leaving.source, leaving.path), focused);
    }
    enrichment?.abort();
    request?.abort();
    const controller = new AbortController();
    const { signal } = controller;
    request = controller;
    uploaded = undefined;
    setBusy(true);
    setError('');
    lastFailed = undefined;
    try {
      const existingGrant=untrack(grant);
      const shallow = !options.search?.q && target.kind !== 'remote' && target.kind !== 'storage';
      const accessPromise = existingGrant && (options.silent || (target.kind==='workspace' && options.navigate))
        ? Promise.resolve(existingGrant) : access(target, signal, path);
      if (!existingGrant) {
        void accessPromise.then(info => {
          if (!signal.aborted && !untrack(grant)) setGrant(info);
        }, () => {});
      }
      const [data, accessInfo] = await Promise.all([list({ source: target, path }, signal, options.search, shallow), accessPromise]);
      if (signal.aborted) return;
      if (options.navigate) {
        if (options.position !== undefined) setCursor(options.position);
        else if (path !== trail()[cursor()]) {
          const paths = [...trail().slice(0, cursor() + 1), path].slice(-100);
          setTrail(paths);
          setCursor(paths.length - 1);
        }
        changeCommand(undefined);
        props.nav.navigate('files', address(target, path), target.kind);
        setPhrase('');
        setFilter('all');
        task.setNotice('');
        task.setError('');
      }
      visited = path;
      visitedLocation = { source: target, path };
      setFolderDetails(new Map());
      setFolder(data);
      if (shallow) loadDetails({ source: target, path }, data);
      if(accessInfo && (target.kind==='user' || (target.kind==='workspace' && accessInfo.space))) {
        rememberProject(target.kind==='workspace'?target.id:undefined);
      }
      setGrant(accessInfo);
      setSearch(options.search);
      const restoreRow = options.restoreRow === activePath() && canvas.contains(document.activeElement)
        ? options.restoreRow : undefined;
      if (!options.keepSelection) clearSelection();
      const remembered = leaving && !options.search && !options.focus
        ? focusMemory.get(focusKey(target, path)) : restoreRow;
      // entries() still holds the previous folder at this point, so check
      // the listing just fetched (plus any record tables shown above it).
      const restored = !!remembered && (data.entries.some(item => item.path === remembered) ||
        untrack(tables).some(item => item.path === remembered));
      if (restored) setActivePath(remembered!);
      if (options.focus) {
        const file = data.entries.find(item => item.path === options.focus?.path && !item.directory && !item.shortcut && !item.recordTable);
        if (file) setView(file);
        else { setError('登録先のファイルが見つかりません。'); lastFailed = () => void browse(path,options); }
      } else if (!options.silent) {
        setView(undefined);
      }
      // Restored rows also take focus after browser back or a paste into a child folder.
      if (restored || (options.navigate && !options.focus && !options.silent)) {
        onSettled(()=>{ if(!signal.aborted && canvas.isConnected) focusCanvas(); });
      }
    } catch (reason) {
      if (signal.aborted) return;
      if ((!options.silent && !options.navigate && !options.search) || reason instanceof ApiError && [401, 403].includes(reason.status)) {
        if (reason instanceof ApiError && reason.status === 401) {
          sidebar.cache?.clear();
        } else if (reason instanceof ApiError && reason.status === 403) {
          const space = untrack(grant)?.space;
          const base = source().kind === 'workspace' && space
            ? `/api/spaces/${encodeURIComponent(space)}/explorer`
            : '/api/explorer';
          sidebar.cache?.delete(`${base}/bookmarks`);
          sidebar.cache?.delete(`${base}/launchers`);
        }
        setFolder(undefined);
        setGrant(undefined);
        setView(undefined);
        clearSelection();
      }
      setError(message(reason));
      lastFailed = () => void browse(path, options);
    } finally {
      if (request === controller) {
        request = undefined;
        setBusy(false);
        if (uploaded) onSettled(refreshUploaded);
      }
    }
  }
  const visit = (path: string, file?: Entry) => {
    if (task.busy() || (reading() && !closeViewer?.())) return;
    void browse(path, { navigate: true, ...(file && { focus: file }) });
  };
  function refresh(silent = false, keepSelection = false) {
    const query = search();
    void browse(directory(), { ...(query && { search: query }), silent, keepSelection });
  }
  function resetSearch() {
    setPhrase('');
    setFilter('all');
    clearSelection();
    if (search()) void browse(directory());
  }
  function step(delta: number) {
    const position = cursor() + delta;
    const path = trail()[position];
    if (path !== undefined && !task.busy() && (!reading() || closeViewer?.())) void browse(path, { navigate: true, position });
  }
  const exit = createMemo(() => props.nav.user?.role === 'admin' ? folder()?.exit : undefined);
  function home() {
    if (task.busy()) return;
    if (source().kind === 'root' || source().kind === 'host') props.returnHome();
    else visit('');
  }
  function up() {
    const parent = folder()?.parent;
    if (search()) { if (!reading() || closeViewer?.()) resetSearch(); }
    else if (parent != null) visit(parent);
    else {
      const target = exit();
      if (target) props.nav.navigate('files', target.path, target.kind);
    }
  }
  createEffect(() => ({path:directory(),target:source(),file:props.location.file}), ({path,target,file}) => {
    if (visited === path && opened === file) return;
    opened = file;
    const paths = untrack(trail);
    if (!paths.length || paths[untrack(cursor)] !== path) {
      const position = paths.lastIndexOf(path);
      if (position === -1) { setTrail([path]); setCursor(0); }
      else setCursor(position);
    }
    setPhrase('');
    setFilter('all');
    setSearch(undefined);
    changeCommand(undefined);
    setView(undefined);
    setFolder(undefined);
    void browse(path, file ? {focus:{path:file}} : {}, target);
  });
  createEffect(() => [selected().length, available().length] as const, ([count, max]) => {
    if (inputCheck) inputCheck.indeterminate = count > 0 && count < max;
  });
  function chooseAll(enabled: boolean) {
    setSelection(enabled ? new Set(available().map(item => item.path)) : new Set<string>());
  }
  function toggle(item: Entry, checked: boolean, extend: boolean) {
    if (command()?.kind === 'rename') setCommand(undefined);
    const rows = available();
    const begin = extend ? rows.findIndex(row => row.path === anchor) : -1;
    const end = rows.indexOf(item);
    const values = begin < 0 ? [item] : rows.slice(Math.min(begin, end), Math.max(begin, end) + 1);
    setSelection(previous => {
      const next = new Set(previous);
      for (const row of values) {
        if (checked) next.add(row.path);
        else next.delete(row.path);
      }
      return next;
    });
    if (begin < 0) anchor = item.path;
  }
  function selectItem(item: Entry, extend: boolean, additive = false) {
    if (task.busy()) return;
    setActivePath(item.path);
    if (!additive) setSelection(new Set<string>());
    if (!available().includes(item)) return;
    toggle(item, extend || !additive || !selection().has(item.path), extend);
  }
  function invoke(item: Entry) {
    if (task.busy()) return;
    if (item.directory && source().kind === 'root' && /^_projects\/project_[^/]+$/.test(item.path)) {
      props.nav.followProject?.(item.path.slice('_projects/project_'.length));
      props.nav.navigate('files', item.path, 'workspace');
    } else if (item.directory && source().kind === 'root' && item.path === '_users/user_' + props.nav.user?.id) {
      props.nav.navigate('files', item.path, 'user');
    } else if (item.directory) visit(item.path);
    else if (item.recordTable) showTable(item.recordTable);
    else setView(item);
  }
  function addUndo(step?: Undo) {
    setRedo([]);
    if (step) setUndo(stack => [...stack.slice(-19), step]);
  }
  function reverse() {
    const step = last();
    if (!step || !writable()) return;
    void task.createOperation(async signal => {
      await step.apply(signal);
      setUndo(stack => stack.slice(0, -1));
      if (step.redo) setRedo(stack => [...stack, step]);
      refresh(true);
      return step.label + 'を取り消しました。';
    });
  }
  function reapply() {
    const step = redo().at(-1);
    if (!step?.redo || !writable()) return;
    const repeat = step.redo;
    void task.createOperation(async signal => {
      const inverse = await repeat(signal);
      setRedo(stack => stack.slice(0, -1));
      if (inverse) setUndo(stack => [...stack.slice(-19), inverse]);
      refresh(true);
      return step.label + 'をやり直しました。';
    });
  }
  async function renameOne(item: {path:string; name:string}, name:string, signal:AbortSignal) {
    const current = source();
    await rename(current,item.path,name,signal);
    const step:Undo = {
      label:name + ' の名前変更',
      apply:next => rename(current,join(parent(item.path),name),item.name,next),
      redo:async next => { await rename(current,item.path,name,next); return step; },
    };
    addUndo(step);
  }
  function replaceNames(changes: Change[]) {
    if (!writable() || task.busy() || search()?.mode !== 'name') return;
    setReplacing(false);
    void task.createOperation(async signal => {
      let complete = 0;
      try {
        for (const row of changes) {
          signal.throwIfAborted();
          if (!mutableEntry(source(),row.path) || !available().some(item => item.path === row.path && item.name === row.name)) {
            throw new ApiError(409,'検索結果が変わりました。');
          }
          await renameOne(row,row.next,signal);
          complete++;
        }
      } catch (reason) {
        throw new ApiError(409,complete + '件変更済み。' + (changes[complete]?.name || '') +
          ' で停止しました。' + message(reason));
      } finally { refresh(true); }
      return complete + '件の名前を変更しました。';
    });
  }
  function nameAction(target: NameTarget, value: string) {
    const {kind}=target;
    if (command()!==target || target.root!==address(source(),directory()) ||
        (kind==='rename' && (!target.path || single()?.path!==target.path))) {
      throw new ApiError(409,'操作対象が変わりました。');
    }
    if (kind === 'path') {
      const path = scopedPath(source(), value);
      setCommand(undefined);
      visit(path);
      return;
    }
    if (kind === 'folder' || kind === 'file') {
      const current = folder();
      if (!current || !canCreate()) throw new ApiError(409, '保存先を確認してください。');
      // A new text file keeps an entered extension and defaults to .md
      // when the name has none, so typing over the initial name does not
      // leave an extensionless file behind.
      const name = kind === 'file' && !/\.[^.]+$/.test(value) ? value + '.md' : value;
      if (current.entries.some(entry => entry.name === name))
        throw new ApiError(409, '同名のファイルまたはフォルダがあります。');
      const location = props.location;
      return task.createOperation(async signal => {
        const directoryEntry = kind === 'folder';
        const create = directoryEntry ? mkdir : createText;
        const result = await create(location, name, signal);
        if (signal.aborted || command() !== target) return;
        setRedo([]);
        setCommand(undefined);
        // Publish only acknowledged writes. Preserve existing rows and their thumbnails.
        if (current !== folder() || !(result?.name === name ||
            (location.source.kind === 'storage' && result?.path === join(location.path,name)))) {
          refresh(true);
        } else {
          const entry: Entry = { name, path:join(location.path,name), directory:directoryEntry,
            shortcut:false, ...(result.modified_at && {modified:result.modified_at}),
            ...(directoryEntry ? {count:0} : {size:0}) };
          clearSelection();
          setFolder({...current, entries:[...current.entries,entry]});
          onSettled(() => {
            const index = entries().indexOf(entry);
            if (index >= 0) focusIndex(index);
          });
        }
        return '作成しました。';
      }, {inlineError:true});
    }
    if (!writable()) return;
    const item = single();
    setCommand(undefined);
    void task.createOperation(async signal => {
      if (item) await renameOne(item,value,signal);
      refresh(true);
      return '名前を変更しました。';
    });
  }
  // Deleting never asks for confirmation, whether it comes from the menu or the
  // Delete key. The result is reported in the bottom-left notice.
  function batch(action: 'move' | 'copy' | 'delete', destination?: string, items = selected()) {
    const current = source();
    if (!items.length || items.some(item => !mutableEntry(current, item.path)) ||
        (destination !== undefined && !writableFolder(current, destination)) || (action === 'delete' ? !removable() : !writable())) return;
    const names = items.length === 1 ? `「${items[0]?.name}」` : `${items.length}件`;
    const listed = folder();
    void task.createOperation(async signal => {
      const errors: string[] = [];
      const done = new Set<string>();
      for (const item of items) {
        signal.throwIfAborted();
        try {
          if (action === 'delete') addUndo(await remove(current, item, signal));
          else if (destination !== undefined) {
            try {
              addUndo(await transfer(current, item, destination, action === 'copy', false, signal));
            } catch (reason) {
              if (action !== 'move' || item.directory || current.kind === 'storage' || !(reason instanceof ApiError) ||
                  reason.status !== 409 || reason.code !== 'already_exists' || signal.aborted) throw reason;
              if (!window.confirm(`移動先に「${item.name}」があります。上書き後は元に戻せません。上書きしますか？`)) {
                throw new ApiError(409, '上書きせずに残しました。');
              }
              await transfer(current, item, destination, false, true, signal);
            }
          }
          done.add(item.path);
        } catch (reason) {
          errors.push(item.name + '　' + message(reason));
        }
      }
      const clip = clipboard();
      if (action === 'move' && clip?.action === 'move' && clip.items === items) {
        const remaining = items.filter(item => !done.has(item.path));
        setClipboard(remaining.length ? { action, items: remaining } : undefined);
      }
      // Transfers also change the destination folder's count when pasting
      // into a child from the source listing. Only deletes can skip refresh.
      if (!errors.length && action === 'delete' && !search() && listed && listed === folder()) {
        setFolder({ ...listed, entries: listed.entries.filter(entry => !done.has(entry.path)) });
        if (view() && done.has(view()!.path)) setView(undefined);
        clearSelection();
      } else if (destination && destination !== directory() && !search()) {
        void browse(directory(), { silent:true, restoreRow:destination });
      } else {
        refresh(true);
      }
      // A failure is reported alone so that its toast is not replaced by a success notice.
      if (errors.length) {
        task.setError((items.length > errors.length ? `${items.length - errors.length}件処理、` : '') +
          `${errors.length}件失敗　${errors.slice(0, 3).join(' ／ ')}`);
        return;
      }
      if (action === 'delete') return names + (current.kind === 'host' ? 'を削除しました' : 'をごみ箱へ移しました');
      return `${items.length}件を処理しました。`;
    });
  }
  function saveShortcut(launcher: boolean, bookmark?: Entry) {
    const accessInfo = grant();
    if (!accessInfo || !capable() || !props.nav.online || busy() || task.busy()) return;
    const item = bookmark || view() || active() || single();
    if (launcher && (!item || item.directory)) {
      task.setError('ランチャーに登録するファイルを選択してください。');
      return;
    }
    const name = launcher ? item!.name : bookmark?.name || directory().split('/').pop() || accessInfo.title;
    const path = address(source(), launcher ? item!.path : (bookmark?.path ?? directory()));
    const url = bookmarkUrl(source(), accessInfo, launcher);
    void task.createOperation(async signal => {
      const records = await checkedApi<{ bookmarks?: Entry[]; launchers?: Entry[] }>(url, { signal });
      const rows = launcher ? records.launchers : records.bookmarks;
      if (!rows) throw new ApiError(502, '登録一覧を取得できません。');
      if (rows.some(row => row.path === path)) return '登録済みです。';
      await checkedApi(url, { ...json('POST', { name, path }), signal });
      setRevision(n => n+1);
      return launcher ? 'ランチャーに登録しました。' : 'ブックマークに登録しました。';
    });
  }
  const [context, setContext] = createSignal<Context>();
  const [info, setInfo] = createSignal<Entry>();
  function paste(destination: string) {
    const clip = clipboard();
    if (!clip || !canCreate()) return;
    batch(clip.action, destination, clip.items);
  }
  function changeCover(item: Entry, clear: boolean) {
    if (!writable() || !['user','host'].includes(source().kind)) return;
    const path = address(source(), item.path);
    const url = '/api/explorer/folder-thumbnail';
    void task.createOperation(async signal => {
      if (clear) await checkedApi(url + '?folder_path=' + encodeURIComponent(path),{signal,method:'DELETE'});
      else await checkedApi(url,{...json('POST',{folder_path:address(source(),parent(item.path)),target_path:path}),signal});
      refresh(true);
      return clear ? 'サムネイル設定を解除しました。' : '親フォルダのサムネイルを変更しました。';
    });
  }
  // Downloads run in their own modal/background pill like uploads, so
  // they never lock focus, navigation, or other operations.
  function downloadSelection() {
    const file = single();
    if (file && !file.directory) downloads.start({ source: source(), items: [file] });
    else if (source().kind !== 'storage') downloads.start({ source: source(), items: selected() });
  }
  function copyText(text: string | Promise<string>, names = false) {
    if (task.busy()) return;
    void copyWithFeedback(text, names ? 'ファイル名をコピーしました' : 'パスをコピーしました',
      'クリップボードにコピーできませんでした。');
  }
  // Paths on the clipboard are the real file system paths, e.g. D:\Dev\...
  function copyEntries(items: Entry[], names: boolean) {
    const current = source();
    copyText(names ? items.map(row => row.name).join('\n') :
      Promise.all(items.map(row => systemPath(current, row.path))).then(rows => rows.join('\n')), names);
  }
  const actions = createMemo(() => {
    const item = context()?.item;
    const list: Action[] = [];
    const add = (key:string,label:string,run:()=>void) => list.push({key,label,run});
    if (item) {
      add('O','開く',() => invoke(item));
      if (!item.directory && !item.shortcut && !item.recordTable) fileAction(add,item,address(source(),item.path),context()!);
      if (capable() && !item.recordTable && !item.shortcut) add('F','ブックマークに登録',() => saveShortcut(false,item));
      if (available().includes(item)) {
        const items = selected().includes(item) ? selected() : [item];
        add('H','パスをコピー (Ctrl+P)',() => copyEntries(items,false));
        add('B','名前をコピー (Ctrl+Shift+P)',() => copyEntries(items,true));
        if (capable() && !item.directory) add('S','ランチャーに登録 (Ctrl+Shift+D)',() => saveShortcut(true,item));
      }
      if (selected().length && props.nav.online && (source().kind !== 'storage' || single() && !item.directory))
        add('L','ダウンロード',downloadSelection);
      if (writable() && mutableSelection() && single() === item) {
        if (['user','host'].includes(source().kind)) {
          if (group(item) === 'image') add('T','親フォルダのサムネに設定',() => changeCover(item,false));
          if (item.directory) add('U','サムネイル設定を解除',() => changeCover(item,true));
        }
        add('R','リネーム',() => setCommand('rename',item));
      }
      if (writable() && mutableSelection()) {
        if (canArchive()) {
          add('C','コピー',() => setClipboard({action:'copy', items:selected()}));
          add('A','圧縮',() => pack(false));
          if (selected().every(entry => group(entry) === 'archive')) add('E','展開',() => pack(true));
        }
        add('K','切り取り',() => setClipboard({action:'move', items:selected()}));
      }
    } else if (canCreate()) {
      add('N','新規フォルダ (F7)',() => setCommand('folder'));
      if (source().kind === 'workspace' && !directory()) add('B','レコード表を作成',()=>setNewTable(true));
      add('T','新規テキストファイル (Shift+F7)',() => setCommand('file'));
    }
    if (clipboard() && canCreate() && (!item?.directory || writableFolder(source(),item.path)) && !item?.shortcut && !item?.recordTable)
      add('P','貼り付け',() => paste(item?.directory ? item.path : directory()));
    if (item) {
      if (removable() && mutableSelection()) add('D','削除',() => batch('delete'));
      add('I','プロパティ',() => setInfo(item));
    } else {
      if (directory() !== '__drives__') {
        add('H','現在のパスをコピー',() => copyText(systemPath(source(),directory())));
      }
      if (writable() && last()) add('Z','元に戻す (Ctrl+Z)',reverse);
      if (writable() && redo().length) add('Y','やり直す (Ctrl+Y)',reapply);
      add('R','更新',() => refresh());
    }
    return list;
  });
  function showMenu(event: MouseEvent, item?:Entry) {
    if (event.defaultPrevented || task.busy() || busy() || document.querySelector('dialog[open]')) return;
    event.preventDefault();
    incremental.reset();
    if (item) {
      const button = (event.currentTarget as Element).querySelector<HTMLElement>('[data-open]');
      button?.focus({preventScroll:true});
      if (!selection().has(item.path)) selectItem(item,false);
    }
    setContext({x:event.clientX,y:event.clientY,...(item && {item})});
  }
  function pack(extract: boolean) {
    void task.createOperation(async signal => {
      await archive(props.location, selected(), extract, signal);
      setRedo([]);
      refresh(true);
      return extract ? '展開しました。' : '圧縮しました。';
    });
  }
  onSettled(() => {
    const protect = () => !task.busy();
    const release = props.nav.registerGuard(protect);
    const quickKey = (event:KeyboardEvent) => {
      if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented ||
          event.isComposing || event.keyCode===229 || event.getModifierState('AltGraph') ||
          (event.code!=='KeyA' && event.key.toLowerCase()!=='a') || !collection()) return;
      const modal=document.querySelectorAll('dialog[open]');
      if (!quick() && (modal.length>1 || (modal.length===1 && !view()))) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat || quick() || task.busy()) return;
      origin=document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
      setQuick(true);
    };
    const nextMatch = (event: KeyboardEvent) => {
      if (props.nav.route.section !== 'files' || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
          !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.getModifierState('AltGraph') ||
          (event.key.toLowerCase() !== 'j' && event.code !== 'KeyJ') ||
          reading() || task.busy() || document.querySelector('dialog[open]')) return;
      const target = event.target;
      if (target instanceof Element && target.closest('input:not([data-file-selection]),select,textarea,[contenteditable],[data-files-sidebar],[data-memo-pad],[role=listbox],[aria-haspopup=listbox]')) return;
      if (incremental.next()) {
        event.preventDefault();
        event.stopPropagation();
      }
    };
    window.addEventListener('keydown', nextMatch, true);
    const downloadKey = (event: KeyboardEvent) => {
      if (props.nav.route.section !== 'files' || !event.shiftKey || event.altKey || event.defaultPrevented) return;
      const target = event.target;
      const primary = event.ctrlKey || event.metaKey;
      const shortcut = primary && (event.key.toLowerCase() === 'l' || event.code === 'KeyL' || event.keyCode === 76);
      const inList = target === window || target === document || target === document.body || target === canvas ||
        (target instanceof Element && canvas.contains(target) && !!target.closest('[role=list],[data-file-selection]'));
      const alternate = !primary && event.key === 'Enter' && inList;
      if (!shortcut && !alternate) return;
      if (shortcut) event.preventDefault();
      if (event.repeat || event.isComposing || event.keyCode === 229 || event.getModifierState('AltGraph') ||
          !props.nav.online || reading() || document.querySelector('dialog[open]')) return;
      if (target instanceof Element && (target.closest('select,textarea,[contenteditable],[aria-haspopup=listbox],[role=listbox],[data-files-sidebar],[data-memo-pad]') ||
          (target.closest('input') && !(target.matches('input[data-file-selection]') && canvas.contains(target))))) return;
      const row = active();
      if (selected().length) downloadSelection();
      else if (inList && row && available().includes(row)) {
        if (!row.directory) downloads.start({ source: source(), items: [row] });
        else if (source().kind !== 'storage') downloads.start({ source: source(), items: [row] });
      } else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', downloadKey, true);
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.getModifierState('AltGraph')) return;
      const mod = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      const editing = event.target instanceof HTMLElement && event.target.closest('input,select,textarea,[contenteditable],[aria-haspopup=listbox],[role=listbox]');
      const modal = document.querySelector('dialog[open]');
      if (mod && !event.altKey && (key === 'n' || event.code === 'KeyN')) {
        event.preventDefault();
        if (!modal && !reading() && !editing && !event.repeat && canCreate()) setCommand(event.shiftKey ? 'file' : 'folder');
        return;
      }
      if (mod && !event.altKey && key === 'd' && (!modal || (view() && event.target instanceof Node && modal.contains(event.target)))) {
        event.preventDefault();
        if (!event.repeat) saveShortcut(event.shiftKey);
        return;
      }
      if (modal || reading()) return;
      // The bookmark tree owns plain arrows. Alt+arrows belong to Files even
      // at a history boundary, where the browser would otherwise leave Files.
      if (!mod && event.altKey && !event.shiftKey && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        if (props.nav.route.section !== 'files' || editing ||
            event.target instanceof Element && event.target.closest('[data-memo-pad]')) return;
        event.preventDefault();
        step(event.key === 'ArrowLeft' ? -1 : 1);
        return;
      }
      if (task.busy()) return;
      if (event.key === 'Delete') {
        if (mod || event.altKey || event.shiftKey || event.repeat || command() || context() || view() ||
            props.nav.route.section !== 'files' || !removable()) return;
        const target = event.target instanceof Element && event.target !== document.body ? event.target : document.activeElement;
        // Only the list's own selection checkboxes are exempt from the input guard.
        if (!target || target.closest('[contenteditable]')) return;
        const inList = canvas.contains(target) &&
          (target.matches('input[data-file-selection]') || (!editing && target.closest('[data-open],[role=list]')));
        if (target !== canvas && target !== document.body && !inList) return;
        const items = keyTargets(target);
        if (!items.length || !items.every(item => mutableEntry(source(), item.path))) return;
        event.preventDefault();
        batch('delete', undefined, items);
        return;
      }
      // Copy, cut and paste also work from a focused row and from a row's checkbox.
      const listCheckbox = event.target instanceof HTMLInputElement && event.target.matches('[data-file-selection]') &&
        canvas.contains(event.target);
      if (mod && !event.altKey && !event.shiftKey && (key === 'c' || key === 'x' || key === 'v') &&
          (!editing || listCheckbox) && !(event.target instanceof Element && event.target.closest('[data-files-sidebar],[data-memo-pad]'))) {
        if (key === 'v') {
          if (clipboard() && canCreate()) {
            event.preventDefault();
            if (!event.repeat) paste(directory());
          }
          return;
        }
        const items = keyTargets(event.target);
        const picked = window.getSelection();
        const text = !!picked?.toString() && !(picked.anchorNode && !!canvas.querySelector('[role=list]')?.contains(picked.anchorNode));
        if (items.length && items.every(item => mutableEntry(source(), item.path)) && writable() &&
            (key === 'x' || canArchive()) && !text) {
          event.preventDefault();
          if (!event.repeat) setClipboard({ items, action: key === 'x' ? 'move' : 'copy' });
        }
        return;
      }
      if (event.repeat && (['F2','F5','F7','Enter'].includes(event.key) ||
          (mod && ['p','z','y','i','u','v'].includes(key)))) {
        if (!editing) event.preventDefault();
        return;
      }
      if (!mod && event.altKey && !event.shiftKey && ['q','e'].includes(key) && showCollectionChrome()) {
        event.preventDefault();
        showSidebar(key === 'e' ? 'launchers' : 'bookmarks');
        return;
      }
      if (event.target === searchField && !event.altKey && !event.shiftKey) {
        if (mod && key === 's' && mode() === 'filter') {
          event.preventDefault();
          closeSearch();
          return;
        }
        if ((mod && (key === 'f' || key === 's')) || (!mod && key === 'f3')) {
          event.preventDefault();
          if (search()) resetSearch();
          setMode(key === 's' || source().kind === 'storage' ? 'filter' : 'name');
          setRegex(false);
          searchField.select();
          return;
        }
      }
      if (event.key === 'Escape' && !mod && !event.altKey && !event.shiftKey && (!editing || listCheckbox) && cutPaths()) {
        setClipboard(undefined);
      }
      if (editing || event.target instanceof Element && event.target.closest('[data-files-sidebar],[data-memo-pad]')) return;
      const plain = !event.altKey && !mod;
      const simple = plain && !event.shiftKey;
      const commandKey = mod && !event.altKey && !event.shiftKey;
      const focused = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-position]') : null;
      const current = (focused ? entries()[Number(focused.dataset.position)] : active()) ?? entries()[0];
      const index = current ? entries().indexOf(current) : -1;
      const offset = event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? -1 :
        event.key === 'ArrowDown' || event.key === 'ArrowRight' ? 1 :
        event.key === 'PageDown' ? pageRows() : event.key === 'PageUp' ? -pageRows() : 0;
      const edge = event.key === 'Home' || event.key === 'End';
      const listFocus = !(event.target instanceof Element) || !event.target.closest('button,a') ||
        !!event.target.closest('[data-open]');
      // Ctrl+up/down moves focus like plain up/down without changing the
      // selection, so Ctrl can stay held while toggling rows with Ctrl+Space.
      // Ctrl+left/right keeps switching Project/User Files.
      const ctrlVertical = mod && !event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown');
      if (commandKey && (event.key === ' ' || event.code === 'Space') && current && available().includes(current)) {
        if (!event.repeat) toggle(current, !selection().has(current.path),false);
      }
      else if (current && listFocus && (plain || ctrlVertical || (edge && mod && event.shiftKey && !event.altKey)) && (offset || edge)) {
        focusIndex(edge ? event.key === 'Home' ? 0 : entries().length - 1 : index + offset, event.shiftKey);
      }
      else if (simple && current && listFocus && event.key === 'Enter') invoke(current);
      else if (plain && event.key === 'F5' && event.shiftKey) refresh();
      else if (simple && event.key === 'Escape') clearSelection(true);
      else if (!mod && !event.shiftKey && event.altKey && event.key === 'ArrowUp') up();
      else if (!mod && !event.shiftKey && event.key === 'Backspace') step(-1);
      else if (event.ctrlKey && event.altKey && !event.shiftKey && !event.metaKey && key === 'h') {
        if (!event.repeat) home();
      }
      else if ((simple && event.key === 'F3') || (commandKey && (key === 'f' || key === 's'))) {
        const filterOnly = key === 's' || source().kind === 'storage';
        if (filterOnly && search()) resetSearch();
        setMode(filterOnly ? 'filter' : 'name');
        setRegex(false);
        openSearch();
      }
      else if (plain && (event.key === ':' || event.key === ';')) setTile(event.key === ':');
      else if (simple && (event.key === 'F8' || event.key === 'F9')) {
        setOrder(event.key === 'F8' ? 'name' : 'modified');
        setDescending(event.key === 'F9');
      }
      else if (plain && event.key === 'F7' && canCreate()) setCommand(event.shiftKey ? 'file' : 'folder');
      else if (commandKey && key === 'a') chooseAll(true);
      else if (commandKey && (key === 'i' || key === 'u') && writable() && canArchive() && mutableSelection()) {
        if (!event.repeat && (key === 'i' || selected().every(item => group(item) === 'archive'))) pack(key === 'u');
      }
      else if (mod && !event.altKey && key === 'p') {
        const row = active();
        const items = selected().length ? selected() : row && available().includes(row) ? [row] : [];
        if (!items.length) return;
        if (!event.repeat) copyEntries(items,event.shiftKey);
      }
      else if (commandKey && key === 'z' && last() && writable()) reverse();
      else if (mod && !event.altKey && ((!event.shiftKey && key === 'y') || (event.shiftKey && key === 'z')) &&
        redo().length && writable()) reapply();
      else if (simple && event.key === 'F2' && writable() && current && mutableEntry(source(), current.path) && available().includes(current)) {
        selectItem(current,false);
        setCommand('rename',current);
      }
      else if (plain && event.key.length === 1 && ![' ', '?'].includes(event.key) && listFocus && !busy()) incremental.append(event.key);
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', quickKey, true);
    window.addEventListener('keydown', shortcut);
    return () => { incremental.reset(); request?.abort(); enrichment?.abort(); release(); window.removeEventListener('keydown',nextMatch,true); window.removeEventListener('keydown',downloadKey,true); window.removeEventListener('keydown',quickKey,true); window.removeEventListener('keydown', shortcut); };
  });

  type BookmarkTarget=NonNullable<ReturnType<typeof collection>>;
  let readPanel: (() => BookmarkPanel | undefined) | undefined;
  function visibleBookmarks(target:BookmarkTarget, rows:Bookmark[]) {
    const root=sourceRoot(target.source);
    return rows.filter(row=>isFolder(row) || (target.source.kind==='workspace' && !!target.access.space) ||
      row.path===root || row.path.startsWith(root+'/'));
  }
  function quickMenu(target:BookmarkTarget) {
    const url=bookmarkUrl(target.source,target.access);
    const panel=readPanel?.();
    const current=panel?.url===url ? panel : undefined;
    const initial=current && visibleBookmarks(target,current.rows);
    async function load(signal:AbortSignal) {
      try {
        const reply=await checkedApi<{bookmarks:Bookmark[]}>(url,{signal});
        if (!Array.isArray(reply.bookmarks)) throw new ApiError(502,'ブックマークを取得できません。');
        signal.throwIfAborted();
        if (!current) return visibleBookmarks(target,reply.bookmarks);
        // Keep DOM identity for unchanged entries, including the Esc return target.
        const previous=new Map(current.rows.map(row=>[row.id,row]));
        const rows=reply.bookmarks.map(row=>{
          const old=previous.get(row.id);
          return old && old.name===row.name && old.path===row.path && old.kind===row.kind &&
            old.parent_id===row.parent_id && old.sort_order===row.sort_order ? old : row;
        });
        if (initial && rows.length===current.rows.length && rows.every((row,i)=>row===current.rows[i])) return initial;
        current.replace(rows);
        return visibleBookmarks(target,rows);
      } catch (reason) {
        if (!signal.aborted && reason instanceof ApiError && [401,403].includes(reason.status)) current?.replace([]);
        throw reason;
      }
    }
    let latest:Promise<Bookmark[]>;
    return <QuickBookmarks dismiss={dismissQuick} initial={initial} load={signal=>latest=load(signal)}
      execute={(item,signal)=>openBookmark(target,item,signal,latest)}/>;
  }
  async function openBookmark(target:BookmarkTarget,item:Bookmark,signal:AbortSignal,latest:Promise<Bookmark[]>) {
    // The menu is immediately navigable. Verify membership and path access
    // concurrently before committing a navigation, even if /info wins the race.
    const [rows,info]=await Promise.all([latest,
      checkedApi<{is_directory:boolean;name:string}>('/api/explorer/info?path='+encodeURIComponent(item.path),{signal})]);
    if (!rows.includes(item)) throw new ApiError(409,'ブックマークが変更されました。');
    if(signal.aborted || task.busy())return;
    if ((command() || shell.querySelector('[data-files-sidebar] form')) &&
        !window.confirm('入力中の名前やパスを破棄して移動しますか？')) { dismissQuick(); return; }
    if (view() && capable() && info.is_directory && item.path.replaceAll('\\','/')===address(source(),directory())) {
      if(!closeViewer?.()) { dismissQuick(); return; }
      origin=undefined;
      setQuick(false);
      onSettled(focusCanvas);
      return;
    }
    const accepted=navigateBookmark({
      nav:props.nav, source:target.source, detached:!capable() || !!view(), visit, focusCanvas:()=>{},
    },item,info.is_directory,info.name);
    if (accepted===false) { dismissQuick(); return; }
    origin=undefined;
    setQuick(false);
    onSettled(focusCanvas);
  }

  return <div class={css.columns} ref={shell}>
    <Show when={quick() && collection()} keyed>{target => untrack(()=>quickMenu(target))}</Show>
    <Show when={showCollectionChrome() && pinned()}>
      <Bookmarks launchers={pinned() === 'launchers'} source={collection()?.source} access={collection()?.access}
        bindPanel={read=>{readPanel=read;return ()=>{if(readPanel===read)readPanel=undefined;};}}
        sidebar={sidebar} nav={props.nav} detached={detachedKind() || (!!collection() && !capable())}
        online={props.nav.online} path={directory()} revision={revision()} focusCanvas={focusCanvas}
        focusOnMount={()=>{const value=focusSidebar;focusSidebar=false;return value;}}
        change={showSidebar} takeDragged={() => { const value = dragged; dragged = []; return value; }}
        close={closeSidebar} visit={visit}/>
      <PanelSplit class={treeStyle.handle} storageKey="aoitalk:panel-width:files-bookmarks" label="ブックマーク欄の幅"
        variable="--bookmark-tree-width" min={160} max={480} reserve={420} />
    </Show>
    <div ref={canvas} tabindex="-1" class={css.pane} data-dragging={dragging() ? "true" : undefined}
    onContextMenu={event => {
      if (event.target instanceof Element && event.target.closest('[role="list"],[data-empty]')) showMenu(event);
    }}
    onDragOver={event => {
      event.preventDefault();
      if (!reading() && canCreate() && !uploads.busy() && event.dataTransfer?.types.includes('Files')) setDragging(true);
    }}
    onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }}
    onDrop={event => {
      event.preventDefault();
      setDragging(false);
      if (!reading() && canCreate() && !uploads.busy() && event.dataTransfer) {
        const items = captureDrop(event.dataTransfer);
        if (items) uploads.start({ items, target: props.location });
      }
    }}>
    <div class={css.breadcrumb}>
      <button title="ホーム（Ctrl＋Alt＋H）" aria-keyshortcuts="Control+Alt+h" aria-label="ホーム" class="icon" disabled={task.busy()} onClick={home}>
        <Glyph name="home"/>
      </button>
      <button class="icon" aria-label="戻る" title="戻る（Backspace / Alt＋←）" disabled={task.busy() || !cursor()}
        onClick={() => step(-1)}><Glyph name="prev"/></button>
      <button class="icon" aria-label="進む" title="進む（Alt＋→）" disabled={task.busy() || cursor() + 1 >= trail().length}
        onClick={() => step(1)}><Glyph name="next"/></button>
      <button class="icon" aria-label="上の階層" title="上の階層（Alt＋↑）" disabled={task.busy() || (folder()?.parent == null && !exit())}
        onClick={up}><Glyph name="up"/></button>
      <div class={css.crumbs}>
        <button onClick={() => visit(source().kind === 'host' ? '__drives__' : '')}>{grant()?.title || '保存先'}</button>
        <For each={crumbs()}>{part => <>
          <Glyph name="next" size={14}/><button title={part.name} onClick={() => visit(part.path)}>{part.name}</button>
        </>}</For>
      </div>
      <button class="icon" title="パスを入力" aria-label="パスを入力" disabled={task.busy()} onClick={() => setCommand('path')}>
        <Glyph name="edit"/>
      </button>
      <Show when={showCollectionChrome()}>
        <button title="ランチャー（Alt＋E）" aria-label="ランチャー" class="icon" aria-expanded={pinned()==='launchers'?'true':'false'} onClick={() => pinned()==='launchers'?closeSidebar():showSidebar('launchers')}><Glyph name="launch"/></button>
        <button title="ブックマーク（Alt＋Q）・クイックランチャー（Alt＋A）" aria-label="ブックマークを開閉" class="icon" aria-expanded={pinned()==='bookmarks'?'true':'false'} onClick={() => pinned()==='bookmarks'?closeSidebar():showSidebar('bookmarks')}><Glyph name="bookmark"/></button>
      </Show>
      <span class={css.spacer}/>
      <Show when={!reading()}>
      <Show when={showCreateTools()} fallback={
        <Show when={source().kind === 'user' || source().kind === 'workspace'}>
          {/* Match the four create/upload slots so permission and list reads don't move the sidebar toggles. */}
          <For each={['folderPlus', 'textPlus', 'upload', 'folderUpload'] as const}>{name =>
            <button class="icon" disabled aria-hidden="true" style={{visibility:'hidden'}}><Glyph name={name}/></button>}
          </For>
        </Show>
      }>
        <button class="icon" title="新しいフォルダ（F7）" aria-label="フォルダ" onClick={() => setCommand('folder')}><Glyph name="folderPlus"/></button>
        <button class="icon" title="新しいテキスト（Shift＋F7）" aria-label="テキスト" onClick={() => setCommand('file')}><Glyph name="textPlus"/></button>
        <UploadButton compact upload={setUploads} disabled={!canCreate() || uploads.busy()}/>
        <Show when={canArchive()}><UploadButton compact folder disabled={!canCreate() || uploads.busy()} upload={setUploads}/></Show>
      </Show>
      <button class="icon" title="検索と絞り込み（Ctrl＋F / Ctrl＋S）" aria-label="検索と絞り込み"
        aria-expanded={findOpen()?'true':'false'} onClick={()=>findOpen()?closeSearch():openSearch()}><Glyph name="search"/></button>

      <div class={css.segments}>
        <button type="button" title="一覧" aria-label="一覧" aria-pressed={tile() ? 'false' : 'true'}
          onClick={() => setTile(false)}><Glyph name="list"/></button>
        <button type="button" title="サムネイル" aria-label="サムネイル" aria-pressed={tile() ? 'true' : 'false'}
          onClick={() => setTile(true)}><Glyph name="grid"/></button>
      </div>
      </Show>
    </div>
    <Show when={command()?.kind === 'rename' ? undefined : command()} keyed>{target =>
      <NameField command={target.kind} initial={target.initial}
        close={() => setCommand(undefined)} submit={name => nameAction(target, name)}/>}</Show>
    <div class={css.pane} hidden={reading()}>
    <form class={css.tools} hidden={!findOpen()} onKeyDown={event => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Enter' && event.repeat) event.preventDefault();
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      event.stopPropagation();
      closeSearch();
    }} onSubmit={event => {
      event.preventDefault();
      const q = phrase().trim();
      const method = mode();
      if (method !== 'filter' && q) void browse(directory(), { search: { q, mode: method, regex: regex() } });
      if (!q && search()) resetSearch();
    }}>
      <div class={css.find}>
        <input ref={searchField} type="search" aria-label="ファイルを検索" placeholder={mode() === 'filter' ? 'このフォルダを絞り込み…' : '配下を検索…'}
          value={phrase()} onInput={event => {
            setPhrase(event.currentTarget.value);
            if (mode() === 'filter') clearSelection();
            if (!event.currentTarget.value && search()) resetSearch();
          }}/>
        <button class="icon" type="submit" aria-label="検索" title="検索"><Glyph name="search"/></button>
      </div>
      <Show when={source().kind !== 'storage'}>
        <Choice label="検索範囲" value={mode()} onChange={value => {
          setMode(value as ReturnType<typeof mode>);
          setRegex(false);
          if (search()) void browse(directory());
        }} options={[
          {value:'filter',label:'このフォルダ',icon:'projects'},
          {value:'name',label:'配下の名前',icon:'files'},
          ...(['user','workspace'].includes(source().kind) ? [{value:'content',label:'配下の本文',icon:'docs' as const}] : []),
        ]}/>
        <Show when={mode() !== 'filter' && source().kind !== 'remote'}>
          <label><input type="checkbox" checked={regex()} onChange={event => setRegex(event.currentTarget.checked)}/>正規表現</label>
        </Show>
      </Show>
      <Show when={source().kind === 'user' || source().kind === 'workspace'}>
        <button type="button" class="outline" disabled={!props.nav.online || task.busy()} onClick={() => setMeaning(true)}>意味検索</button>
      </Show>
      <Show when={search()?.mode === 'name' && writable() && available().length}>
        <button type="button" class="outline" onClick={() => setReplacing(true)}>名前を置換</button>
      </Show>
      <Choice label="種類" value={filter()} options={Object.entries(labels).map(([value,label])=>({value,label}))}
        onChange={value => { setFilter(value as Selection); clearSelection(); }}/>
      <Show when={search() || phrase() || filter() !== 'all'}><button type="button" onClick={resetSearch}>解除</button></Show>
      <span class={css.spacer}/>
      <button class="icon" type="button" title="検索を閉じる（Esc）" aria-label="検索を閉じる" onClick={closeSearch}><Glyph name="close"/></button>
    </form>
    <div class={css.headings}>
      <input ref={inputCheck} data-file-selection type="checkbox" aria-label="すべて選択" disabled={!available().length}
        checked={!!available().length && available().length === selected().length}
        onChange={event => chooseAll(event.currentTarget.checked)}/>
      <For each={['name','modified','size'] as Order[]}>{column =>
        <button aria-label={{ name: '名前順', modified: '更新日時順', size: 'サイズ順' }[column]}
          onClick={() => { setOrder(column); setDescending(order() === column ? !descending() : column !== 'name'); }}>
          {{ name: '名前', modified: '更新日時', size: 'サイズ' }[column]}
          <Show when={order() === column}>{descending() ? ' ↓' : ' ↑'}</Show>
        </button>}
      </For>
    </div>
    <Show when={entries().length} fallback={
      <div class={css.empty} data-empty role="status"><Glyph name="folder" size={42}/>
        {busy() ? '読み込み中…' : error() ? '' : search() || phrase() || filter() !== 'all' ?
          '条件に一致するファイルはありません。' : 'このフォルダは空です。'}
      </div>
    }>
      <WindowList items={entries()} bindCursor={(focus,page) => { focusRow = focus; pageRows = page; }} tile={tile()} caption label="ファイル一覧" reset={directory() + filter() + tile() + order() + phrase()}
        render={item => {
          // Each window row is keyed by its immutable entry. Only media needs thumbnail state.
          const kind = group(item);
          const enriched = () => item.directory ? folderDetails().get(item) ?? item : item;
          const preview = () => item.directory
            ? tile() && !!enriched().preview
            : !!item.preview || kind === 'image' || kind === 'video';
          const modified = when(item.modified);
          const detail = () => item.recordTable ? (item.count ?? 0) + '行' : item.directory ? (enriched().count === undefined ? '—' : enriched().count + '件') : size(item.size);
          const editing = () => command()?.kind === 'rename' && command()?.path === item.path ? command() : undefined;
          return <div class={tile() ? css.card : css.row} onContextMenu={e => showMenu(e,item)} data-selected={selection().has(item.path) ? "true" : undefined}
            data-cut={cutPaths()?.has(item.path) ? 'true' : undefined}
            data-drop={dropTarget() === item.path ? 'true' : undefined}
            draggable={!editing() && !item.shortcut && !item.recordTable && (capable() || writable() && mutableEntry(source(),item.path)) ? "true" : "false"}
            onDragStart={event => {
              if (!event.dataTransfer || (!capable() && !writable()) || !available().includes(item)) { event.preventDefault(); return; }
              dragged = selection().has(item.path) ? selected() : [item];
              event.dataTransfer.setData('application/x-aoitalk-file-selection','files');
              event.dataTransfer.effectAllowed = writable() ? 'copyMove' : 'copy';
            }}
            onDragEnd={() => { dragged = []; setDropTarget(''); }}
            onDragOver={event => {
              if (!canDrop(item) || !event.dataTransfer) return;
              event.preventDefault();
              event.stopPropagation();
              event.dataTransfer.dropEffect = 'move';
              setDropTarget(item.path);
            }}
            onDragLeave={event => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropTarget('');
            }}
            onDrop={event => {
              if (!dragged.length) return;
              event.preventDefault();
              event.stopPropagation();
              if (canDrop(item)) batch('move',item.path,dragged);
              dragged = []; setDropTarget('');
            }}
            onClick={event => {
              if (event.target instanceof HTMLInputElement) return;
              incremental.reset();
              if (event.detail === 0) invoke(item);
              else {
                event.currentTarget.querySelector<HTMLButtonElement>('[data-open]')?.focus({preventScroll:true});
                selectItem(item, event.shiftKey, event.ctrlKey || event.metaKey);
              }
            }}
            onDblClick={event => {
              if (!(event.target instanceof HTMLInputElement) && !event.ctrlKey && !event.metaKey && !event.shiftKey) invoke(item);
            }}>
          <input data-file-selection type="checkbox" aria-label={item.name + ' を選択'} checked={selection().has(item.path)}
            disabled={item.shortcut || !!item.recordTable || directory() === '__drives__' || task.busy()}
            onClick={event => toggle(item, event.currentTarget.checked, event.shiftKey)}/>
          <button data-open hidden={!!editing()} onFocus={() => setActivePath(item.path)} title={item.path} aria-label={item.name} aria-pressed={selection().has(item.path) ? 'true' : 'false'}>
            <span class={css.illustration} data-kind={kind}>
              {preview() ? <Thumbnail source={source()} entry={enriched()} tile={tile()}/> : <Glyph size={tile() ? 46 : 21} name={kind}/>}
            </span>
            <span><b>{item.name}</b>
              <small hidden={!search() || tile()}>{search() && !tile() ? item.snippet || item.path : ''}</small>
            </span>
          </button>
          <Show when={editing()} keyed>{target =>
            <div class={css.renameCell}>
              <span class={css.illustration} data-kind={kind}><Glyph size={tile() ? 46 : 21} name={kind}/></span>
              <NameField command="rename" initial={target.initial} selectStem={!item.directory}
                close={() => setCommand(undefined)} submit={name => nameAction(target, name)}/>
            </div>}
          </Show>
          <time hidden={tile()}>{modified}</time>
          <small hidden={tile()}>{detail()}</small>
        </div>;
        }}/>
    </Show>
    <div class={css.bottom}>
      <span>{entries().length}件</span>
      <Show when={clipboard()}>{clip =>
        <button disabled={!canCreate()} onClick={() => paste(directory())}>{clip().items.length}件を{clip().action === 'copy' ? 'コピー' : '移動'}（Ctrl＋V）</button>}
      </Show>
      <Show when={folder()?.truncated}><span>一部の結果のみ表示しています。</span></Show>
      <Show when={grant() && !grant()?.write}><span><Glyph name="lock"/>読み取り専用</span></Show>
      <Show when={busy()}><span role="status">読み込み中…</span></Show>
      <span class={css.spacer}/>
      <Show when={last()}>{step => <button disabled={!writable()} onClick={reverse} title={step().label + 'を取り消す（Ctrl＋Z）'}>
        <Glyph name="undo"/>元に戻す</button>}</Show>
      <Show when={redo().length > 0}><button disabled={!writable()} onClick={reapply} title="やり直す（Ctrl＋Y）">やり直す</button></Show>

    </div>
    </div>
    <Show when={replacing() && search()}>{query =>
      <ReplaceNames query={query()} rows={available().filter(item => mutableEntry(source(),item.path))} truncated={!!folder()?.truncated}
        close={() => setReplacing(false)} submit={replaceNames}/>}
    </Show>
    <Show when={grant() && source().kind === 'workspace' && (newTable() || tableId())} keyed>{key =>
      <Loading fallback={<p role="status">表を開いています…</p>}>
        <Records nav={props.nav} project={source().id} writable={writable()}
          tableId={typeof key === 'string' ? key : undefined}
          refresh={() => refreshTables(v=>v+1)} created={id => { setNewTable(false);showTable(id); }}
          close={() => { if (newTable()) setNewTable(false); else closeTable(); }}/>
      </Loading>}
    </Show>
    <Show when={meaning()}>
      <Meaning location={props.location} initial={phrase()} close={() => setMeaning(false)} visit={visit}/>
    </Show>
    <Show when={context()}>{point =>
      <ItemMenu context={point()} actions={actions()} close={() => setContext(undefined)}/>}
    </Show>
    <Show when={info()}>{item =>
      <Properties item={item()} source={source()} close={() => setInfo(undefined)}/>}
    </Show>
    <Show when={view()}>{item =>
      <FileViewer bindClose={fn=>{closeViewer=fn;}} item={item()} files={entries()} source={source()} write={editorWritable(source(),item().path,actor,!!grant()?.write)} online={props.nav.online} registerGuard={props.nav.registerGuard}
        close={() => {
          setView(undefined);
          onSettled(focusCanvas);
          if (props.location.file) props.nav.navigate('files',address(source(),directory()),source().kind);
        }} select={setView} refresh={() => refresh(true)}/>}</Show>
  </div></div>;
}
