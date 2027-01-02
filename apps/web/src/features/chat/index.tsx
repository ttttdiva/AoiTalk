import { createEffect, createMemo, createSignal, lazy, Loading, onSettled, Show, untrack, type Component } from 'solid-js';

import type { ScreenProps } from '../../platform';
import type { Ticket } from './Research';
import { History } from './History';
import { Thread, type Draft } from './Thread';
import { createTools } from './tools';
import { type ChatMode, saveMode, storedMode } from './mode';
import { persona, type RoomTurn } from '../../shell/persona';
import { PanelSplit } from '../../shell/PanelSplit';
import { TooltipLayer } from '../../shell/Tooltip';
import { Icon } from '../../Icon';
import style from './chat.module.css';

const loadRoom = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
  Object.values(import.meta.glob<{default:Component<{owner:string; session?:string|undefined; standalone:boolean; back:()=>void; page?:ScreenProps;
    turn?:()=>RoomTurn|undefined}>}>('../companion/Companion.tsx'))[0];
const Room = loadRoom && lazy(loadRoom);

type ChatProps = ScreenProps & { pane?:Component<ScreenProps & {openList?:(()=>void)|undefined}> };

export default function Screen(props: ChatProps) {
  const allowed = () => !!Room && props.capabilities?.profile === 'personal' && !!props.user?.id;
  // The popped-out window is the room alone. In the main window the room stands beside the chat.
  const popped = () => props.route.section === 'chat' && props.route.sub === 'companion-window';
  return <Show keyed when={popped() && allowed() && props.user?.id}
    fallback={<AgentChat {...props} companion={allowed()}/>}>{owner =>
      <Loading fallback={<div role="status">部屋を開いています…</div>}>
        {Room && <Room owner={owner} session={props.route.id} standalone page={props}
          back={() => props.navigate('chat',props.route.id)}/>}
      </Loading>}
  </Show>;
}

