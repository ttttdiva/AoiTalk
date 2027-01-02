import type { components, paths } from "./api-types.gen";
type TaskAssignmentResponse = paths["/api/tasks/{task_id}/agent-assignees"]["get"]["responses"][200]["content"]["application/json"];
export * from "../../../shared/task-agent-assignees";

import { withBasePath } from "./base-path";
import { normalizeTaskAssignmentProjection } from "../../../shared/task-agent-assignees";

async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(withBasePath(`/api/python-proxy${path}`), {
    method: body === undefined ? "GET" : "POST",
    credentials: "include", cache: "no-store",
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) throw new Error("登録エージェントの担当を確認できません");
  return response.json();
}
export async function listTaskAgentCandidates() {
  const { agents } = await request<{ agents: { id: string; display_name: string; state: string }[] }>("/agents");
  return agents.filter((row) => row.state !== "retired");
}
export const registeredTaskAgents = {
  read: async (taskId: string) => normalizeTaskAssignmentProjection(await request<TaskAssignmentResponse>(`/tasks/${encodeURIComponent(taskId)}/agent-assignees`), taskId),
  assign: (taskId: string, agentId: string) => request(`/agents/${encodeURIComponent(agentId)}/task-assignments`, { task_id: taskId, assignment_role: "owner" } satisfies components["schemas"]["TaskAssignmentRequest"]),
  revoke: (agentId: string, assignmentId: string) => request(`/agents/${encodeURIComponent(agentId)}/task-assignments/${encodeURIComponent(assignmentId)}/revoke`, {}),
};
