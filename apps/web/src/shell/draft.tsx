import { createEffect, createMemo, createSignal, Show, untrack } from 'solid-js';
import { sessionSignal } from '../platform';
import styles from './draft.module.css';

export type DraftStorage = 'session' | 'memory';

const PREFIX = 'aoitalk:draft:';
const memoryBySession = new WeakMap<AbortSignal, Map<string, unknown>>();

function storageKey(actor: string, key: string): string {
  return PREFIX + encodeURIComponent(actor) + ':' + key;
}

function memoryMap(): Map<string, unknown> {
  const signal = sessionSignal();
  let map = memoryBySession.get(signal);
  if (!map) {
    map = new Map<string, unknown>();
    memoryBySession.set(signal, map);
  }
  return map;
}

function defaultIsEmpty<T>(value: T, initial: T): boolean {
  try {
    return JSON.stringify(value) === JSON.stringify(initial);
  } catch {
    return Object.is(value, initial);
  }
}

export function readDraft<T>(storage: DraftStorage, actor: string | undefined, key: string): { found: true; value: T } | { found: false } {
  if (!actor || !key) return { found: false };
  const full = storageKey(actor, key);
  if (storage === 'memory') {
    const map = memoryBySession.get(sessionSignal());
    if (!map || !map.has(full)) return { found: false };
    return { found: true, value: map.get(full) as T };
  }
  try {
    const raw = sessionStorage.getItem(full);
    if (raw === null) return { found: false };
    return { found: true, value: JSON.parse(raw) as T };
  } catch {
    return { found: false };
  }
}

export function writeDraft<T>(storage: DraftStorage, actor: string | undefined, key: string, value: T): void {
  if (!actor || !key) return;
  const full = storageKey(actor, key);
  if (storage === 'memory') {
    memoryMap().set(full, value);
    return;
  }
  try {
    sessionStorage.setItem(full, JSON.stringify(value));
  } catch {
    /* sessionStorage が無効または容量超過時は無視 */
  }
}

export function deleteDraft(storage: DraftStorage, actor: string | undefined, key: string): void {
  if (!actor || !key) return;
  const full = storageKey(actor, key);
  if (storage === 'memory') {
    memoryBySession.get(sessionSignal())?.delete(full);
    return;
  }
  try {
    sessionStorage.removeItem(full);
  } catch {
    /* sessionStorage が無効時は無視 */
  }
}

/** ログアウト・セッション切替時に下書きを消去する。actor を指定した場合はその利用者のみ消す。 */
export function clearDrafts(actor?: string): void {
  const prefix = actor ? PREFIX + encodeURIComponent(actor) + ':' : PREFIX;
  const map = memoryBySession.get(sessionSignal());
  if (map) {
    if (!actor) map.clear();
    else {
      for (const k of map.keys()) {
        if (k.startsWith(prefix)) map.delete(k);
      }
    }
  }
  try {
    const keys: string[] = [];
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i);
      if (k && k.startsWith(prefix)) keys.push(k);
    }
    for (const k of keys) sessionStorage.removeItem(k);
  } catch {
    /* sessionStorage が無効時は無視 */
  }
}

export interface DraftOptions<T> {
  key: () => string;
  actor: () => string | undefined;
  storage?: DraftStorage;
  initial: () => T;
  isEmpty?: (value: T, initial: T) => boolean;
  validate?: (raw: unknown, initial: T) => T | undefined;
}

export interface DraftHandle<T> {
  value: () => T;
  set: (next: T | ((prev: T) => T)) => void;
  dirty: () => boolean;
  resumed: () => boolean;
  discard: () => void;
  clear: () => void;
}

type Stored<T> = { scope: string; data: T; resumed: boolean };

export function createDraft<T>(options: DraftOptions<T>): DraftHandle<T> {
  const storage: DraftStorage = options.storage ?? 'session';
  const isEmpty = options.isEmpty ?? defaultIsEmpty;
  const scope = createMemo(() => {
    const actor = options.actor();
    const key = options.key();
    return actor && key ? storageKey(actor, key) : '';
  });

  function load(actor: string | undefined, key: string): Stored<T> | undefined {
    if (!actor || !key) return undefined;
    const hit = readDraft<unknown>(storage, actor, key);
    if (!hit.found) return undefined;
    const init = untrack(options.initial);
    const parsed = options.validate ? options.validate(hit.value, init) : (hit.value as T);
    if (parsed === undefined || isEmpty(parsed, init)) {
      deleteDraft(storage, actor, key);
      return undefined;
    }
    return { scope: storageKey(actor, key), data: parsed, resumed: true };
  }

  let lastScope = untrack(scope);
  let currentLocal: Stored<T> | undefined = untrack(() => load(options.actor(), options.key()));
  const [local, setLocalSignal] = createSignal<Stored<T> | undefined>(currentLocal);
  function setLocal(next: Stored<T> | undefined) {
    currentLocal = next;
    setLocalSignal(next);
  }

  createEffect(
    () => [options.actor(), options.key()] as const,
    ([actor, key]) => {
      const next = actor && key ? storageKey(actor, key) : '';
      if (next === lastScope) return;
      lastScope = next;
      setLocal(load(actor, key));
    },
  );

  const value = (): T => {
    const current = local();
    if (current && current.scope === scope()) return current.data;
    return options.initial();
  };

  function set(next: T | ((prev: T) => T)) {
    const actor = untrack(options.actor);
    const key = untrack(options.key);
    const s = actor && key ? storageKey(actor, key) : '';
    const init = untrack(options.initial);
    const prev = currentLocal && currentLocal.scope === s ? currentLocal.data : init;
    const data = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
    if (isEmpty(data, init)) {
      deleteDraft(storage, actor, key);
      setLocal(defaultIsEmpty(data, init) ? undefined : { scope: s, data, resumed: false });
      return;
    }
    writeDraft(storage, actor, key, data);
    setLocal({ scope: s, data, resumed: currentLocal?.scope === s ? currentLocal.resumed : false });
  }

  const dirty = (): boolean => {
    const current = local();
    return !!current && current.scope === scope() && !isEmpty(current.data, options.initial());
  };

  const resumed = (): boolean => {
    const current = local();
    return !!current && current.scope === scope() && current.resumed && !isEmpty(current.data, options.initial());
  };

  function clear() {
    deleteDraft(storage, untrack(options.actor), untrack(options.key));
    setLocal(undefined);
  }

  return {
    value,
    set,
    dirty,
    resumed,
    discard: clear,
    clear,
  };
}

export function DraftNotice(props: { resumed: boolean; onDiscard: () => void; disabled?: boolean }) {
  return (
    <Show when={props.resumed}>
      <div role="status" class={styles.notice} data-motion="enter">
        <span>入力の途中から再開しています。</span>
        <button type="button" class="outline" disabled={props.disabled} onClick={() => props.onDiscard()}>
          下書きを破棄
        </button>
      </div>
    </Show>
  );
}
