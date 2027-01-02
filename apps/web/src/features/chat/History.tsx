import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { ComboBox } from '../../shell/ComboBox';
import type { ScreenProps } from '../../platform';
import type { ChatRow } from '../work/api';
import { createWorkList, grouped, residentRow, Start, Summary, surfaces } from '../work/List';
import list from '../work/List.module.css';
import { Resume } from '../work/Status';
import { Choice } from '../../Choice';
import { showContextMenu } from '../../shell/layers';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, json, message } from '../../platform';
import { type Conversation, historyPath, path, title } from './conversation';
import { readRoom, roomChanges, unreadIn } from '../notifications/rooms';
import { Glyph } from './MessageBody';
import type { ChatMode } from './mode';
import { NewPeopleChat } from './People';
import { GroupFaces } from './person';
import { persona } from '../../shell/persona';
import style from './chat.module.css';

interface Entry extends Conversation {
  unavailable?: boolean;
  session_id?: string;
  snippet?: string;
  message_id?: string | null;
}
interface Page {
  conversations: Entry[];
  next_offset?: number | null;
  has_more?: boolean;
}

export interface HistoryRow {
  unavailable?:boolean;
  section:'work'|'desk'|'chat';
  work?:ChatRow;
  unread?:boolean;
  group?:boolean;
  id:string;
  session:string;
  message:string | undefined;
  title:string;
  /** Character slug when the conversation has no title of its own. */
  untitled?:string | undefined;
  snippet:string;
  pin:boolean;
  status:string;
  state:Conversation['history_status'];
  project:string;
  activity:number;
  started:number;
}

/** Keep only visible data and navigation targets. Preserve both the row and the
 * list identity when a reload returns the same history in a new JSON object. */
export function historyRows(previous:HistoryRow[], incoming:Entry[], append = false):HistoryRow[] {
  const old = new Map(previous.map(row => [row.id,row]));
  const next = append ? new Map(old) : new Map<string,HistoryRow>();
  for (const entry of incoming) {
    const id = entry.id;
    const before = old.get(id);
    const when = entry.last_activity || entry.session_start;
    const status = entry.history_status === 'needs_attention' ? '要確認' :
      entry.history_status === 'working' ? '処理中' : entry.history_status === 'ready' ? '準備完了' :
      entry.is_unread ? '未読' : '';
    const row:HistoryRow = {
      id, section:'chat', unread:!!entry.is_unread, group:!!entry.is_group_chat, session:entry.session_id ?? id, message:entry.message_id ?? undefined, title:title(entry),
      untitled:entry.title?.trim() ? undefined : entry.character_name || undefined,
      snippet:entry.snippet || '', pin:!!entry.is_pinned, status, unavailable:!!entry.unavailable,
      state:entry.history_status, project:entry.project_id ?? '',
      activity:Date.parse(when ?? '') || 0, started:Date.parse(entry.session_start ?? '') || 0,
    };
    const unchanged = before && before.session === row.session && before.message === row.message &&
      before.title === row.title && before.untitled === row.untitled && before.snippet === row.snippet && before.pin === row.pin &&
      before.state === row.state && before.project === row.project && before.activity === row.activity &&
      before.group === row.group && before.started === row.started && before.status === row.status && before.unread === row.unread && before.unavailable === row.unavailable;
    next.set(id, unchanged ? before : row);
  }
  const rows = [...next.values()];
  return rows.length === previous.length && rows.every((item,index) => previous[index] === item) ? previous : rows;
}

const statuses = {all:'すべて',ready:'準備完了',needs_attention:'要確認',working:'処理中'} as const;
type HistoryFilter = keyof typeof statuses;
const filterKey = 'aoitalk-chat-history-status';
const viewKey = 'aoitalk-chat-history-view';

function readSetting(key:string) {
  try { return localStorage.getItem(key) ?? ''; } catch { return ''; }
}

function saveSetting(key:string,value:string) {
  try { localStorage.setItem(key,value); } catch { /* Storage is optional. */ }
}

