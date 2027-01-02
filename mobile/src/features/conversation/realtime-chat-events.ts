import type { ConversationMessage, WSMessage } from "../../types/api";

/**
 * Realtime shared-chat events (Task b1735021, contract §3 / §5).
 *
 * Pure parsers only: no React, no network, no storage. Unknown fields are
 * ignored and missing optional fields are tolerated, so older servers keep
 * working and newer servers can extend the payloads.
 */

export type RealtimeAiStateValue =
  | "queued"
  | "running"
  | "waiting_stop"
  | "cancelled"
  | "failed"
  | "completed";

export const REALTIME_AI_STATE_VALUES: readonly RealtimeAiStateValue[] = [
  "queued",
  "running",
  "waiting_stop",
  "cancelled",
  "failed",
  "completed",
];

const TERMINAL_AI_STATES: ReadonlySet<RealtimeAiStateValue> = new Set([
  "cancelled",
  "failed",
  "completed",
]);

/** True for AI states after which the human message stays as-is. */
export function isTerminalAiState(state: RealtimeAiStateValue): boolean {
  return TERMINAL_AI_STATES.has(state);
}

export type RealtimeAiState = {
  sessionId: string;
  agentRunId: string | null;
  state: RealtimeAiStateValue;
  reason: string | null;
  receivedAt: string;
};

export type ConversationPersistedEvent = {
  sessionId: string;
  messageId: string;
  role: string;
  senderType: string | null;
  senderId: string | null;
  senderDisplayName: string | null;
  clientMessageId: string | null;
  createdAt: string | null;
};

export type MessageAckEvent = {
  sessionId: string;
  clientMessageId: string;
  messageId: string;
};

export type AiStateEvent = {
  sessionId: string;
  agentRunId: string | null;
  state: RealtimeAiStateValue;
  reason: string | null;
};

