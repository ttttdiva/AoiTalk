import { stableId } from '../../stableId';
import { createEffect, createMemo, createSignal, onSettled } from 'solid-js';
import { api, ApiError, json, message, request, type ScreenProps } from '../../platform';
import { activeRules, serverFilter, type Conditions } from './FilterRules';
import { localDay, scopeQuery, type Task, type TaskDetail } from './model';

export type Load<T> = {
  data: () => T | undefined;
  busy: () => boolean;
  error: () => string;
  reload: () => void;
};

// A changed scope immediately hides the previous response, even if abort
// races a resolved fetch. A refresh of the same scope keeps the view stable.
export function useLoad<T>(path: () => string, fetcher = (url: string, signal: AbortSignal) =>
  api<T>(url, { signal })): Load<T> {
  const url = createMemo(path);
  const [revision, bump] = createSignal(0);
  const [answer, setAnswer] = createSignal<{
    url: string; revision: number; value?: T; error?: string;
  }>();
  createEffect(() => ({ url: url(), revision: revision() }), key => {
    if (!key.url) {setAnswer(undefined);return;}
    const job = new AbortController();
    void fetcher(key.url, job.signal).then(value => {
      if (!job.signal.aborted) setAnswer({ ...key, value });
    }, error => {
      if (!job.signal.aborted) setAnswer({ ...key, error: message(error) });
    });
    return () => job.abort();
  });
  const current = createMemo(() => answer()?.url === url() ? answer() : undefined);
  return {
    data: () => current()?.value,
    busy: () => !!url() && current()?.revision !== revision(),
    error: () => current()?.error ?? '',
    reload: () => bump(n => n + 1),
  };
}

export function useGuard(ctx: () => ScreenProps, allow: () => boolean, unsaved: () => boolean) {
  onSettled(() => {
    const remove = ctx().registerGuard(allow);
    function beforeUnload(event: BeforeUnloadEvent) {
      if (unsaved()) event.preventDefault();
    }
    window.addEventListener('beforeunload', beforeUnload);
    return () => {
      remove();
      window.removeEventListener('beforeunload', beforeUnload);
    };
  });
}

export function useCommand(ctx: () => ScreenProps) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  let locked = false;
  let disposed = false;
  onSettled(() => () => { disposed = true; });
  useGuard(ctx, () => !locked, () => locked);

  async function createRequest<T>(call: () => Promise<T>, done: (value: T) => void) {
    if (locked || disposed) return;
    if (!ctx().online) {
      setError('オフラインです。再接続後に操作してください。');
      return;
    }
    locked = true;
    setBusy(true);
    setError('');
    let value: T;
    try {
      value = await call();
    } catch (reason) {
      if (!disposed) {
        setError(reason instanceof ApiError && reason.code === 'task_cas_stale'
          ? 'このタスクは別の画面で更新されました。入力内容を控え、再読み込みしてください。'
          : message(reason));
      }
      return;
    } finally {
      locked = false;
      if (!disposed) setBusy(false);
    }
    if (!disposed) done(value);
  }
  return { busy, error, createRequest };
}

export const pageSize = 40;
export type TaskPage = { tasks: Task[]; more: boolean };
export type TaskFilter = {
  showClosed: boolean; showFuture: boolean; overdue: boolean;
};
export function taskUrl(scope: string, search: string, assignee: string, page: number, filter?: TaskFilter, conditions?: Conditions) {
  const params = scopeQuery(scope);
  params.set('projection', 'compact');
  params.set('limit', String(pageSize));
  params.set('offset', String(page * pageSize));
  return filteredTasksUrl(params, search, assignee, filter, conditions);
}

export type TaskCounts = {projects:Record<string,number>; spaces:Record<string,number>; total:number};

// The tree spans every participating scope, independent of the selected page.
export function taskCountsUrl(search: string, assignee: string, filter: TaskFilter, conditions: Conditions) {
  const params = new URLSearchParams({ projection: 'compact', counts: 'true', limit: '1' });
  const rules = activeRules(conditions);
  if (rules.length) {
    params.set('rules', JSON.stringify({ ...conditions, rules }));
    params.set('day', localDay());
  }
  return filteredTasksUrl(params, search, assignee, filter, conditions);
}

