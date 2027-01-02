import type { components, paths } from "../types/api-types.gen";
type TaskAssignmentResponse = paths["/api/tasks/{task_id}/agent-assignees"]["get"]["responses"][200]["content"]["application/json"];
export * from "../../../shared/task-agent-assignees";
import { fetchApiAtServerFingerprint } from "./api-client";
import { normalizeTaskAssignmentProjection } from "../../../shared/task-agent-assignees";
const request = <T,>(server: string, path: string, signal?: AbortSignal, body?: unknown) =>
  fetchApiAtServerFingerprint<T>(server, `/api${path}`, {
    method: body === undefined ? "GET" : "POST", signal,
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
export const registeredTaskAgents = {
  read: async (server: string, taskId: string, signal?: AbortSignal) => normalizeTaskAssignmentProjection(await request<TaskAssignmentResponse>(server, `/tasks/${encodeURIComponent(taskId)}/agent-assignees`, signal), taskId),
  assign: (server: string, taskId: string, agentId: string) => request(server, `/agents/${encodeURIComponent(agentId)}/task-assignments`, undefined, { task_id: taskId, assignment_role: "owner" } satisfies components["schemas"]["TaskAssignmentRequest"]),
  revoke: (server: string, agentId: string, assignmentId: string) => request(server, `/agents/${encodeURIComponent(agentId)}/task-assignments/${encodeURIComponent(assignmentId)}/revoke`, undefined, {}),
};
