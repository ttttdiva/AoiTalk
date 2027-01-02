import { sendFile } from '../../upload';
import type { Mention } from './Mentions';
import type { Reaction } from './reactionUpdates';
import type { AppChoice, Action } from './Commands';
import type { WorkRuleProposalPayload } from '../workRules/types';
import { api, ApiError, json } from '../../platform';

export interface Conversation {
  id: string;
  title?: string | null;
  character_name: string;
  project_id?: string | null;
  app_id?: string | null;
  app_target_id?: string | null;
  agent_id?: string | null;
  last_activity?: string | null;
  session_start?: string | null;
  is_pinned?: boolean;
  is_unread?: boolean;
  history_status?: 'idle' | 'working' | 'ready' | 'needs_attention';
  message_count?: number;
  user_id?: string;
  is_group_chat?: boolean;
  group_character_names?: string[];
  rp_settings?: Record<string, number>;
}

export interface Attachment {
  name: string;
  size?: number;
  path?: string;
  project_relative_path?: string;
  kind?: string;
  registered?: boolean;
  mime_type?: string;
}

export interface ChatMessage {
  id: string;
  session_id: string;
  role: string;
  content: string;
  client_message_id?: string | null;
  created_at?: string;
  updated_at?: string | null;
  sender_type?: string | null;
  sender_id?: string | null;
  sender_display_name?: string | null;
  parent_message_id?: string | null;
  is_active_branch?: boolean;
  deleted_at?: string | null;
  can_delete?: boolean;
  branch_count?: number;
  branch_index?: number;
  metadata?: {
    reactions?: Reaction[];
    attachments?: Attachment[];
    agent_run_id?: string;
    fork_source_message_id?: string;
    model?: string;
    model_name?: string;
    /** The route that answered. */
    route?: { provider?: string; model?: string };
    character_name?: string;
    character_reaction?: string;
    /** Vellium generationStats of a character reply. */
    generation_stats?: { inputTokens?: number };
    generation_status?: string;
    is_error?: boolean;
    client_message_id?: string;
    delivery_kind?: string;
    generation_metrics?: { tokens_per_second?: number; output_tokens?: number; prompt_tokens?: number; generation_ms?: number; prompt_ms?: number };
    cache_usage?: { input_tokens?: number; output_tokens?: number; reasoning_tokens?: number; output_includes_reasoning?: boolean | number; cache_provider?: string; duration_ms?: number; ttft_ms?: number };
    work_rule_proposals?: WorkRuleProposalPayload[];
  };
}

export interface Transcript {
  messages: ChatMessage[];
  server_time?: string;
}

export interface RouteChoice {
  provider: string;
  model: string;
  effort?: string;
  billing?: 'free' | 'paid';
}

export interface ChatPreferences {
  character_name?: string;
  project_id?: string;
  agent_id?: string;
  main_route?: RouteChoice;
}

export const profiles = {
  chat: ['チャットモード','C'],
  assisted_work: ['支援作業','S'],
  autonomous_work: ['自律作業','A'],
  review: ['レビュー','R'],
} as const;
export type Profile = keyof typeof profiles;

export interface Dispatch {
  mentions?:Mention[];
  generation_profile?: Profile;
  /** Spoken by the companion beside the chat: answered with little thinking. */
  companion?: true;
  companion_r18?: true;
  command_capabilities?: string[];
  tools_required?: boolean;
  message: string;
  client_message_id: string;
  expected_agent_id?: string | null;
  edit_message_id?: string;
  project_id?: string;
  app_id?: string|null;
  app_target_id?: string|null;
  include_project_context?: boolean;
  attachments?: Attachment[];
  attachment_context?: string;
}

export interface Receipt {
  success: boolean;
  queued: boolean;
  completed?: boolean;
  session_id?: string;
  client_message_id?: string;
  user_message_id?: string | null;
  agent_run_id?: string | null;
  ai?: { state?: string; reason?: string };
}

export const historyPath = '/api/conversations';

/** 人を選んで作った会話（AIの役を参加させて作った会話は含めない）。 */
export const isPeopleChat = (session: Conversation | undefined) =>
  !!session?.is_group_chat && !session.group_character_names?.length;

