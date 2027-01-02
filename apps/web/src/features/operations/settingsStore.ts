import { createEffect, createSignal, onSettled, useContext } from 'solid-js';

import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { History, useSettingChange } from '../settings/settingHistory';
import { createQuery } from './async';
import type { Schema } from './domain';

// 個人版だけの経路の項目は共有のAPI仕様に載せないので、型はこの画面(配布対象外)で持つ。
type PersonalRoute = { adult_routing_enabled?: boolean | null };
export type Plane = Schema['AoidotsControlPlaneOut'] & PersonalRoute;
type PlanePatch = Partial<Schema['AoidotsControlPlanePatch'] & PersonalRoute>;

/** すぐ保存する設定。変更は先に画面へ出し、1件ずつ順に送る。失敗した時は、保存済みの値に戻す。 */
export function createSaved<T>(path: () => string | undefined, read = (url: string, signal: AbortSignal): Promise<T | undefined> => api<T>(url, { signal })) {
  const record = useSettingChange();
  type Notice = { label: string; display: string };
  type Item = { notice?: Notice | undefined; mutate: (value: T) => T; send: (base: T, next: T) => Promise<unknown>; done: ((next: T) => void) | undefined };
  let latest: T | undefined;
  let queue: Item[] = [];
  let working = false;
  let pending: Promise<boolean> | undefined;
  const history = useContext(History);
  onSettled(() => {
    const editor = { pending: () => working, flush: () => pending ?? Promise.resolve(false) };
    history?.editors.add(editor);
    return () => { history?.editors.delete(editor); };
  });
  const [value, setValue] = createSignal<{ data: T | undefined }>({ data: undefined });
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const query = createQuery<T>(path, async (url, signal) => {
    const data = await read(url, signal);
    if (data === undefined) throw new ApiError(502, '設定を読み取れませんでした。');
    if (!signal.aborted) latest = data;
    return data;
  });
  createEffect(query.data, data => { if (!working) setValue({ data }); });

  async function work() {
    working = true;
    setBusy(true);
    try {
      for (let item = queue[0]; item && latest !== undefined; item = queue[0]) {
        const before: T = latest;
        const next = item.mutate(before);
        const scope = path();
        const reply = await item.send(before, next);
        if (reply === undefined) await query.reload();
        else { latest = reply as T; query.replace(latest); }
        queue.shift();
        const done = item.done;
        setValue({ data: queue.reduce<T>((data, row) => row.mutate(data), latest) });
        done?.(next);
        // 再送するのは編集した設定だけ。期待値やバージョンは毎回最新の応答から取る。
        const { notice, send } = item;
        if (notice && scope && scope === path()) {
          const keys = (Object.keys(next as object) as (keyof T)[]).filter(key =>
            next[key] !== before[key] && JSON.stringify(next[key]) !== JSON.stringify(before[key]));
          const pick = (source: T) => Object.fromEntries(keys.map(key => [key, source[key]]));
          const old = pick(before), changed = pick(next);
          if (keys.length) record(notice.label, notice.display, async forward => {
            if (working || latest === undefined || query.busy() || !query.data()) return false;
            setError('');
            queue.push({ mutate: now => ({ ...now, ...(forward ? changed : old) }), send, done });
            pending = work();
            return pending;
          }, () => scope === path());
        }
      }
      return true;
    } catch (reason) {
      queue = [];
      setError(message(reason));
      await query.reload();
      return false;
    } finally {
      working = false;
      setValue({ data: latest });
      setBusy(false);
    }
  }
  /** send は保存後の全体を返すか、何も返さずに読み直しを任せる。 */
  function change(mutate: (value: T) => T, send: (base: T, next: T) => Promise<T | void>, done?: (next: T) => void, notice?: Notice) {
    const shown = value().data;
    if (shown === undefined || latest === undefined) return;
    setError('');
    queue.push({ mutate, send, done, notice });
    setValue({ data: queue.reduce<T>((data, row) => row.mutate(data), latest) });
    if (!working) pending = work();
  }
  return { data: () => value().data, loading: query.busy, loadError: query.error, busy, error, clear: () => setError(''), reload: query.reload, change };
}
export type Saved<T> = ReturnType<typeof createSaved<T>>;

export async function saveSetting(key: string, value: object | string) {
  const result = await api<{ success: boolean }>('/api/settings', json('PATCH', { key, value, persist: true }));
  if (!result?.success) throw new ApiError(502, '保存結果を確認できませんでした。');
  return result;
}

const plane = '/api/aoidots/control-plane';
export const createPlane = (on: () => boolean) => createSaved<Plane>(() => on() ? plane : undefined);
export function editPlane(store: Saved<Plane>, patch: PlanePatch | ((now: Plane) => PlanePatch), done?: () => void) {
  const part = (now: Plane) => typeof patch === 'function' ? patch(now) : patch;
  const labels = { mode: '実行先', model_id: 'ローカルモデル', keep_warm: 'ローカルモデルの常駐',
    cloud_fallback: 'クラウドへの自動切り替え', adult_routing_enabled: 'NSFWモデルの使用', paused_harnesses: '提供元' };
  const current = store.data();
  if (!current) return;
  const requested = part(current);
  const name = Object.keys(requested)[0] as keyof typeof labels;
  const value = requested[name];
  const display = typeof value === 'boolean' ? (value ? 'オン' : 'オフ') : Array.isArray(value) ? '新しい使用設定' :
    value === 'cloud' ? 'クラウド' : value === 'local' ? 'ローカル' : value ?? '自動選択';
  store.change(now => {
    const next = part(now);
    return { ...now, ...next, ...('model_id' in next && { configured_model_id: next.model_id ?? null, model_id: now.model_id }) } as Plane;
  }, (_, next) => api<Plane>(plane, json('PATCH', Object.fromEntries(Object.keys(requested).map(key =>
    [key, key === 'model_id' ? next.configured_model_id : next[key as keyof Plane]])))), done, { label: labels[name], display });
}

export const admin = (screen: ScreenProps) => screen.user?.role === 'admin';
