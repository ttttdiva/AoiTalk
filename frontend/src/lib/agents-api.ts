import { withBasePath } from "@/lib/base-path";
import type { ModelRoute, WorkRole } from "@/lib/model-roles-api";

/** Agent management uses the authenticated FastAPI proxy, never the projection writer. */
export class AgentApiError extends Error {
  /** `reason` is the server's own text, kept only for the fixed 「従量課金が許可されていません」 refusal (see `rejectionReason`). */
  constructor(public readonly status: number, public readonly reason?: string) {
    super(reason ? reason
      : status === 409 ? "他の更新と競合しました。再読み込みして変更を確認してください。"
      : status === 403 ? "管理者権限、所属範囲または実行環境の許可がありません。"
      : status === 401 ? "ログイン状態を確認してください。"
      : status === 422 ? "入力内容または参照先が無効です。必須項目と権限の範囲を確認してください。"
      : status === 404 ? "対象または機能が見つかりません。設定と有効化状態を確認してください。"
      : status === 503 ? "接続先または実行サービスを利用できません。準備状態を確認してください。"
      : "通信に失敗しました。再読み込みして保存状態を確認してください。");
  }
}

export function agentKey(): string { return crypto.randomUUID(); }
const PAID_ROUTE_REFUSAL = /(OpenAI|OpenRouter) は従量課金が許可されていません。エージェント編成でこの提供元の課金を『従量課金も可』にしてください。/u;
/** Error bodies may echo credentials, so only the server's fixed paid-route refusal (a 400/422 detail) is kept. */
async function rejectionReason(response: Response): Promise<string | undefined> {
  if (response.status !== 400 && response.status !== 422) return undefined;
  try {
    const detail = ((await response.json()) as { detail?: unknown } | null)?.detail;
    return typeof detail === "string" ? PAID_ROUTE_REFUSAL.exec(detail)?.[0] : undefined;
  } catch {
    return undefined;
  }
}
export async function agentRequest<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  // Error bodies may contain echoed credentials or validation input; never retain them.
  const response = await fetch(withBasePath(`/api/python-proxy${path.replace(/^\/api(?=\/)/u, "")}`), {
    method, credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  }).catch(() => { throw new AgentApiError(0); });
  if (!response.ok) throw new AgentApiError(response.status, await rejectionReason(response));
  return response.json() as Promise<T>;
}
export async function agentScopeRequest<T>(path: string): Promise<T> {
  const response = await fetch(withBasePath(path), { credentials: "include", cache: "no-store" })
    .catch(() => { throw new AgentApiError(0); });
  if (!response.ok) throw new AgentApiError(response.status);
  return response.json() as Promise<T>;
}
export type AgentRecord = {
  id: string;
  display_name: string;
  slug: string;
  state: "draft" | "active" | "paused" | "retired";
  character_id?: string | null;
  character_name?: string | null;
  thumbnail_artifact_id?: string | null;
  created_at?: string;
  updated_at?: string;
  is_default_chat_agent?: boolean;
  manager_agent_id?: string | null;
  job_title?: string | null;
  organization_profile?: AgentProfile | null;
  permission_controls_enabled?: import("@/lib/api-types.gen").components["schemas"]["AgentIdentityListItem"]["permission_controls_enabled"];
};
/** Per-role model routes of one Agent revision; roles without an entry use the global role table. */
export type AgentModelOverrides = Partial<Record<"chat" | "plan" | "work" | WorkRole, { routes: ModelRoute[]; /** 通常の本数（先頭から）。残りは予備。無ければ 1。 */ primary_count?: number | null; allow_paid_fallback?: boolean; fallback_on?: ("model_unavailable" | "provider_unavailable" | "rate_limited" | "connect_timeout" | "authentication")[] | null }>> & { difficulty_routing?: boolean };
export type AgentDelegatePolicy = { agents: string[] | "any_owned" };
/** `candidates`: the routes actually tried, in order; the first `primary_count` are the usual ones, the rest the backups. */
export type AgentEffectiveRoute = { route: ModelRoute | null; source: "agent" | "global" | "global_free_pool" | "inherit_chat" | string; candidates?: ModelRoute[]; primary_count?: number };
export type AgentToolCatalogEntry = { id: string; label: string; group: string; description?: string; requires_capabilities: string[] };
export type AgentRevision = {
  id: string; agent_id: string; version: number; display_name: string; mission: string;
  responsibility_summary: string; operational_instructions: string; capability_ceiling: string[];
  budget_policy: { max_run_cost_micros?: number; max_daily_cost_micros?: number; currency?: string };
  concurrency_policy: { max_parallel_runs?: number; max_parallel_tasks?: number; queue_class?: string };
  wake_policy?: Record<string, string | number>; created_at?: string;
  /** Null on revisions written before Agents carried their own models and tools. */
  model_overrides?: AgentModelOverrides | null;
  tool_ids?: string[] | null;
  delegate_policy?: AgentDelegatePolicy | null;
  effective_model_routes?: Partial<Record<"chat" | "plan" | "work" | WorkRole, AgentEffectiveRoute>>;
};
export type AgentRevisionInput = Omit<AgentRevision, "id" | "agent_id" | "created_at" | "effective_model_routes" | "mission" | "responsibility_summary" | "operational_instructions">
  & Partial<Pick<AgentRevision, "mission" | "responsibility_summary" | "operational_instructions">>
  & { idempotency_key: string };