// Reuse the locale's comparator across history refreshes and rail remounts.
const compareHistoryIds = new Intl.Collator().compare;
function ordered(rows:HistoryRow[],byProject:boolean,names:Map<string,string>) {
  const sorted = rows.toSorted((a,b) => Number(b.pin) - Number(a.pin) || b.activity - a.activity ||
    b.started - a.started || compareHistoryIds(b.id,a.id));
  if (!byProject) return {rows:sorted,labels:new Map<string,string>()};
  const groups = new Map<string,{label:string;rows:HistoryRow[]}>();
  for (const row of sorted) {
    const key = row.pin ? 'pinned' : !row.project ? 'none' : names.has(row.project) ? 'project:' + row.project : 'unknown';
    const label = row.pin ? 'ピン留め' : !row.project ? 'プロジェクトなし' : names.get(row.project) ?? '不明なプロジェクト';
    const group = groups.get(key) ?? {label,rows:[]};
    group.rows.push(row);
    groups.set(key,group);
  }
  const labels = new Map<string,string>();
  const grouped = [...groups.values()].flatMap(group => {
    const first = group.rows[0];
    if (first) labels.set(first.id,group.label + ' ・ ' + group.rows.length);
    return group.rows;
  });
  return {rows:grouped,labels};
}

type Action = 'pin' | 'rename' | 'delete' | 'copy';
type Target = { row: HistoryRow; button: HTMLButtonElement; x: number; y: number };
function RowMenu(props: {target:Target; close:()=>void; act:(action:Action)=>void; disabled:boolean}) {
  let menu!:HTMLDialogElement;
  const options = createMemo(()=>[
    ['pin', 'P', props.target.row.pin ? 'ピン留めを解除' : 'ピン留め'],
    ['rename', 'E', '名前を変更'],['copy', 'C', '会話IDをコピー'],['delete', 'D', '削除'],
  ] as const);
  const buttons=()=>[...menu.querySelectorAll<HTMLButtonElement>('button:enabled')];
  onSettled(()=>{
    const dismiss = showContextMenu(menu);
    const {x,y,button}=props.target;
    menu.style.left = Math.max(8,Math.min(x,innerWidth-menu.offsetWidth-8))+'px';
    menu.style.top = Math.max(8,Math.min(y,innerHeight-menu.offsetHeight-8))+'px';
    buttons()[0]?.focus();
    return ()=>{ dismiss(); if(button.isConnected && document.activeElement===document.body) button.focus({preventScroll:true}); };
  });
  return <dialog ref={menu} aria-label="会話履歴の操作" class={style.historyMenu}
    onCancel={e=>{e.preventDefault();props.close();}}
    onKeyDown={e=>{
      if(e.isComposing || e.keyCode===229 || e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented) return;
      const items=buttons();
      const current=items.indexOf(document.activeElement as HTMLButtonElement);
      if (['ArrowUp','ArrowDown','Home','End'].includes(e.key)) {
        e.preventDefault();
        items[e.key==='Home'?0:e.key==='End'?items.length-1:(current+items.length+(e.key==='ArrowUp'?-1:1))%items.length]?.focus();
        return;
      }
      const target=items.find(item=>item.dataset.key===e.key.toUpperCase());
      if(target) {e.preventDefault();if(!e.repeat)target.click();}
    }}>
    <For each={options().filter(([action])=>action!=='delete'||props.target.row.section==='chat')}>{([action,key,name])=>
      <button class={action==='delete'?style.danger:''} disabled={action!=='copy' && props.disabled}
        data-key={key} aria-label={name} aria-keyshortcuts={key} onClick={()=>props.act(action)}>
        {name}<kbd>{key}</kbd>
      </button>}
    </For>
  </dialog>;
}

