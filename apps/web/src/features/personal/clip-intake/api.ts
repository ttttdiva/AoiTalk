import { api, ApiError, apiUrl, basePath, json } from '../../../platform';
import { idPart } from '../../docs/api';

const base = '/api/personal/clip-intake';

export const routes = {
  finance_receipt: '家計台帳',
  person: '人物',
  contract: '契約・サブスク',
  purchase: '購入品・家電',
  docs: 'Docs',
  files: 'Files',
  unknown: '未判定',
} as const;
export type RouteKind = keyof typeof routes;
export type TargetRoute = Exclude<RouteKind, 'unknown'>;
export const targetRoutes = Object.keys(routes).filter((key): key is TargetRoute => key !== 'unknown');

const routeAliases: Record<string, string> = {
  subscription: '契約・サブスク',
  contract_subscription: '契約・サブスク',
  personal_contract: '契約・サブスク',
  appliance: '購入品・家電',
  purchase_appliance: '購入品・家電',
  personal_purchase: '購入品・家電',
  personal_document: '個人書類',
  document: '個人書類',
};

export const statuses = {
  routed: '振り分け済み', needs_review: '要確認', duplicate: '重複', corrected: '訂正済み', failed: '失敗',
} as const;
export type Status = keyof typeof statuses;
export const statusLabel = (status: string) => Object.hasOwn(statuses, status) ? statuses[status as Status] : '処理中';
export const pending = (record: IntakeRecord) => !Object.hasOwn(statuses, record.status);
export const routeLabel = (kind: string) =>
  Object.hasOwn(routes, kind)
    ? routes[kind as RouteKind]
    : Object.hasOwn(routeAliases, kind)
      ? routeAliases[kind]
      : routes.unknown;

export interface TaskCandidate {
  title: string;
  due_hint?: string | null;
  due_date?: string | null;
  reason?: string | null;
  created_task_id?: string | null;
  task_id?: string | null;
}

export interface ReviewExplanation {
  code?: string | null;
  stage?: string | null;
  cause?: string | null;
  state?: string | null;
  next?: string | null;
}

export interface IntakeRecord {
  id: string;
  original_sha256?: string | null;
  original_filename?: string | null;
  original_mime?: string | null;
  source_label?: string | null;
  source_text?: string | null;
  route_kind: string;
  sub_kind?: string | null;
  destination_id?: string | null;
  destination_url?: string | null;
  destination_label?: string | null;
  destination_meta?: Record<string, unknown> | null;
  confidence?: number | null;
  model_used?: string | null;
  reason?: string | null;
  status: string;
  review_reason?: string | null;
  review_explanation?: ReviewExplanation | null;
  aoidots_chat_id?: string | null;
  task_candidates?: TaskCandidate[] | null;
  correction_history?: Record<string, unknown>[] | null;
  original_url?: string | null;
  created_at?: string | null;
}

export type Counts = Partial<Record<Status, number>>;

export interface SearchItem {
  kind: string;
  title: string;
  snippet?: string | null;
  original_link?: string | null;
  original_url?: string | null;
  destination_url?: string | null;
  url?: string | null;
  metadata?: Record<string, unknown> | null;
}

export interface Correction {
  target_route: TargetRoute;
  person_action?: 'create' | 'merge';
  person_id?: string;
  note?: string;
  learn_hint: true;
}

export type Filter = 'review' | 'all' | TargetRoute;
export const filters: [Filter, string][] = [
  ['review', '要確認箱'], ['all', 'すべて'], ...targetRoutes.map((key): [Filter, string] => [key, routes[key]]),
];

function invalid(): never {
  throw new ApiError(502, '台帳の応答を読み取れません。最新の状態を確認してください。');
}

export const isRecord = (value: unknown): value is IntakeRecord => !!value && typeof value === 'object' &&
  typeof (value as IntakeRecord).id === 'string' && !!(value as IntakeRecord).id &&
  typeof (value as IntakeRecord).status === 'string' && typeof (value as IntakeRecord).route_kind === 'string';

function one(value: unknown): IntakeRecord {
  const record = (value as { record?: unknown } | null)?.record;
  return isRecord(record) ? record : invalid();
}

export async function listRecords(filter: Filter, signal: AbortSignal, limit = 50) {
  const query = new URLSearchParams();
  if (filter === 'review') query.set('status', 'needs_review');
  else if (filter !== 'all') query.set('route_kind', filter);
  query.set('limit', String(limit));
  const data = await api<{ records?: unknown; counts?: unknown }>(`${base}/records?${query}`, { signal });
  if (!Array.isArray(data?.records) || !data.records.every(isRecord)) invalid();
  return { records: data.records as IntakeRecord[], counts: (data.counts ?? {}) as Counts };
}

/** Returns null when the server does not offer the ledger to this user. Other failures are thrown. */
export async function probeIntake(signal: AbortSignal): Promise<Counts | null> {
  try {
    return (await listRecords('all', signal, 1)).counts;
  } catch (reason) {
    if (reason instanceof ApiError && [403, 404, 405, 501].includes(reason.status)) return null;
    throw reason;
  }
}

