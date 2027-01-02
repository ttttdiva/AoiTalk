import { createContext, createSignal, onSettled, useContext } from 'solid-js';
import { History, useSettingChange, type Snapshot } from './settingHistory';
import { ApiError, message, sessionSignal, withKeepalive } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';

export type Save = {
  state: () => string;
  error: () => string;
  pending: () => boolean;
  flush: () => Promise<boolean>;
  retry: () => void;
  blocked: () => boolean;
  conflict?: () => boolean;
};

export const Saves = createContext<Set<Save> | null>(null);
export const SectionSaves = createContext<((save: Save) => () => void) | null>(null);

const RETRY_DELAYS_MS = [1500, 3000, 6000] as const;

function isTransientStatus(status: number): boolean {
  return status === 0 || status === 408 || status === 429 || status >= 500;
}

let leaving = false;
if (typeof window !== 'undefined') {
  window.addEventListener('pagehide', () => { leaving = true; }, { capture: true });
  window.addEventListener('pageshow', () => { leaving = false; }, { capture: true });
}

/**
 * 書く前に最新を読み直す保存で使う。タブを閉じる・再読み込みする時は応答を待つと書き込みが届かないので、
 * 手元の値（known）ですぐ続ける。読み直しは画面の寿命に結び付けない。続く書き込みは keepalive を付けること。
 */
export async function readBeforeWrite<T>(read: (signal: AbortSignal) => Promise<T>, known: T): Promise<T> {
  if (leaving) return known;
  let leave!: () => void;
  const left = new Promise<T>(resolve => { leave = () => resolve(known); });
  window.addEventListener('pagehide', leave);
  try {
    return await Promise.race([read(sessionSignal()), left]);
  } finally {
    window.removeEventListener('pagehide', leave);
  }
}

/** 画面を離れた後に失敗した保存を、開いている画面の下部で知らせる。画面が残っていれば何もしない。 */
export function createLeaveNotice() {
  let gone = false;
  onSettled(() => () => { gone = true; });
  return (text: string) => {
    if (gone) showFeedback(text, { alert: true });
    return gone;
  };
}

// Only a new edit (not opening the page) supersedes a previous editor's retry.
// Keep each account's writes separate, including while signing out.
type Supersede = () => Promise<boolean> | undefined;
const pendingBySession = new WeakMap<AbortSignal, Map<string, Supersede>>();

export type AutosaveOptions<T = void> = {
  key?: string | undefined;
  /** 現在の編集内容を表す文字列。送信中・保存済みの内容と同じなら重複送信を抑止する。 */
  fingerprint?: (() => string) | undefined;
  /** 初期表示時点でサーバーと一致している内容の fingerprint。 */
  initial?: string | undefined;
  /** 上書き（supersede）されずセッション継続のまま保存が確定した時に呼ばれる。 */
  onSaved?: ((result: T) => void) | undefined;
};