export function History(props: {
  screen:ScreenProps;
  visit:(section:string,id?:string)=>void;
  character:()=>void;
  selected: string;
  current: (action: 'pin' | 'rename' | 'delete')=>void;
  deleted: (session:string)=>void;
  open: (id?: string, message?: string) => void;
  close: () => void;
  reload: number;
  online: boolean;
  /** Lists only this mode's conversations. Without it the list holds every conversation. */
  mode?: ChatMode | undefined;
}) {
  let history!: HTMLElement;
  const [text, setText] = createSignal('');
  const query = createMemo(() => text().trim());
  const [entries, setEntries] = createSignal<HistoryRow[]>([]);
  const [status,setStatus] = createSignal<HistoryFilter>(() => {
    const saved = readSetting(filterKey);
    return Object.hasOwn(statuses,saved) ? saved as HistoryFilter : 'all';
  });
  const [byProject,setByProject] = createSignal(() => readSetting(viewKey) === 'project');
  const [filtersOpen,setFiltersOpen] = createSignal(false);
  let filterButton!:HTMLButtonElement;
  const [names,setNames] = createSignal(new Map<string,string>());
  const [projectError,setProjectError] = createSignal('');
  // Untitled conversations fall back to the character slug; show the character's name instead.
  const [characterNames,setCharacterNames] = createSignal<Record<string,string>>({});
  const needsNames = createMemo(() => persona.available && props.online && entries().some(row => !!row.untitled));
  createEffect(() => needsNames(), needed => {
    if (!needed) return;
    const request = new AbortController();
    void api<{character_options?:{slug:string;name:string}[]}>('/api/characters',{signal:request.signal}).then(data => {
      if (request.signal.aborted) return;
      setCharacterNames(Object.fromEntries((data?.character_options ?? []).map(row => [row.slug,row.name])));
    }).catch(() => { /* The slug stays. */ });
    return () => request.abort();
  });
  const shownTitle = (row:HistoryRow) => (row.untitled && characterNames()[row.untitled]) || row.title;
  const unified = () => !!props.screen.work;
  const [surface,setSurface]=createSignal('all');
  const [project,setProject]=createSignal('');
  const [retry,setRetry]=createSignal(0);
  const [now,setNow]=createSignal(Date.now());
  const work=createWorkList(()=>props.screen,query,project,retry);
  const activeFilters=()=>status()!=='all' || byProject() || surface()!=='all' || !!project();
  const historyMode=():ChatMode|undefined=>surface()==='agent'?'agent':surface()==='character'?'character':props.mode;
  const includes=(kind:string)=>surface()==='all' || surface()===kind || kind==='chat' && !!historyMode();
  const selected=(row:HistoryRow)=>{
    const {section,id}=props.screen.route;
    return row.section==='chat' ? row.session===props.selected :
      section===row.section && (section==='desk' || id===row.session || id===row.work?.card_id);
  };
  function visit(row:HistoryRow) {
    if(row.section==='chat') props.open(row.session,row.message);
    else props.visit(row.section,row.session || undefined);
  }
  const visible = createMemo(() => {
    if (unified()) {
      const rows:HistoryRow[]=[];
      if (includes('work')) rows.push(...work.rows());
      if (includes('chat')) rows.push(...entries());
      if (includes('desk') && residentRow.title.toLowerCase().includes(query().toLowerCase())) rows.push(residentRow);
      const filtered=rows.filter(row=>(!project() || row.project===project()) && (status()==='all' || row.state===status()));
      const result=ordered(filtered,byProject() && !query(),names());
      return byProject() && !query() ? result : grouped(result.rows);
    }
    const rows = status() === 'all' ? entries() : entries().filter(row => row.state === status());
    return query() ? {rows,labels:new Map<string,string>()} : ordered(rows,byProject(),names());
  });
  /** Loaded rows on screen after search and filters, deduplicated by conversation. */
  const visibleUnread = () => {
    const bySession = new Map<string,HistoryRow>();
    for (const row of visible().rows) {
      if (row.unavailable || row.section === 'desk' || !(row.unread || unreadIn(row.session) > 0)) continue;
      const key = row.section + ':' + row.session;
      if (!bySession.has(key)) bySession.set(key,row);
    }
    return [...bySession.values()];
  };
  const [next, setNext] = createSignal<number | undefined>();
  const [isBusy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  let active: AbortController | undefined;
  const [target,setTarget]=createSignal<Target>();
  const [editing,setEditing]=createSignal<HistoryRow>();
  const [draft,setDraft]=createSignal('');
  const [writing,setWriting]=createSignal(false);
  const [markingRead,setMarkingRead]=createSignal(false);
  const [creating,setCreating] = createSignal(false);
  const [feedback,setFeedback]=createSignal('');
  const changes=new AbortController();
  let rename:HTMLInputElement | undefined;
  let locked=false;
  onSettled(()=>()=>changes.abort());
  function show(row:HistoryRow,button:HTMLButtonElement,x?:number,y?:number) {
    if (locked || editing() || row.section==='desk') return;
    const rect=button.getBoundingClientRect();
    button.focus({preventScroll:true});
    setTarget({row,button,x:x||rect.left,y:y||rect.bottom});
    setFeedback('');
  }
  async function change(row:HistoryRow,action:Action,value?:string) {
    if (locked) return;
    setTarget();
    if (action==='copy') {
      try { await navigator.clipboard.writeText(row.session); setFeedback('会話IDをコピーしました。'); }
      catch { setFeedback('会話IDをコピーできませんでした。'); }
      return;
    }
    if (!props.online || !(row.section==='work'
      ? work.rows().some(entry=>entry.id===row.id && entry.pin===row.pin)
      : entries().includes(row))) { setFeedback('会話の状態を再確認してください。');return; }
    if (row.section==='chat' && row.session===props.selected && !value) { props.current(action);return; }
    if (action==='rename' && !value) {
      setDraft(shownTitle(row));
      setEditing(row);
      onSettled(()=>{rename?.focus();rename?.select();});
      return;
    }
    if(action==='delete' && !window.confirm('「'+shownTitle(row)+'」を削除しますか？ 会話履歴も削除されます。'))return;
    locked=true;
    setWriting(true);
    try {
      const signal=changes.signal;
      if(row.section==='work') {
        const store=props.screen.work!;
        const chat=await store.api.patch(row.session,action==='pin'?{pinned:!row.pin}:{title:value!});
        if(!signal.aborted) {
          store.apply({type:'chat.changed',chat});
          if(action==='rename') finishRename();
        }
        return;
      }
      if(action==='delete') {
        await api(path(row.session),{method:'DELETE',signal});
        if(!signal.aborted) props.deleted(row.session);
      } else {
        const update=action==='pin'?{is_pinned:!row.pin}:{title:value};
        const result=await api<{session:Conversation}>(path(row.session),{...json('PUT',update),signal});
        if(result.session?.id!==row.session) throw new ApiError(409,'会話の変更を確認できませんでした。');
      }
      if(!signal.aborted){if(action==='rename')finishRename();setRetry(n=>n+1);}
    } catch(reason){if(!changes.signal.aborted)setFeedback(message(reason));}
    finally {locked=false;if(!changes.signal.aborted)setWriting(false);}
  }
  function finishRename() {
    const id=editing()?.id;
    setEditing();
    setDraft('');
    onSettled(()=>document.getElementById('history-title-'+id)?.closest('button')?.focus({preventScroll:true}));
  }
  function Rename() {
    return <form class={style.rename} onSubmit={e=>{
      e.preventDefault();
      const row=editing();
      if(row && draft().trim()) void change(row,'rename',draft().trim());
    }}>
      <input required ref={rename} aria-label="会話履歴のタイトル" maxlength={255}
        value={draft()} onInput={e=>setDraft(e.currentTarget.value)}
        disabled={writing()} onKeyDown={e=>{
          if(e.key==='Enter' && (e.isComposing || e.keyCode===229)) e.preventDefault();
          if(e.key==='Escape' && !e.isComposing && e.keyCode!==229){e.preventDefault();e.stopPropagation();finishRename();}
        }}/>
      <button disabled={writing() || !draft().trim()} type="submit" aria-label="保存" title="保存"><Glyph icon="check"/></button>
      <button disabled={writing()} type="button" onClick={finishRename} aria-label="取消" title="取消"><Icon name="close"/></button>
    </form>;
  }
  let pageRequest = false;

  async function load(controller: AbortController, q: string, offset: number, mode: ChatMode | undefined) {
    const signal = controller.signal;
    const scope: Record<string,string> = mode ? { mode } : {};
    try {
      if (q) {
        const search = await api<{ results: Entry[] }>(`${historyPath}/search?${new URLSearchParams({ q, limit: '50', ...scope })}`, { signal });
        if (!signal.aborted) setEntries(previous => historyRows(previous, search.results.filter(row => row.session_id)));
      } else {
        const params = new URLSearchParams({ limit: '50', offset: String(offset), ...scope });
        const result = await api<Page>(`${historyPath}?${params}`, { signal });
        if (!signal.aborted) {
          setEntries(previous => historyRows(previous,result.conversations,offset > 0));
          if (result.has_more && result.next_offset != null && result.next_offset > offset) {
            setNext(result.next_offset);
          } else setNext(undefined);
        }
      }
    } catch (reason) {
      if (!signal.aborted) {
        if (import.meta.env.DEV && reason instanceof ApiError && reason.status===404 && new URLSearchParams(location.search).get('fake')==='1') {
          setEntries([]);
          return;
        }
        if (reason instanceof ApiError && [401,403].includes(reason.status)) {
          setEntries([]);
          setNext(undefined);
        }
        setError(message(reason));
      }
    } finally {
      if (!signal.aborted) {
        setBusy(false);
        pageRequest = false;
      }
    }
  }

  createEffect(() => ({ q: query(), reload: props.reload, posts: roomChanges(), retry: retry(), online: props.online, mode: historyMode() }),
    ({ q, online, mode }, previous) => {
      pageRequest = false;
      // The other mode's rows never stay on screen while this mode's list loads.
      if (previous?.q !== q || previous?.mode !== mode) setEntries([]);
      setNext(undefined);
      setError('');
      setBusy(online);
      if (!online) return;
      const controller = active = new AbortController();
      let delay: number | undefined;
      if (q) delay = window.setTimeout(() => void load(controller, q, 0, mode), 240);
      else void load(controller, q, 0, mode);
      return () => {
        clearTimeout(delay);
        controller.abort();
      };
    });

  createEffect(() => ({enabled:(byProject() || unified() && (filtersOpen() || !!project())) && props.online,retry:retry()}), ({enabled}) => {
    setProjectError('');
    setNames(new Map());
    if (!enabled) return;
    const controller = new AbortController();
    void api<{projects:{id:string;name:string}[]}>('/api/projects',{signal:controller.signal}).then(data => {
      if (!controller.signal.aborted) setNames(new Map(data.projects.map(p => [p.id,p.name])));
    }).catch(reason => { if (!controller.signal.aborted) setProjectError(message(reason)); });
    return () => controller.abort();
  });

  onSettled(() => {
    function adjacent(event:KeyboardEvent) {
      if (history.closest('[hidden],[inert]') || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented ||
        event.isComposing || event.keyCode === 229 || !['ArrowUp','ArrowDown'].includes(event.key) ||
        document.querySelector('dialog[open]') || event.target instanceof Element &&
          event.target.closest('[role=menu],[role=listbox],[role=combobox],[data-memo-pad],select')) return;
      const rows = visible().rows.filter(row=>!row.unavailable);
      const index = rows.findIndex(selected);
      const down = event.key === 'ArrowDown';
      const target = rows[index < 0 ? (down ? 0 : rows.length-1) : index + (down ? 1 : -1)];
      if (!target) return;
      event.preventDefault();
      visit(target);
      reveal(target.id);
    }
    window.addEventListener('keydown',adjacent);
    return () => window.removeEventListener('keydown',adjacent);
  });
  createEffect(unified,enabled=>{
    if (!enabled) return;
    const tick=window.setInterval(()=>setNow(Date.now()),30000);
    return ()=>clearInterval(tick);
  });

  function more() {
    const offset = next();
    if (!active || active.signal.aborted || pageRequest || !offset || query()) return;
    pageRequest = true;
    setBusy(true);
    setError('');
    void load(active, '', offset, historyMode());
  }

  let held:number|undefined;
  let originX=0, originY=0;
  let suppressClick=false;
  function cancelHold(){clearTimeout(held);held=undefined;}
  onSettled(()=>cancelHold);
  // Keep the order and shortcuts over the full list, but mount only pages near the viewport.
  const pageSize=16;
  const pages=createMemo(()=>{
    const rows=visible().rows;
    if (!unified() || rows.length<=pageSize*2 || !window.IntersectionObserver) return [rows];
    return Array.from({length:Math.ceil(rows.length/pageSize)},(_,i)=>rows.slice(i*pageSize,(i+1)*pageSize));
  });
  const [jumpTo,setJumpTo]=createSignal('');
  function reveal(id:string,focus=false) {
    setJumpTo(id);
    onSettled(()=>{
      const button=document.getElementById('history-title-'+id)?.closest('button');
      button?.scrollIntoView?.({block:'nearest'});
      if (focus) button?.focus({preventScroll:true});
    });
  }
  function Batch(batch:{rows:HistoryRow[]; index:number}) {
    let block!:HTMLDivElement;
    const [near,setNear]=createSignal(untrack(()=>batch.index===0));
    const [focused,setFocused]=createSignal(false);
    const mounted=createMemo(()=>near() || focused() || pages().length===1 ||
      batch.rows.some(row=>row.id===jumpTo() || row.id===editing()?.id || row.id===target()?.row.id || selected(row)));
    const height=()=>batch.rows.length*52 + batch.rows.filter(row=>visible().labels.has(row.id)).length*35;
    onSettled(()=>{
      if (!window.IntersectionObserver || !untrack(unified)) return;
      const observer=new IntersectionObserver(([entry])=>setNear(!!entry?.isIntersecting),
        {root:block.parentElement,rootMargin:'480px 0px'});
      observer.observe(block);
      return ()=>observer.disconnect();
    });
    return <div ref={block} style={{display:'flow-root',height:mounted()?undefined:height()+'px'}}
      onFocusIn={()=>setFocused(true)} onFocusOut={()=>setFocused(false)}>
      <Show when={mounted()}><For each={batch.rows} keyed={row => row.id}>{row => <>
        <Show when={visible().labels.get(row().id)}>{label => <h3 class={style.groupTitle}>{label()}</h3>}</Show>
        <div class={[style.entryWrap,unified() && list.wrap]}>
        <Show when={!row().unavailable} fallback={<div class={list.unavailable}>この会話は開けません</div>}>
        <Show when={editing()?.id === row().id} fallback={<>
        <button type="button" class={[style.entry,unified() && list.entry]} data-session={row().id}
          aria-current={selected(row()) ? 'page' : undefined}
          onPointerDown={e=>{
            cancelHold();
            suppressClick=false;
            if(e.pointerType==='mouse' || row().section==='desk') return;
            const {currentTarget,clientX,clientY}=e;
            originX=clientX; originY=clientY;
            held=window.setTimeout(()=>{
              if(!currentTarget.isConnected) return;
              suppressClick=true;
              show(row(),currentTarget,clientX,clientY);
            },500);
          }} onPointerMove={e=>{if(held!==undefined && Math.hypot(e.clientX-originX,e.clientY-originY)>8) cancelHold();}} onPointerCancel={cancelHold} onPointerUp={cancelHold}
          onContextMenu={e=>{e.preventDefault();cancelHold();if(!suppressClick)show(row(),e.currentTarget,e.clientX,e.clientY);}}
          onKeyDown={e=>{
            if(!e.isComposing && !e.repeat && (e.key==='ContextMenu' || e.key==='F10' && e.shiftKey)) {
              e.preventDefault();show(row(),e.currentTarget);
            }
          }}
          onClick={e=>{if(!suppressClick || !e.detail) visit(row()); suppressClick=false;}}>
          <Show when={unified()} fallback={<>
          <span class={style.entryStatus} data-status={row().state || (row().status ? 'unread' : 'idle')}
            role={row().status ? 'img' : undefined} aria-label={row().status || undefined} title={row().status || undefined}>
            <Show when={row().status === '準備完了'} fallback={
              <Show when={row().status === '処理中'} fallback={
                <Show when={row().status === '要確認'} fallback={
                  <Show when={row().status === '未読'} fallback={<Icon name="conversations" />}>
                    <Show when={unreadIn(row().session)} fallback={<span class={style.unreadDot} />}>{count => <b class={style.unreadCount}>{count()}</b>}</Show>
                  </Show>
                }>
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 4v.1"/></svg>
                </Show>
              }><Icon name="reload" /></Show>
            }><Glyph icon="check" /></Show>
          </span>
          <span class={style.entryContent}>
            <span class={style.entryTitle}><Show when={row().group}><GroupFaces session={row().session}/></Show>
              <Show when={row().pin}><span aria-label="ピン留め中" title="ピン留め中" role="img"><Glyph icon="pin" /></span></Show>
              <span id={'history-title-'+row().id} title={shownTitle(row())}>{shownTitle(row())}</span>
            </span>
            <Show when={row().snippet}>
              <span class={style.entrySub}><span title={row().snippet}>{row().snippet}</span></span>
            </Show>
          </span>
          </>}><Summary row={row()} title={shownTitle(row())} now={now()} paused={props.screen.work?.paused()}/></Show>
        </button>
        <Show when={row().section!=='desk'}>
        <button type="button" class={[style.entryMenu,unified() && list.entryMenu]} aria-label="履歴項目の操作" title="履歴項目の操作" aria-describedby={'history-title-'+row().id}
          onClick={e => show(row(),e.currentTarget)}><Glyph icon="more" /></button>
        </Show>
        </>}><Rename/></Show>
        </Show>
        </div>
      </>}</For></Show>
    </div>;
  }
  function refresh(){
    if(isBusy() || work.busy() || props.screen.work?.loading()) return;
    setRetry(n=>n+1);
    void props.screen.work?.reload();
  }
  async function markVisibleRead() {
    if (markingRead() || writing() || !props.online) return;
    const targets = visibleUnread();
    if (!targets.length) return;
    const signal = changes.signal;
    setMarkingRead(true);
    setFeedback('');
    try {
      const results = await Promise.allSettled(targets.map(async row => {
        if (row.section === 'work') {
          const store = props.screen.work;
          if (!store) throw new ApiError(409,'仕事の状態を再確認してください。');
          const chat = await store.api.patch(row.session,{read:true});
          if (!signal.aborted) store.apply({type:'chat.changed',chat});
          return row;
        }
        await api(`${path(row.session)}/read`,{method:'POST',signal});
        return row;
      }));
      if (signal.aborted) return;
      const done = targets.filter((_,index) => results[index]?.status === 'fulfilled');
      const failed = targets.length - done.length;
      const readSessions = new Set(done.filter(row => row.section === 'chat').map(row => row.session));
      if (readSessions.size) {
        // Only conversations the server confirmed stay read; failures keep their unread mark for a retry.
        setEntries(rows => rows.map(row => readSessions.has(row.session)
          ? {...row,unread:false,status:row.status === '未読' ? '' : row.status} : row));
        for (const session of readSessions) readRoom(session,false);
      }
      if (failed) setFeedback(failed + '件を既読にできませんでした。未読のまま残っています。');
    } finally {
      if (!signal.aborted) setMarkingRead(false);
    }
  }
  return <section ref={history} class={[style.history,unified() && list.history]} aria-label="会話履歴" id="chat-history">
    <div class={style.historyHead}>
      <Show when={unified()} fallback={<>
      <h1>チャット</h1>
      <button data-new-chat class="icon" title="新しい会話" aria-label="新しい会話" onClick={() => props.open()}><Icon name="add" /></button>
      <button type="button" class="icon" title="人を選んで会話を作る" aria-label="人を選んで会話を作る" aria-haspopup="dialog"
        disabled={!props.online} onClick={() => setCreating(true)}><Icon name="people" /></button>
      </>}>
        {/* The shell's new-conversation shortcut still goes directly to a blank thread. */}
        <button hidden data-new-chat onClick={()=>props.open()}/>
        <Start online={props.online} character={props.character} people={()=>setCreating(true)} ordinary={()=>props.open()} visit={props.visit}/>
        <button class={list.view} title="カンバンで見る" onClick={()=>props.visit('board')}>
          <Icon name="tasks"/>カンバン
        </button>
      </Show>
      <button ref={filterButton} class="icon" aria-label="履歴の表示設定"
        title={!activeFilters() ? '履歴の表示設定' : '履歴の表示設定（絞り込み・分類中）'}
        data-filter-active={activeFilters() ? '' : undefined}
        aria-expanded={filtersOpen() ? 'true' : 'false'} aria-controls="chat-history-filters"
        onClick={() => setFiltersOpen(open => !open)}><Icon name="filter" /></button>
      <button type="button" class="icon" aria-label="表示中の未読を既読にする" title="表示中の未読を既読にする"
        disabled={!props.online || markingRead() || writing() || isBusy() || work.busy() || props.screen.work?.loading() || !visibleUnread().length}
        onClick={() => void markVisibleRead()}><Icon name="check" /></button>
      <RefreshOnReturn blocked={!props.online || isBusy() || work.busy() || props.screen.work?.loading()} run={refresh}/>
      <button class={['icon', style.closeRail]} onClick={() => props.close()} aria-label="履歴を閉じる" title="履歴を閉じる">
        <Icon name="close" />
      </button>
    </div>

    <Show when={props.screen.work?.paused() ?? work.rows().some(row=>row.work?.paused)}><Resume screen={props.screen}/></Show>
    <Show when={creating()}>
      <NewPeopleChat online={props.online} close={() => setCreating(false)} created={id => {
        setCreating(false);
        setRetry(n => n + 1);
        props.open(id);
      }} />
    </Show>

    <label class={style.search}>
      <Icon name="search" />
      <input type="search" name="conversation-query" autocomplete="off" aria-label="会話を検索" placeholder={unified()?"題名・本文を検索":"タイトル・本文を検索…"}
        value={text()} onInput={e => setText(e.currentTarget.value)} />
    </label>
    <div class={[style.filters,unified() && list.filters]} id="chat-history-filters" hidden={!filtersOpen()} onKeyDown={e => {
      if (e.key === 'Escape' && !e.defaultPrevented && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        setFiltersOpen(false);
        filterButton.focus();
      }
    }}>
      <Show when={unified()}>
        <Choice label="チャットの種類" value={surface()} options={surfaces} onChange={setSurface}/>
        <ComboBox label="プロジェクトで絞り込み" value={project()} change={setProject}
          options={[{value:'',label:'すべてのプロジェクト'}, ...Array.from(names(),([value,label])=>({value,label}))]}/>
      </Show>
      <Choice label="履歴の状態で絞り込み" value={status()} onChange={value => {
        setStatus(value as HistoryFilter);
        saveSetting(filterKey,value);
      }} options={Object.entries(statuses).map(([value,label]) => ({value,label}))}/>
      <button aria-label="プロジェクト別に表示" title="プロジェクトごとにまとめて表示" aria-pressed={byProject() ? 'true' : 'false'}
        disabled={!!query()} onClick={() => {
          const next = !byProject();
          setByProject(next);
          saveSetting(viewKey,next ? 'project' : 'timeline');
        }}>プロジェクト別</button>
    </div>
    <Show when={projectError()}><p role="alert">{projectError()}</p></Show>
    <Show when={feedback()}><p role="status">{feedback()}</p></Show>
    <Show when={target()} keyed>{item=>
      <RowMenu target={item} disabled={!props.online || writing() || item.row.section==='chat' && item.row.state==='working'}
        close={()=>setTarget()} act={action=>void change(item.row,action)} />}
    </Show>
    <Show when={editing() && !visible().rows.some(row=>row.id===editing()?.id)}><Rename/></Show>
    <div class={style.list} onKeyDown={e=>{
      if (e.defaultPrevented || e.isComposing || e.altKey || !['ArrowUp','ArrowDown','Home','End'].includes(e.key)) return;
      const id=(e.target as HTMLElement).dataset.session;
      const rows=visible().rows.filter(row=>!row.unavailable);
      const i=rows.findIndex(row=>row.id===id);
      if(i<0) return;
      e.preventDefault();
      const next=rows[e.key==='Home'?0:e.key==='End'?rows.length-1:i+(e.key==='ArrowDown'?1:-1)];
      if(next) reveal(next.id,true);
    }} aria-busy={isBusy() || work.busy() ? 'true' : 'false'}>
      <Show when={unified() && props.online && visible().rows.length && (work.busy() || props.screen.work?.loading() && !props.screen.work.chats().length)}>
        <p class={style.statusText} role="status">履歴を取得中…</p>
      </Show>
      <Show when={unified() && !props.online && visible().rows.length}><p role="status">オフラインです。前回の一覧を表示しています。</p></Show>
      <Show when={includes('work') && (work.error() || props.screen.work?.error())}>{reason=>
        <div role="alert">{reason()} <button onClick={refresh}>再試行</button></div>}
      </Show>
      <Show when={includes('chat') && error()}>
        <div role="alert">{error()} <button class="outline" onClick={() => setRetry(n => n + 1)}>再試行</button></div>
      </Show>
      <Show when={!visible().rows.length && !(includes('chat') && error()) && !(includes('work') && (work.error() || props.screen.work?.error()))}>
        <p class={style.statusText} role="status">
          {!props.online ? 'オフラインです' : isBusy() || work.busy() || props.screen.work?.loading() ? '履歴を取得中…' : query() || activeFilters() ? '一致する会話はありません'
            : props.mode === 'character' ? `${persona.noun}との会話はまだありません` : '会話はまだありません'}
        </p>
      </Show>
      <For each={pages()} keyed={false}>{(rows,i)=><Batch rows={rows()} index={i}/>}</For>
      <Show when={includes('work') && work.more()}>
        <button class={style.more} disabled={work.busy() || !props.online} onClick={()=>void work.next()}>
          {work.busy()?'取得中…':'以前の仕事を読み込む'}
        </button>
      </Show>
      <Show when={includes('chat') && next() && !query()}>
        <button class={style.more} disabled={isBusy()} onClick={more}>{isBusy() ? '取得中…' : 'さらに読み込む'}</button>
      </Show>
    </div>
  </section>;
}
