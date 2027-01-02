/** External worker references only. Registered Agents use AgentTaskAssignment.
 * These labels never create identities, permissions or dispatch instructions. */
export type TaskAgentAssignee = {
  source: string;
  id: string;
  display_name: string;
};

export const MAX_TASK_AGENT_ASSIGNEES = 20;

/** Only an explicit single-field patch may change external responsibility. */
export function isTaskAgentMetadataPatch(
  metadata: Record<string, unknown>,
): boolean {
  return (
    Object.keys(metadata).length === 1 &&
    Object.prototype.hasOwnProperty.call(metadata, "agent_assignees")
  );
}

export function mergeTaskAgentMetadataPatch(
  current: Record<string, unknown>,
  metadata: Record<string, unknown>,
): Record<string, unknown> {
  if (isTaskAgentMetadataPatch(metadata)) return { ...current, ...metadata };
  const result = { ...metadata };
  delete result.agent_assignees;
  if (Object.prototype.hasOwnProperty.call(current, "agent_assignees"))
    result.agent_assignees = current.agent_assignees;
  return result;
}
const invalid = () =>
  new Error("エージェント担当の識別元・ID・表示名を確認してください");

export function taskAgentAssigneeKey(value: TaskAgentAssignee): string {
  return JSON.stringify([value.source, value.id]);
}

export function normalizeTaskAgentAssignees(
  value: unknown,
): TaskAgentAssignee[] {
  if (!Array.isArray(value) || value.length > MAX_TASK_AGENT_ASSIGNEES)
    throw invalid();
  const result = new Map<string, TaskAgentAssignee>();
  for (const raw of value) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw invalid();
    const row = raw as Record<string, unknown>;
    if (
      typeof row.source !== "string" ||
      typeof row.id !== "string" ||
      typeof row.display_name !== "string"
    )
      throw invalid();
    const source = row.source.trim();
    const id = row.id.trim();
    const display_name = row.display_name.trim();
    if (
      !/^[a-z][a-z0-9_.-]{0,63}$/u.test(source) ||
      !id ||
      Array.from(id).length > 512 ||
      !display_name ||
      Array.from(display_name).length > 160 ||
      /[\u0000-\u001f\u007f]/u.test(id + display_name)
    )
      throw invalid();
    if (source === "aoitalk") throw invalid();
    const normalized = { source, id, display_name };
    result.set(taskAgentAssigneeKey(normalized), normalized);
  }
  return [...result.values()];
}

/** Malformed legacy metadata never crashes Task rendering or changes the User list. */
export function readTaskAgentAssignees(metadata: unknown): TaskAgentAssignee[] {
  if (!metadata || typeof metadata !== "object" || Array.isArray(metadata))
    return [];
  const value = (metadata as Record<string, unknown>).agent_assignees;
  if (value === undefined) return [];
  try {
    return normalizeTaskAgentAssignees(value);
  } catch {
    return [];
  }
}

export function normalizeTaskAgentMetadata(
  metadata: Record<string, unknown>,
): Record<string, unknown> {
  return Object.prototype.hasOwnProperty.call(metadata, "agent_assignees")
    ? {
        ...metadata,
        agent_assignees: normalizeTaskAgentAssignees(metadata.agent_assignees),
      }
    : metadata;
}

/** Canonical read projection. Never persist these rows in task metadata. */
export type RegisteredTaskAssignment = {
  id: string;
  agent_id: string;
  task_id: string;
  display_name: string;
  assignment_role: "owner" | "executor" | "reviewer" | "observer";
  state: "active" | "revoked" | "expired";
  active_from: string | null;
  active_until: string | null;
};
export type TaskAssignmentProjection = {
  task_id: string;
  can_manage: boolean;
  truncated: boolean;
  assignments: RegisteredTaskAssignment[];
};
/** Validate cached and network projections before rendering or enabling writes. */
export function normalizeTaskAssignmentProjection(value: unknown, taskId: string): TaskAssignmentProjection {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw invalid();
  const data = value as Record<string, unknown>;
  if (data.task_id !== taskId || typeof data.can_manage !== "boolean" || typeof data.truncated !== "boolean" || !Array.isArray(data.assignments) || data.assignments.length > 500) throw invalid();
  const seen = new Set<string>();
  const assignments = data.assignments.map((value): RegisteredTaskAssignment => {
    if (!value || typeof value !== "object" || Array.isArray(value)) throw invalid();
    const row = value as Record<string, unknown>;
    if (row.task_id !== taskId || typeof row.id !== "string" || !row.id || seen.has(row.id) || typeof row.agent_id !== "string" || !row.agent_id || typeof row.display_name !== "string" || !row.display_name.trim() || !["owner", "executor", "reviewer", "observer"].includes(String(row.assignment_role)) || !["active", "revoked", "expired"].includes(String(row.state))) throw invalid();
    for (const key of ["active_from", "active_until"]) {
      const timestamp = row[key];
      if (timestamp !== null && (typeof timestamp !== "string" || !Number.isFinite(Date.parse(timestamp)))) throw invalid();
    }
    seen.add(row.id);
    return { id: row.id, agent_id: row.agent_id, task_id: taskId, display_name: row.display_name, assignment_role: row.assignment_role as RegisteredTaskAssignment["assignment_role"], state: row.state as RegisteredTaskAssignment["state"], active_from: row.active_from as string | null, active_until: row.active_until as string | null };
  });
  return { task_id: taskId, can_manage: data.can_manage, truncated: data.truncated, assignments };
}
export function isEffectiveTaskAssignment(row: RegisteredTaskAssignment, now = Date.now()): boolean {
  const timestamp = (value: string) => Date.parse(/[zZ]|[+-]\d\d:\d\d$/u.test(value) ? value : `${value}Z`);
  return row.state === "active" &&
    (row.active_from == null || timestamp(row.active_from) <= now) &&
    (row.active_until == null || timestamp(row.active_until) > now);
}
export function taskAgentNames(external: TaskAgentAssignee[], registered: RegisteredTaskAssignment[]): string[] {
  return [...new Set([
    ...registered.filter((row) => isEffectiveTaskAssignment(row)).map((row) => row.display_name),
    ...external.map((row) => row.display_name),
  ])];
}
