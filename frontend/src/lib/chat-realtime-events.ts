import {
  getWebSocketMessageAgentRunId,
  getWebSocketMessageClientMessageId,
  getWebSocketMessageCreatedAt,
  getWebSocketMessageId,
  getWebSocketMessageReason,
  getWebSocketMessageRole,
  getWebSocketMessageSenderDisplayName,
  getWebSocketMessageSenderId,
  getWebSocketMessageSenderType,
  getWebSocketMessageSessionId,
  getWebSocketMessageState,
} from "@/lib/chat-websocket-events";
import type { ConversationMessage } from "@/lib/chat-api";

/**
 * 共有会話のリアルタイム契約（Task b1735021 §3・§5）の Web 側パーサー。
 *
 * サーバーは既存イベントにフィールドを追加する後方互換の形で送るため、
 * ここでは未知フィールドを無視し、欠けた任意フィールドを null として扱う。
 * メッセージ本文は読まない。判定に使うのは id / 時刻 / 送信者識別子だけ。
 */

export type RealtimeWebSocketMessage = {
  type?: unknown;
  session_id?: unknown;
  data?: unknown;
  [key: string]: unknown;
};

export type RealtimeAiState =
  | "queued"
  | "running"
  | "waiting_stop"
  | "cancelled"
  | "failed"
  | "completed";

export const REALTIME_AI_STATES: readonly RealtimeAiState[] = [
  "queued",
  "running",
  "waiting_stop",
  "cancelled",
  "failed",
  "completed",
];

export function isRealtimeAiState(value: unknown): value is RealtimeAiState {
  return (
    typeof value === "string" &&
    (REALTIME_AI_STATES as readonly string[]).includes(value)
  );
}

export type ConversationPersistedRealtimeEvent = {
  sessionId: string;
  role: string | null;
  messageId: string | null;
  senderType: string | null;
  senderId: string | null;
  senderDisplayName: string | null;
  clientMessageId: string | null;
  createdAt: string | null;
};

export type MessageAckRealtimeEvent = {
  sessionId: string;
  clientMessageId: string;
  messageId: string;
  status: "persisted";
};

export type AiStateRealtimeEvent = {
  sessionId: string;
  agentRunId: string | null;
  state: RealtimeAiState;
  reason: string | null;
};

function eventType(message: RealtimeWebSocketMessage): string | null {
  if (typeof message.type === "string" && message.type.trim()) {
    return message.type.trim();
  }
  const nested = message.data;
  if (nested && typeof nested === "object" && !Array.isArray(nested)) {
    const nestedType = (nested as { type?: unknown }).type;
    if (typeof nestedType === "string" && nestedType.trim()) {
      return nestedType.trim();
    }
  }
  return null;
}

/**
 * `conversation_persisted` の拡張フィールドを読み取る。session_id が無い
 * ものは他セッションへの漏れを防ぐため null を返す。role / sender_* /
 * client_message_id / created_at は任意で、欠ければ null になる。
 */
export function parseConversationPersistedEvent(
  message: RealtimeWebSocketMessage,
): ConversationPersistedRealtimeEvent | null {
  if (eventType(message) !== "conversation_persisted") return null;
  const sessionId = getWebSocketMessageSessionId(message);
  if (!sessionId) return null;
  return {
    sessionId,
    role: getWebSocketMessageRole(message),
    messageId: getWebSocketMessageId(message),
    senderType: getWebSocketMessageSenderType(message),
    senderId: getWebSocketMessageSenderId(message),
    senderDisplayName: getWebSocketMessageSenderDisplayName(message),
    clientMessageId: getWebSocketMessageClientMessageId(message),
    createdAt: getWebSocketMessageCreatedAt(message),
  };
}

/**
 * 別の書き手（Job の配送など）がこのセッションへ保存した行の `new_message`。
 * 画面向けに組み立てた `{ type: "assistant", message }` の形ではなく、保存済みの行
 * そのもの（`id` と `role` があり `type` は無い）で届く。本文は読まず、再取得の
 * 目印にするその行の id だけを返す。該当しなければ null。
 */
export function persistedRowAnnouncementId(
  message: RealtimeWebSocketMessage,
): string | null {
  if (message.type !== "new_message") return null;
  const data = message.data;
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  const row = data as { type?: unknown; id?: unknown; role?: unknown };
  if (row.type !== undefined || typeof row.role !== "string") return null;
  return typeof row.id === "string" && row.id.trim() ? row.id.trim() : null;
}

/**
 * `message_ack`（WS 直接送信パス用）を読み取る。送信者本人の確認のため
 * client_message_id と message_id の両方が必須で、status は "persisted"
 * のみ受け付ける。欠けたものは ACK として扱わない。
 */