function recordOf(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function optionalString(value: unknown): string | null {
  const text = typeof value === "string" ? value.trim() : "";
  return text || null;
}

function eventField(
  event: WSMessage,
  key: string,
): unknown {
  const data = recordOf(event.data);
  const top = (event as unknown as Record<string, unknown>)[key];
  return top !== undefined ? top : data[key];
}

function eventSessionId(event: WSMessage): string | null {
  return optionalString(eventField(event, "session_id"));
}

/** Null when the event belongs to another session (or is unusable). */
function sessionMatches(event: WSMessage, sessionId: string): boolean {
  const eventSessionIdValue = eventSessionId(event);
  return eventSessionIdValue === null || eventSessionIdValue === sessionId;
}

/**
 * Parses a `conversation_persisted` event, including the §3 extension
 * fields. Returns null for another session or for an event without a
 * message id. `role` / sender fields may be absent on older servers.
 */
export function parseConversationPersistedEvent(
  event: WSMessage,
  sessionId: string,
): ConversationPersistedEvent | null {
  if (!sessionMatches(event, sessionId)) return null;
  const messageId = optionalString(eventField(event, "message_id"));
  if (!messageId) return null;
  return {
    sessionId,
    messageId,
    role: optionalString(eventField(event, "role")) ?? "",
    senderType: optionalString(eventField(event, "sender_type")),
    senderId: optionalString(eventField(event, "sender_id")),
    senderDisplayName: optionalString(
      eventField(event, "sender_display_name"),
    ),
    clientMessageId: optionalString(
      eventField(event, "client_message_id"),
    ),
    createdAt: optionalString(eventField(event, "created_at")),
  };
}

/**
 * A `new_message` that carries a stored row another writer (e.g. a Job
 * delivery) persisted into this session. It arrives as the row itself (`id`
 * and `role`, no `type`), not as the `{ type: "assistant", message }`
 * entry a generation turn announces. Returns the row id (the text is not read)
 * so the client only pulls it; null for any other `new_message`.
 */
export function persistedRowAnnouncementId(event: WSMessage): string | null {
  if (event.type !== "new_message") return null;
  const row = recordOf(event.data);
  if (row.type !== undefined || typeof row.role !== "string") return null;
  return optionalString(row.id);
}

/** True when the persisted message was sent by a human user. */
export function isUserPersistenceEvent(
  event: ConversationPersistedEvent,
): boolean {
  return (
    event.role === "user" ||
    event.senderType === "user" ||
    event.senderType === "human"
  );
}

/**
 * True when the persisted message was sent by the current user. Only the
 * server-assigned sender id identifies the author; a matching
 * client_message_id is checked separately by the caller against the outbox.
 */
export function isOwnPersistedMessage(
  event: ConversationPersistedEvent,
  currentUserId: string | null | undefined,
): boolean {
  const userId = typeof currentUserId === "string" ? currentUserId.trim() : "";
  return Boolean(userId) && event.senderId === userId;
}

/**
 * Parses a `message_ack` event (WS direct-send path). HTTP 202 already
 * acks REST sends, so this event only ever confirms a WS-sent message.
 * Returns null for another session, a missing id, or a non-persisted
 * status when the status field is present.
 */
export function parseMessageAckEvent(
  event: WSMessage,
  sessionId: string,
): MessageAckEvent | null {
  if (!sessionMatches(event, sessionId)) return null;
  const status = optionalString(eventField(event, "status"));
  if (status !== null && status !== "persisted") return null;
  const clientMessageId = optionalString(
    eventField(event, "client_message_id"),
  );
  const messageId = optionalString(eventField(event, "message_id"));
  if (!clientMessageId || !messageId) return null;
  return { sessionId, clientMessageId, messageId };
}

/**
 * Parses an `ai_state` event. Unknown states are ignored (null) so a
 * future server state cannot corrupt the AI indicator. Human-message
 * display is never derived from this event.
 */
export function parseAiStateEvent(
  event: WSMessage,
  sessionId: string,
): AiStateEvent | null {
  if (!sessionMatches(event, sessionId)) return null;
  const rawState = optionalString(eventField(event, "state"));
  if (
    !rawState ||
    !(REALTIME_AI_STATE_VALUES as readonly string[]).includes(rawState)
  ) {
    return null;
  }
  return {
    sessionId,
    agentRunId: optionalString(eventField(event, "agent_run_id")),
    state: rawState as RealtimeAiStateValue,
    reason: optionalString(eventField(event, "reason")),
  };
}

/**
 * Server-assigned display order (contract §5): `(created_at, message_id)`.
 * Missing `created_at` sorts before any dated message, matching the
 * existing `?? ""` handling in the sync merge.
 */
export function compareConversationServerOrder(
  left: Pick<ConversationMessage, "created_at" | "id">,
  right: Pick<ConversationMessage, "created_at" | "id">,
): number {
  const createdDiff = (left.created_at ?? "").localeCompare(
    right.created_at ?? "",
  );
  if (createdDiff !== 0) return createdDiff;
  return left.id.localeCompare(right.id);
}

/** Sorted copy in server order; simultaneous posts stay deterministic. */
export function sortConversationMessagesByServerOrder<
  T extends Pick<ConversationMessage, "created_at" | "id">,
>(messages: readonly T[]): T[] {
  return [...messages].sort(compareConversationServerOrder);
}

function isAckTarget(
  message: ConversationMessage,
  clientMessageId: string,
): boolean {
  return (
    message.id === clientMessageId ||
    message.metadata?.client_message_id === clientMessageId
  );
}

/**
 * Applies a `message_ack` to a timeline: the optimistic bubble sent with
 * `client_message_id` becomes the persisted server message. The optimistic
 * row is replaced in place (same array position), so the message is never
 * shown twice. If the server row already arrived via a delta refresh, the
 * optimistic row is dropped instead. No match returns the input unchanged.
 */
export function applyMessageAck(
  messages: ConversationMessage[],
  ack: Pick<MessageAckEvent, "clientMessageId" | "messageId">,
): ConversationMessage[] {
  const targetIndex = messages.findIndex((message) =>
    isAckTarget(message, ack.clientMessageId),
  );
  if (targetIndex < 0) return messages;
  const target = messages[targetIndex];
  if (target.id === ack.messageId) {
    // Already confirmed (e.g. a duplicate ack): just clear pending flags.
    if (
      !target.metadata?.local_only &&
      !target.metadata?.pending
    ) {
      return messages;
    }
    const confirmed = confirmMessage(target, ack);
    return messages.map((message, index) =>
      index === targetIndex ? confirmed : message,
    );
  }
  const alreadyPersisted = messages.some(
    (message, index) => index !== targetIndex && message.id === ack.messageId,
  );
  if (alreadyPersisted) {
    return messages.filter((_, index) => index !== targetIndex);
  }
  const confirmed = confirmMessage(target, ack);
  return messages.map((message, index) =>
    index === targetIndex ? confirmed : message,
  );
}

function confirmMessage(
  message: ConversationMessage,
  ack: Pick<MessageAckEvent, "clientMessageId" | "messageId">,
): ConversationMessage {
  const metadata = { ...(message.metadata ?? {}) };
  delete metadata.local_only;
  delete metadata.pending;
  metadata.client_message_id = ack.clientMessageId;
  metadata.message_state = "persisted";
  return { ...message, id: ack.messageId, metadata };
}
