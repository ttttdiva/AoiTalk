import type { components } from "../types/api-types.gen";
import { fetchApiAtServerFingerprint, isApiHttpError, createApiRequestId } from './api-client';

export type ModelRoute = { kind: 'llm'; provider: string; model: string; effort?: string | null; billing?: 'free' | 'paid' | null } | { kind: 'pool'; pool_id: string };
export type Role = 'chat' | 'plan' | 'work' | 'code' | 'review' | 'research' | 'summarize';
export type Fallback = 'model_unavailable' | 'provider_unavailable' | 'rate_limited' | 'connect_timeout';
export type AgentRoleModelOverride = { routes: ModelRoute[]; primary_count?: number | null; allow_paid_fallback?: boolean | null; fallback_on?: Fallback[] | null };
export type AgentModelOverrides = Partial<Record<Role, AgentRoleModelOverride>> & {
  difficulty_routing?: boolean | null;
  specialty_team?: string | null;
};
export type AgentDelegatePolicy = { agents: string[] | 'any_owned' };
export type AgentEffectiveRoute = { route: ModelRoute | null; source: string; candidates?: ModelRoute[]; primary_count?: number };
export type AgentUserSummary = {
  id: string;
  username?: string | null;
  display_name?: string | null;
};
export type SpecialtyTeamSummary = {
  members?: string[];
  paid_fallback?: boolean;
};
export type ModelPriorityRule = {
  id: string;
  ledger_id: string;
  ledger_label: string;
  executor: string;
  use: string;
  use_label: string;
  direction: 'prefer' | 'avoid';
  rank?: number | null;
  effort?: string | null;
  expires_at?: string | null;
  until_reset: boolean;
  reason?: string;
  created_at: string;
};
export type TemporaryPriorityUse = components["schemas"]["ModelPriorityCreateItem"]["use"];
export type PriorityCreateItem = { ledger_id: string; use: TemporaryPriorityUse; direction: 'prefer' | 'avoid'; expires_at?: string | null; until_reset?: boolean; rank?: number | null; effort?: string | null; reason?: string; replace_rule_id?: string; order_only?: boolean };
export type PriorityProvider = { id: string; label: string; status_label?: string; available?: boolean | null; quota?: { used_ratio?: number | null; resets_at?: string | null; exhausted_until?: string | null; recovery_pending?: boolean } | null };
export type PriorityLedgerEntry = { status_label?: string; id: string; model_id: string; label: string; executor: string; enabled: boolean; route?: ModelRoute; score?: number | null; priority_effort_options?: string[]; credit_allowance_status?: { open: boolean; reason_label?: string } };
export type OrgSettingsResponse = {
  settings?: {
    job_team?: {
      specialty_teams?: Record<string, SpecialtyTeamSummary>;
      auto_routes?: Record<string, { standard?: (ModelRoute & { ledger_id?: string; exclusion?: string })[] }>;
      model_ledger?: PriorityLedgerEntry[];
      model_catalog?: Record<string, { label: string }>;
      disabled_models?: string[];
      providers?: PriorityProvider[];
    };
  };
};
export type AgentOrganizationProfile = {
  job_title?: string | null;
  responsibility_summary?: string | null;
  primary_space_id?: string | null;
  manager_agent_id?: string | null;
  manager_user_id?: string | null;
  autonomy_level?: string | null;
  employment_state?: string | null;
};
export type AgentRecord = {
  id: string;
  display_name: string;
  slug?: string | null;
  state: string;
  created_by: string | null;
  created_by_user_id?: string | null;
  is_default_chat_agent: boolean;
  character_id?: string | null;
  character_name?: string | null;
  manager_agent_id?: string | null;
  job_title?: string | null;
  organization_profile?: AgentOrganizationProfile | null;
};
export type AgentRevision = {
  id: string;
  agent_id: string;
  version: number;
  display_name: string;
  mission: string;
  responsibility_summary: string;
  operational_instructions: string;
  model_overrides: AgentModelOverrides | null;
  capability_ceiling: string[];
  budget_policy: Record<string, unknown>;
  concurrency_policy: Record<string, unknown>;
  wake_policy: Record<string, unknown>;
  tool_ids: string[] | null;
  delegate_policy: AgentDelegatePolicy | null;
  effective_model_routes?: Partial<Record<Role, AgentEffectiveRoute>> | null;
};
export type RevisionInput = {
  version: number;
  display_name: string;
  mission: string;
  responsibility_summary: string;
  operational_instructions: string;
  model_overrides?: AgentModelOverrides | null;
  idempotency_key: string;
};
export type RevisionPatchInput = {
  version: number;
  display_name?: string;
  tool_ids?: string[];
  delegate_policy?: AgentDelegatePolicy;
  idempotency_key: string;
};
export type TeamRole = 'leader' | 'worker' | 'reviewer' | 'verifier';
export type TeamMember = {
  agent_id: string;
  role: TeamRole;
  label?: string | null;
  sort_order: number;
};
export type AgentTeam = {
  id: string;
  key: string | null;
  name: string;
  description: string | null;
  sort_order: number;
  updated_at: string;
  created_at?: string;
  archived_at?: string | null;
  members: TeamMember[];
};
export type TeamPatchInput = {
  expected_updated_at: string;
  name?: string | null;
  description?: string | null;
  sort_order?: number | null;
  members?: TeamMember[] | null;
};
export type ModelCatalog = { providers: { id: string; label: string; selection_kind?: string; models: { id: string; label?: string; selection_kind?: string }[] }[] };
const path = (id: string) => `/api/agents/${encodeURIComponent(id)}`;
const request = <T,>(server: string, url: string, signal?: AbortSignal, body?: unknown, method?: 'GET' | 'POST' | 'PATCH' | 'DELETE') =>
  fetchApiAtServerFingerprint<T>(server, url, {
    method: method ?? (body === undefined ? 'GET' : 'POST'),
    signal,
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
export const agentKey = () => createApiRequestId('agent');
export const agentApi = {
  modelBenchmarkHistory: (server: string, ledgerId: string, runId: string | null, offset=0, signal?: AbortSignal) =>
    request<components["schemas"]["BenchmarkHistory"]>(server,
      "/api/model-benchmarks/"+encodeURIComponent(ledgerId)+"?offset="+offset+"&limit=20"+(runId?"&run_id="+encodeURIComponent(runId):""), signal),
  list: (server: string, signal?: AbortSignal, limit?: number) =>
    request<{ agents: AgentRecord[] }>(server, limit ? `/api/agents?limit=${limit}` : '/api/agents', signal),
  catalog: async (server: string, signal?: AbortSignal) => {
    try {
      return await request<{ can_manage: boolean }>(server, '/api/agents/catalog', signal);
    } catch (error) {
      if (isApiHttpError(error) && error.status === 403) return { can_manage: false };
      throw error;
    }
  },
  revisions: (server: string, id: string, signal?: AbortSignal, limit?: number) =>
    request<{ revisions: AgentRevision[] }>(server, limit ? `${path(id)}/revisions?limit=${limit}` : `${path(id)}/revisions`, signal),
  teams: (server: string, signal?: AbortSignal) =>
    request<{ teams: AgentTeam[] }>(server, '/api/agent-teams', signal),
  patchTeam: (server: string, teamId: string, body: TeamPatchInput, signal?: AbortSignal) =>
    request<AgentTeam>(server, `/api/agent-teams/${encodeURIComponent(teamId)}`, signal, body, 'PATCH'),
  models: (server: string, signal?: AbortSignal) => request<ModelCatalog>(server, '/api/llm/models', signal),
  pools: (server: string, signal?: AbortSignal) => request<{ profile?: { pools?: Record<string, unknown> } }>(server, '/api/free-team/settings', signal),
  users: (server: string, signal?: AbortSignal, limit = 200) =>
    request<{ users?: AgentUserSummary[] }>(server, `/api/users?limit=${limit}`, signal),
  orgSettings: (server: string, signal?: AbortSignal) =>
    request<OrgSettingsResponse>(server, '/api/settings', signal),
  modelPriorities: (server: string, signal?: AbortSignal) =>
    request<{ rules: ModelPriorityRule[] }>(server, '/api/model-priorities', signal),
  createModelPriorities: (server: string, rules: PriorityCreateItem[], signal?: AbortSignal) =>
    request<{ rules: ModelPriorityRule[] }>(server, '/api/model-priorities', signal, { rules }),
  deleteModelPriority: (server: string, ruleId: string, signal?: AbortSignal) =>
    request<{ deleted: boolean; removed_count: number }>(
      server,
      `/api/model-priorities/${encodeURIComponent(ruleId)}`,
      signal,
      undefined,
      'DELETE',
    ),
  create: (server: string, display_name: string, idempotency_key: string, signal?: AbortSignal) =>
    request<{ agent: AgentRecord }>(server, '/api/agents', signal, { display_name, idempotency_key }),
  revision: (server: string, id: string, body: RevisionInput, signal?: AbortSignal) =>
    request<{ revision: AgentRevision }>(server, `${path(id)}/revisions`, signal, body),
  patchRevision: (server: string, id: string, body: RevisionPatchInput, signal?: AbortSignal) =>
    request<{ revision: AgentRevision }>(server, `${path(id)}/revisions`, signal, body),
};
export function agentError(error: unknown): string {
  if (isApiHttpError(error)) return error.status === 403 ? '管理者権限または所属範囲を確認してください。' : error.status === 409 ? '他の更新と競合しました。変更を保持しています。再読み込みして確認してください。' : error.status === 401 ? 'ログイン状態を確認してください。' : error.status === 404 || error.status === 503 ? 'Agent 機能または接続先を利用できません。' : '入力内容と接続先を確認してください。';
  return '通信結果を確認できません。再読み込みして保存状態を確認してください。';
}

/** Uncertain requests stay bound to their actor and server for this process. */
export const agentPending = new Map<string, { key: string; payload: string }>();
