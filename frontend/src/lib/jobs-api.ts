import { AgentApiError, agentRequest } from "@/lib/agents-api";
import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";

export type Difficulty = NonNullable<components["schemas"]["JobCreate"]["difficulty"]>;
export type ResourceWait = { resource_id: string; resource_name: string; position: number; requested_at: string; reason_code: string; reason_text: string; holder_name?: string | null; holder_step_title?: string | null; generated_at?: string | null };
export type ResourceHold = { resource_id: string; resource_name: string; acquired_at: string | null; span?: string };
export type JobAttempt = { id: string; executor?: string | null; provider?: string | null; model?: string | null; effort?: string | null; status?: string; number?: number | null; failure_class?: string | null; error_message?: string | null; started_at?: string | null; ended_at?: string | null; progress?: Record<string, unknown> | null };
export type JobStep = { plan_generation?: number; depends_on?: string[]; resource_wait?: ResourceWait | null; resource_waits?: ResourceWait[]; resource_holds?: ResourceHold[]; difficulty?: Difficulty | null; id: string; kind: string; status: string; summary?: string | null; waiting_reason?: string | null; human_input?: Record<string, unknown> | null; title?: string | null; instruction?: string | null; assignee_agent_id?: string | null; input?: Record<string, unknown>; output?: Record<string, unknown> | null; current_attempt?: (Omit<JobAttempt, 'id'> & { id?: string }) | null; attempts?: JobAttempt[] };
export type SupersededSideEffect = { attempt_id: string; title?: string | null; step_key?: string | null; side_effects: string; summary?: string | null };
export type InterventionSource = "origin" | "work_session";
export type JobAttachment = { name: string; path?: string; size?: number; mime_type?: string; upload_failed?: boolean; error?: string };
export type AmendmentReceipt = { job_id: string; operation_id: string; instruction_revision: number; plan_generation?: number | null; duplicate?: boolean; superseded_attempts?: string[] };
export type RejectedJobFile = { name: string; reason: string; source?: string | null };
export type JobManagement = "current" | "paused" | "review" | "archived";
export type Job = { management_state?: JobManagement; management_reason?: string | null; autonomy?: string | null; rejected_files?: RejectedJobFile[]; rejected_files_current?: RejectedJobFile[]; outcome?: string | null; difficulty?: Difficulty | null; id: string; title: string; goal: string; status: string; owner_agent_id: string; origin_kind?: string; origin_ref?: string; instruction_revision?: number; plan_generation?: number; work_session_id?: string | null; amendable?: boolean | null; amend_unavailable_reason?: string | null; dossier?: { engine?: string; difficulty?: Difficulty; instruction_revision?: number; superseded_side_effects?: SupersededSideEffect[] }; project_id?: string | null; result_summary?: string | null; result?: Record<string, unknown> | null; created_at?: string | null; updated_at?: string | null; workspace?: { repo_path?: string | null; base_ref?: string | null; branch?: string | null } | null; steps: JobStep[]; artifacts: { id: string; title?: string | null; kind: string }[]; received_files?: { id: string; name: string; size: number; source: string }[] };
export type JobAnswerReceipt = Job & { nonblocking?: boolean; followup_job_id?: string | null };
export type JobMemory = { id: string; kind: string; content: string; created_at?: string | null };
export type JobCreate = components["schemas"]["JobCreate"];
/** The Jobs linked to a Task, its progress record (oldest first) and the recorder's Docs (`GET /api/jobs/task-records/{task_id}`). */
export type TaskRecords = components["schemas"]["TaskRecordsResponse"];
export type ExecutionSummary = components["schemas"]["ExecutionSummary"];
export type ExecutionStep = components["schemas"]["ExecutionStep"];
export type ProjectExecution = components["schemas"]["ProjectExecutionResponse"];
export type TaskExecutionResponse = components["schemas"]["TaskExecutionResponse"];
export type TaskRecordJob = components["schemas"]["TaskRecordJob"];
export type TaskProgressEntry = components["schemas"]["TaskRecordProgress"];
export type TaskRecordDoc = components["schemas"]["TaskRecordDocs"];
export type JobConversation = components["schemas"]["JobConversationResponse"];
export type ConversationJobSummary = components["schemas"]["ConversationJobSummary"];
export type ConversationParticipant = components["schemas"]["ConversationParticipant"];
export type ConversationThread = components["schemas"]["ConversationThread"];
export type ConversationEntry = components["schemas"]["ConversationEntry"];
export type ConversationSignal = components["schemas"]["ConversationSignal"];
export type ConversationRoute = components["schemas"]["ConversationRoute"];
export type ConversationRouteHop = components["schemas"]["ConversationRouteHop"];
export type ConversationReviewItem = components["schemas"]["ConversationReviewItem"];
export type ConversationEntryDetail = components["schemas"]["JobConversationEntryDetailResponse"];
export type ConversationCompareRow = components["schemas"]["ConversationCompareRow"];
export type JobAttemptTranscript = components["schemas"]["JobAttemptTranscriptResponse"];
export type ConversationTranscriptItem = components["schemas"]["ConversationTranscriptItem"];
const query = (params: Record<string, string | undefined>) => { const q = new URLSearchParams(); Object.entries(params).forEach(([key, value]) => { if (value) q.set(key, value); }); return q.toString(); };
/**
 * SWR key of a Job list. The Job panel and the chat's "この質問に回答" state read the
 * same origin chat list, so they share one key (one request, one refresh).
 */
