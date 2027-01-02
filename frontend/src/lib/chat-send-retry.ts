import { ChatApiError } from "@/lib/chat-api";

export class DispatchCancelledError extends Error {
  constructor() { super("送信の再試行が取り消されました。"); }
}

type RetryIdentity = { sessionId: string; clientMessageId: string };
const activeRetries = new Set<{ identity: RetryIdentity; cancelled: boolean }>();

/** Stop only explicit user cancellations; navigation and unmount do not call this. */
export function cancelDispatchRetries(sessionId: string, clientMessageId?: string | null): void {
  for (const retry of activeRetries) {
    if (clientMessageId && retry.identity.sessionId === sessionId && retry.identity.clientMessageId === clientMessageId) {
      retry.cancelled = true;
    }
  }
}

/** Retry the same idempotent submission until it is accepted or the budget expires. */
export async function retryDispatch<T>(
  send: () => Promise<T>,
  isAccepted: () => boolean,
  onUncertain: () => void,
  canRetry: boolean,
  identity?: RetryIdentity,
  onCancelledSuccess?: (result: T) => void,
): Promise<T | null> {
  const retry = identity ? { identity, cancelled: false } : undefined;
  if (retry) activeRetries.add(retry);
  const deadline = Date.now() + 90_000;
  let delay = 1_000;
  try { for (;;) {
    if (retry?.cancelled) throw new DispatchCancelledError();
    try {
      const result = await send();
      if (retry?.cancelled) { onCancelledSuccess?.(result); throw new DispatchCancelledError(); }
      return result;
    } catch (error) {
      if (retry?.cancelled || error instanceof DispatchCancelledError) throw new DispatchCancelledError();
      if (isAccepted()) return null;
      if (error instanceof ChatApiError && error.status != null &&
          error.status >= 400 && error.status < 500 && error.status !== 408 && error.status !== 429) throw error;
      if (!canRetry || Date.now() >= deadline) throw error;
      onUncertain();
      await new Promise<void>((resolve) => setTimeout(resolve, Math.min(delay, Math.max(0, deadline - Date.now()))));
      if (retry?.cancelled) throw new DispatchCancelledError();
      if (isAccepted()) return null;
      if (Date.now() >= deadline) throw error;
      delay = Math.min(delay * 2, 15_000);
    }
  } } finally { if (retry) activeRetries.delete(retry); }
}