function AgentChat(props: ChatProps & {companion:boolean}) {
  const [research,setResearch] = createSignal(new Map<string,Ticket>());
  const taskKey = (actor:string,session:string) => JSON.stringify([actor,session]);
  function remember(ticket: Ticket) {
    setResearch(previous => new Map(previous).set(taskKey(ticket.actor,ticket.session),ticket));
  }
  function finish(actor:string,session:string,id:string) {
    setResearch(previous => {
      const key = taskKey(actor,session);
      if (previous.get(key)?.id !== id) return previous;
      const next = new Map(previous);
      next.delete(key);
      return next;
    });
  }
  const [revision, setRevision] = createSignal(0);
  let workspace!: HTMLDivElement;
  const [wide,setWide] = createSignal(false);
  const [pinned,setPinned] = createSignal(true);
  const [drawer,setDrawer] = createSignal(false);
  // The conversation column beside the room can be put away so the room takes the width.
  const [chatHidden,setChatHidden] = createSignal(false);
  function showRoomChat(value:boolean) {
    setChatHidden(!value);
    try { localStorage.setItem('aoitalk-room-chat-collapsed',String(!value)); } catch { /* Storage disabled. */ }
  }
  const listRoute = createMemo(() => props.route.section==='work' && !props.route.id && !!props.work);
  const listOnly = createMemo(() => !wide() && listRoute());
  const docked = createMemo(() => wide() && (pinned() || listRoute()));
  const rail = createMemo(() => listRoute() || (wide() ? pinned() : drawer()));
  function showRail(value:boolean) {
    if (listRoute() && !value) props.navigate('work','new');
    if (wide()) {
      setPinned(value);
      try { localStorage.setItem('aoitalk-chat-history-collapsed',String(!value)); } catch { /* Storage disabled. */ }
    } else setDrawer(value);
    if (!value) onSettled(()=>workspace.querySelector<HTMLButtonElement>(
      'button[aria-controls="chat-history"],button[aria-label="一覧を開く"],button[aria-label="チャット一覧を表示"]')?.focus({preventScroll:true}));
  }
  const normal = () => props.route.section === 'chat';
  const selected = createMemo(() => normal() ? props.route.id ?? '' : '');
  const actor = () => props.user?.id ?? '';
  // The agent / character switch exists only where characters do (the personal profile).
  const switchable = () => !!createTools && props.capabilities?.profile === 'personal' && !!actor();
  // Character mode is the room: it is the chat with the character standing beside it, so the
  // history, the switch, model, character, memory and state stay where they are.
  const roomView = createMemo(() => normal() && props.companion && props.route.sub === 'companion');
  const [chosen,setChosen] = createSignal<{actor:string;mode:ChatMode}>();
  const remembered = () => {
    const pick = chosen();
    return pick && pick.actor === actor() ? pick.mode : storedMode(actor());
  };
  const mode = createMemo((): ChatMode | undefined => {
    if (!switchable()) return undefined;
    return roomView() ? 'character' : remembered();
  });
  const [turn,setTurn] = createSignal<RoomTurn>();
  /** A message searched for while the room is open: the route keeps saying it is the room. */
  const [jump,setJump] = createSignal<{session:string;message:string}>();
  /** A conversation just created by sending from the room: its first answer is still to be heard. */
  let fresh: string | undefined;
  const thread = createMemo(() => ({ id: selected(), actor: actor(), mode: mode() }));
  // Original files and drafts never enter localStorage, cross-tab events or the URL.
  // Keep them across conversation changes only for this mounted, authenticated screen.
  const drafts = new Map<string, Draft>();
  let currentAction: ((action:'pin'|'rename'|'delete')=>void) | undefined;
  let switching = false;
  let locked = false;

  function keepMode(next: ChatMode) {
    saveMode(actor(), next);
    setChosen({actor:actor(),mode:next});
  }
  /** The switch: a draft is discarded only after the same confirmation as leaving the chat. */
  function changeMode(next: ChatMode) {
    if (locked) return;
    // Character mode is the room itself: this toggle is the only entry and
    // there is no separate room button. Coming back from the room lands on
    // the character conversation, where pressing it again re-enters.
    if (next === 'character' && props.companion) {
      if (next === mode()) { go(selected() || undefined, 'companion'); return; }
      if (hasDrafts() && !window.confirm('送信していない下書きがあります。下書きを破棄してモードを切り替えますか？')) return;
      drafts.clear();
      keepMode(next);
      go(undefined, 'companion');
      return;
    }
    if (next === mode()) return;
    if (hasDrafts() && !window.confirm('送信していない下書きがあります。下書きを破棄してモードを切り替えますか？')) return;
    drafts.clear();
    const leaving = roomView();
    keepMode(next);
    // A conversation belongs to one mode; switching starts a new conversation in the other.
    if (!normal() || selected() || leaving) go();
    // The thread header is rebuilt for the new conversation; keep keyboard focus on the switch.
    requestAnimationFrame(() => workspace.querySelector<HTMLButtonElement>(
      '[role="group"][aria-label="チャットのモード"] [aria-pressed="true"]')?.focus());
  }
  /** A conversation opened directly (search, link) shows the mode it belongs to. */
  function followMode(next: ChatMode) {
    // Called from the thread's effect callback: read the current values without tracking them.
    untrack(() => {
      if (locked || !mode() || next === mode()) return;
      const leaving = roomView();
      keepMode(next);
      // An agent conversation has no room.
      if (leaving) go(selected() || undefined);
    });
  }

  function go(id?: string, target?: string) {
    if (locked) return;
    switching = true;
    try {
      props.navigate('chat', id, target);
      setDrawer(false);
    } finally {
      switching = false;
    }
  }
  /** Moving between conversations keeps the room open. */
  function open(id?: string, target?: string, enter = false) {
    if (locked) return;
    if (!enter && !untrack(roomView)) { go(id, target); return; }
    setJump(id && target && target !== 'companion' ? {session:id,message:target} : undefined);
    go(id, 'companion');
  }

  function unsaved(draft:Draft) {
    return !!(draft.text || draft.files.length || draft.edit || draft.failed || draft.queue?.length);
  }
  const hasDrafts = () => [...drafts.values()].some(unsaved);
  function cache(id: string, draft: Draft) {
    if (unsaved(draft) || draft.webSearch || draft.command || draft.app !== undefined || draft.research || draft.projectChosen || draft.settings.main_route || draft.settings.agent_id) drafts.set(id, draft);
    else drafts.delete(id);
  }

  // Entering the room by a link is entering character mode.
  createEffect(() => roomView() && switchable(), entered => {
    if (entered && untrack(remembered) !== 'character') keepMode('character');
  });

  /** The memory and state screen is a page of its own: remember that the room was left for it. */
  function leaveFor(section: Parameters<ScreenProps['navigate']>[0], id?: string, sub?: string) {
    if (section === 'characters' && sub && untrack(roomView)) persona.leaveRoom(sub);
    props.navigate(section, id, sub);
  }

  onSettled(() => {
    // Its 「会話に戻る」 opens the conversation (perhaps at a message): go on into the room.
    if (persona.returnsToRoom(props.route.id) && normal() && props.companion && props.route.sub !== 'companion') open(props.route.id, props.route.sub, true);
    try { setPinned(localStorage.getItem('aoitalk-chat-history-collapsed') !== 'true'); } catch { /* Storage disabled. */ }
    try { setChatHidden(localStorage.getItem('aoitalk-room-chat-collapsed') === 'true'); } catch { /* Storage disabled. */ }
    const resize = () => {
      const desktop = workspace.clientWidth >= (props.work ? 800 : 1000);
      setWide(desktop);
      if (desktop) setDrawer(false);
    };
    resize();
    let frame = 0;
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(resize);
    }) : undefined;
    observer?.observe(workspace);
    const unregister = props.registerGuard(() => !locked && (switching || !hasDrafts() ||
      window.confirm('送信していない下書きがあります。下書きを破棄してチャットを離れますか？')));
    const unload = (event: BeforeUnloadEvent) => {
      if (!hasDrafts() && !locked) return;
      event.preventDefault();
      event.returnValue = true;
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing && event.keyCode!==229 && drawer() && !document.querySelector('dialog[open]')) showRail(false);
    };
    window.addEventListener('beforeunload', unload);
    window.addEventListener('keydown', escape);
    return () => {
      window.removeEventListener('beforeunload', unload);
      window.removeEventListener('keydown', escape);
      observer?.disconnect();
      if (frame) cancelAnimationFrame(frame);
      unregister();
      drafts.clear();
    };
  });

  function startCharacter() {
    if (locked) return;
    if (mode()!=='character') {
      changeMode('character');
      return;
    }
    open(undefined,undefined,props.companion);
  }
  function visit(section:string,id?:string) {
    if (locked) return;
    props.navigate(section,id);
    setDrawer(false);
  }
  createEffect(() => drawer(), visible => {
    if (visible) workspace.querySelector<HTMLInputElement>('[name=conversation-query]')?.focus();
  });
  function openList() {
    if (props.route.section==='work' && window.innerWidth<=760) props.navigate('work');
    else showRail(true);
  }
  return <div class={style.workspace} data-list={listOnly()?'only':undefined} data-unified={props.work ? '' : undefined} ref={workspace} data-docked={docked() ? 'true' : undefined}
    data-room={roomView() ? 'true' : undefined} data-narrow={wide() ? undefined : 'true'}
    data-chat-hidden={roomView() && chatHidden() ? 'true' : undefined}>
    <Show when={drawer()}>
      <button class={style.scrim} onClick={() => showRail(false)} aria-label="会話履歴を隠す" />
    </Show>
    <div class={[style.rail, rail() && style.railOpen]}>
      <History selected={selected()} screen={props} visit={visit} character={startCharacter} current={action=>currentAction?.(action)} deleted={id=>{
        drafts.delete(JSON.stringify([props.user?.id ?? '',id]));
        if(selected()===id)open();
      }} open={(id,target)=>{
        if (!id && props.work && mode()==='character') changeMode('agent');
        else open(id,target);
      }} close={() => showRail(false)} reload={revision()} online={props.online} mode={props.work ? undefined : mode()} />
    </div>
    <Show when={docked()}>
      <PanelSplit class={style.historyHandle} storageKey="aoitalk:panel-width:chat-history" label="会話履歴の幅"
        variable="--chat-history-width" min={192} max={480} reserve={560} />
    </Show>
    <Show when={!normal() && !listOnly() && props.pane} keyed>{Pane =>
      <Pane {...props} openList={rail() ? undefined : openList}/>}
    </Show>
    <Show when={normal()}>
    <Show keyed when={roomView() && actor()}>{owner => <>
      <div class={style.roomPane}>
        <Loading fallback={<div role="status">部屋を開いています…</div>}>
          {Room && <Room owner={owner} session={selected() || undefined} standalone={false} page={props} turn={turn}
            back={() => go(selected() || undefined)}/>}
        </Loading>
      </div>
      <Show when={wide()}>
        <PanelSplit class={style.roomHandle} storageKey="aoitalk:panel-width:room-chat" label="会話欄の幅"
          variable="--room-chat-width" edge="start" min={320} max={900} reserve={available => Math.min(640, available / 2)} />
      </Show>
    </>}</Show>
    <Show keyed when={thread()}>{key =>
      <Thread actions={fn=>{currentAction=fn;}} id={key.id} actor={key.actor} capabilities={props.capabilities} online={props.online}
        target={roomView() ? (jump()?.session === key.id ? jump()?.message : undefined) : props.route.sub}
        room={roomView()} hideRoomChat={() => showRoomChat(false)} roomTurn={setTurn} sent={id => { fresh = roomView() ? id : undefined; }}
        awaitReply={() => { const mine = !!key.id && fresh === key.id; if (mine) fresh = undefined; return mine; }}
        navigate={leaveFor}
        open={(id, target) => open(id, target)} initial={() => drafts.get(JSON.stringify([key.actor, key.id]))}
        cache={draft => cache(JSON.stringify([key.actor, key.id]), draft)}
        lock={value => { locked = value; }}
        refreshList={() => setRevision(n => n + 1)} showRail={() => showRail(!rail())}
        railOpen={rail()} openDots={props.openDots} projectId={props.projectId} projectName={props.projectName} followProject={props.followProject}
        research={research().get(taskKey(key.actor,key.id))} remember={remember}
        finish={id => finish(key.actor,key.id,id)}
        mode={key.mode} setMode={changeMode} followMode={followMode} />
    }</Show>
    <Show when={roomView() && chatHidden()}>
      <button type="button" class={style.roomChatReopen} aria-label="会話欄を表示" title="会話欄を表示"
        onClick={() => showRoomChat(true)}><Icon name="panel" />会話</button>
    </Show>
    </Show>
    <TooltipLayer root={() => workspace} />
  </div>;
}
