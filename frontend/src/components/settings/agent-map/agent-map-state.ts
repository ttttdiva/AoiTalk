import { GLOBAL_ROUTE_ROLES, type ModelRoles } from "@/lib/model-roles-api";
import type { Team } from "./agent-map-model";

/** The editable values are kept apart from the refreshed detection data. */
export type Draft = Pick<Team, "local_route" | "specialty_teams" | "quota_windows" | "response_timeouts" | "provider_billing" | "task_dispatch" | "approval_policy"> & { chatModel?: { provider: string; model: string; billing?: "paid" }; modelRoles?: ModelRoles["roles"]; workspaceWork?: Record<string, boolean> };
export type DraftState = { saved: Draft; draft: Draft; history: Draft[] };
export type DraftAction = { type: "change"; patch: Partial<Draft> } | { type: "undo" } | { type: "savedSnapshot"; draft: Draft } | { type: "reset"; draft: Draft } | { type: "partialSaved"; patch: Partial<Draft> } | { type: "hydrate"; patch: Partial<Draft> };
const copy = <T,>(value: T): T => structuredClone(value);
const canonical = (value: unknown) => JSON.stringify(value ?? null, (_key, item: unknown) =>
  item && typeof item === "object" && !Array.isArray(item)
    ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)) : item);
const equal = (a: unknown, b: unknown): boolean => canonical(a) === canonical(b);
export function draftFromTeam(team: Team): Draft {
  return copy({ local_route: team.local_route ?? null, specialty_teams: team.specialty_teams, quota_windows: team.quota_windows, response_timeouts: team.response_timeouts, provider_billing: team.provider_billing ?? {}, task_dispatch: team.task_dispatch, approval_policy: team.approval_policy, workspaceWork: Object.fromEntries(Object.entries(team.workspace_work ?? {}).map(([id, value]) => [id, value.enabled])) });
}
export function createDraftState(draft: Draft): DraftState { return { saved: copy(draft), draft: copy(draft), history: [] }; }
export function draftReducer(state: DraftState, action: DraftAction): DraftState {
  switch (action.type) {
    case "change": {
      const draft = { ...state.draft, ...copy(action.patch) };
      return equal(draft, state.draft) ? state : { ...state, draft, history: [...state.history, copy(state.draft)].slice(-50) };
    }
    case "undo": return state.history.length ? { ...state, draft: state.history[state.history.length - 1], history: state.history.slice(0, -1) } : state;
    case "savedSnapshot": return { ...state, saved: copy(action.draft) };
    case "reset": return createDraftState(action.draft);
    case "hydrate": return { ...state, saved: { ...state.saved, ...copy(action.patch) }, draft: { ...state.draft, ...copy(action.patch) } };
    case "partialSaved": return { ...state, saved: { ...state.saved, ...copy(action.patch) } };
  }
}
const labels: Partial<Record<keyof Draft, string>> = { local_route: "ローカル LLM のモデル", specialty_teams: "成人向けチーム", quota_windows: "利用枠のリセット", response_timeouts: "応答の待ち時間", provider_billing: "API の課金（従量課金の許可）", task_dispatch: "Task の自動着手", approval_policy: "作業中の確認", workspaceWork: "担当の PC 作業（作業可能・作業不可）" };
/** Human-readable list of what a save would change (shown in the confirmation). */
export function getChanges(saved: Draft, draft: Draft): string[] {
  const result = (Object.keys(labels) as (keyof Draft)[]).filter(key => !equal(saved[key], draft[key])).map(key => labels[key]!);
  if (!equal(saved.chatModel, draft.chatModel) || !equal(saved.modelRoles?.chat, draft.modelRoles?.chat)) result.push("全体の既定のモデル");
  if (GLOBAL_ROUTE_ROLES.some(role => !equal(saved.modelRoles?.[role], draft.modelRoles?.[role]))) result.push("用途別の予備");
  return result;
}
export function buildSaveValue(draft: Draft, saved: Draft, workDefaults: Team["workspace_work"] = {}): Record<string, unknown> {
  const { specialty_teams, chatModel: _chatModel, modelRoles: _modelRoles, workspaceWork, ...rest } = draft;
  void _chatModel; void _modelRoles;
  // PC 作業: only the executors changed in this draft; going back to the server default is sent as null.
  const work = Object.fromEntries(Object.entries(workspaceWork ?? {}).filter(([id, on]) => saved.workspaceWork?.[id] !== on).map(([id, on]) => [id, workDefaults?.[id]?.default === on ? null : on]));
  const teams = specialty_teams && Object.fromEntries(Object.entries(specialty_teams).map(([id, team]) => [id, { local_route: team.local_route, paid_fallback: team.paid_fallback }]));
  return { ...rest, ...(teams === undefined ? {} : { specialty_teams: teams }), ...(Object.keys(work).length ? { workspace_work: work } : {}) };
}
export function previewKey(draft: Draft, autoRoutes: Team["auto_routes"]): string {
  return JSON.stringify([draft.provider_billing ?? {}, draft.workspaceWork ?? {}, autoRoutes ?? null]);
}
