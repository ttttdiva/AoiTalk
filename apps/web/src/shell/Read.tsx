import { createEffect, createSignal, Match, Switch } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { api, ApiError, message } from '../platform';

type ResponseState<T> = {loading: true} | {loading: false; error: string} | {loading: false; data: T};

/** One active read per mounted view. A stale completion cannot replace the next selection. */
export function Read<T>(props: {
  path: string;
  reload?: number;
  serviceMessage?:(error:ApiError)=>string|undefined;
  children: (data: T, refresh: () => void) => JSX.Element;
}) {
  const [revision, setRevision] = createSignal(0);
  const [state, setState] = createSignal<ResponseState<T>>({loading:true});
  function refresh() { setRevision(v => v + 1); }

  createEffect(() => ({path: props.path, revision: revision(), reload: props.reload}), ({path}) => {
    const controller = new AbortController();
    setState({loading:true});
    const describe=props.serviceMessage;
    api<T>(path, { signal: controller.signal }).then(data => {
      if (!controller.signal.aborted) setState({loading: false, data});
    }).catch(reason => {
      if (!controller.signal.aborted) setState({loading: false, error:(reason instanceof ApiError && describe?.(reason)) || message(reason)});
    });
    return () => controller.abort();
  });

  function content() {
    const view = state();
    return 'data' in view ? view : undefined;
  }
  function failure() {
    const view = state();
    return 'error' in view ? view.error : '';
  }
  return (
    <Switch fallback={<p role="status" class="muted">読み込み中…</p>}>
      <Match when={failure()}>
        <div class="read-error">
          <p role="alert">{failure()}</p>
          <button class="outline" onClick={refresh}>再試行</button>
        </div>
      </Match>
      <Match keyed when={content()}>{view => props.children(view.data, refresh)}</Match>
    </Switch>
  );
}

function instant(value:string) {
  return new Date(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?$/.test(value) ? value + 'Z' : value);
}

export function dateTime(value: string | null | undefined) {
  if (!value) return '—';
  const parsed = instant(value);
  return Number.isNaN(+parsed) ? '—' : parsed.toLocaleString('ja-JP', { dateStyle: 'medium', timeStyle: 'short' });
}

export function shortDateTime(value:string, now = new Date()) {
  const date = instant(value);
  if (!Number.isFinite(+date)) return '—';
  const day = (d:Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  const days = (day(date) - day(now)) / 86400000;
  const prefix = days === 0 ? '' : days === 1 ? '明日 ' : days === -1 ? '昨日 ' :
    (date.getFullYear() === now.getFullYear() ? '' : date.getFullYear() + '/') +
    (date.getMonth() + 1) + '/' + date.getDate() + ' ';
  return prefix + date.getHours() + ':' + String(date.getMinutes()).padStart(2, '0');
}
