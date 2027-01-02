/**
 * AoiDots 常駐エージェントの FastAPI 呼び出し。
 *
 * 会話・送信・リセットの wire 型は生成された OpenAPI 型を使う。
 * `/api/aoidots/status` は OpenAPI 上 `unknown` を返すため、Web
 * (`frontend/src/lib/aoidots-api.ts`) と同じ形を受け取り側で検証して使う。
 */

import { fetchApi } from "./api-client";
import type { components } from "../types/api-types.gen";

export type AoiDotsContextSettings = components["schemas"]["ContextSettings"];
export type AoiDotsContextSettingsResponse = components["schemas"]["AoidotsContextSettingsOut"];
export type AoiDotsFastshSettings = components["schemas"]["FastshSettingsResponse"];

export type AoiDotsMessage = components["schemas"]["AoidotsMessageOut"];
export type AoiDotsThreadResponse = components["schemas"]["AoidotsThreadOut"];
export type AoiDotsPostMessageRequest = components["schemas"]["AoidotsPostIn"];
export type AoiDotsPostMessageResponse = components["schemas"]["AoidotsPostOut"];
export type AoiDotsResetResponse = components["schemas"]["AoidotsResetOut"];

export type AoiDotsJobSummary = {
  management_state?: "current" | "paused" | "review" | "archived";
  management_reason?: string | null;
  id: string;
  title: string;
  status: string;
  assignee: string | null;
  step: string | null;
  last_progress: string | null;
  waiting_question: string | null;
  unanswered_questions?: { step_id: string; question: string; assumption: string | null; nonblocking: true }[];
  updated_at: string | null;
};

export type AoiDotsUnreportedItem = {
  job_id: string;
  kind: string;
  text: string;
};

export type AoiDotsStateSnapshot = {
  jobs: AoiDotsJobSummary[];
  unreported: AoiDotsUnreportedItem[];
  generated_at: string | null;
};

function optionalString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

/** サーバーの状態スナップショットを検証して正規化する。形が違えば null。 */
export function parseAoiDotsStateSnapshot(raw: unknown): AoiDotsStateSnapshot | null {
  if (!raw || typeof raw !== "object") return null;
  const value = raw as { jobs?: unknown; unreported?: unknown; generated_at?: unknown };
  if (!Array.isArray(value.jobs)) return null;
  const jobs: AoiDotsJobSummary[] = [];
  for (const item of value.jobs) {
    if (!item || typeof item !== "object") continue;
    const job = item as Record<string, unknown>;
    if (typeof job.id !== "string" || !job.id) continue;
    jobs.push({
      id: job.id,
      title: optionalString(job.title) ?? "無題の仕事",
      status: optionalString(job.status) ?? "unknown",
      assignee: optionalString(job.assignee),
      step: optionalString(job.step),
      last_progress: optionalString(job.last_progress),
      waiting_question: optionalString(job.waiting_question),
      ...(Array.isArray(job.unanswered_questions) ? { unanswered_questions: job.unanswered_questions.flatMap((item) => {
        if (!item || typeof item !== "object") return [];
        const question = item as Record<string, unknown>;
        if (typeof question.step_id !== "string" || typeof question.question !== "string" || question.nonblocking !== true) return [];
        return [{ step_id: question.step_id, question: question.question, assumption: optionalString(question.assumption), nonblocking: true as const }];
      }) } : {}),
      updated_at: optionalString(job.updated_at),
    });
  }
  const unreported: AoiDotsUnreportedItem[] = [];
  if (Array.isArray(value.unreported)) {
    for (const item of value.unreported) {
      if (!item || typeof item !== "object") continue;
      const entry = item as Record<string, unknown>;
      if (typeof entry.job_id !== "string") continue;
      unreported.push({
        job_id: entry.job_id,
        kind: optionalString(entry.kind) ?? "progress",
        text: typeof entry.text === "string" ? entry.text : "",
      });
    }
  }
  return { jobs, unreported, generated_at: optionalString(value.generated_at) };
}

export const aoidotsApi = {
  getFastshSettings: () => fetchApi<AoiDotsFastshSettings>("/api/aoidots/fastsh-settings"),
  patchFastshSettings: (enabled: boolean) => fetchApi<AoiDotsFastshSettings>("/api/aoidots/fastsh-settings", { method: "PATCH", body: JSON.stringify({ enabled }) }),
  getContextSettings: () => fetchApi<AoiDotsContextSettingsResponse>("/api/aoidots/context-settings"),
  patchContextSettings: (settings: Partial<AoiDotsContextSettings>) => fetchApi<AoiDotsContextSettingsResponse>("/api/aoidots/context-settings", { method: "PATCH", body: JSON.stringify(settings) }),
  getThread: () => fetchApi<AoiDotsThreadResponse>("/api/aoidots/thread"),
  dispatchTask: (payload: components["schemas"]["AoidotsTaskDispatchIn"]) =>
    fetchApi<components["schemas"]["AoidotsTaskDispatchOut"]>("/api/aoidots/task-dispatch", { method: "POST", body: JSON.stringify(payload) }),
  postMessage: (content: string, clientMessageId: string, sessionId: string) =>
    fetchApi<AoiDotsPostMessageResponse>("/api/aoidots/messages", {
      method: "POST",
      body: JSON.stringify({
        content,
        client_message_id: clientMessageId,
        session_id: sessionId,
      } satisfies AoiDotsPostMessageRequest),
    }),
  getStatus: async (): Promise<AoiDotsStateSnapshot> => {
    const raw = await fetchApi<unknown>("/api/aoidots/status");
    const snapshot = parseAoiDotsStateSnapshot(raw);
    if (!snapshot) throw new Error("仕事の状態の形式が正しくありません");
    return snapshot;
  },
  resetThread: () =>
    fetchApi<AoiDotsResetResponse>("/api/aoidots/reset", { method: "POST" }),
};
