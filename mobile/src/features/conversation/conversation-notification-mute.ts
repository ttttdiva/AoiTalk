import { useCallback, useEffect, useRef, useState } from "react";
import { fetchApi, isApiHttpError } from "../../lib/api-client";

/**
 * Per-conversation notification mute (Task b1735021, contract §4).
 *
 * GET / PUT /api/conversations/{session_id}/notification-mute.
 * Mute only suppresses notifications: history, sync and WebSocket
 * delivery keep running. The route is registered by the lead; until it
 * exists the server answers 404 and this module reports `unsupported`
 * instead of failing the chat screen.
 */

export type ConversationNotificationMute = {
  muted: boolean | null;
  loading: boolean;
  error: string | null;
  /** True when the server has no notification-mute route yet. */
  unsupported: boolean;
  setMuted: (muted: boolean) => Promise<void>;
  refresh: () => Promise<void>;
};

function isNotFound(error: unknown): boolean {
  return isApiHttpError(error) && error.status === 404;
}

function mutePath(sessionId: string): string {
  return `/api/conversations/${encodeURIComponent(sessionId)}/notification-mute`;
}

function readMuted(value: unknown): boolean {
  const record =
    value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  if (typeof record.muted !== "boolean") {
    throw new Error("通知ミュート設定の応答が不正です。");
  }
  return record.muted;
}

export async function getConversationNotificationMute(
  sessionId: string,
): Promise<boolean> {
  const data = await fetchApi<unknown>(mutePath(sessionId));
  return readMuted(data);
}

export async function setConversationNotificationMute(
  sessionId: string,
  muted: boolean,
): Promise<boolean> {
  const data = await fetchApi<unknown>(mutePath(sessionId), {
    method: "PUT",
    body: JSON.stringify({ muted }),
  });
  return readMuted(data);
}

/**
 * Loads the mute flag for one conversation and toggles it. A stale
 * response (session switched while loading, or an older save finishing
 * after a newer one) never overwrites the current session: loads and
 * saves share one epoch, and only the latest epoch may apply its result.
 * A failed toggle rolls the switch back. Local-only sessions
 * (no server session id) stay idle with `muted: null`.
 */
export function useConversationNotificationMute(
  sessionId: string | null,
): ConversationNotificationMute {
  const [muted, setMutedState] = useState<boolean | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unsupported, setUnsupported] = useState(false);
  const epochRef = useRef(0);
  const mutedRef = useRef<boolean | null>(null);
  mutedRef.current = muted;

  const refresh = useCallback(async () => {
    if (!sessionId) return;
    const epoch = ++epochRef.current;
    setLoading(true);
    setError(null);
    try {
      const value = await getConversationNotificationMute(sessionId);
      if (epochRef.current !== epoch) return;
      setMutedState(value);
      setUnsupported(false);
    } catch (refreshError) {
      if (epochRef.current !== epoch) return;
      if (isNotFound(refreshError)) {
        setUnsupported(true);
        setMutedState(null);
        return;
      }
      setError("通知ミュート設定を読み込めませんでした。");
    } finally {
      if (epochRef.current === epoch) setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => {
    epochRef.current += 1;
    setMutedState(null);
    setError(null);
    setUnsupported(false);
    setLoading(false);
    if (sessionId) void refresh();
  }, [refresh, sessionId]);

  const setMuted = useCallback(
    async (next: boolean) => {
      if (!sessionId || unsupported) return;
      const epoch = ++epochRef.current;
      const previous = mutedRef.current;
      setMutedState(next);
      setError(null);
      try {
        const value = await setConversationNotificationMute(sessionId, next);
        if (epochRef.current !== epoch) return;
        setMutedState(value);
      } catch (saveError) {
        if (epochRef.current !== epoch) return;
        setMutedState(previous);
        if (isNotFound(saveError)) {
          setUnsupported(true);
          return;
        }
        setError("通知ミュート設定を保存できませんでした。");
      }
    },
    [sessionId, unsupported],
  );

  return { muted, loading, error, unsupported, setMuted, refresh };
}
