import { createEffect, createMemo, createSignal, onSettled } from 'solid-js';

import { api, ApiError, message, type ScreenProps } from '../../platform';

type Load<T> = { path: string; data?: T; busy: boolean; error: string };

/** One in-flight GET per view. No values are shared across navigation, identities or scopes. */
export function createQuery<T>(path: () => string | undefined, read = (url: string, signal: AbortSignal) => api<T>(url, { signal }), keepOnError = true) {
  const key = createMemo(path);
  const [result, setResult] = createSignal<Load<T>>();
  let controller: AbortController | undefined;
  let disposed = false;
  let current: Load<T> | undefined;
  function publish(next: Load<T> | undefined) {
    current = next;
    setResult(next);
  }
  async function load(url: string, retain: boolean) {
    if (disposed) return;
    controller?.abort();
    const ctrl = controller = new AbortController();
    const previous = retain && current?.path === url ? current.data : undefined;
    publish({ path: url, ...(previous !== undefined && { data: previous }), busy: true, error: '' });
    try {
      const data = await read(url, ctrl.signal);
      if (!disposed && !ctrl.signal.aborted) publish({ path: url, data, busy: false, error: '' });
    } catch (err) {
      if (!disposed && !ctrl.signal.aborted) {
        const keep = keepOnError && previous !== undefined && err instanceof ApiError && (err.status === 0 || err.status >= 500);
        publish({ path: url, ...(keep && { data: previous }), busy: false, error: message(err) });
      }
    }
  }
  createEffect(key, url => {
    if (url) void load(url, false);
    else publish(undefined);
    return () => controller?.abort();
  });
  onSettled(() => () => { disposed = true; controller?.abort(); });
  function reload() {
    const url = key();
    if (url) return load(url, true);
    return Promise.resolve();
  }
  function replace(data: T) {
    const url = key();
    if (!url || disposed) return;
    controller?.abort();
    publish({ path: url, data, busy: false, error: '' });
  }
  const state = createMemo(() => {
    const row = result();
    return row?.path === key() ? row : undefined;
  });
  return {
    data: () => state()?.data,
    busy: () => state()?.busy ?? !!key(),
    error: () => state()?.error ?? '',
    reload, replace,
  };
}

/** A synchronous lock fences repeated keyboard / pointer activation before signal flush. */
export function action() {
  let locked = false;
  let disposed = false;
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  onSettled(() => () => { disposed = true; });
  function clear() { setError(''); setNotice(''); }
  async function run<T>(
    operation: () => Promise<T>,
    done: (result: T) => void,
    describe = message,
  ) {
    if (locked || disposed) return;
    locked = true;
    setBusy(true);
    clear();
    try {
      const result = await operation();
      if (!disposed) done(result);
    } catch (err) {
      if (!disposed) setError(describe(err));
    } finally {
      locked = false;
      if (!disposed) setBusy(false);
    }
  }
  return { busy, error, notice, run, clear, setNotice, setError };
}

export function createGuard(props: () => ScreenProps, dirty: () => boolean, busy: () => boolean) {
  onSettled(() => {
    const remove = props().registerGuard(() => !busy() && (!dirty() || window.confirm('保存していない入力を破棄して移動しますか？')));
    const before = (e: BeforeUnloadEvent) => {
      if (busy() || dirty()) {
        e.preventDefault();
        e.returnValue = true;
      }
    };
    window.addEventListener('beforeunload', before);
    return () => {
      window.removeEventListener('beforeunload', before);
      remove();
    };
  });
}

/** A tab inside a page may dispose a form without changing the browser URL.
 * Check just the forms that would be discarded, also forwarding guards to the shell. */
export function createTabGuard(screen: () => ScreenProps) {
  const checks = new Set<() => boolean>();
  function registerGuard(check: () => boolean) {
    const release = screen().registerGuard(check);
    checks.add(check);
    return () => {checks.delete(check);release();};
  }
  const nested = createMemo(() => ({...screen(), registerGuard}));
  return {
    screen: nested,
    allowed: () => [...checks].every(check => check()),
  };
}

/** Poll only open, visible work. Never enqueue a second fetch during the first one. */
export function createLiveRefresh(when: () => boolean, reload: () => void, interval = 15_000) {
  const active = createMemo(when);
  createEffect(active, enabled => {
    if (!enabled) return;
    const update = () => { if (document.visibilityState === 'visible' && navigator.onLine !== false) reload(); };
    const timer = window.setInterval(update, interval);
    document.addEventListener('visibilitychange', update);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  });
}

export function operationKey() {
  let pending: { signature: string; id: string } | undefined;
  return {
    claim(value: unknown) {
      const signature = JSON.stringify(value);
      if (pending?.signature !== signature) pending = { signature, id: crypto.randomUUID() };
      return pending.id;
    },
    clear() { pending = undefined; },
  };
}
