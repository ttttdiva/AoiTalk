import { fetchApi, fetchApiBytes } from "./api-client";
import type { components } from "../types/api-types.gen";

export type JobStep = { id: string; kind: string; status: string; title?: string | null; difficulty?: string | null; summary?: string | null; instruction?: string | null; assignee_agent_id?: string | null; input?: Record<string, unknown>; output?: Record<string, unknown>; human_input?: Record<string, unknown> | null; waiting_reason?: string | null; resource_wait?: { resource_id: string; resource_name: string; position: number; requested_at: string; reason_code: string; reason_text: string; holder_name?: string | null; holder_step_title?: string | null } | null; resource_holds?: { resource_id: string; resource_name: string; acquired_at: string }[]; current_attempt?: { executor?: string; model?: string; status?: string; progress?: Record<string, unknown> | null; started_at?: string | null; ended_at?: string | null } | null };
export type SupersededSideEffect = { attempt_id: string; title?: string | null; step_key?: string | null; side_effects: string; summary?: string | null };
export type InterventionSource = "origin" | "work_session";
export type AmendmentReceipt = { job_id: string; operation_id: string; instruction_revision: number; plan_generation?: number | null; duplicate?: boolean; superseded_attempts?: string[] };
export type JobManagement = "current" | "paused" | "review" | "archived";
export type Job = { management_state?: JobManagement; management_reason?: string | null; id: string; title: string; goal?: string; difficulty?: string | null; status: string; owner_agent_id: string; origin_kind?: string; origin_ref?: string; instruction_revision?: number; plan_generation?: number; work_session_id?: string | null; amendable?: boolean | null; amend_unavailable_reason?: string | null; dossier?: { engine?: string; instruction_revision?: number; superseded_side_effects?: SupersededSideEffect[] }; project_id?: string | null; workspace?: { repo_path?: string | null; base_ref?: string | null; branch?: string | null }; steps: JobStep[]; artifacts?: { id: string; title?: string; kind: string; content?: string }[]; result_summary?: string | null; result?: Record<string, unknown> | null };
export type JobAnswerReceipt = Job & { nonblocking?: boolean; followup_job_id?: string | null };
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
export type JobWorkspace = { repo_path?: string | null; base_ref?: string | null; write?: boolean; keep?: boolean };
const path = (id: string) => `/api/jobs/${encodeURIComponent(id)}`;
export type JobAuditPage = { root_job_id:string; next_offset:number|null; attempts:unknown[]; [key:string]:unknown };
export const jobsApi = {
  auditDetail: (jobId:string, offset=0) => fetchApi<JobAuditPage>(`/api/jobs/${encodeURIComponent(jobId)}/audit-detail?offset=${offset}&limit=5`),

  list: (originRef?: string, offset?: number, projectId?: string | null, limit?: number, management?: JobManagement | "all") => {
    const query = new URLSearchParams();
    if (originRef) query.set("origin_ref", originRef);
    if (projectId) query.set("project_id", projectId);
    if (management) query.set("management", management);
    if (offset !== undefined || limit !== undefined) query.set("limit", String(limit ?? 50));
    if (offset !== undefined) query.set("offset", String(offset));
    return fetchApi<Job[]>(`/api/jobs${query.toString() ? `?${query}` : ""}`);
  },
  artifact: (id: string, artifactId: string) => fetchApiBytes(`${path(id)}/artifacts/${encodeURIComponent(artifactId)}`),
  get: (id: string) => fetchApi<Job>(path(id)),
  setManagement: (id: string, state: JobManagement) => fetchApi<{ management_state: JobManagement; management_reason?: string | null }>(`${path(id)}/management`, { method: "POST", body: JSON.stringify({ state }) }),
  create: (data: { owner_agent_id: string; title: string; goal: string; project_id?: string | null; workspace?: JobWorkspace }) => fetchApi<Job>("/api/jobs", { method: "POST", body: JSON.stringify(data) }),
  answer: (id: string, step_id: string, answer_text: string, choice?: string, options: { operation_id?: string; source?: InterventionSource } = {}) => fetchApi<JobAnswerReceipt>(`${path(id)}/answer`, { method: "POST", body: JSON.stringify({ step_id, answer_text, choice, ...options }) }),
  approve: (id: string, step_id: string, approved: boolean) => fetchApi<Job>(`${path(id)}/approve`, { method: "POST", body: JSON.stringify({ step_id, approved }) }),
  cancel: (id: string) => fetchApi<Job>(`${path(id)}/cancel`, { method: "POST" }),
  retry: (id: string) => fetchApi<Job>(`${path(id)}/retry`, { method: "POST" }),
  taskExecution: (ids: string[]) => fetchApi<TaskExecutionResponse>("/api/jobs/task-execution", { method: "POST", body: JSON.stringify({ task_ids: ids }) }),
  projectExecution: (projectId: string) => fetchApi<ProjectExecution>(`/api/jobs/project-execution/${encodeURIComponent(projectId)}`),
  taskRecords: (taskId: string) => fetchApi<TaskRecords>(`/api/jobs/task-records/${encodeURIComponent(taskId)}`),
  amend: (id: string, body: { operation_id: string; expected_instruction_revision: number; instruction: string; source?: InterventionSource }) => fetchApi<AmendmentReceipt>(`${path(id)}/amend`, { method: "POST", body: JSON.stringify(body) }),
  conversation: (jobId: string, params: { after?: string; include_details?: boolean } = {}) => {
    const query = new URLSearchParams();
    if (params.after) query.set("after", params.after);
    if (params.include_details) query.set("include_details", "true");
    return fetchApi<JobConversation>(`${path(jobId)}/conversation${query.toString() ? `?${query}` : ""}`);
  },
  conversationEntry: (jobId: string, entryId: string) =>
    fetchApi<ConversationEntryDetail>(`${path(jobId)}/conversation/entries/${encodeURIComponent(entryId)}`),
  /**
   * Mobile 契約により、途中経過は必ず `detail=summary`（発言・ツール名・成否・所要時間のみ）で取得する。
   */
  attemptTranscript: (jobId: string, attemptId: string, params: { after?: number; limit?: number } = {}) => {
    const query = new URLSearchParams();
    query.set("detail", "summary");
    if (params.after !== undefined) query.set("after", String(params.after));
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    return fetchApi<JobAttemptTranscript>(`${path(jobId)}/attempts/${encodeURIComponent(attemptId)}/transcript?${query}`);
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
