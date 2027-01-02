/**
 * AoiDots の常駐会話の状態（純粋関数）。
 *
 * Web (`frontend/src/components/aoidots/aoidots-resident-view.tsx`) と同じ規則で
 * メッセージを client_message_id / id で突き合わせ、WebSocket の
 * `aoidots.message` / `aoidots.stream` / `aoidots.state` を適用する。
 * Mobile はオフラインで書いた送信を端末内の outbox に残し、接続が戻ったら
 * 同じ client_message_id で再送する（サーバーは同じ id を再受理として扱う）。
 */

import AsyncStorage from "@react-native-async-storage/async-storage";
import {
  parseAoiDotsStateSnapshot,
  type AoiDotsMessage,
  type AoiDotsStateSnapshot,
} from "../../lib/aoidots-api";

export type AoiDotsDeliveryState = "queued" | "pending" | "accepted" | "failed" | "draft";

export type AoiDotsLocalMessage = AoiDotsMessage & {
  localKey: string;
  deliveryState?: AoiDotsDeliveryState;
  deliveryError?: string | null;
};

export type AoiDotsStreamingMessage = {
  id: string;
  content: string;
};

export type AoiDotsOutboxItem = {
  client_message_id: string;
  content: string;
  created_at: string;
  draft?: boolean;
};

export type AoiDotsWsEffect =
  | { kind: "none" }
  | { kind: "state"; snapshot: AoiDotsStateSnapshot }
  | { kind: "stream"; messageId: string; delta: string }
  | { kind: "message"; message: AoiDotsMessage }
  | { kind: "permission"; sessionId: string; requestId: string; toolName: string; description: string; toolArgs: Record<string, unknown>; allowForSession: boolean; expiresAt: number | null }
  | { kind: "permission-resolved"; requestId: string }
  | AoiDotsExternalReview;

export type AoiDotsExternalReview = {
  kind: "external-review";
  sessionId: string;
  requestId: string;
  reviewNonce: string;
  bindingDigest: string;
  originalPayload: string;
  candidatePayload: string;
  action: string;
  transport: string;
  destination: string;
  maskingStatus: "MASKING_APPLIED" | "MASKING_UNNECESSARY";
  description: string;
  warning: string;
  expiresAt: number | null;
};

/** 端末に残す会話の上限（古いものから捨てる）。 */
export const AOIDOTS_CACHE_MESSAGE_LIMIT = 200;