export function parseMessageAckEvent(
  message: RealtimeWebSocketMessage,
): MessageAckRealtimeEvent | null {
  if (eventType(message) !== "message_ack") return null;
  const sessionId = getWebSocketMessageSessionId(message);
  const clientMessageId = getWebSocketMessageClientMessageId(message);
  const messageId = getWebSocketMessageId(message);
  if (!sessionId || !clientMessageId || !messageId) return null;
  const record = message.data;
  const status =
    message.status ??
    (record && typeof record === "object" && !Array.isArray(record)
      ? (record as { status?: unknown }).status
      : undefined);
  if (status !== "persisted") return null;
  return { sessionId, clientMessageId, messageId, status: "persisted" };
}

/**
 * `ai_state` を読み取る。state が契約の 6 値のいずれでもないものは無視する。
 * agent_run_id / reason は任意で、欠ければ null になる。
 */
export function parseAiStateEvent(
  message: RealtimeWebSocketMessage,
): AiStateRealtimeEvent | null {
  if (eventType(message) !== "ai_state") return null;
  const sessionId = getWebSocketMessageSessionId(message);
  if (!sessionId) return null;
  const state = getWebSocketMessageState(message);
  if (!isRealtimeAiState(state)) return null;
  return {
    sessionId,
    agentRunId: getWebSocketMessageAgentRunId(message),
    state,
    reason: getWebSocketMessageReason(message),
  };
}

export type AiStateGenerationEventType =
  | "dispatch_accepted"
  | "stream_started"
  | "cancellation_pending"
  | "completed"
  | "cancelled"
  | "failed";

/** AI 状態を既存の生成状態イベントへ写す。人間投稿の ACK とは別系統。 */
export function mapAiStateToGenerationEventType(
  state: RealtimeAiState,
): AiStateGenerationEventType {
  switch (state) {
    case "queued":
      return "dispatch_accepted";
    case "running":
      return "stream_started";
    case "waiting_stop":
      return "cancellation_pending";
    case "completed":
      return "completed";
    case "cancelled":
      return "cancelled";
    case "failed":
      return "failed";
  }
}

/**
 * AI 状態の表示文。failed / cancelled でも人間メッセージは残るため、
 * その旨を文面に含める。reason があればそれを優先する。
 */
export function aiStateStatusMessage(
  state: RealtimeAiState,
  reason: string | null,
): string | null {
  if (reason) return reason;
  switch (state) {
    case "queued":
      return "AIの応答をキューに追加しました";
    case "running":
      return "AIが応答を生成しています";
    case "waiting_stop":
      return "AIの応答を停止しています";
    case "completed":
      return "AIの応答が完了しました";
    case "cancelled":
      return "AIの応答はキャンセルされました。送信済みのメッセージは保存されています。";
    case "failed":
      return "AIの応答に失敗しました。送信済みのメッセージは保存されています。";
  }
}

/**
 * その行が自分のメッセージかどうか。sender_id が分かればそれで判定し、
 * 分からなければ sender_type / role に従う（sender 情報を持たない既存の
 * 個人チャット行は従来通り自分の行として扱う）。
 */
export function isOwnRealtimeMessage(
  message: Pick<
    ConversationMessage,
    "role" | "sender_type" | "sender_id"
  >,
  currentUserId: string | null | undefined,
): boolean {
  const senderId =
    typeof message.sender_id === "string" && message.sender_id
      ? message.sender_id
      : null;
  if (senderId && currentUserId) return senderId === currentUserId;
  const senderType =
    typeof message.sender_type === "string" && message.sender_type
      ? message.sender_type
      : null;
  if (senderType) return senderType === "user";
  return message.role === "user";
}

function realtimeMessageTimestampMs(
  message: Pick<ConversationMessage, "created_at">,
): number {
  const value = message.created_at;
  if (!value) return 0;
  const timestamp = new Date(value).getTime();
  return Number.isFinite(timestamp) ? timestamp : 0;
}

/**
 * §5 の順序：サーバー割当の (created_at, message_id) 順。created_at が
 * 同じ・欠けた場合は message_id で決める。描画側の chat-state と同じ規則。
 */
export function compareRealtimeMessages(
  a: Pick<ConversationMessage, "id" | "created_at">,
  b: Pick<ConversationMessage, "id" | "created_at">,
): number {
  const timeDifference =
    realtimeMessageTimestampMs(a) - realtimeMessageTimestampMs(b);
  if (timeDifference !== 0) return timeDifference;
  return a.id.localeCompare(b.id);
}

export function sortRealtimeMessages<
  T extends Pick<ConversationMessage, "id" | "created_at">,
>(messages: T[]): T[] {
  return [...messages].sort(compareRealtimeMessages);
}
