import { api, ApiError, json } from '../../../platform';
import { operationKey } from '../../operations/async';
import { segment, type Schema } from '../../operations/domain';

/** These routes are local to AoiTalk. Jobs remain separate from external
 * engagements: displaying a proposal must never start an external action. */
export const areas = {
  overview: '活動状況',
  resources: '共有リソース',
  connections: '外部連携',
  opportunities: '外部案件',
  actions: '承認と照合',
  studio: '発信用の人格',
  content: '企画と原稿',
  research: '調査',
  calendar: '発信予定',
};
export type Area = keyof typeof areas;
export const supported = (name?: string) => !!name && (Object.hasOwn(areas, name) || name === 'review');
export const root = '/api/operations';
export const media = root + '/media';
export const entity = (name: string, id: string) => root + '/' + name + '/' + segment(id);
export const mediaItem = (name: string, id: string) => media + '/' + name + '/' + segment(id);

export function sourceUrl(raw: unknown) {
  if (typeof raw !== 'string' || !raw.trim()) return undefined;
  try {
    const url = new URL(raw);
    return (url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password ? url.href : undefined;
  } catch { return undefined; }
}

/** Activity and creation APIs differ in whether the server persists operation
 * keys. Reuse an unchanged key after transport failure. The caller must reconcile
 * non-idempotent operations and may not retry them blindly.
 */
export function command() {
  const key = operationKey();
  async function execute<T>(url: string, method: string, body: unknown, includeKey = false) {
    const id = key.claim([url,method,body]);
    const values = includeKey ? { ...body as object, idempotency_key: id } : body;
    const init = json(method, values);
    const result = await api<T>(url, { ...init, headers: { ...init.headers, 'Idempotency-Key': id } });
    key.clear();
    return result;
  }
  return execute;
}

export function confirmed<T extends { id?: string | null }>(value: T, id?: string) {
  if (!value?.id || (id && value.id !== id)) throw new ApiError(502, '保存先を確認できません。最新の状態を取得してください。');
  return value;
}

export function uncertain(reason: unknown) {
  return !(reason instanceof ApiError) || !reason.status || reason.status >= 500;
}

export const typedState: Record<string, string> = {
  open:'受付中', archived:'保管済み', application_drafted:'提案準備済み', approved:'承認済み', proposed:'確認待ち',
  contract_accepted:'受注済み', attempting:'実行中', waiting:'待機', pending:'受付済み',
  rejected:'却下', executing:'実行中', submitted:'送信済み', ready:'準備完了', draft:'下書き',
  adopted:'採用済み', awaiting_adoption:'採用待ち', needs_review:'要確認', published:'公開済み', in_progress:'進行中',
  running:'実行中', paused:'一時停止', cancelled:'取消済み', awaiting_approval:'承認待ち', pending_approval:'承認待ち',
  review_required:'要確認', passed:'合格', not_run:'未確認', cleared:'確認済み', blocked:'保留',
  manual:'手動', provider:'提供元', uncertain:'結果の照合が必要', failed:'失敗', succeeded:'完了',
  unverified:'未確認', verified:'確認済み', unknown:'未確認', connected:'接続済み', disabled:'無効',
  submitted_confirmed:'送信確認済み', active:'有効', expired:'期限切れ', queued:'順番待ち', candidate:'候補',
};
export function stateName(value?: string | null) {
  if (!value) return '未確認';
  return Object.hasOwn(typedState,value) ? typedState[value]! : value;
}

export function validateReceipt(row: Schema['ActionResponse']) {
  return !!row.id && typeof row.version === 'number' && Number.isSafeInteger(row.version) && row.version > 0 &&
    typeof row.action_version === 'number' && row.action_version > 0 && Number.isSafeInteger(row.action_version) &&
    typeof row.payload_hash === 'string' && /^[a-f\d]{64}$/i.test(row.payload_hash) &&
    Array.isArray(row.artifact_hashes) && row.artifact_hashes.every(value => /^[a-f\d]{64}$/i.test(value));
}
