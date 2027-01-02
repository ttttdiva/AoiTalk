import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";

export type AoiDotsMessage = components["schemas"]["AoidotsMessageOut"];
export type AoiDotsMessageRole = AoiDotsMessage["role"];
export type AoiDotsMessageKind = AoiDotsMessage["kind"];
export type AoiDotsThreadResponse = components["schemas"]["AoidotsThreadOut"];
export type AoiDotsPostMessageRequest = components["schemas"]["AoidotsPostIn"];
export type AoiDotsPostMessageResponse = components["schemas"]["AoidotsPostOut"];

export type AoiDotsJobSummary = {
  management_state?: "current" | "paused" | "review" | "archived";
  management_reason?: string | null;
  id: string;
  parent_job_id?: string | null;
  completed_steps?: number;
  total_steps?: number;
  /** Current plan generation in actual step order. Optional for older servers. */
  step_states?: { status: string; title: string }[];
  title: string;
  status: string;
  assignee: string | null;
  step: string | null;
  last_progress: string | null;
  waiting_question: string | null;
  unanswered_questions?: { step_id: string; question: string; assumption: string | null; nonblocking: true }[];
  updated_at: string | null;
};

export type AoiDotsUnreportedKind =
  | "result"
  | "question"
  | "failed"
  | "progress"
  | (string & {});

export type AoiDotsUnreportedItem = {
  job_id: string;
  kind: AoiDotsUnreportedKind;
  text: string;
};

export type AoiDotsStateSnapshot = {
  jobs: AoiDotsJobSummary[];
  unreported: AoiDotsUnreportedItem[];
  generated_at: string;
};

export type AoiDotsResetResponse = components["schemas"]["AoidotsResetOut"];

export type AoiDotsStreamEvent = {
  type: "aoidots.stream";
  session_id: string;
  message_id: string;
  delta: string;
};

export type AoiDotsMessageEvent = {
  type: "aoidots.message";
  session_id: string;
  message: AoiDotsMessage;
};

export type AoiDotsStateEvent = {
  type: "aoidots.state";
  state: AoiDotsStateSnapshot;
  session_id?: string;
};

export type AoiDotsWebSocketEvent =
  | AoiDotsStreamEvent
  | AoiDotsMessageEvent
  | AoiDotsStateEvent;

export class AoiDotsApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "AoiDotsApiError";
  }
}

async function readErrorMessage(response: Response): Promise<string> {
  const payload = (await response.json().catch(() => null)) as {
    detail?: unknown;
    error?: unknown;
    message?: unknown;
  } | null;
  for (const candidate of [payload?.detail, payload?.error, payload?.message]) {
    if (typeof candidate === "string" && candidate.trim()) {
      return candidate.trim();
    }
  }
  return `HTTP ${response.status}`;
}

async function requestAoiDotsJson<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const response = await fetch(withBasePath(path), {
    ...init,
    credentials: "include",
    cache: "no-store",
  });
  if (!response.ok) {
    throw new AoiDotsApiError(
      await readErrorMessage(response),
      response.status,
    );
  }
  return (await response.json()) as T;
}

export function getAoiDotsThread(): Promise<AoiDotsThreadResponse> {
  return requestAoiDotsJson<AoiDotsThreadResponse>(
    "/api/python-proxy/aoidots/thread",
    { method: "GET" },
  );
}

export function postAoiDotsMessage(
  content: string,
  clientMessageId: string,
  sessionId: string,
): Promise<AoiDotsPostMessageResponse> {
  return requestAoiDotsJson<AoiDotsPostMessageResponse>(
    "/api/python-proxy/aoidots/messages",
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        content,
        client_message_id: clientMessageId,
        session_id: sessionId,
      } satisfies AoiDotsPostMessageRequest),
    },
  );
}

export function getAoiDotsStatus(): Promise<AoiDotsStateSnapshot> {
  return requestAoiDotsJson<AoiDotsStateSnapshot>(
    "/api/python-proxy/aoidots/status",
    { method: "GET" },
  );
}

export function resetAoiDotsThread(): Promise<AoiDotsResetResponse> {
  return requestAoiDotsJson<AoiDotsResetResponse>(
    "/api/python-proxy/aoidots/reset",
    { method: "POST" },
  );
}

export const aoidotsApi = {
  getThread: getAoiDotsThread,
  postMessage: postAoiDotsMessage,
  getStatus: getAoiDotsStatus,
  resetThread: resetAoiDotsThread,
};

// The server returns the persisted values separately from the automatic defaults.
export type AoiDotsContextSettings = components["schemas"]["ContextSettings"];
export type AoiDotsContextSettingsResponse = components["schemas"]["AoidotsContextSettingsOut"];
export function getAoiDotsContextSettings(): Promise<AoiDotsContextSettingsResponse> {
  return requestAoiDotsJson("/api/python-proxy/aoidots/context-settings", { method: "GET" });
}
export function patchAoiDotsContextSettings(settings: Partial<AoiDotsContextSettings>): Promise<AoiDotsContextSettingsResponse> {
  return requestAoiDotsJson("/api/python-proxy/aoidots/context-settings", { method: "PATCH", headers: { "content-type": "application/json" }, body: JSON.stringify(settings) });
}

export type AoiDotsTaskDispatchRequest = components["schemas"]["AoidotsTaskDispatchIn"];
export type AoiDotsTaskDispatchResponse = components["schemas"]["AoidotsTaskDispatchOut"];

export function dispatchAoiDotsTask(payload: AoiDotsTaskDispatchRequest): Promise<AoiDotsTaskDispatchResponse> {
  return requestAoiDotsJson("/api/python-proxy/aoidots/task-dispatch", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}
export type AoiDotsFastshSettings = components["schemas"]["FastshSettingsResponse"];

export function getAoiDotsFastshSettings(): Promise<AoiDotsFastshSettings> {
  return requestAoiDotsJson("/api/python-proxy/aoidots/fastsh-settings", { method: "GET" });
}

export function patchAoiDotsFastshSettings(enabled: boolean): Promise<AoiDotsFastshSettings> {
  return requestAoiDotsJson("/api/python-proxy/aoidots/fastsh-settings", {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
}