export const jobsListKey = (p: { originRef?: string; projectId?: string; agentId?: string; status?: string; since?: string; page?: number }) =>
  ["jobs", p.originRef, p.projectId, p.agentId ?? "", p.status ?? "", p.since ?? "", p.page ?? 0] as const;
/** Answer errors are limited to the known, user-facing Job validation messages. */
export class JobAnswerError extends AgentApiError {
  constructor(status: number, public readonly reason: "closed" | "invalid", public readonly notice: string) { super(status); }
}
async function answerRequest(id: string, body: unknown): Promise<JobAnswerReceipt> {
  const response = await fetch(withBasePath(`/api/python-proxy/jobs/${encodeURIComponent(id)}/answer`), {
    method: "POST", credentials: "include", cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }).catch(() => { throw new AgentApiError(0); });
  if (!response.ok) {
    if (response.status === 409) {
      const payload = await response.json().catch(() => null) as { detail?: unknown; code?: unknown } | null;
      const detail = typeof payload?.detail === "string" ? payload.detail : "";
      if (detail === "already answered" || detail === "step is not awaiting human input") throw new JobAnswerError(409, "closed", "この質問には既に回答済みか、指示の更新で不要になりました。");
      const notice = payload?.code === "human_input" || detail.startsWith("次の添付は受け取れませんでした:") || detail === "承認する場合は『承認』、しない場合は『不承認』と返信してください" ? detail : "回答を受け付けられませんでした。内容を確認してください。";
      throw new JobAnswerError(409, "invalid", notice);
    }
    throw new AgentApiError(response.status);
  }
  return response.json() as Promise<JobAnswerReceipt>;
}
export type JobAuditPage = { root_job_id:string; next_offset:number|null; attempts:unknown[]; [key:string]:unknown };
export const jobsApi = {
  auditDetail: (jobId:string, offset=0) => agentRequest<JobAuditPage>(`/api/jobs/${encodeURIComponent(jobId)}/audit-detail?offset=${offset}&limit=5`),

  list: async (params: { project_id?: string; agent_id?: string; origin_ref?: string; status?: string; since?: string; limit?: string; offset?: string; management?: JobManagement | "all" } = {}) => {
    const data = await agentRequest<Job[] | { jobs: Job[] }>(`/api/jobs?${query(params)}`);
    return Array.isArray(data) ? data : data.jobs;
  },
  setManagement: (id: string, state: JobManagement) => agentRequest<{ management_state: JobManagement; management_reason?: string | null }>(`/api/jobs/${encodeURIComponent(id)}/management`, "POST", { state }),
  get: (id: string) => agentRequest<Job>(`/api/jobs/${encodeURIComponent(id)}`),
  create: (body: JobCreate) => agentRequest<Job>("/api/jobs", "POST", body),
  answer: (id: string, step_id: string, answer_text: string, choice?: string, options: { operation_id?: string; source?: InterventionSource; attachments?: JobAttachment[] } = {}) => answerRequest(id, { step_id, answer_text, ...(choice ? { choice } : {}), ...(options.operation_id ? { operation_id: options.operation_id } : {}), ...(options.source ? { source: options.source } : {}), ...(options.attachments?.length ? { attachments: options.attachments } : {}) }),
  approve: (id: string, step_id: string, approved: boolean) => agentRequest<Job>(`/api/jobs/${encodeURIComponent(id)}/approve`, "POST", { step_id, approved }),
  cancel: (id: string) => agentRequest<Job>(`/api/jobs/${encodeURIComponent(id)}/cancel`, "POST"),
  retry: (id: string) => agentRequest<Job>(`/api/jobs/${encodeURIComponent(id)}/retry`, "POST"),
  taskExecution: (ids: string[]) => agentRequest<TaskExecutionResponse>("/api/jobs/task-execution", "POST", { task_ids: ids }),
  projectExecution: (projectId: string) => agentRequest<ProjectExecution>(`/api/jobs/project-execution/${encodeURIComponent(projectId)}`),
  taskRecords: (taskId: string) => agentRequest<TaskRecords>(`/api/jobs/task-records/${encodeURIComponent(taskId)}`),
  amend: (id: string, body: { operation_id: string; expected_instruction_revision: number; instruction: string; source?: InterventionSource; attachments?: JobAttachment[] }) => agentRequest<AmendmentReceipt>(`/api/jobs/${encodeURIComponent(id)}/amend`, "POST", body),
  memories: async (agentId: string) => { const data = await agentRequest<JobMemory[] | { memories: JobMemory[] }>(`/api/jobs/memories?${query({ agent_id: agentId })}`); return Array.isArray(data) ? data : data.memories; },
  artifactUrl: (id: string, artifactId: string) => withBasePath(`/api/python-proxy/jobs/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(artifactId)}`),
  artifactProxyUrl: (url: string) => {
    if (url.startsWith("/api/jobs/")) return withBasePath(`/api/python-proxy${url.slice(4)}`);
    return withBasePath(url);
  },
  conversation: (jobId: string, params: { after?: string; include_details?: boolean } = {}) => {
    const qs = query({
      after: params.after,
      include_details: params.include_details ? "true" : undefined,
    });
    return agentRequest<JobConversation>(`/api/jobs/${encodeURIComponent(jobId)}/conversation${qs ? `?${qs}` : ""}`);
  },
  conversationEntry: (jobId: string, entryId: string) =>
    agentRequest<ConversationEntryDetail>(
      `/api/jobs/${encodeURIComponent(jobId)}/conversation/entries/${encodeURIComponent(entryId)}`,
    ),
  attemptTranscript: (
    jobId: string,
    attemptId: string,
    params: { after?: number; limit?: number; detail?: "full" | "summary" } = {},
  ) => {
    const qs = query({
      after: params.after !== undefined ? String(params.after) : undefined,
      limit: params.limit !== undefined ? String(params.limit) : undefined,
      detail: params.detail,
    });
    return agentRequest<JobAttemptTranscript>(
      `/api/jobs/${encodeURIComponent(jobId)}/attempts/${encodeURIComponent(attemptId)}/transcript${qs ? `?${qs}` : ""}`,
    );
  },
};


// Download explicit, owner-only pages as one evidence package. Do not
// auto-send the contents to any model or external destination.
export async function loadJobAudit(jobId:string):Promise<string>{
  const first=await jobsApi.auditDetail(jobId,0);
  const attempts=[...first.attempts];
  let next=first.next_offset;
  while(next!==null){
    const page=await jobsApi.auditDetail(jobId,next);
    if(page.root_job_id!==first.root_job_id || (page.next_offset!==null&&page.next_offset<=next))throw new Error("監査ログのページが不正です");
    attempts.push(...page.attempts);next=page.next_offset;
  }
  return JSON.stringify({...first,attempts,next_offset:null},null,2);
}
