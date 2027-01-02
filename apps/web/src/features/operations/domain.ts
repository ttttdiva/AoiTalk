import type { components } from '../../openapi';
import type { Reaction } from '../chat/reactionUpdates';
// edition:personal begin personal
import type { components as personal } from '../../../../../frontend/src/lib/api-types.personal';
// edition:personal end personal
import { names as selectionRoles } from '../settings/selection';
import { nonempty, record } from './protocol';

export type Schema =
  // edition:personal begin personal
  personal['schemas'] &
  // edition:personal end personal
  components['schemas'];
export type ResidentMessage = Schema['AoidotsMessageOut'] & { metadata?: { reactions?: Reaction[] } | null };
export type CardStatus = Schema['ChatRow']['status'];
export type Agent = Schema['AgentIdentityListItem'];
export function myAgents(agents: Agent[], userId?: string) {
  if (!userId) return [];
  return agents.filter(a => (a.created_by_user_id ?? a.created_by) === userId);
}
export type Revision = Schema['AgentRevisionProjection'];
export type Automation = Schema['AutomationView'];
export type Destination = { id: string; name: string };

export function residentMessage(raw: unknown): raw is ResidentMessage {
  return record(raw) && (raw.role === 'user' || raw.role === 'assistant') && nonempty(raw.id)
    && typeof raw.content === 'string';
}

const labels: Record<string, string> = {
  recovering: '復旧中', active: '有効', queued: '順番待ち', running: '実行中', waiting_human: '回答待ち',
  succeeded: '完了', completed: '完了', failed: '失敗', cancelled: '中止', canceled: '中止', skipped: '見送り',
  claimed: '確保済み', pending: '待機', waiting: '待機', current: '通常', paused: '一時停止', archived: '保管済み',
  blocked: '対応待ち', uncertain: '要確認', dead_letter: '保留', awaiting_approval: '承認待ち', draft: '下書き',
  retired: '引退', plan: '計画', work: '作業', review: 'レビュー', revise: '修正', return: '報告',
  verify: '検証',
  integration: '統合', superseded: '置換済み', reassigned: '再割当済み', dependencies: '先行工程待ち', human: '本人の回答待ち',
  resource: 'リソース待ち', resource_force: 'リソース再開待ち', route_quality: '適任者待ち',
  owner_proxy: '代理回答待ち', idle: '待機', starting: '起動中', ready: '準備完了', busy: '処理中', unavailable: '利用不可',
  autonomous: '自律', supervised: '監督あり', partial: '部分達成', incomplete: '未完了', stale: '更新停止',
  ...selectionRoles, leader: '自動化の起点', reviewer: 'レビュー', verifier: '検証', plan_lead: '計画',
  progress: '進捗報告', instruction: '作業指示',
  request: '依頼', question: '質問', answer: '回答', result: '結果', output: '出力', amendment: '指示変更',
  verdict: '判定', rework: '再作業', end: '終了', system: 'システム', plan_returned: '計画の差し戻し',
  review_limit: 'レビュー回数', recorder: '記録', route: '実行経路', stall: '停滞', requeue: '再割当',
  command: 'コマンド', tool: 'ツール', thinking: '思考', message: 'メッセージ', status: '状態', omitted: '省略',
  agent: '担当', coding: '実装', research: '調査', general: '汎用', design: '設計',
  route_capacity: '実行経路の空き待ち',
  global_capacity: '全体の実行枠待ち', base_waiting: '開始版の担当待ち', base_failed: '開始版の担当が終了',
  in_place_write_busy: '同じ作業先の書き込み待ち', retry_wait: '再試行待ち', budget_exceeded: '予算超過',
};
export const label = (key?: string | null) => key ? Object.hasOwn(labels, key) ? labels[key]! : key : '—';
export const terminal = (status: string) => ['succeeded', 'failed', 'cancelled', 'canceled'].includes(status);
export const problem = (status: string) => ['recovering', 'failed', 'blocked', 'uncertain', 'dead_letter', 'awaiting_approval', 'waiting_human'].includes(status);

/* ---- 仕事のチャット ---- */
export const cardWords: Record<CardStatus, string> = { queued: '順番待ち', running: '実行中', blocked: '返事待ち', done: '完了', failed: '失敗', cancelled: '中止' };
const assignees: Record<string, string> = {
  // edition:personal begin personal
  codex: 'Codex', claude_code: 'Claude Code', antigravity: 'Antigravity', grok: 'Grok Build', muse: 'Muse', gemini_web: 'Gemini Web', sakana_web: 'Sakana Web',
  sakana_code: 'Sakana Code', gpt_dots: 'GPT dots', grok_bot: 'Grok Web', claude_duet: 'Claude Duet', cue: 'Cue', pickle: 'Pickle', dola: 'Dola',
  // edition:personal end personal
  mistral_vibe: 'Mistral Vibe', opencode_free: 'OpenCode', pool: 'Gemini API（無料枠）', gemini: 'Gemini API（従量課金）', local_llm: 'ローカル',
};
export const assigneeName = (id?: string | null) => id ? assignees[id] ?? id : '';