export type AgentCatalog = {
  can_manage: boolean; runtime_profile?: string;
  capabilities: { id: string; family: string; access: string; native: boolean }[];
};
export type AgentProfile = { job_title?: string; responsibility_summary?: string; primary_space_id?: string | null; manager_agent_id?: string | null; manager_user_id?: string | null; autonomy_level?: string; employment_state?: string };
export type ScopeOption = { id: string; name?: string; display_name?: string; title?: string; project_id?: string | null; space_id?: string | null; current_revision?: { display_name?: string } };
export type AssignmentKind = "space-assignments" | "project-grants" | "task-assignments" | "persona-operator-assignments";
export type AgentAssignment = { id: string; state: string; space_id?: string; project_id?: string; task_id?: string; persona_id?: string; role?: string; assignment_kind?: string; assignment_role?: string; capability_ceiling?: string[] };
export type ActionDefinition = { action_type: string; display_name: string; category: string; status: string; connection_provider_keys: string[]; required_capabilities: string[]; constraints_schema: Record<string, unknown> | null };
export type ProcurementConstraints = { fixed_item_ref: string; fixed_ship_to_ref: string; min_quantity: number; max_quantity: number; default_quantity: number; currency: string; max_order_total_minor: number; require_quote_before_execute: boolean };
export type CrowdWorksConstraints = { search_urls: string[]; scan_interval_minutes: number; max_pages_per_scan: number; max_opportunities_per_scan: number; max_applications_per_scan: number; min_expected_profit: number; min_profit_per_hour: number; currency: string; llm_provider?: string | null; llm_model?: string | null; llm_effort?: string | null };
export type PolicyRevision = { id: string; version: number; action_type: string; connection_id: string; authorization_mode: "human_approval" | "bounded_auto"; constraints: Partial<ProcurementConstraints & CrowdWorksConstraints> & { route_id?: string; allowed_destination_keys?: string[] }; rate_limit: { window_seconds: number; max_actions: number }; dedupe_window_seconds: number; fallback_behavior: string; active_from?: string | null; active_until?: string | null };
export type AgentPolicy = { id: string; display_name: string; state: string; version: number; current_revision: PolicyRevision | null };
export const assignmentEnvelope: Record<AssignmentKind, string> = { "space-assignments": "space_assignments", "project-grants": "project_grants", "task-assignments": "task_assignments", "persona-operator-assignments": "persona_operator_assignments" };
/** 会話Character（characters テーブル）。Agent.character_id の参照先と同一identity。Media Persona ではない。 */
export type ConversationCharacter = { id: string; name: string; slug?: string; is_enabled: boolean };
export const agentPath = (id: string) => `/api/agents/${encodeURIComponent(id)}`;
export const agentApi = {
  list: () => agentRequest<{ agents: AgentRecord[] }>("/api/agents"),
  catalog: () => agentRequest<AgentCatalog>("/api/agents/catalog"),
  characters: async (): Promise<ConversationCharacter[]> => {
    const body = await agentRequest<{ characters?: { id?: unknown; name?: unknown; slug?: unknown; is_enabled?: unknown }[] }>("/api/characters/manage");
    return (body.characters ?? []).flatMap(c => typeof c.id === "string" && c.id
      ? [{ id: c.id, name: typeof c.name === "string" && c.name ? c.name : c.id, ...(typeof c.slug === "string" ? { slug: c.slug } : {}), is_enabled: c.is_enabled !== false }] : []);
  },
  get: (id: string) => agentRequest<{ agent: AgentRecord }>(agentPath(id)),
  revisions: (id: string, limit?: number) => agentRequest<{ revisions: AgentRevision[] }>(`${agentPath(id)}/revisions${limit === undefined ? "" : `?limit=${limit}`}`),
  editableRevision: (id: string, revisionId: string) => agentRequest<import("@/lib/api-types.gen").components["schemas"]["EditableAgentRevision"]>(`${agentPath(id)}/revisions/${encodeURIComponent(revisionId)}/editable`),
  profile: (id: string) => agentRequest<{ organization_profile: AgentProfile }>(`${agentPath(id)}/organization-profile`),
  create: (body: { display_name: string; slug?: string; character_id?: string; idempotency_key: string }) => agentRequest<{ agent: AgentRecord }>("/api/agents", "POST", body),
  permissionControls: (id: string, body: import("@/lib/api-types.gen").components["schemas"]["AgentPermissionControlsRequest"]) => agentRequest<{ agent: AgentRecord }>(`${agentPath(id)}/permission-controls`, "PATCH", body),
  state: (id: string, state: AgentRecord["state"], expected_state: AgentRecord["state"]) => agentRequest<{ agent: AgentRecord }>(`${agentPath(id)}/state`, "PATCH", { state, expected_state }),
  thumbnail: (id: string, body: import("@/lib/api-types.gen").components["schemas"]["AgentThumbnailPatchRequest"]) => agentRequest<import("@/lib/api-types.gen").components["schemas"]["AgentThumbnailResponse"]>(`${agentPath(id)}/thumbnail`, "PATCH", body),
  revision: (id: string, body: AgentRevisionInput) => agentRequest<{ revision: AgentRevision }>(`${agentPath(id)}/revisions`, "POST", body),
  toolCatalog: () => agentRequest<{ tools: AgentToolCatalogEntry[] }>("/api/agent-tools/catalog"),
  saveProfile: (id: string, body: AgentProfile) => agentRequest<{ organization_profile: AgentProfile }>(`${agentPath(id)}/organization-profile`, "PATCH", body),
};