export function segment(id: string) {
  if (!id || id === '.' || id === '..' || /[\\/]/u.test(id) || [...id].some(c => c.charCodeAt(0) < 32)) {
    throw new ApiError(400, '会話の参照先を確認してください。');
  }
  return encodeURIComponent(id);
}

export function path(id: string) {
  return `${historyPath}/${segment(id)}`;
}

export function title(row: Conversation) {
  return row.title?.trim() || row.character_name || '無題の会話';
}

interface TimeFormats {
  clock: Intl.DateTimeFormat;
  calendar: Intl.DateTimeFormat;
  yearCalendar: Intl.DateTimeFormat;
  full: Intl.DateTimeFormat;
  day: Intl.DateTimeFormat;
}
const timeFormats = new Map<string, TimeFormats>();
function formats(timeZone?: string): TimeFormats {
  const key = timeZone ?? '';
  let found = timeFormats.get(key);
  if (!found) {
    found = {
      clock: new Intl.DateTimeFormat('ja-JP', { hour: '2-digit', minute: '2-digit', timeZone }),
      calendar: new Intl.DateTimeFormat('ja-JP', { month: 'short', day: 'numeric', timeZone }),
      yearCalendar: new Intl.DateTimeFormat('ja-JP',
        { year: 'numeric', month: 'short', day: 'numeric', timeZone }),
      full: new Intl.DateTimeFormat('ja-JP', { dateStyle: 'medium', timeStyle: 'short', timeZone }),
      day: new Intl.DateTimeFormat('en-CA',
        { year: 'numeric', month: '2-digit', day: '2-digit', timeZone }),
    };
    timeFormats.set(key, found);
  }
  return found;
}

/** Message timestamps are stored as naive UTC; a missing offset must not be read as local time. */
export function parseMessageTime(value?: string | null): Date | undefined {
  if (!value) return undefined;
  const naive = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(value);
  const date = new Date(naive ? `${value.replace(' ', 'T')}Z` : value);
  return Number.isFinite(date.valueOf()) ? date : undefined;
}

export function displayTime(
  value?: string | null, full = false, now: Date = new Date(), timeZone?: string,
) {
  const date = parseMessageTime(value);
  if (!date) return '';
  const format = formats(timeZone);
  if (full) return format.full.format(date);
  if (format.day.format(date) === format.day.format(now)) return format.clock.format(date);
  const sameYear = format.day.format(date).slice(0, 4) === format.day.format(now).slice(0, 4);
  return `${(sameYear ? format.calendar : format.yearCalendar).format(date)} ${format.clock.format(date)}`;
}

/** The 5-second overlap of /messages?since= includes edited and inactive rows. */
export function mergeTranscript(id: string, previous: readonly ChatMessage[], patch: readonly ChatMessage[]) {
  const rows = new Map(previous.map(row => [row.id, row]));
  for (const row of patch) {
    if (!row.id || row.session_id !== id) continue;
    const existing = rows.get(row.id);
    if (existing?.updated_at && row.updated_at && Date.parse(row.updated_at) < Date.parse(existing.updated_at)) {
      continue;
    }
    if (row.deleted_at || row.is_active_branch === false) rows.delete(row.id);
    else rows.set(row.id, row);
  }
  return [...rows.values()].sort((a, b) => Date.parse(a.created_at ?? '') - Date.parse(b.created_at ?? ''));
}

export { stableId } from '../../stableId';

export function draftFilesError(files: readonly File[]) {
  if (files.length > 12) return '一度に添付できるファイルは12件までです。';
  return '';
}

export async function upload(file: File, project: string | null | undefined, signal: AbortSignal,
  progress?: (percent: number) => void): Promise<Attachment> {
  const url = project ? `/api/projects/${segment(project)}/files/upload` : '/api/user/attachments';
  const result = await sendFile<{ name?: string; path: string; size?: number }>(
    url, file, { signal, progress: (_, percent) => progress?.(percent) },
  );
  if (!result.path || /^[\\/]|^[a-z]+:/iu.test(result.path) ||
      result.path.split(/[\\/]/u).some(part => part === '..')) {
    throw new ApiError(502, '添付の保存先を確認できませんでした。');
  }
  const relative = result.path.replaceAll('\\', '/');
  return {
    name: result.name || relative.split('/').at(-1) || file.name,
    size: result.size ?? file.size,
    kind: 'attachment', registered: false,
    ...(file.type ? { mime_type: file.type } : {}),
    ...(project ? {
      path: `_projects/project_${project}/${relative}`, project_relative_path: relative,
    } : { path: relative }),
  };
}

