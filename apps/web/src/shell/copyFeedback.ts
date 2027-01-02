import { createEffect, onSettled } from 'solid-js';
import styles from './copyFeedback.module.css';
import { reducedMotion, riseExit } from './motion';

// Every floating notice of the app goes through here: bottom left, one look, and gone by itself.
export interface FeedbackAction { label: string; run: () => void }
export interface FeedbackOptions {
  // Failures are announced assertively and stay a little longer.
  alert?: boolean;
  // Stay until dismissed: an operation is running, or it waits for a decision.
  persist?: boolean;
  // Show a spinner next to the text.
  busy?: boolean;
  // Pressing one of these also takes the notice away.
  actions?: readonly FeedbackAction[];
}
export interface Feedback extends FeedbackOptions { text: string }

let stack: HTMLDivElement | undefined;
let watcher: MutationObserver | undefined;
// Only one passing notice at a time. Lasting ones stay above it until they are settled.
let passing: { dismiss: () => void } | undefined;

function topModal() {
  return [...document.querySelectorAll<HTMLDialogElement>('dialog[open]')].filter(dialog => {
    try { return dialog.matches(':modal'); } catch { return false; } // jsdom does not know :modal
  }).at(-1);
}

// A modal dialog covers the page and makes everything outside it inert, so the
// notices move into the topmost one while it is open and back out when it closes.
function place() {
  if (!stack) return;
  const home = topModal() ?? document.body;
  if (stack.parentElement === home) return;
  for (const notice of stack.children) notice.setAttribute('data-moved', '');
  stack.removeAttribute('popover');
  home.append(stack);
  if (home !== document.body && stack.showPopover) {
    stack.popover = 'manual';
    stack.showPopover();
  }
}

function host() {
  if (!stack) {
    stack = document.createElement('div');
    stack.className = styles.stack!;
    watcher = new MutationObserver(place);
    watcher.observe(document.body, { subtree: true, childList: true, attributeFilter: ['open'] });
  }
  place();
  return stack;
}

function release() {
  if (!stack || stack.childElementCount) return;
  watcher?.disconnect();
  stack.remove();
  stack = undefined;
}

export function clearFeedback() {
  posts.forEach(remove => remove());
  passing?.dismiss();
  stack?.replaceChildren();
  release();
}

// The returned handle changes and removes only its own notice, never a newer one.
export function showFeedback(text: string, options: FeedbackOptions = {}) {
  const status = document.createElement('div');
  status.className = styles.toast!;
  let timer: number | undefined;
  let live = true;
  function remove() { status.remove(); release(); }
  function finish(fade: boolean) {
    if (!live) return;
    live = false;
    clearTimeout(timer);
    if (passing === handle) passing = undefined;
    if (!fade || !status.animate || reducedMotion()) { remove(); return; }
    status.inert = true;
    status.removeAttribute('aria-live');
    status.animate(...riseExit).finished.then(remove, remove);
  }
  function draw(next: string, { alert, persist, busy, actions = [] }: FeedbackOptions) {
    clearTimeout(timer);
    status.setAttribute('role', alert ? 'alert' : 'status');
    status.setAttribute('aria-live', alert ? 'assertive' : 'polite');
    const label = document.createElement('span');
    label.textContent = next;
    status.replaceChildren(label, ...actions.map(action => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = action.label;
      button.addEventListener('click', () => { finish(false); action.run(); });
      return button;
    }));
    if (busy) {
      const spinner = document.createElement('i');
      spinner.dataset.motion = 'spin';
      spinner.setAttribute('aria-hidden', 'true');
      status.prepend(spinner);
    }
    if (!persist) timer = window.setTimeout(() => finish(true), alert || actions.length ? 10000 : 3000);
  }
  const handle = {
    dismiss: () => finish(false),
    update(next: string, changed: FeedbackOptions = options) { if (live) draw(next, changed); },
  };
  if (!options.persist) {
    passing?.dismiss();
    passing = handle;
  }
  draw(text, options);
  host().append(status);
  return handle;
}

export interface PostNotice { key: string; from: string; place?: string | undefined; text: string; open: () => void }
const posts = new Map<string, () => void>();
const POSTS = 3;

/** A post that arrived somewhere else. The whole notice opens it; a newer one of the same place takes its spot. */
export function showPost({ key, from, place, text, open }: PostNotice) {
  posts.get(key)?.();
  if (posts.size >= POSTS) posts.values().next().value?.();
  const notice = document.createElement('button');
  notice.type = 'button';
  notice.className = styles.post!;
  notice.setAttribute('role', 'status');
  const head = document.createElement('b');
  head.textContent = from;
  if (place) {
    const where = document.createElement('small');
    where.textContent = place;
    head.append(where);
  }
  const body = document.createElement('span');
  body.textContent = text;
  notice.append(head, body);
  let timer: number | undefined;
  const remove = () => {
    clearTimeout(timer);
    if (posts.get(key) === remove) posts.delete(key);
    notice.remove();
    release();
  };
  const wait = () => {
    clearTimeout(timer);
    timer = window.setTimeout(() => {
      if (!notice.animate || reducedMotion()) { remove(); return; }
      notice.inert = true;
      notice.animate(...riseExit).finished.then(remove, remove);
    }, 7000);
  };
  notice.addEventListener('pointerenter', () => clearTimeout(timer));
  notice.addEventListener('pointerleave', wait);
  notice.addEventListener('click', () => { remove(); open(); });
  posts.set(key, remove);
  host().append(notice);
  wait();
}

// Keeps one notice in step with a component's state. A changed text is swapped
// in place, and the notice leaves with the component.
export function useFeedback(source: () => Feedback | false | '' | undefined) {
  let shown: { lasting: boolean; notice: ReturnType<typeof showFeedback> } | undefined;
  const clear = () => { shown?.notice.dismiss(); shown = undefined; };
  createEffect(source, value => {
    if (!value) { clear(); return; }
    const { text, ...options } = value;
    if (shown?.lasting && options.persist) { shown.notice.update(text, options); return; }
    clear();
    shown = { lasting: !!options.persist, notice: showFeedback(text, options) };
  });
  onSettled(() => clear);
}

// A new attempt supersedes the previous result, even if the next write fails.
// A pending text keeps the click's permission to write while it is resolved.
async function write(text: string | Promise<string>) {
  if (typeof text === 'string') return navigator.clipboard.writeText(text);
  if (typeof ClipboardItem === 'undefined' || !navigator.clipboard.write) return navigator.clipboard.writeText(await text);
  const blob = text.then(value => new Blob([value], { type: 'text/plain' }));
  return navigator.clipboard.write([new ClipboardItem({ 'text/plain': blob })]);
}

let copies = 0;
export async function copyWithFeedback(text: string | Promise<string>, success: string, failure?: string) {
  const attempt = ++copies;
  passing?.dismiss();
  try {
    await write(text);
  } catch (error) {
    if (attempt !== copies) return;
    if (!failure) throw error;
    showFeedback(failure);
    return;
  }
  if (attempt === copies) showFeedback(success);
}
