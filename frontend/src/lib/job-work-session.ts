import { withBasePath } from "@/lib/base-path";

/** A work session is the conversation created for a Job delegated from a normal chat. */
export type JobWorkSession = { jobId: string; originSessionId: string | null };

export function jobWorkSessionOf(session: { context?: Record<string, unknown> | null } | null | undefined): JobWorkSession | null {
  const value = session?.context?.job_work_session;
  if (!value || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  if (typeof record.job_id !== "string" || !record.job_id) return null;
  return { jobId: record.job_id, originSessionId: typeof record.origin_session_id === "string" ? record.origin_session_id : null };
}

export const chatSessionHref = (sessionId: string) => withBasePath(`/chat?s=${encodeURIComponent(sessionId)}`);

/** Only a real Job delivery in this conversation warrants an origin Job lookup. */
export function hasOriginJobDelivery(
  messages: ReadonlyArray<{ session_id: string; role: string; metadata?: Record<string, unknown> | null }>,
  sessionId: string | null | undefined,
): boolean {
  return Boolean(sessionId && messages.some(message =>
    message.session_id === sessionId &&
    message.role === "assistant" &&
    typeof message.metadata?.job_id === "string" &&
    Boolean(message.metadata.job_id.trim()) &&
    typeof message.metadata.delivery_kind === "string" &&
    Boolean(message.metadata.delivery_kind.trim())
  ));
}
