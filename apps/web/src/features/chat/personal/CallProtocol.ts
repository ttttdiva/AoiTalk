import { api, ApiError, json } from '../../../platform';
import { segment, type ChatMessage, type Conversation } from '../conversation';

export const modes = {
  pipeline: '交互に話す',
  realtime_native: 'リアルタイム',
  realtime_character_tts: 'リアルタイム・キャラクター音声',
};
export type Mode = keyof typeof modes;
export const liveRoot = '/api/live-voice/sessions';
const unifiedRoot = '/api/voice-sessions';

interface Snapshot {
  id?: string;
  live_session_id?: string;
  voice_session_id?: string;
  conversation_session_id: string;
  mode?: Mode;
  actor?: { id: string };
  project_id?: string | null;
  status: string;
  created_at?: string;
  capabilities?: { webrtc: boolean; custom_audio: boolean };
}

interface Result {
  session: Snapshot;
  conversation_session_id?: string;
  success?: boolean;
  live_session_id?: string;
  voice_session_id?: string;
}

export interface Channel {
  mode: Mode;
  actor: string;
  conversationId: string;
  project: string;
  id: string;
  url: string;
  created?: string;
}

function invalid(): never {
  throw new ApiError(409, '通話と会話の組み合わせを確認できませんでした。', 'voice_identity');
}

function channel(row: Snapshot, actor: string, live: boolean): Channel {
  // The nested session_id is the durable chat id. Never use it for voice requests.
  const id = row?.voice_session_id || row?.live_session_id || row?.id;
  const mode = row?.mode || 'realtime_native';
  if (!actor || !id || !row.conversation_session_id || id === row.conversation_session_id ||
      !Object.hasOwn(modes, mode) || (live && !row.actor) || (row.actor && row.actor.id !== actor) ||
      [row.id, row.live_session_id, row.voice_session_id].some(key => key && key !== id)) invalid();
  const url = (mode === 'realtime_native' ? liveRoot : unifiedRoot) + '/' + segment(id);
  return { actor, mode, id, url, conversationId: row.conversation_session_id, project: row.project_id || '',
    ...(row.created_at ? { created: row.created_at } : {}) };
}

export function same(a: Channel, b: Channel) {
  return a.actor === b.actor && a.conversationId === b.conversationId &&
    a.project === b.project && a.mode === b.mode && a.id === b.id;
}

export async function listActive(actor: string, signal: AbortSignal): Promise<Channel[]> {
  // An administrator can receive rows belonging to other actors. The unified
  // projection omits the actor, so use the live registry for recovery.
  const result = await api<{sessions:Snapshot[]}>(liveRoot, { signal });
  return result.sessions.filter(row => row.actor?.id === actor && row.status === 'active')
    .map(row => channel(row, actor, true));
}

export async function startVoice(mode: Mode, actor: string, conversation: Conversation, include: boolean) {
  const native = mode === 'realtime_native';
  // If the user cancels during creation, wait for the runtime identifier so
  // that it can still be ended. The shared login epoch always cancels this request.
  const result = await api<Result>(native ? liveRoot : unifiedRoot, {
    ...json('POST', {
      conversation_session_id: conversation.id, character_name: conversation.character_name,
      ...(conversation.project_id ? { project_id: conversation.project_id } : {}),
      include_project_context: include,
      ...(native ? { provider: 'openai_realtime' } : { mode }),
    }),
  });
  const value = channel(result.session, actor, native);
  if (value.mode !== mode || value.conversationId !== conversation.id ||
    value.project !== (conversation.project_id || '') ||
    (result.conversation_session_id && result.conversation_session_id !== conversation.id) ||
    [result.voice_session_id, result.live_session_id].some(key => key && key !== value.id)) invalid();
  const caps = result.session.capabilities;
  if (result.success === false || result.session.status !== 'active' || (caps &&
      (caps.webrtc !== (mode !== 'pipeline') || caps.custom_audio !== (mode === 'realtime_character_tts')))) {
    await endVoice(value);
    throw new ApiError(409, '通話方式を確認できませんでした。');
  }
  return value;
}

export async function checkVoice(value: Channel, signal: AbortSignal, recovery = false) {
  const live = recovery || value.mode === 'realtime_native';
  const result = await api<Result>(live ? liveRoot + '/' + segment(value.id) : value.url, { signal, timeoutMs: 8000 });
  if (!same(value, channel(result.session, value.actor, live))) invalid();
  if (result.session.status !== 'active') throw new ApiError(410, '通話は終了しました。');
}

export async function endVoice(value: Channel) {
  const native = value.mode === 'realtime_native';
  try {
    const result = await api<{success:boolean; audit_pending?:boolean}>(value.url + (native ? '/end' : ''), {
      method: native ? 'POST' : 'DELETE', keepalive: true, timeoutMs: 8000,
    });
    if (!result?.success) throw new ApiError(502, '通話の終了を確認できませんでした。');
    return result.audit_pending === true;
  } catch (reason) {
    if (reason instanceof ApiError && [404,410].includes(reason.status)) return false;
    throw reason;
  }
}

export async function exchange(value: Channel, sdp: string, signal: AbortSignal) {
  const native = value.mode === 'realtime_native';
  const init = json('POST', native ? { session_id: value.id, sdp } : { sdp });
  const bytes = (text: string) => new TextEncoder().encode(text).byteLength;
  if (!sdp || bytes(String(init.body)) > 256 * 1024) throw new ApiError(400, '通話の接続情報が無効です。');
  const result = await api<{sdp?:string;answer?:string;session_description?:string;success?:boolean}>(
    native ? '/api/live-voice/sdp' : value.url + '/webrtc', { ...init, signal },
  );
  const answer = result.sdp || result.answer || result.session_description;
  if (result.success === false || typeof answer !== 'string' || !answer.trim() || bytes(answer) > 256 * 1024) {
    throw new ApiError(502, '通話の接続情報を取得できませんでした。');
  }
  return answer;
}

export interface CallUpdate {
  state: (label: string, listening: boolean) => void;
  line: (speaker: 'user' | 'assistant', text: string) => void;
  ready: () => void;
  history: () => void;
  fail: (reason: unknown) => void;
  canSend: (value: boolean) => void;
}
export interface Transport {
  interrupt: () => Promise<void>;
  send?: () => void;
  observe?: (live:boolean, assistant?:ChatMessage) => void;
}

export function interrupt(value: Channel, signal: AbortSignal) {
  return api(value.url + '/interrupt', { method: 'POST', signal });
}
