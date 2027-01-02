import type { Draft, DraftState } from "./agent-map-state";

/**
 * The unsaved draft of this tab (sessionStorage). It survives moving to another screen without the leave
 * question (command palette, header menus) and coming back. Storage that is unavailable means no keeping.
 */
const KEY = "agent-map-draft";
export type StoredDraft = { saved: Draft; draft: Draft; history: Draft[] };

export function readStoredDraft(): StoredDraft | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    const value = raw ? JSON.parse(raw) as StoredDraft : null;
    return value && value.saved && value.draft ? { ...value, history: Array.isArray(value.history) ? value.history : [] } : null;
  } catch { return null; }
}

export function writeStoredDraft(state: DraftState | null): void {
  try {
    if (state) window.sessionStorage.setItem(KEY, JSON.stringify({ saved: state.saved, draft: state.draft, history: state.history.slice(-20) }));
    else window.sessionStorage.removeItem(KEY);
  } catch { /* Keeping the draft is optional. */ }
}

/** The kept draft applies only while the server still has the values it was based on. */
const savedSettings = (value: Draft) => ({
  local_route: value.local_route, provider_billing: value.provider_billing,
  quota_windows: value.quota_windows, response_timeouts: value.response_timeouts,
  task_dispatch: value.task_dispatch, approval_policy: value.approval_policy,
  specialty_teams: value.specialty_teams && Object.fromEntries(Object.entries(value.specialty_teams).map(([id, team]) => [id, { local_route: team.local_route, paid_fallback: team.paid_fallback }])),
  workspaceWork: value.workspaceWork, chatModel: value.chatModel, modelRoles: value.modelRoles,
});
const canonical = (value: unknown) => JSON.stringify(value, (_key, item: unknown) =>
  item && typeof item === "object" && !Array.isArray(item)
    ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
    : item);
export const sameSaved = (stored: StoredDraft, current: Draft) => canonical(savedSettings(stored.saved)) === canonical(savedSettings(current));

/** Refresh display-only specialty data while retaining each draft's editable settings. */
export function refreshDraftDetection(draft: Draft, current: Draft): Draft {
  const fields = savedSettings(draft);
  if (!draft.specialty_teams) return { ...fields, specialty_teams: undefined };
  return { ...fields, specialty_teams: Object.fromEntries(Object.entries(draft.specialty_teams).map(([id, team]) => {
    const fresh = current.specialty_teams?.[id];
    return [id, fresh ? { ...team, label: fresh.label, members: fresh.members, usable: fresh.usable, agents: fresh.agents } : team];
  })) };
}
