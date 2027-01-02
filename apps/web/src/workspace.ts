import { ApiError, api, json } from './platform';
import type { components, operations } from './openapi';

export type Kind = operations['read_workspace_page']['parameters']['path']['kind'];
export type Entry = components['schemas']['WorkspaceEntry'];
export type Page = components['schemas']['WorkspacePage'];

export const sections = {
  memories: '個人の記憶',
  conversations: '会話',
  tasks: 'タスク',
  projects: 'プロジェクト',
  docs: 'Docs',
  cards: 'カンバン',
} as const satisfies Record<Kind,string>;

function isEntry(value: unknown): value is Entry {
  if (!value || typeof value !== 'object') return false;
  const entry = value as Record<string, unknown>;
  return !!entry.id && (entry.session_id == null || typeof entry.session_id === 'string') &&
    ['id', 'title', 'body', 'status', 'updated_at', 'source']
    .every(key => typeof entry[key] === 'string')
    && (entry.version === null || Number.isSafeInteger(entry.version));
}

export async function loadPage(kind: Kind, query: string, limit: number, signal: AbortSignal): Promise<Page> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (query) params.set('q', query);
  const page = await api<Page>(`/api/v2/workspace/${kind}?${params}`, { signal });
  if (!Array.isArray(page?.items) || !page.items.every(isEntry) || typeof page.has_more !== 'boolean') {
    throw new ApiError(502, '一覧の形式を確認できません。再読み込みしてください。');
  }
  return page;
}

export async function correctMemory(id: string, content: string, version: number) {
  const patch: components['schemas']['MemoryCorrection'] = {content,version};
  const saved = await api<components['schemas']['CorrectionReceipt']>(
    `/api/v2/workspace/memories/${encodeURIComponent(id)}`, json('PATCH',patch));
  if (!saved?.id || typeof saved.id !== 'string' || saved.id === id || saved.version !== version + 1) {
    throw new ApiError(502, '保存結果を確認できませんでした。再読み込みして内容を確認してください。');
  }
  return saved.id;
}

export async function logout() {
  const result = await api<{authenticated:boolean;global_revocation:boolean}>('/api/auth/logout', json('POST', {}));
  if (result?.authenticated !== false || result.global_revocation !== true) {
    throw new ApiError(503, 'すべての端末での失効を確認できません。');
  }
}

export async function login(username: string, password: string, source: 'local' | 'active_directory') {
  const result = await api<{authenticated:boolean}>('/api/auth/login', json('POST', { username, password, credential_source: source }));
  if (result?.authenticated !== true) throw new ApiError(401, '認証に失敗しました。');
}

const labels = new Map(Object.entries({
  active: '有効', pending: '待機中', waiting: '待機中', open: 'オープン', todo: 'オープン',
  in_progress: '進行中', running: '実行中', succeeded: '成功',
  failed: '失敗', closed: '終了', cancelled: 'キャンセル済み',
  blocked: '対応待ち', on_hold: '保留中', completed: '完了',
  waiting_next_occurrence: '次回待ち', manual: '手動', user: '個人',
  conversation: '会話', project: 'プロジェクト', task: 'タスク',
  ready: '準備完了', idle: '待機中', generating: '応答中', archived: 'アーカイブ済み',
  manual_update: '手動で訂正', correction: '訂正', scope_move: '範囲の変更', verified: '確認済み', inferred: '推定',
}));

export function label(key: string) {
  return labels.get(key) ?? key;
}

const date = new Intl.DateTimeFormat('ja-JP', {dateStyle: 'short'});
const timestamp = new Intl.DateTimeFormat('ja-JP', {dateStyle: 'medium', timeStyle: 'short'});
export function displayTime(raw: string, short = false) {
  const value = new Date(raw);
  return Number.isNaN(value.valueOf()) ? raw : (short ? date : timestamp).format(value);
}