export function createClientMessageId(): string {
  const cryptoApi = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoApi && typeof cryptoApi.randomUUID === "function") {
    return cryptoApi.randomUUID();
  }
  return `aoidots-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

export function localKeyOf(message: Pick<AoiDotsMessage, "id" | "role" | "client_message_id">): string {
  return message.role === "user" && message.client_message_id
    ? `client:${message.client_message_id}`
    : message.id;
}

export function toLocalMessage(
  message: AoiDotsMessage,
  deliveryState?: AoiDotsDeliveryState,
): AoiDotsLocalMessage {
  return {
    ...message,
    localKey: localKeyOf(message),
    ...(deliveryState ? { deliveryState } : {}),
  };
}

export function optimisticUserMessage(
  item: AoiDotsOutboxItem,
  deliveryState: AoiDotsDeliveryState,
): AoiDotsLocalMessage {
  return {
    id: `client:${item.client_message_id}`,
    localKey: `client:${item.client_message_id}`,
    role: "user",
    content: item.content,
    kind: "message",
    job_id: null,
    created_at: item.created_at,
    client_message_id: item.client_message_id,
    deliveryState,
    deliveryError: null,
  };
}

/** 確定したメッセージを一覧へ入れる。同じ id・同じ client_message_id は置き換える。 */
export function upsertMessage(
  prev: AoiDotsLocalMessage[],
  incoming: AoiDotsMessage,
  deliveryState?: AoiDotsDeliveryState,
): AoiDotsLocalMessage[] {
  const byId = prev.findIndex((item) => item.id === incoming.id);
  if (byId >= 0) {
    const next = [...prev];
    next[byId] = {
      ...next[byId],
      ...incoming,
      deliveryState: deliveryState ?? next[byId].deliveryState,
      deliveryError: null,
    };
    return next;
  }
  if (incoming.role === "user" && incoming.client_message_id) {
    const byClient = prev.findIndex(
      (item) =>
        item.client_message_id === incoming.client_message_id ||
        item.localKey === `client:${incoming.client_message_id}`,
    );
    if (byClient >= 0) {
      const next = [...prev];
      next[byClient] = {
        ...incoming,
        localKey: next[byClient].localKey,
        deliveryState: deliveryState ?? "accepted",
        deliveryError: null,
      };
      return next;
    }
  }
  return [...prev, toLocalMessage(incoming, deliveryState)];
}

/** 送信前・送信中の自分の発言を置く（同じ client_message_id があれば状態を更新）。 */
export function upsertOptimistic(
  prev: AoiDotsLocalMessage[],
  optimistic: AoiDotsLocalMessage,
): AoiDotsLocalMessage[] {
  const idx = prev.findIndex(
    (item) =>
      item.localKey === optimistic.localKey ||
      (optimistic.client_message_id != null &&
        item.client_message_id === optimistic.client_message_id),
  );
  if (idx < 0) return [...prev, optimistic];
  const next = [...prev];
  next[idx] = { ...next[idx], ...optimistic };
  return next;
}

export function markDelivery(
  prev: AoiDotsLocalMessage[],
  clientMessageId: string,
  deliveryState: AoiDotsDeliveryState,
  deliveryError: string | null = null,
): AoiDotsLocalMessage[] {
  return prev.map((item) =>
    item.client_message_id === clientMessageId && item.deliveryState !== "accepted"
      ? { ...item, deliveryState, deliveryError }
      : item,
  );
}

/**
 * サーバーから読み直した会話に、まだサーバーに届いていない自分の発言
 * （オフライン送信待ち・送信中・失敗）を残して重ねる。
 */
export function mergeServerThread(
  serverMessages: AoiDotsMessage[],
  local: AoiDotsLocalMessage[],
): AoiDotsLocalMessage[] {
  return orderMessages(serverMessages.reduce(
    (merged, message) => upsertMessage(merged, message, message.role === "user" ? "accepted" : undefined),
    local,
  ).slice());
}

export function orderMessages(messages: AoiDotsLocalMessage[]): AoiDotsLocalMessage[] {
  return messages.sort((left, right) => (Date.parse(left.created_at ?? "") || 0) - (Date.parse(right.created_at ?? "") || 0));
}

export function carryUnsentDrafts(messages: AoiDotsLocalMessage[]): AoiDotsLocalMessage[] {
  return messages.flatMap((message) => message.role === "user" && message.deliveryState && message.deliveryState !== "accepted"
    ? [{ ...message, deliveryState: "draft", deliveryError: null }]
    : []);
}

function permissionExpiry(data: Record<string, unknown>): number | null {
  return typeof data.expires_at === "string" ? Date.parse(data.expires_at) || null : null;
}

/** WebSocket の受信を解釈する。別の会話のイベントは捨てる。 */
export function interpretAoiDotsEvent(
  raw: Record<string, unknown>,
  currentSessionId: string | null,
): AoiDotsWsEffect {
  const type = typeof raw.type === "string" ? raw.type : "";
  if (!currentSessionId) return { kind: "none" };
  const eventSessionId = typeof raw.session_id === "string" ? raw.session_id : null;
  if (type === "external_llm_permission_request") {
    const data = raw.data as Record<string, unknown> | undefined;
    if (data?.session_id !== currentSessionId || typeof data.request_id !== "string" || !data.request_id) return { kind: "none" };
    return {
      kind: "permission",
      sessionId: currentSessionId,
      requestId: data.request_id,
      toolName: String(data.tool_name || "tool"),
      description: String(data.description || "ツール実行を許可しますか？"),
      toolArgs: data.tool_args && typeof data.tool_args === "object" ? data.tool_args as Record<string, unknown> : {},
      allowForSession: Array.isArray(data.scope_options) && data.scope_options.includes("session"),
      expiresAt: permissionExpiry(data),
    };
  }
  if (type === "external_model_prompt_request") {
    const data = raw.data as Record<string, unknown> | undefined;
    if (data?.session_id !== currentSessionId || data.contract_version !== 2) return { kind: "none" };
    const required = (key: string) => typeof data[key] === "string" ? (data[key] as string) : "";
    const requestId = required("request_id");
    const reviewNonce = required("review_nonce");
    const bindingDigest = required("binding_digest");
    const originalPayload = required("original_payload");
    const candidatePayload = required("candidate_payload");
    const action = required("action");
    const transport = required("transport");
    const destination = required("destination");
    const maskingStatus = data.masking_status;
    if (![requestId, reviewNonce, bindingDigest, originalPayload, candidatePayload, action, transport, destination].every((value) => value.trim()) ||
        !Array.isArray(data.redaction_findings) ||
        (maskingStatus !== "MASKING_APPLIED" && maskingStatus !== "MASKING_UNNECESSARY")) return { kind: "none" };
    return {
      kind: "external-review", sessionId: currentSessionId, requestId, reviewNonce, bindingDigest,
      originalPayload, candidatePayload, action, transport, destination, maskingStatus,
      description: required("description") || "外部サービスに送る内容を確認してください。",
      warning: required("warning"),
      expiresAt: permissionExpiry(data),
    };
  }
  if (type === "aoidots.permission_resolved") {
    const data = raw.data as Record<string, unknown> | undefined;
    return data?.session_id === currentSessionId && typeof data.request_id === "string"
      ? { kind: "permission-resolved", requestId: data.request_id }
      : { kind: "none" };
  }
  if (type === "aoidots.state") {
    if (eventSessionId && eventSessionId !== currentSessionId) return { kind: "none" };
    const snapshot = parseAoiDotsStateSnapshot(raw.state);
    return snapshot ? { kind: "state", snapshot } : { kind: "none" };
  }
  if (eventSessionId !== currentSessionId) return { kind: "none" };
  if (type === "aoidots.stream") {
    const messageId = typeof raw.message_id === "string" ? raw.message_id : "";
    const delta = typeof raw.delta === "string" ? raw.delta : "";
    if (!messageId || !delta) return { kind: "none" };
    return { kind: "stream", messageId, delta };
  }
  if (type === "aoidots.message") {
    const message = raw.message as AoiDotsMessage | undefined;
    if (!message || typeof message.id !== "string" || typeof message.content !== "string") {
      return { kind: "none" };
    }
    return {
      kind: "message",
      message: {
        ...message,
        kind: typeof message.kind === "string" && message.kind ? message.kind : "message",
      },
    };
  }
  return { kind: "none" };
}

export function appendStream(
  prev: Record<string, AoiDotsStreamingMessage>,
  messageId: string,
  delta: string,
): Record<string, AoiDotsStreamingMessage> {
  const existing = prev[messageId];
  return {
    ...prev,
    [messageId]: { id: messageId, content: `${existing?.content ?? ""}${delta}` },
  };
}

export function dropStream(
  prev: Record<string, AoiDotsStreamingMessage>,
  messageId: string,
): Record<string, AoiDotsStreamingMessage> {
  if (!(messageId in prev)) return prev;
  const next = { ...prev };
  delete next[messageId];
  return next;
}

/** 返事として数える assistant 発言か（見張り役の報告は返事に数えない）。 */
export function pendingAoiDotsRequests(messages: readonly AoiDotsLocalMessage[]): number {
  const receipts = new Map<string, string[]>();
  const results = new Map<string, Set<string>>();
  for (const message of messages) {
    const request = message.reply_to_client_message_id;
    if (message.role !== "assistant" || !request) continue;
    if (message.action_id) {
      const completed = results.get(request) ?? new Set<string>();
      completed.add(message.action_id);
      results.set(request, completed);
    } else if (message.kind !== "report") {
      receipts.set(request, message.pending_action_ids ?? []);
    }
  }

  // Historical replies have no request key. Only these replies consume the
  // older chronological queue, leaving identified actions independent.
  let legacyPending = 0;
  let resultBeforeReceipt = 0;
  for (const message of messages) {
    const request = message.client_message_id;
    if (message.role === "user" && request && !receipts.has(request) &&
        message.deliveryState !== "failed" && message.deliveryState !== "queued" && message.deliveryState !== "draft") {
      if (results.has(request)) resultBeforeReceipt += 1;
      else legacyPending += 1;
    } else if (message.role === "assistant" && message.kind !== "report" && !message.reply_to_client_message_id) {
      legacyPending = Math.max(0, legacyPending - 1);
    }
  }
  let pending = legacyPending + resultBeforeReceipt;
  for (const [request, actions] of receipts) {
    if (actions.some((action) => !results.get(request)?.has(action))) pending += 1;
  }
  return pending;
}

export function isReportMessage(message: AoiDotsMessage): boolean {
  return message.role === "assistant" && message.kind === "report";
}

/** 注意が必要か（回答待ちの質問、まだ報告していない節目）。 */
export function snapshotNeedsAttention(snapshot: AoiDotsStateSnapshot | null): boolean {
  if (!snapshot) return false;
  return (
    snapshot.unreported.length > 0 ||
    snapshot.jobs.some((job) => Boolean(job.waiting_question))
  );
}

const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "待機中",
  pending: "待機中",
  running: "実行中",
  waiting_human: "回答待ち",
  waiting: "回答待ち",
  waiting_for_user: "回答待ち",
  waiting_child: "子Job待ち",
  succeeded: "完了",
  completed: "完了",
  failed: "失敗",
  cancelled: "中止",
};

/** 状態契約に基づき、終了済みの Job を進行中の件数に含めない。 */
export function isActiveAoiDotsJob(status: string): boolean {
  return ["queued", "pending", "running", "waiting_human", "waiting", "waiting_for_user", "waiting_child"].includes(status);
}

export function isTerminalAoiDotsJob(status: string): boolean {
  return ["succeeded", "completed", "failed", "cancelled"].includes(status);
}

export function aoidotsJobStatusLabel(status: string): string {
  return JOB_STATUS_LABELS[status] ?? "処理中";
}

export type AoiDotsJobTone = "running" | "waiting" | "failed" | "done" | "neutral";

export function aoidotsJobStatusTone(status: string): AoiDotsJobTone {
  if (status === "running") return "running";
  if (status === "waiting_human" || status === "waiting" || status === "waiting_for_user") {
    return "waiting";
  }
  if (status === "failed") return "failed";
  if (status === "succeeded" || status === "completed") return "done";
  return "neutral";
}

// ---------- 端末内の保存（会話のキャッシュと outbox） ----------

export type AoiDotsPersistedState = {
  sessionId: string | null;
  messages: AoiDotsMessage[];
  outbox: AoiDotsOutboxItem[];
  status: AoiDotsStateSnapshot | null;
  savedAt: string;
};

const STORAGE_PREFIX = "aoidots:resident:v1:";

/** 利用者と接続先ごとに分ける。他の利用者の会話を表示しない。 */
export function aoidotsStorageKey(
  userId: string | null | undefined,
  serverFingerprint: string | null | undefined,
): string | null {
  if (!userId) return null;
  return `${STORAGE_PREFIX}${serverFingerprint || "default"}:${userId}`;
}

function isMessage(value: unknown): value is AoiDotsMessage {
  if (!value || typeof value !== "object") return false;
  const message = value as Record<string, unknown>;
  return (
    typeof message.id === "string" &&
    typeof message.content === "string" &&
    (message.role === "user" || message.role === "assistant")
  );
}

function isOutboxItem(value: unknown): value is AoiDotsOutboxItem {
  if (!value || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return (
    typeof item.client_message_id === "string" &&
    item.client_message_id.length > 0 &&
    typeof item.content === "string" &&
    typeof item.created_at === "string"
  );
}

export function parsePersistedState(raw: string | null): AoiDotsPersistedState | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as Record<string, unknown>;
    return {
      sessionId: typeof value.sessionId === "string" ? value.sessionId : null,
      messages: Array.isArray(value.messages)
        ? value.messages.filter(isMessage).map((message) => ({
            ...message,
            kind: typeof message.kind === "string" && message.kind ? message.kind : "message",
          }))
        : [],
      outbox: Array.isArray(value.outbox) ? value.outbox.filter(isOutboxItem) : [],
      status: parseAoiDotsStateSnapshot(value.status),
      savedAt: typeof value.savedAt === "string" ? value.savedAt : "",
    };
  } catch {
    return null;
  }
}

/** 一覧から保存する形を作る。確定した発言はキャッシュへ、未送信は outbox へ。 */
export function buildPersistedState(
  sessionId: string | null,
  messages: AoiDotsLocalMessage[],
  status: AoiDotsStateSnapshot | null,
  now: Date = new Date(),
): AoiDotsPersistedState {
  const confirmed: AoiDotsMessage[] = [];
  const outbox: AoiDotsOutboxItem[] = [];
  for (const item of messages) {
    if (item.role === "user" && item.deliveryState && item.deliveryState !== "accepted") {
      if (item.client_message_id) {
        outbox.push({
          client_message_id: item.client_message_id,
          content: item.content,
          created_at: item.created_at ?? now.toISOString(),
          ...(item.deliveryState === "draft" ? { draft: true } : {}),
        });
      }
      continue;
    }
    const { localKey: _localKey, deliveryState: _state, deliveryError: _error, ...message } = item;
    confirmed.push(message);
  }
  return {
    sessionId,
    messages: confirmed.slice(-AOIDOTS_CACHE_MESSAGE_LIMIT),
    outbox,
    status,
    savedAt: now.toISOString(),
  };
}

/** 保存した状態から画面の一覧を復元する。outbox の発言は「送信待ち」に戻す。 */
export function restoreMessages(state: AoiDotsPersistedState): AoiDotsLocalMessage[] {
  const restored = state.messages.map((message) => toLocalMessage(message));
  for (const item of state.outbox) {
    if (restored.some((message) => message.client_message_id === item.client_message_id)) continue;
    restored.push(optimisticUserMessage(item, item.draft === true ? "draft" : "queued"));
  }
  return restored;
}

export async function loadPersistedState(key: string): Promise<AoiDotsPersistedState | null> {
  try {
    return parsePersistedState(await AsyncStorage.getItem(key));
  } catch {
    return null;
  }
}

export async function savePersistedState(
  key: string,
  state: AoiDotsPersistedState,
): Promise<void> {
  try {
    await AsyncStorage.setItem(key, JSON.stringify(state));
  } catch {
    // 端末保存に失敗しても画面の会話は保つ。次の更新で保存し直す。
  }
}