export interface Submission {
  mentions?:Mention[];
  profile?: Profile;
  webSearch?: boolean;
  research?: boolean;
  command?: Action;
  capability?: string;
  app?: AppChoice|null;
  clientId: string;
  createId: string;
  settings: ChatPreferences;
  session?: Conversation;
  text: string;
  files: File[];
  saved: Attachment[];
  edit?: string;
  inherited?: Attachment[];
  projectContext: boolean;
  body?: Dispatch;
  steerRun?: string;
  companion?: boolean;
  companionR18?: boolean;
}

/** Voice and text share the same durable conversation identity and project checks.
 * Only a voice call opens with the character's greeting; a text chat starts with the user's message. */
export async function createConversation(createId: string, settings: ChatPreferences, signal: AbortSignal, greeting = false) {
  const result = await api<{ session: Conversation }>(`${historyPath}/client/${segment(createId)}`,
    { ...json('PUT', { ...settings, initial_greeting: greeting }), signal });
  if (!result.session?.id || (settings.agent_id && result.session.agent_id !== settings.agent_id)
    || (result.session.project_id || undefined) !== settings.project_id) {
    throw new ApiError(409, '新しい会話の設定を確認できませんでした。');
  }
  return result.session;
}

/** Freeze the exact payload when the first dispatch starts, including persisted upload paths.
 * A failed PUT or POST is retried explicitly under the original id. Never fall back to POST /conversations.
 */
export async function submit(attempt: Submission, signal: AbortSignal, progress?: (percent: number) => void) {
  if (!attempt.session) {
    attempt.session = await createConversation(attempt.createId, attempt.settings, signal);
  }
  const session = attempt.session;
  if (!attempt.body) {
    const error = draftFilesError(attempt.files);
    if (error) throw new ApiError(413, error);
    for (const file of attempt.files.slice(attempt.saved.length)) {
      signal.throwIfAborted();
      attempt.saved.push(await upload(file, session.project_id, signal, progress));
    }
    const attachments = [...(attempt.inherited ?? []), ...attempt.saved];
    attempt.body = {
      message: attempt.text, client_message_id: attempt.clientId,
      ...(attempt.mentions?.length && {mentions:attempt.mentions}),
      ...(attempt.profile ? {generation_profile: attempt.profile} : {}),
      ...(attempt.companion ? {companion:true as const} : {}),
      ...(attempt.companionR18 ? {companion_r18:true as const} : {}),
      ...(attempt.capability || attempt.webSearch ?
        {command_capabilities:[attempt.capability || 'web_search'],tools_required:true} : {}),
      ...(session.agent_id !== undefined ? { expected_agent_id: session.agent_id } : {}),
      ...(attempt.edit ? { edit_message_id: attempt.edit } : {}),
      ...(session.project_id ? { project_id: session.project_id, include_project_context: attempt.projectContext } : {}),
      ...(attempt.command === 'help' ? {} : attempt.app !== undefined ?
        {app_id:attempt.app?.id ?? null,app_target_id:attempt.app?.target ?? null} :
        {...(session.app_id ? { app_id:session.app_id } : {}),
          ...(session.app_target_id ? { app_target_id:session.app_target_id } : {})}),
      ...(attachments.length ? {
        attachments,
        attachment_context: attachments.map(a => `[添付ファイル: ${a.name}] ${a.path}`).join('\n'),
      } : {}),
    };
  }
  signal.throwIfAborted();
  const receipt = await api<Receipt>(`${path(session.id)}/dispatch`, { ...json('POST', attempt.body), signal });
  if (receipt.success !== true || (receipt.session_id && receipt.session_id !== session.id)
    || (receipt.client_message_id && receipt.client_message_id !== attempt.clientId)) {
    throw new ApiError(502, '送信結果を確認できませんでした。');
  }
  return { receipt, session };
}