function filteredTasksUrl(params: URLSearchParams, search: string, assignee: string, filter?: TaskFilter, conditions?: Conditions) {
  const sf = conditions ? serverFilter(conditions) : undefined;
  if (search.trim()) params.set('search', search.trim());
  if (!params.has('counts')) {
    if (sf?.status) params.set('status', sf.status);
    if (sf?.priority) params.set('priority', sf.priority);
  }
  if (assignee) params.set('assignee_id', assignee);
  if (filter) {
    if (!params.has('counts')) params.set('timing', 'true');
    if (!filter.showClosed && !sf?.includesClosed) params.set('unfinished', 'true');
    if (!filter.showFuture) params.set('hide_future', 'true');
    if (filter.overdue) params.set('overdue', 'true');
  }
  return '/api/tasks?' + params;
}
export async function taskPage(path: string, signal: AbortSignal): Promise<TaskPage> {
  const response = await request(path, { signal });
  const tasks: Task[] = await response.json();
  if (!Array.isArray(tasks)) throw new ApiError(502, 'タスク一覧を読み取れません。');
  return { tasks, more: response.headers.get('x-aoitalk-has-more') === 'true' };
}

// Keep the previous object for every task whose content is the same.
export function sameTasks(previous: Task[] | undefined, next: Task[]) {
  if (!previous) return next;
  const known = new Map(previous.map(task => [task.id, task]));
  return next.map(task => {
    const old = known.get(task.id);
    return old && JSON.stringify(old) === JSON.stringify(task) ? old : task;
  });
}

export type Anchor = {task_id:string; expected_updated_at:string};
export type TaskOperation =
  | { action: 'create'; payload: Record<string, unknown>; insert_after?: Anchor; insert_before?: Anchor }
  | { action: 'update'; task_id: string; expected_updated_at: string; changes: Record<string, unknown>; insert_after?: Anchor; insert_before?: Anchor }
  | { action: 'delete'; task_id: string; expected_updated_at: string }
  | { action: 'restore'; task_id: string; deletion_batch_id: string };
type Receipt = {
  committed: boolean;
  operation_id: string;
  action: string;
  details_redacted?: boolean;
  result: { id: string; updated_at?: string; deletion_batch_id?: string } | null;
};

// Each editor owns its receipt key. A lost HTTP response is not evidence
// that a write failed. Inspect the receipt before an identical re-submit.
export function taskOperation() {
  let pending: { id: string; body: string } | undefined;
  const unknown = () => new ApiError(503,
    '保存結果が未確認です。同じ内容で再確認してください。', 'unconfirmed');
  return async (op: TaskOperation) => {
    const body = JSON.stringify(op);
    if (pending && pending.body !== body) throw unknown();
    const key = pending ?? { id: stableId(), body };
    const path = '/api/tasks/operations/' + key.id;
    const verify = (receipt: Receipt) => {
      if (!receipt?.committed || receipt.operation_id !== key.id || receipt.action !== op.action) throw unknown();
      pending = undefined;
      if (!receipt.result?.id || receipt.details_redacted)
        throw new ApiError(403, '操作は確定しましたが、詳細は表示できません。一覧を更新してください。', 'committed_redacted');
      return receipt.result;
    };
    const observe = async () => {
      try {
        return await api<Receipt>(path);
      } catch (error) {
        if (error instanceof ApiError && error.status === 404 && error.code === 'not_observed') return null;
        throw unknown();
      }
    };
    if (pending) {
      const saved = await observe();
      if (saved) return verify(saved);
    }
    pending = key;
    let response: Receipt;
    try {
      response = await api<Receipt>(path, json('PUT', op));
    } catch (error) {
      if (error instanceof ApiError && error.status >= 400 && error.status < 500
        && error.status !== 408) {
        pending = undefined;
        throw error;
      }
      const saved = await observe();
      if (!saved) throw unknown();
      return verify(saved);
    }
    return verify(response);
  };
}

export function update(task: TaskDetail, changes: Record<string, unknown>): TaskOperation {
  return { action: 'update', task_id: task.id, expected_updated_at: task.updated_at, changes };
}

export async function schedulePage(path:string, signal:AbortSignal):Promise<TaskPage> {
  const tasks:Task[] = [];
  const seen = new Set<string>();
  const url = new URL(path,location.origin);
  url.searchParams.set('limit','100');
  if (url.hash === '#schedule') url.searchParams.delete('timing');
  for (;;) {
    signal.throwIfAborted();
    url.searchParams.set('offset',String(tasks.length));
    const page = await taskPage(url.pathname + url.search,signal);
    if ((page.more && !page.tasks.length) || page.tasks.some(task => seen.has(task.id)))
      throw new ApiError(409,'一覧の並び順が変わりました。再読み込みしてください。');
    for (const task of page.tasks) { tasks.push(task); seen.add(task.id); }
    if (!page.more) return {tasks,more:false};
  }
}
