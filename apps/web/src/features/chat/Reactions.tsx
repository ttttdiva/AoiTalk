import { createMemo, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import { api, json, message } from '../../platform';
import { path, segment } from './conversation';
import { EmojiPicker } from './EmojiPicker';
import type { Reaction, ReactionUpdate } from './reactionUpdates';
import { PersonAvatar, PersonName, resolvePerson, type Person } from './person';
import { showContextMenu, trackDropdown } from '../../shell/layers';
import css from './reactions.module.css';

const defaults = ['👍', '❤️', '😂'];
const [usageRevision, refreshUsage] = createSignal(0);

function frequent(actor: string, used?: string) {
  const key = 'aoitalk.reactions.' + actor;
  try {
    const counts: Record<string, number> = JSON.parse(localStorage.getItem(key) || '{}');
    if (used) {
      counts[used] = (counts[used] ?? 0) + 1;
      localStorage.setItem(key, JSON.stringify(counts));
      refreshUsage(n => n + 1);
    }
    const ranked = Object.keys(counts).sort((a, b) => counts[b]! - counts[a]!);
    return [...new Set([...ranked, ...defaults])].slice(0, 16);
  } catch { return defaults; }
}

type Change = { emoji: string; on: boolean };

function preview(rows: Reaction[], { emoji, on }: Change, actor: string): Reaction[] {
  const group = rows.find(row => row.emoji === emoji);
  const mine = { id: actor, name: 'あなた' };
  if (!group) return on ? [...rows, { emoji, users: [mine] }] : rows;
  const others = group.users.filter(user => user.id !== actor);
  if (on && others.length !== group.users.length) return rows;
  const users = on ? [...others, mine] : others;
  return users.length ? rows.map(row => row === group ? { emoji, users } : row) : rows.filter(row => row !== group);
}

/** The existing reaction chip remains the only action; its tooltip lists the people. */
function ReactionChip(props: {
  emoji: string; people: readonly Person[]; selected: boolean; toggle: () => void;
}) {
  let anchor!: HTMLButtonElement;
  const id = createUniqueId();
  const [open, setOpen] = createSignal(false);
  let focused = false;
  let closeTimer: number | undefined;
  const cancelClose = () => { window.clearTimeout(closeTimer); closeTimer = undefined; };
  const show = () => { cancelClose(); setOpen(true); };
  const close = () => { cancelClose(); setOpen(false); };
  const leave = () => {
    cancelClose();
    if (!focused) closeTimer = window.setTimeout(close, 120);
  };
  onSettled(() => cancelClose);
  const names = () => props.people.map(person => person.name).join('、');
  return <div class={css.chip}>
    <button ref={anchor} type="button" title={open() ? undefined : names()}
      aria-pressed={props.selected ? 'true' : 'false'}
      aria-label={props.emoji + ' ' + props.people.length + '人、' + names()}
      aria-describedby={open() ? id : undefined}
      onPointerEnter={event => { if (event.pointerType !== 'touch') show(); }}
      onPointerLeave={leave}
      onFocus={() => { focused = true; show(); }}
      onBlur={() => { focused = false; close(); }}
      onKeyDown={event => {
        if (event.key === 'Escape' && open() && !event.isComposing && event.keyCode !== 229) {
          event.preventDefault(); event.stopPropagation(); close();
        }
      }}
      onClick={() => props.toggle()}>
      <span>{props.emoji}</span>{props.people.length}
    </button>
    <Show when={open() && props.people.length}>
      <ReactionPeople id={id} people={props.people} anchor={anchor}
        enter={cancelClose} leave={leave}/>
    </Show>
  </div>;
}

function ReactionPeople(props: {
  id: string; people: readonly Person[]; anchor: HTMLElement;
  enter: () => void; leave: () => void;
}) {
  let panel!: HTMLDivElement;
  onSettled(() => {
    const owner = new AbortController();
    if (panel.showPopover) {
      panel.popover = 'manual';
      panel.showPopover();
    }
    trackDropdown(panel, props.anchor, 'bottom', owner.signal);
    return () => owner.abort();
  });
  return <div ref={panel} id={props.id} role="tooltip" class={css.reactionPeople}
    onPointerEnter={() => props.enter()} onPointerLeave={() => props.leave()}>
    <For each={props.people} keyed={person => person.id}>{person =>
      <div class={css.reactionPerson}><PersonAvatar person={person()}/><PersonName person={person()}/></div>
    }</For>
  </div>;
}

/** Shared post surface. The body and existing tools stay in their original layout. */
export function Reactions(props: {
  people?: readonly Person[] | undefined; session: string;
  post: string;
  actor: string;
  value: Reaction[] | undefined;
  update: (event: ReactionUpdate) => void;
  error: (detail: string) => void;
  remove?: (() => void) | undefined;
  name: string;
  id?: string;
  class?: JSX.ClassValue;
  own?: boolean;
  children: JSX.Element;
  tools?: JSX.Element;
}) {
  let article!: HTMLElement;
  let trigger!: HTMLButtonElement;
  const [menu, setMenu] = createSignal<{ x: number; y: number }>();
  const [open, setOpen] = createSignal(false);
  const recent = createMemo(() => {
    if (!menu()) return [];
    usageRevision();
    return frequent(props.actor);
  });
  const [pending, setPending] = createSignal<Change[]>([]);
  const actor = () => props.actor || 'default_user';
  const rows = createMemo(() => {
    const id = actor();
    return pending().reduce((all, change) => preview(all, change, id), props.value ?? []);
  });
  const mine = (emoji: string) => {
    const id = actor();
    return !!rows().find(group => group.emoji === emoji)?.users.some(user => user.id === id);
  };

  // Serialize writes per post, overlaying every outstanding intent on the latest socket snapshot.
  const queue: Change[] = [];
  async function toggle(emoji: string) {
    queue.push({ emoji, on: !mine(emoji) });
    setPending([...queue]);
    if (queue.length > 1) return;
    const session_id = props.session, message_id = props.post, user = props.actor;
    while (queue.length) {
      const change = queue[0]!;
      const before = props.value;
      try {
        const result = await api<{ reactions: Reaction[] }>(
          `${path(session_id)}/messages/${segment(message_id)}/reactions`, json('PUT', change));
        // The socket may have delivered our acknowledgement and then another reader's update.
        const confirmed = props.value?.some(group => group.emoji === change.emoji && group.users.some(u => u.id === actor()));
        if (props.value === before || !!confirmed !== change.on) {
          props.update({ session_id, message_id, reactions: result.reactions });
        }
        if (change.on) frequent(user, change.emoji);
      } catch (reason) {
        props.error(message(reason));
      }
      queue.shift();
      setPending([...queue]);
    }
  }

  let timer: number | undefined;
  let startX = 0, startY = 0;
  function cancelPress() { clearTimeout(timer); timer = undefined; }
  onSettled(() => cancelPress);
  function show(x: number, y: number) {
    cancelPress();
    setMenu({ x, y });
  }
  function press(e: PointerEvent) {
    if (!props.post || e.pointerType === 'mouse' || e.button !== 0 ||
        (e.target as Element).closest('button,a,input,textarea,select,dialog')) return;
    cancelPress();
    startX = e.clientX;
    startY = e.clientY;
    timer = window.setTimeout(() => show(startX, startY), 450);
  }
  function dismiss() {
    setOpen(false);
    setMenu(undefined);
  }
  function restore() {
    setOpen(false);
    trigger.focus({ preventScroll: true });
  }
  function choose(emoji: string) {
    dismiss();
    article.focus({ preventScroll: true });
    void toggle(emoji);
  }

  return <article ref={article} id={props.id} aria-label={props.name} tabindex={props.post ? 0 : -1}
    class={[css.post, props.class]} data-own={props.own === undefined ? undefined : String(props.own)}
    aria-keyshortcuts={props.post ? 'Shift+F10' : undefined}
    onPointerLeave={cancelPress}
    onTouchEnd={e => {
      // A synthetic click on the message after a long press would immediately dismiss the menu.
      if (menu() && !(e.target as Element).closest('dialog')) e.preventDefault();
    }}
    onPointerDown={press} onPointerUp={cancelPress} onPointerCancel={cancelPress}
    onPointerMove={e => { if (timer && Math.hypot(e.clientX - startX, e.clientY - startY) > 10) cancelPress(); }}
    onContextMenu={e => {
      if (!props.post || (e.target as Element).closest('button,a,input,textarea,select')) return;
      e.preventDefault();
      show(e.clientX, e.clientY);
    }}
    onKeyDown={e => {
      if (e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
      if (e.key === 'Escape' && open()) {
        e.preventDefault();
        e.stopPropagation();
        restore();
      } else if (props.post && e.target === article && (e.key === 'ContextMenu' || e.shiftKey && e.key === 'F10')) {
        e.preventDefault();
        const rect = article.getBoundingClientRect();
        show(rect.left, rect.top);
      }
    }}>
    <Show when={menu()} keyed>{point => {
      let panel!: HTMLDialogElement;
      onSettled(() => {
        const cleanup = showContextMenu(panel);
        panel.style.left = Math.max(8, Math.min(point.x, innerWidth - panel.offsetWidth - 8)) + 'px';
        panel.style.top = Math.max(8, Math.min(point.y, innerHeight - panel.offsetHeight - 8)) + 'px';
        panel.querySelector('button')?.focus({ preventScroll: true });
        return cleanup;
      });
      return <dialog ref={panel} class={css.bar} aria-label="リアクション"
        onCancel={e => { e.preventDefault(); dismiss(); }}
        onKeyDown={e => {
          if (e.key === 'Escape' && !open() && !e.isComposing && e.keyCode !== 229) {
            e.preventDefault();
            dismiss();
            article.focus({ preventScroll: true });
          }
        }}>
        <For each={recent().slice(0, 3)} keyed={emoji => emoji}>{emoji =>
          <button type="button" aria-label={emoji() + ' でリアクション'} aria-pressed={mine(emoji()) ? 'true' : 'false'}
            onClick={() => choose(emoji())}>{emoji()}</button>}
        </For>
        <button type="button" ref={trigger} aria-label="絵文字を選ぶ" title="絵文字を選ぶ" aria-expanded={open() ? 'true' : 'false'}
          aria-haspopup="dialog" onClick={() => setOpen(!open())}>
          <svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.8"
            stroke-linecap="round" aria-hidden="true">
            <path d="M21 12a9 9 0 1 1-9-9M8 14q4 5 8 0M9 9v1m6-1v1M19 2v6m-3-3h6" />
          </svg>
        </button>
        <Show when={props.remove}>
          <button type="button" class={css.remove} onClick={() => { dismiss(); props.remove?.(); }}>削除</button>
        </Show>
        <Show when={open()}>
          <EmojiPicker anchor={trigger} recent={recent()} close={restore} pick={choose} error={props.error} />
        </Show>
      </dialog>;
    }}</Show>
    {props.children}
    <Show when={props.post && rows().length}>
      <div class={css.chips}>
        <For each={rows()} keyed={row => row.emoji}>{row => {
          const people = () => row().users.map(user => resolvePerson(props.people ?? [], user.id, user.name));
          return <ReactionChip emoji={row().emoji} people={people()} selected={mine(row().emoji)}
            toggle={() => void toggle(row().emoji)}/>;
        }}</For>
      </div>
    </Show>
    {props.tools}
  </article>;
}
