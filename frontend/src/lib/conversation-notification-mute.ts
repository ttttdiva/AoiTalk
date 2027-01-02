import { withBasePath } from "@/lib/base-path";

/**
 * 会話単位の通知ミュート（Task b1735021 §4）。
 * GET/PUT /api/conversations/{session_id}/notification-mute を呼ぶ。
 * Web の同一 origin から FastAPI へは直接届かないため、chat-api と同じ
 * 認証付き python-proxy 経由にする（/api/python-proxy/conversations/{id}/...
 * → FastAPI の /api/conversations/{id}/...）。
 * ルーター登録は lead 所有のため、未デプロイの場合は HTTP エラーになる。
 * その場合もチャット本体は壊さない（呼び出し側でエラー表示に留める）。
 * mute は通知だけを抑止し、履歴・同期・WS 配信には影響しない。
 */

export type ConversationNotificationMuteState = {
  muted: boolean;
};

export class ConversationNotificationMuteError extends Error {
  constructor(
    message: string,
    readonly status?: number,
  ) {
    super(message);
    this.name = "ConversationNotificationMuteError";
  }
}

type FetchLike = (
  input: string,
  init?: RequestInit,
) => Promise<{ ok: boolean; status: number; json: () => Promise<unknown> }>;

function muteUrl(sessionId: string): string {
  return withBasePath(
    `/api/python-proxy/conversations/${encodeURIComponent(sessionId)}/notification-mute`,
  );
}

function parseMuted(body: unknown): boolean | null {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const muted = (body as { muted?: unknown }).muted;
  return typeof muted === "boolean" ? muted : null;
}

async function readMuted(
  response: { ok: boolean; status: number; json: () => Promise<unknown> },
  action: string,
): Promise<ConversationNotificationMuteState> {
  if (!response.ok) {
    throw new ConversationNotificationMuteError(
      `通知ミュート設定を${action}できませんでした (HTTP ${response.status})`,
      response.status,
    );
  }
  const muted = parseMuted(await response.json().catch(() => null));
  if (muted === null) {
    throw new ConversationNotificationMuteError(
      "通知ミュート設定の応答が不正です",
      response.status,
    );
  }
  return { muted };
}

export async function getConversationNotificationMute(
  sessionId: string,
  fetchImpl: FetchLike = fetch,
): Promise<ConversationNotificationMuteState> {
  return readMuted(
    await fetchImpl(muteUrl(sessionId), {
      method: "GET",
      credentials: "include",
      headers: { Accept: "application/json" },
    }),
    "取得",
  );
}

export async function setConversationNotificationMute(
  sessionId: string,
  muted: boolean,
  fetchImpl: FetchLike = fetch,
): Promise<ConversationNotificationMuteState> {
  return readMuted(
    await fetchImpl(muteUrl(sessionId), {
      method: "PUT",
      credentials: "include",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ muted }),
    }),
    "変更",
  );
}