export function mergeMessages(messages: ResidentMessage[], delta: ResidentMessage[]) {
  const values = new Map<string, ResidentMessage>();
  const identities = new Map<string, string>();
  for (const msg of [...messages, ...delta]) {
    if (msg.client_message_id) {
      const key = msg.role + '/' + msg.client_message_id;
      const previous = identities.get(key);
      if (previous && previous !== msg.id) values.delete(previous);
      identities.set(key, msg.id);
    }
    // Replayed aoidots.message and POST receipts carry the body without reaction metadata.
    const metadata = values.get(msg.id)?.metadata;
    values.set(msg.id, metadata && !msg.metadata ? { ...msg, metadata } : msg);
  }
  return [...values.values()].sort((a, b) => (a.created_at ?? '').localeCompare(b.created_at ?? ''));
}

/** 一覧の1行に出す説明。最初の文だけを使い、識別番号や装飾の記号は除く。 */
export function brief(text?: string | null) {
  const first = (text ?? '').split('\n').map(line => line.trim()).find(line => line && !/^[-|:*\s]+$/u.test(line)) ?? '';
  return plainIds(first.replace(/^#+\s+/u, '').replace(/\*\*|`/gu, '')).trim();
}
/** 文の中の長い識別子。名前が続く時は消し、それ以外は先頭だけにする。 */
export const plainIds = (text: string) => text
  .replace(/(?:\b(?:task|job)|タスク)?\s*[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\s*(?=[「『])/giu, '').replace(/^(?:task|job)\s+(?=[「『])/iu, '')
  .replace(/([0-9a-f]{8})-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/giu, '$1');
/** ページごと取得した募集文から、仕事の詳細だけを取り出し、見出しと箇条書きで改行する。 */
export function posting(text: string) {
  const start = text.indexOf('仕事の詳細 ');
  if (start < 0) return text;
  const end = text.indexOf(' クライアント情報 ', start);
  return text.slice(start + 6, end < 0 ? undefined : end).replace(/\s+(?=[■◆●▼★【])/gu, '\n\n').replace(/\s+(?=[・※○◎✓✔])/gu, '\n').trim();
}
// edition:personal begin personal
const blockers: Record<string, string> = {
  content_variant_missing: '投稿先ごとの原稿がまだありません', content_variant_limit_exceeded: '原稿の数が上限を超えています', content_variant_scope_mismatch: '原稿の持ち主が企画と違います',
  analysis_evidence_missing: '根拠になる調査がまだありません', content_item_revision_mismatch: '企画を変更したあと、原稿を更新していません', revision_missing: '原稿がまだありません', revision_hash_invalid: '原稿の記録が壊れています',
  qa_missing: '品質の確認がまだです', qa_failed: '品質の確認で不合格になりました', qa_variant_mismatch: '品質の確認が別の原稿のものです', qa_revision_mismatch: '原稿を変更したあと、品質を確認していません', qa_hash_invalid: '品質の確認の記録が壊れています',
  rights_missing: '権利の確認がまだです', rights_blocked: '権利の確認で不可になりました', rights_variant_mismatch: '権利の確認が別の原稿のものです', rights_revision_mismatch: '原稿を変更したあと、権利を確認していません', rights_hash_invalid: '権利の確認の記録が壊れています',
  account_binding_missing: '投稿するアカウントが決まっていません', persona_account_binding_missing_or_mismatch: '投稿するアカウントが、このチャンネルのものではありません',
  generation_output_missing: '使う生成結果が見つかりません', generation_output_manifest_invalid: '生成結果の記録が壊れています', generation_output_hash_mismatch: '生成結果が、選んだ時から変わっています', generation_output_payload_invalid: '原稿の素材の指定が正しくありません', generation_output_payload_unpinned: '原稿の素材が、選んだ生成結果とつながっていません', generation_output_scope_mismatch: '生成結果が別の企画のものです',
  product_rights_checklist_missing: '作品の権利の確認項目がまだありません', product_rights_checklist_invalid: '作品の権利の確認項目が正しくありません', fanza_ai_usage_unconfirmed: 'FANZAのAI使用の区分が未確認です', tiktok_music_rights_unconfirmed: 'TikTokで使う曲の権利が未確認です',
  stock_snapshot_changed: '採用したあとに内容が変わりました', stock_adoption_record_missing: '採用の記録がありません', stock_state_changed: '採用の状態が変わりました',
};
/** 採用や投稿に進めない理由。知らない符号は、そのまま出す。 */
export const blockerText = (code: string) => Object.hasOwn(blockers, code) ? blockers[code]! : code;
// edition:personal end personal
/** 締切の書き方。今日のものは、日付の前に「今日」を付ける。 */
export const dueText = (at: string) => (isToday(at) ? '今日 ' : '') + moment(at);
// edition:personal begin personal
const failures: Record<string, string> = {
  direct_execution_interrupted: '実行の途中で中断されました。', dispatch_failed: '開始できませんでした。', dispatch_attempts_exhausted: '何度か試しても開始できませんでした。',
  procedure_failed: '処理の途中で失敗しました。', maintenance_failed: '整理の途中で失敗しました。',
  skipped_browser_unavailable: '専用ブラウザが起動していないため、実行できませんでした。', skipped_browser_login_required: 'ログインが切れているため、実行できませんでした。',
  crowdworks_scan_incomplete: '一部の案件を読み取れないまま終わりました。',
};
/** 自動化の失敗理由。記録が符号だけの時は、意味の分かる文にする。 */
export const failureNote = (value?: string | null) => value && Object.hasOwn(failures, value) ? failures[value]! : value ?? '';
// edition:personal end personal
/** 返事を待っている依頼の数。1時間以上前の依頼は、返事が来ないまま終わったものとして数えない。 */
export const awaitingDesk = (messages: ResidentMessage[], now = Date.now()) => awaiting(messages, now).size;
/** いまの返事を待ち始めた時刻。続けて送った依頼は最初の1件から数える。 */
export const waitingSince = (messages: ResidentMessage[]) => awaiting(messages, Date.now()).values().next().value;
function awaiting(messages: ResidentMessage[], now: number) {
  const requests = new Map<string, number>();
  for (const row of messages) {
    // タスクから始めた指示には返事を出さない（仕事のチャットで進める）。
    if (row.role === 'user' && row.client_message_id && !row.client_message_id.startsWith('task-dispatch:')) {
      if (now - timestamp(row.created_at) < 3600000 || Number.isNaN(timestamp(row.created_at))) requests.set(row.client_message_id, timestamp(row.created_at));
    } else if (row.role === 'assistant') {
      // AoiDotsから話しかけた報告は返事ではないので、待っている依頼を片付けない。
      if (row.kind === 'report') continue;
      const keys = row.reply_to_client_message_ids?.length
        ? row.reply_to_client_message_ids
        : (row.reply_to_client_message_id ? [row.reply_to_client_message_id] : []);
      if (keys.length) {
        for (const key of keys) requests.delete(key);
      } else {
        const first = requests.keys().next().value;
        if (first) requests.delete(first);
      }
    }
  }
  return requests;
}

const fullDate = new Intl.DateTimeFormat('ja-JP', { dateStyle: 'short', timeStyle: 'short' });
const time = new Intl.DateTimeFormat('ja-JP', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
export function timestamp(value?: string | null) {
  if (!value) return NaN;
  return Date.parse(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value) ? value + 'Z' : value);
}
export function date(value?: string | null, short = false) {
  const ms = timestamp(value);
  return Number.isNaN(ms) ? '—' : (short ? time : fullDate).format(ms);
}

export function duration(start?: string | null, end?: string | null) {
  const seconds = Math.floor((timestamp(end) - timestamp(start)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  if (seconds < 60) return seconds + '秒';
  if (seconds < 3600) return Math.floor(seconds / 60) + '分' + (seconds % 60) + '秒';
  return Math.floor(seconds / 3600) + '時間' + Math.floor(seconds % 3600 / 60) + '分';
}

const hour = new Intl.DateTimeFormat('ja-JP', { hour: '2-digit', minute: '2-digit' });
const monthDay = new Intl.DateTimeFormat('ja-JP', { month: 'numeric', day: 'numeric' });
const dayName = new Intl.DateTimeFormat('ja-JP', { month: 'long', day: 'numeric', weekday: 'short' });
export const dayOf = (value?: string | null) => {
  const ms = timestamp(value);
  return Number.isNaN(ms) ? '' : new Date(ms).toDateString();
};
export const isToday = (value?: string | null) => dayOf(value) === new Date().toDateString();
export const dayTitle = (value?: string | null) => {
  const ms = timestamp(value);
  return Number.isNaN(ms) ? '' : dayName.format(ms);
};
export function clock(value?: string | number | null) {
  const ms = typeof value === 'number' ? value : timestamp(value);
  return Number.isNaN(ms) ? '' : hour.format(ms);
}
/** 今日なら時刻、それ以外は月日。 */
export function moment(value?: string | null) {
  const ms = timestamp(value);
  return Number.isNaN(ms) ? '' : isToday(value) ? hour.format(ms) : monthDay.format(ms);
}
export function span(ms: number) {
  if (!Number.isFinite(ms) || ms < 0) return '';
  const minutes = Math.floor(ms / 60000);
  if (minutes < 1) return Math.floor(ms / 1000) + '秒';
  if (minutes < 60) return minutes + '分';
  if (minutes < 2880) return Math.floor(minutes / 60) + '時間' + (minutes % 60 ? minutes % 60 + '分' : '');
  return Math.floor(minutes / 1440) + '日';
}
export const since = (start?: string | null, now = Date.now()) => span(now - timestamp(start));

export const segment = (id: string) => {
  if (!nonempty(id) || id === '.' || id === '..') throw new Error('識別子を確認してください。');
  return encodeURIComponent(id);
};
export const agentPath = (id: string) => '/api/agents/' + segment(id);
export const automationPath = (id: string) => '/api/automations/' + segment(id);