export async function sendIntake(source: string, files: File[], signal: AbortSignal): Promise<IntakeRecord[]> {
  const form = new FormData();
  form.append('source_text', source);
  for (const file of files) form.append('files', file);
  form.append('source_label', 'web_clip');
  const data = await api<{ records?: unknown }>(`${base}/ingest`, {
    method: 'POST', body: form, signal, timeoutMs: 300_000,
  });
  if (!Array.isArray(data?.records) || !data.records.every(isRecord)) invalid();
  return data.records as IntakeRecord[];
}

const recordUrl = (id: string) => `${base}/records/${idPart(id)}`;

export async function correctRecord(id: string, correction: Correction, signal: AbortSignal) {
  return one(await api(`${recordUrl(id)}/correct`, { ...json('POST', correction), signal, timeoutMs: 180_000 }));
}

export async function retryRecord(id: string, note: string, signal: AbortSignal) {
  const body: Record<string, unknown> = { quality: 'high' };
  if (note.trim()) body.note = note.trim();
  return one(await api(`${recordUrl(id)}/retry`, { ...json('POST', body), signal, timeoutMs: 300_000 }));
}

export async function requestAoidots(id: string, note: string, signal: AbortSignal) {
  const data = await api<{ record?: unknown; chat_id?: string }>(`${recordUrl(id)}/aoidots-request`, {
    ...json('POST', note.trim() ? { note: note.trim() } : {}), signal, timeoutMs: 120_000,
  });
  return { record: one(data), chatId: typeof data?.chat_id === 'string' ? data.chat_id : '' };
}

export async function createTask(id: string, index: number, signal: AbortSignal) {
  return one(await api(`${recordUrl(id)}/create-task`, { ...json('POST', { candidate_index: index }), signal }));
}

export async function searchIntake(q: string, signal: AbortSignal): Promise<SearchItem[]> {
  const data = await api<{ items?: unknown }>(`${base}/search?${new URLSearchParams({ q })}`, { signal });
  if (!Array.isArray(data?.items)) invalid();
  return data.items as SearchItem[];
}

export interface Link {
  href: string;
  inApp: boolean;
}

/** Server-provided links are data: only application paths and plain web addresses become anchors. */
export function safeLink(raw: string | null | undefined): Link | null {
  if (!raw) return null;
  if (/^https?:\/\//i.test(raw)) return { href: raw, inApp: false };
  if (raw.startsWith('#/')) return { href: raw, inApp: true };
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return null;
  if (raw.startsWith('/api/')) {
    try { return { href: apiUrl(raw), inApp: false }; } catch { return null; }
  }
  const hash = raw.indexOf('#/');
  return hash < 0 ? { href: basePath() + raw, inApp: false } : { href: raw.slice(hash), inApp: true };
}

const metaLabels: Record<string, string> = {
  store: '店', merchant: '店', date: '日付', occurred_on: '日付', purchased_on: '購入日', purchase_date: '購入日',
  amount: '金額', total: '金額', price: '料金', fee: '料金', currency: '通貨', category: 'カテゴリ',
  name: '名前', person_name: '名前', company: '会社', affiliation: '会社・所属', relation: '関係',
  channel: '接点', contact: '連絡先', provider: '契約先', vendor: '契約先', plan: '内容',
  renewal_date: '更新日', cancellation_terms: '解約条件', warranty_until: '保証期限', warranty_date: '保証期限',
  summary: '要約', rating: '区分', prompt: 'プロンプト', path: '保存場所',
};
const hiddenMetaKeys = new Set(['tags', 'has_generation_metadata', 'id', 'sub_kind']);

export function tagsOf(meta: Record<string, unknown> | null | undefined): string[] {
  return Array.isArray(meta?.tags) ? meta.tags.filter((tag): tag is string => typeof tag === 'string' && !!tag) : [];
}

/** Flat values only; identifiers and nested structures are not meaningful to read. */
export function metaEntries(meta: Record<string, unknown> | null | undefined): [string, string][] {
  return Object.entries(meta ?? {}).flatMap(([key, value]): [string, string][] => {
    if (hiddenMetaKeys.has(key) || key.endsWith('_id')) return [];
    if (typeof value !== 'string' && typeof value !== 'number') return [];
    const text = String(value);
    return text ? [[metaLabels[key] ?? key, text.length > 300 ? text.slice(0, 300) + '…' : text]] : [];
  });
}

export interface PersonCandidate {
  id: string;
  label: string;
}

export function personCandidates(meta: Record<string, unknown> | null | undefined): PersonCandidate[] {
  const rows = meta?.person_candidates;
  if (!Array.isArray(rows)) return [];
  return rows.flatMap((row) => {
    const person = row as { id?: unknown; name?: unknown; company?: unknown } | null;
    if (typeof person?.id !== 'string' || !person.id || typeof person.name !== 'string') return [];
    return [{ id: person.id, label: typeof person.company === 'string' && person.company
      ? `${person.name}（${person.company}）` : person.name }];
  });
}