export function createAutosave<T = void>(
  write: () => Promise<T>,
  keyOrOptions?: string | AutosaveOptions<T>,
  snapshot?: () => Snapshot,
) {
  const options: AutosaveOptions<T> = typeof keyOrOptions === 'string'
    ? { key: keyOrOptions }
    : (keyOrOptions ?? {});
  const key = options.key;
  const fingerprint = options.fingerprint;
  const session = sessionSignal();
  const editors = pendingBySession.get(session) ?? new Map<string, Supersede>();
  if (key) pendingBySession.set(session, editors);
  const history = useContext(History);
  const record = useSettingChange();
  let committed: Snapshot | undefined;
  let replay: Snapshot | undefined;
  const all = useContext(Saves);
  const register = useContext(SectionSaves);
  const [state, setState] = createSignal('');
  const [error, setError] = createSignal('');
  const [blocked, setBlocked] = createSignal(false);
  const [conflict, setConflict] = createSignal(false);

  let timer: number | undefined;
  let retryTimer: number | undefined;
  let settledTimer: number | undefined;
  let queued = false;
  let composing = false;
  let failed = false;
  let stopped = false;
  let nonRetryable = false;
  let notifiedAfterLeave = false;
  let retryCount = 0;
  let unmounted = false;
  let running: Promise<boolean> | undefined;
  let previous: Promise<boolean> | undefined;
  let generation = 0;
  let pageHidden = false;
  let lastCommitted: string | undefined = options.initial;
  let inFlightFingerprint: string | undefined;

  function isRedundant(fp: string): boolean {
    if (inFlightFingerprint !== undefined) return fp === inFlightFingerprint;
    return lastCommitted !== undefined && fp === lastCommitted;
  }

  function release() {
    if (key && editors.get(key) === supersede) editors.delete(key);
  }

  function supersede() {
    reset();
    return running ?? previous;
  }

  function clearTimers() {
    window.clearTimeout(timer);
    window.clearTimeout(retryTimer);
    window.clearTimeout(settledTimer);
    timer = undefined;
    retryTimer = undefined;
    settledTimer = undefined;
  }

  function scheduleRetry() {
    const delay = RETRY_DELAYS_MS[retryCount]!;
    retryCount += 1;
    if (!unmounted) setState('再試行中');
    window.clearTimeout(retryTimer);
    retryTimer = window.setTimeout(() => {
      retryTimer = undefined;
      if (session.aborted || composing) {
        release();
        return;
      }
      queued = true;
      failed = false;
      void flush();
    }, delay);
  }

  async function restore(target: Snapshot) {
    if (unmounted || composing || stopped || session.aborted || running || queued) return false;
    if (target.restore() === false) return false;
    replay = target;
    await Promise.resolve();
    if (unmounted || session.aborted) return false;
    change();
    return flush();
  }

  function remember(next: Snapshot, replayed: boolean) {
    const old = next.before ? next.before() : committed;
    committed = next;
    if (replayed || !old || old.scope !== next.scope || JSON.stringify(old.value) === JSON.stringify(next.value)) return;
    const display = next.display ?? (typeof next.value === 'boolean' ? (next.value ? 'オン' : 'オフ') : String(next.value));
    record(next.label, display, forward => restore(forward ? next : old),
      () => !unmounted && !session.aborted && snapshot?.().scope === next.scope);
  }

  async function drain(): Promise<boolean> {
    if (previous) {
      await previous;
      previous = undefined;
    }
    while (queued && !composing && !session.aborted) {
      const revision = generation;
      queued = false;
      failed = false;
      nonRetryable = false;
      setBlocked(false);
      setConflict(false);
      const fp = fingerprint?.();
      if (fp !== undefined && isRedundant(fp)) {
        retryCount = 0;
        notifiedAfterLeave = false;
        if (!unmounted) {
          setError('');
          setConflict(false);
          setState(prev => (prev === '保存中' || prev === '再試行中' ? '' : prev));
        }
        continue;
      }
      if (!unmounted) setState('保存中');
      if (fp !== undefined) inFlightFingerprint = fp;
      try {
        // 小さなJSONの保存は keepalive 付きで送り、送信直後の再読み込み・タブ閉じでも届かせる。
        const next = history && snapshot?.();
        const replayed = !!replay && JSON.stringify(replay.value) === JSON.stringify(next?.value);
        const result = await withKeepalive(() => write());
        if (revision === generation && fp !== undefined && inFlightFingerprint === fp) inFlightFingerprint = undefined;
        if (revision !== generation || session.aborted) continue;
        if (fp !== undefined) lastCommitted = fp;
        retryCount = 0;
        notifiedAfterLeave = false;
        if (next && !unmounted) remember(next, replayed);
        replay = undefined;
        options.onSaved?.(result);
        if (!unmounted) {
          setError('');
          setConflict(false);
          setState('✓');
          window.clearTimeout(settledTimer);
          settledTimer = window.setTimeout(() => {
            if (!unmounted && !queued && !running && !failed && state() === '✓') {
              setState('');
            }
          }, 2600);
        }
      } catch (reason) {
        if (revision === generation && fp !== undefined && inFlightFingerprint === fp) inFlightFingerprint = undefined;
        if (revision !== generation || session.aborted) continue;
        const status = reason instanceof ApiError ? reason.status : 0;
        // pagehide 後の接続切断(status 0)は送信済み keepalive 通信の画面破棄に伴うものなので再送しない。
        if (pageHidden && status === 0) return true;
        const isConflict = status === 409;
        stopped = isConflict || status === 403;
        // A newer value may already correct a validation error. Never let the
        // failed request discard that edit, except on a permission/conflict stop.
        if (queued && !stopped) continue;
        queued = false;
        failed = true;
        const retry = isTransientStatus(status) && retryCount < RETRY_DELAYS_MS.length;
        nonRetryable = !retry;
        const errorMessage = isConflict
          ? 'ほかの場所で更新されました。最新を読み込んで確認してください。'
          : message(reason) + (retry ? '（自動で再試行します）' : '');
        if (!unmounted) {
          setBlocked(stopped);
          setConflict(isConflict);
          setError(errorMessage);
          if (!retry) setState('!');
        } else if (!retry && !notifiedAfterLeave) {
          notifiedAfterLeave = true;
          showFeedback(
            isConflict
              ? '設定を保存できませんでした。ほかの場所で更新されています。'
              : `設定を保存できませんでした。${message(reason)}`,
            { alert: true },
          );
        }
        if (retry) scheduleRetry();
        return false;
      }
    }
    return !queued && !session.aborted;
  }

  function flush(): Promise<boolean> {
    if (session.aborted) {
      reset();
      return Promise.resolve(false);
    }
    window.clearTimeout(timer);
    window.clearTimeout(retryTimer);
    timer = undefined;
    retryTimer = undefined;
    if (composing) return Promise.resolve(false);
    if (running) return running.then(ok => (queued ? flush() : ok));
    if (failed && nonRetryable && !queued) return Promise.resolve(false);
    if (failed && !nonRetryable) {
      queued = true;
      failed = false;
    }
    if (!queued) return Promise.resolve(true);
    running = drain().finally(() => {
      running = undefined;
      if ((!queued && retryTimer === undefined) || session.aborted) release();
    });
    return running;
  }

  function flushOnHide(unloading: boolean) {
    if (session.aborted) return;
    if (composing) composing = false;
    if (!queued && !(failed && !nonRetryable)) return;
    if (running || previous) {
      // タブ切替（visibilitychange）では直列順を守るが、ページ破棄（pagehide）時は
      // 先行通信の完了を待つと新しい値が届かずに消えるため、同期的に keepalive で送る。
      if (!unloading) return;
      clearTimers();
      const fp = fingerprint?.();
      queued = false;
      failed = false;
      nonRetryable = false;
      if (fp !== undefined && isRedundant(fp)) return;
      const revision = generation;
      if (fp !== undefined) inFlightFingerprint = fp;
      withKeepalive(() => {
        void write().then(
          result => {
            if (fp !== undefined && inFlightFingerprint === fp) inFlightFingerprint = undefined;
            if (revision === generation && !session.aborted) {
              if (fp !== undefined) lastCommitted = fp;
              options.onSaved?.(result);
            }
          },
          () => {
            if (fp !== undefined && inFlightFingerprint === fp) inFlightFingerprint = undefined;
          },
        );
      });
      return;
    }
    withKeepalive(() => {
      void flush();
    });
  }

  function change(immediate = false) {
    if (stopped || unmounted || session.aborted) return;
    if (key) {
      const other = editors.get(key);
      if (other && other !== supersede) previous = other();
      editors.set(key, supersede);
    }
    clearTimers();
    failed = false;
    nonRetryable = false;
    notifiedAfterLeave = false;
    retryCount = 0;
    setBlocked(false);
    setConflict(false);
    setError('');
    queued = true;
    setState('保存中');
    if (composing) return;
    // 直前に変えた値が画面側で確定してから読む。同じ処理の中で読むと古い値のままで、変更が消える。
    if (immediate) queueMicrotask(() => { if (queued) void flush(); });
    else timer = window.setTimeout(() => { void flush(); }, 250);
  }

  /** Forget what has not been sent. A request already on its way still finishes. */
  function reset() {
    generation += 1;
    inFlightFingerprint = undefined;
    if (!running) release();
    clearTimers();
    queued = false;
    failed = false;
    stopped = false;
    nonRetryable = false;
    notifiedAfterLeave = false;
    retryCount = 0;
    setBlocked(false);
    setConflict(false);
    setError('');
    setState('');
  }

  const save = {
    state,
    error,
    blocked,
    conflict,
    flush,
    change,
    reset,
    retry: () => {
      retryCount = 0;
      change(true);
    },
    pending: () => !session.aborted && Boolean(queued || running || (failed && !nonRetryable)),
    onCompositionStart: () => {
      composing = true;
      window.clearTimeout(timer);
      timer = undefined;
    },
    onCompositionEnd: () => {
      composing = false;
      change();
    },
    onBlur: () => {
      if (queued || (failed && !nonRetryable)) void flush();
    },
  };

  onSettled(() => {
    if (history && snapshot) {
      committed = snapshot();
      history.editors.add(save);
    }
    all?.add(save);
    const remove = register?.(save);
    const onPageHide = () => {
      pageHidden = true;
      flushOnHide(true);
    };
    const onPageShow = () => {
      pageHidden = false;
    };
    const onVisibilityChange = () => {
      if (!pageHidden && document.visibilityState === 'hidden') flushOnHide(false);
    };
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onPageShow);
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      // Flush debounced writes (including unfinished IME input) without blocking navigation.
      unmounted = true;
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pageshow', onPageShow);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.clearTimeout(settledTimer);
      if (session.aborted) {
        reset();
      } else {
        if (composing) composing = false;
        if (queued) void flush();
      }
      history?.editors.delete(save);
      all?.delete(save);
      remove?.();
    };
  });

  return save;
}
