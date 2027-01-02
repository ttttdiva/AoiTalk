"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { mutate } from "swr";
import { modelRolesApi, ModelRolesConflictError, GLOBAL_ROUTE_ROLES, sameRoute, type ModelRoles, type ModelRoute } from "@/lib/model-roles-api";
import { hasRouteBilling } from "@/lib/model-role-billing";
import { PROVIDER_BILLING_SWR_KEY } from "@/hooks/use-provider-billing";
import { useOpenAiFreeModels } from "@/hooks/use-openai-free-models";
import { getLlmModelCatalog } from "@/lib/chat-api";
import { useConfirm } from "@/hooks/use-confirm";
import { useRouteOptions } from "@/components/operations/agents/route-options";
import { pyFetch } from "../llm-model-section-types";
import { engineRequestFor } from "../llm-engine-request";
import { describeSettingsSaveError, useSettingsBackendConnection } from "../settings-connection";
import { requestFreeTeamDialog } from "../free-team-dialog-request";
import { AgentMapCanvas, selectionNodeId, type AgentMapSelection, type MapEntries, type MapFallbacks, type MapSpecialty } from "./agent-map-canvas";
import { AgentMapInspector } from "./agent-map-inspector";
import { AgentMapList } from "./agent-map-list";
import { AgentMapRoster, type RosterItem } from "./agent-map-roster";
import { AgentMapToolbar, type AgentMapViewMode } from "./agent-map-toolbar";
import { AgentMapLedger } from "./agent-map-ledger";
import { StatePill } from "./agent-map-status";
import { AgentMapLinksContext, settingsHref, type AgentCompositionSelection, type SettingsLink } from "./agent-map-links";
import { useLeaveGuard } from "./agent-map-leave-guard";
import { readStoredDraft, refreshDraftDetection, sameSaved, writeStoredDraft } from "./agent-map-draft-store";
import { AgentMapSummary } from "./agent-map-summary";
import { ExecutorInspector, type ExecutorRoute } from "./inspector-executor";
import { RouteInspector, type RouteLedgerRow } from "./inspector-route";
import { LaneInspector } from "./inspector-lane";
import { InspectorChat, InspectorTask, approvalLabels } from "./inspector-entry";
import { InspectorSpecialty, SPECIALTY_PAID_NOTE, specialtyMemberState, specialtyUsable } from "./inspector-specialty";
import { InspectorFallback, fallbackRolesSummary, useIndividualRoutes } from "./inspector-fallback";
import { ROLE_IDS, TIER_IDS, aliases, billingKind, routeBlocked, cellWarning, executorGroup, executorKind, executorLabel, withExecutorNames, getExecutorBadges, getExecutorState, isIdle, specialtyMembers, needsAttention, providerId, WORKSPACE_ROLES, roles, routeModelText, tiers, useLabels, type Catalog, type ModelPriorityRule, type PriorityCreateItem, type PreviewRoute, type Provider, type Role, type RouteUses, type Routes, type Team, type Tier, type Use } from "./agent-map-model";
import { buildSaveValue, createDraftState, draftFromTeam, draftReducer, getChanges, previewKey, type Draft, type DraftState } from "./agent-map-state";
import type { MapLane } from "./agent-map-layout";
import "./agent-map.css";

type Toast = { message: string; undoable: boolean; id: number };
const SAVED_MESSAGE = "保存しました。次に始まる工程から適用されます。";
const readPreference = (key: string): string | null => { try { return window.localStorage.getItem(`agent-map-${key}`); } catch { return null; } };
const narrowQuery = "(max-width: 700px)";
/** Calm retry pace for a failed read (the settings list uses 1-5s while the server starts). */
const RELOAD_DELAYS_MS = [2_000, 3_000, 5_000, 10_000] as const;
const PAID_REMOVED = /^(OpenAI|OpenRouter) の従量課金の指定を \d+ 件外しました。$/u;
const revokedPaidProviders = (saved: Record<string, "free" | "paid"> | undefined, draft: Record<string, "free" | "paid"> | undefined) =>
  ["openai", "openrouter"].filter(id => saved?.[id] === "paid" && draft?.[id] !== "paid");
/** Drops `billing: "paid"` of the given providers from a draft (工程・Chat・予備), as the server does on save. */
function stripPaidMarks(draft: Draft, providers: string[]): Draft {
  const walk = (value: unknown) => {
    if (Array.isArray(value)) { value.forEach(walk); return; }
    if (!value || typeof value !== "object") return;
    const item = value as Record<string, unknown>;
    if (item.billing === "paid" && providers.includes(String(item.provider))) delete item.billing;
    Object.values(item).forEach(walk);
  };
  walk(draft.modelRoles); walk(draft.chatModel);
  return draft;
}
const isNarrow = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(narrowQuery).matches;

/** The panel a link opens (`?select=…`, or 「経路と実行手段で変える →」 of Agent とつながり). */
const selectionOf = (select: AgentCompositionSelection | null | undefined): AgentMapSelection | null => select === "chat" ? { type: "entry", id: "chat" } : select === "fallback" ? { type: "fallback", id: "roles" } : select === "specialty" ? { type: "specialty" } : select?.startsWith("executor:") ? { type: "executor", id: select.slice(9) } : null;

/** The composition page: the whole map, its toolbar and the panels, filling the area below the app bar. */
export function AgentMapEditor({ initialSelection, focusSelection = null, identity, active = true, onDirtyChange }: { initialSelection?: AgentCompositionSelection | null; /** Selects that panel after the page opened (a new `key` asks again). */ focusSelection?: { select: AgentCompositionSelection; key: number } | null; /** The page's own title and view switch (Agent Map). */ identity?: ReactNode; /** False while the other view of Agent Map is shown. */ active?: boolean; /** Tells the page (the view tabs) whether this view has unsaved changes. */ onDirtyChange?: (dirty: boolean) => void }) {
  const router = useRouter();
  const askConfirm = useConfirm();
  // The routes' 「無料枠」 checks read the OpenAI free model list: redraw once it arrives.
  useOpenAiFreeModels();
  const [team, setTeam] = useState<Team | null>(null);
  const [state, setState] = useState<DraftState | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [rolesVersion, setRolesVersion] = useState(0);
  const [settled, setSettled] = useState({ catalog: false, roles: false });
  const [preview, setPreview] = useState<Routes>({});
  const [routeUses, setRouteUses] = useState<RouteUses>({});
  const [warnings, setWarnings] = useState<string[]>([]);
  /** What the last save changed by itself (e.g. 「OpenAI の従量課金の指定を 2 件外しました。」). */
  const [saveNotes, setSaveNotes] = useState<string[]>([]);
  const [pending, setPending] = useState(true);
  const { poolIds } = useRouteOptions();
  const [compare, setCompare] = useState(() => typeof window !== "undefined" && readPreference("tier") === "compare");
  const [tier, setTier] = useState<Tier>(() => { const value = typeof window !== "undefined" ? readPreference("tier") : null; return value === "light" || value === "hard" ? value : "standard"; });
  const [narrow, setNarrow] = useState(isNarrow);
  const [view, setView] = useState<AgentMapViewMode>(() => { const saved = typeof window !== "undefined" ? readPreference("view") : null; return saved === "map" || saved === "list" || saved === "ledger" ? saved : "map"; });
  /** The ledger row to bring into view (「台帳でこの行を見る」). */
  const [ledgerFocus, setLedgerFocus] = useState<string | null>(null);
  const [narrowMap, setNarrowMap] = useState(false);
  // 言語モデルの「エージェント編成で変更 →」から、全体の既定のモデル・用途別の予備を選んだ状態で開く。
  const [selection, setSelection] = useState<AgentMapSelection | null>(() => selectionOf(initialSelection));
  const focusedKey = useRef(0);
  useEffect(() => { if (!focusSelection || focusedKey.current === focusSelection.key) return; focusedKey.current = focusSelection.key; const next = selectionOf(focusSelection.select); void Promise.resolve().then(() => setSelection(next)); }, [focusSelection]);
  const [checking, setChecking] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [saveRequested, setSaveRequested] = useState(false);
  const [busy, setBusy] = useState(false);
  const [clearingPriorityId, setClearingPriorityId] = useState<string | null>(null);
  const [creatingPriority, setCreatingPriority] = useState(false);
  const [error, setError] = useState("");
  const [savedMessage, setSavedMessage] = useState("");
  const [toast, setToast] = useState<Toast | null>(null);
  const focusOrigin = useRef<HTMLElement | null>(null);
  const toastSeq = useRef(0);
  const body = useRef<HTMLDivElement>(null);
  const individual = useIndividualRoutes(active);
  const sentPreview = useRef<string | null>(null);
  const restoreChecked = useRef(false);
  const [restoreNote, setRestoreNote] = useState("");
  const previewInFlight = useRef(false);
  const loaded = useRef({ team: false, roles: false });
  const [reloadTick, setReloadTick] = useState(0);
  const connection = useSettingsBackendConnection();
  const previousConnection = useRef(connection);
  const clearError = (message: string) => setError(current => current === message ? "" : current);

  useEffect(() => { if (typeof window.matchMedia !== "function") return; const media = window.matchMedia(narrowQuery); const update = () => setNarrow(media.matches); media.addEventListener?.("change", update); return () => media.removeEventListener?.("change", update); }, []);
  useEffect(() => { try { window.localStorage.setItem("agent-map-tier", compare ? "compare" : tier); window.localStorage.setItem("agent-map-view", view); } catch { /* Preferences are optional. */ } }, [tier, compare, view]);
  useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(null), 4200); return () => window.clearTimeout(timer); }, [toast]);

  const loadDetection = useCallback(async () => {
    const data = await pyFetch<{ settings: { job_team: Team } }>("/settings");
    const fresh = data.settings.job_team;
    // Detection and quota are replaced; the draft is never touched.
    setTeam(current => current ? { ...current, providers: fresh.providers, auto_routes: fresh.auto_routes, auto_route_uses: fresh.auto_route_uses, model_ledger: fresh.model_ledger, model_priorities: fresh.model_priorities, detection_refreshing: fresh.detection_refreshing, specialty_teams: Object.fromEntries(Object.entries(current.specialty_teams ?? {}).map(([id, value]) => [id, { ...value, members: fresh.specialty_teams?.[id]?.members ?? value.members, usable: fresh.specialty_teams?.[id]?.usable ?? value.usable, agents: fresh.specialty_teams?.[id]?.agents ?? value.agents }])) } : fresh);
    return fresh;
  }, []);
  useEffect(() => {
    let active = true; let timer: number | undefined; let catalogTimer: number | undefined; let attempts = 0;
    const poll = () => { timer = window.setTimeout(() => { void loadDetection().then(data => { if (active && data.detection_refreshing) poll(); }).catch(() => { if (active) poll(); }); }, 1000); };
    const initial = pyFetch<{ settings: { job_team: Team } }>("/settings").then(data => { if (!active) return false; if (!loaded.current.team) { loaded.current.team = true; const value = data.settings.job_team; setTeam(value); setState(createDraftState(draftFromTeam(value))); setPreview(value.auto_routes ?? {}); setRouteUses(value.auto_route_uses ?? {}); if (value.detection_refreshing) poll(); } clearError("編成を読み込めませんでした。"); return true; }).catch(() => { if (active) setError(current => current || "編成を読み込めませんでした。"); return false; });
    const mainBilling = pyFetch<{ llm_billing?: string | null }>("/llm/engine?include_available=false").then(data => data?.llm_billing === "paid" ? "paid" as const : undefined, () => undefined);
    const ready = Promise.all([initial, mainBilling]);
    const loadCatalog = () => { void getLlmModelCatalog().then(data => { if (!active) return; setCatalog(data); clearError("モデル一覧を読み込めませんでした。"); if (data.current?.provider && data.current?.model) void ready.then(([, billing]) => { const provider = data.current!.provider; if (active) setState(current => current && !current.draft.chatModel ? draftReducer(current, { type: "hydrate", patch: { chatModel: { provider, model: data.current!.model, ...(billing && hasRouteBilling(provider) ? { billing } : {}) } } }) : current); }); void ready.then(() => { if (active) setSettled(current => current.catalog ? current : { ...current, catalog: true }); }); if ((data as Catalog).local_inventory_pending && attempts++ < 30) catalogTimer = window.setTimeout(loadCatalog, 1000); }).catch(() => { if (active) setError(current => current || "モデル一覧を読み込めませんでした。"); }); };
    loadCatalog();
    void modelRolesApi.get().then(value => { if (active) { void initial.then(ok => { if (!active || !ok || loaded.current.roles) return; loaded.current.roles = true; setRolesVersion(value.version); setState(current => current ? draftReducer(current, { type: "hydrate", patch: { modelRoles: value.roles } }) : current); setSettled(current => ({ ...current, roles: true })); clearError("用途別の予備を読み込めませんでした。"); }); } }).catch(() => { if (active) setError(current => current || "用途別の予備を読み込めませんでした。"); });
    return () => { active = false; window.clearTimeout(timer); window.clearTimeout(catalogTimer); };
  }, [loadDetection, reloadTick]);
  // A failed read comes back by itself: retried at a calm pace, and at once when the server answers again
  // (the same connection probe the settings list uses), so nothing stays on 「読み込めませんでした」 until a reload.
  const readFailed = error === "編成を読み込めませんでした。" || error === "モデル一覧を読み込めませんでした。" || error === "用途別の予備を読み込めませんでした。";
  const retryCount = useRef(0);
  useEffect(() => { if (!readFailed) { retryCount.current = 0; return; } const delay = RELOAD_DELAYS_MS[Math.min(retryCount.current, RELOAD_DELAYS_MS.length - 1)]; retryCount.current += 1; const timer = window.setTimeout(() => setReloadTick(value => value + 1), delay); return () => window.clearTimeout(timer); }, [readFailed, reloadTick]);
  // The Agents list behind 「担当ごとの経路」 is retried the same way.
  const individualRefresh = useRef(individual.refresh);
  useEffect(() => { individualRefresh.current = individual.refresh; });
  const individualFailed = !!individual.error;
  const individualRetries = useRef(0);
  const [individualTick, setIndividualTick] = useState(0);
  useEffect(() => { if (!active || !individualFailed) { individualRetries.current = 0; return; } const delay = RELOAD_DELAYS_MS[Math.min(individualRetries.current, RELOAD_DELAYS_MS.length - 1)]; individualRetries.current += 1; const timer = window.setTimeout(() => { individualRefresh.current(); setIndividualTick(value => value + 1); }, delay); return () => window.clearTimeout(timer); }, [active, individualFailed, individualTick]);
  useEffect(() => { const before = previousConnection.current; previousConnection.current = connection; if (connection === "connected" && before !== "connected" && readFailed) setReloadTick(value => value + 1); }, [connection, readFailed]);
  const draft = state?.draft;
  const saved = state?.saved;
  const key = draft && team ? previewKey(draft, team.auto_routes) : null;
  useEffect(() => {
    if (!draft || !saved || !team || key == null || sentPreview.current === key) return;
    let active = true;
    const timer = window.setTimeout(() => {
      sentPreview.current = key; previewInFlight.current = true;
      void pyFetch<{ routes: Routes; route_uses?: RouteUses; warnings?: string[] }>("/settings", { method: "PATCH", body: JSON.stringify({ key: "agent_jobs.preview", value: buildSaveValue(draft, saved, team.workspace_work) }) }).then(result => {
        if (!active) return;
        setPreview(result.routes ?? {});
        if (result.route_uses) setRouteUses(result.route_uses);
        setWarnings(result.warnings ?? []);
      }).catch(() => { if (sentPreview.current === key) sentPreview.current = null; if (active) setError("編成の見込みを計算できませんでした。"); })
        .finally(() => { if (active) { previewInFlight.current = false; setPending(false); } });
    }, 200);
    // A request cut short by a newer key is forgotten, so returning to its key asks again.
    return () => { active = false; if (previewInFlight.current) sentPreview.current = null; previewInFlight.current = false; window.clearTimeout(timer); };
    // The draft, saved values and team are read when the key changes; only the key decides a new request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  // Edits that do not change the automatic cells are ready at once.
  useEffect(() => { if (key != null && key === sentPreview.current && !previewInFlight.current) setPending(false); }, [draft, key]);
  // ⤢ hides the app bar and the icon rail (CSS on <html>), so the same page fills the window and every
  // popover, select and dialog keeps its usual layer above it.
  useEffect(() => {
    if (!expanded) return;
    document.documentElement.classList.add("agent-map-fullscreen");
    return () => document.documentElement.classList.remove("agent-map-fullscreen");
  }, [expanded]);
  useEffect(() => { if (!expanded) return; const key = (event: KeyboardEvent) => { if (event.key === "Escape" && !event.defaultPrevented) setExpanded(false); }; window.addEventListener("keydown", key); return () => window.removeEventListener("keydown", key); }, [expanded]);
  const dirty = !!state && getChanges(state.saved, state.draft).length > 0;
  const canUndo = !!state?.history.length;
  const discardDraft = useCallback(() => writeStoredDraft(null), []);
  const confirmLeave = useLeaveGuard(dirty, discardDraft);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  // The draft of this tab comes back after leaving without the question (once everything is loaded).
  // It lives outside React (sessionStorage): read here, applied right after this render.
  useEffect(() => {
    if (restoreChecked.current || !state || !settled.catalog || !settled.roles) return;
    restoreChecked.current = true;
    const stored = readStoredDraft();
    if (!stored) return;
    const loaded = state.saved;
    void Promise.resolve().then(() => {
      if (!sameSaved(stored, loaded)) {
        writeStoredDraft(null);
        setRestoreNote("前回の保存していない変更は、そのあと設定が変わったため戻していません。必要なら入れ直してください。");
        return;
      }
      setPending(true);
      setState(current => current && sameSaved({ ...stored, saved: loaded }, current.saved) ? { saved: current.saved, draft: refreshDraftDetection(stored.draft, current.saved), history: stored.history.map(item => refreshDraftDetection(item, current.saved)) } : current);
      toastSeq.current += 1;
      setToast({ message: "保存していなかった変更を戻しました", undoable: false, id: toastSeq.current });
    });
  }, [state, settled]);
  useEffect(() => { if (restoreChecked.current && state) writeStoredDraft(dirty ? state : null); }, [state, dirty]);
  const openSettings = useCallback((target: SettingsLink) => {
    void confirmLeave().then(ok => {
      if (!ok) return;
      if (target === "free-team") requestFreeTeamDialog();
      router.push(settingsHref(target));
    });
  }, [confirmLeave, router]);
  useEffect(() => {
    if (!canUndo || !active) return;
    const key = (event: KeyboardEvent) => { const target = event.target as HTMLElement; if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !event.shiftKey && !["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) && !target.isContentEditable) { event.preventDefault(); setPending(true); setState(current => current ? draftReducer(current, { type: "undo" }) : current); setSavedMessage(""); } };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [canUndo, active]);

  const activeTeam = useMemo(() => team && state ? { ...team, ...state.draft } : null, [team, state]);
  if (!activeTeam || !state || !team) return <div className={`agent-map am am-page${active ? "" : " ag-hidden"}`}>
    <header className="am-bar"><PageIdentity identity={identity} /></header>
    <div className="am-loading">{error ? <p role="alert" className="err">{error}</p> : <p role="status">読み込み中…</p>}</div>
  </div>;

  const providers = activeTeam.providers;
  const billing = activeTeam.provider_billing ?? {};
  const checkingAll = checking || !!team.detection_refreshing;
  const ledger = team.model_ledger ?? [];
  const ledgerRow = (id: string | undefined): RouteLedgerRow | undefined => { const entry = id ? ledger.find(item => item.id === id) : undefined; return entry ? { id: entry.id, label: entry.label, values: entry } : undefined; };
  const cellRoutes = (role: Role, t: Tier): PreviewRoute[] => preview[role]?.[t] ?? [];
  const routes: Routes = Object.fromEntries(ROLE_IDS.map(role => [role, Object.fromEntries(TIER_IDS.map(t => [t, cellRoutes(role, t)]))]));
  const usesOf = (role: Role, t: Tier): Use[] => routeUses[role]?.[t] ?? [];
  const usesText = (list: Use[]) => list.length ? list.map(use => useLabels[use]).join("・") : "用途なし";
  const chat = state.draft.chatModel ?? catalog?.current ?? null;
  const spec = activeTeam.specialty_teams?.nsfw;
  const specMembers = spec ? specialtyMembers(spec).map(([id]) => id) : undefined;
  const badgeContext = { routes, specialtyMembers: specMembers, chatProvider: chat?.provider, billing };
  const stateOf = (p: Provider) => getExecutorState(p, checkingAll);
  const providerOf = (id: string) => providers.find(p => p.id === id);
  // PC 作業: 作業不可 executors are skipped on the stages that touch files (作業：コード), whatever the route.
  const workMap = state.draft.workspaceWork ?? {};
  const noWork = (id: string) => workMap[id] === false;
  const items: RosterItem[] = providers.map(p => {
    const status = stateOf(p); const badges = getExecutorBadges(p, badgeContext); const ratio = p.quota?.used_ratio;
    return { id: p.id, label: executorLabel(p), kind: executorKind(p), reason: p.detail, group: executorGroup(p), state: status, badges, attention: needsAttention(getExecutorState(p), badges), idle: isIdle(badges), noWork: noWork(p.id), quota: { percent: ratio == null ? null : ratio * 100, label: ratio == null ? "残量は未取得" : `残 ${Math.max(0, 100 - Math.round(ratio * 100))}%（${p.quota?.source === "measured" ? "実測" : "見積り"}）`, estimated: p.quota?.source === "estimated" } };
  });
  const individualCount = individual.rows?.length ?? null;
  const shownTiers: Tier[] = compare ? TIER_IDS : [tier];
  const lanes: MapLane[] = ROLE_IDS.map(role => ({ role, label: roles[role], uses: usesText([...new Set(shownTiers.flatMap(t => usesOf(role, t)))]), cells: shownTiers.map(t => {
    const list = cellRoutes(role, t);
    return {
      tier: t, uses: usesText(usesOf(role, t)), warning: cellWarning(list, role, providers, billing, workMap),
      emptyText: "候補なし",
      routes: list.map(route => {
        const id = providerId(route); const p = providerOf(id);
        return { provider: route.kind === "llm" ? route.provider : "pool", executor: id, label: p ? executorLabel(p) : id, model: routeModelText(route, catalog), state: p ? stateOf(p) : { key: "unknown" as const, tone: "neutral" as const, word: "未確認" }, noWork: WORKSPACE_ROLES.includes(role) && noWork(id), blocked: routeBlocked(route, p, billing), paid: route.kind === "llm" && route.billing === "paid", reserve: route.route_stage === "reserve" };
      }),
    };
  }) }));
  const warningCounts = Object.fromEntries(TIER_IDS.map(t => [t, ROLE_IDS.filter(role => cellWarning(cellRoutes(role, t), role, providers, billing, workMap)).length])) as Record<Tier, number>;
  const changes = getChanges(state.saved, state.draft);
  const attention = items.filter(item => item.attention);
  const readyCount = items.filter(item => getExecutorState(providerOf(item.id)!).key === "ready").length;
  const chatProviderId = chat ? aliases[chat.provider] ?? chat.provider : null;
  const chatModelLabel = chat ? catalog?.providers.find(p => p.id === chat.provider)?.models.find(m => m.id === chat.model)?.label ?? chat.model : "会話モデル";
  const chatProviderLabel = chat ? catalog?.providers.find(p => p.id === chat.provider)?.label ?? chat.provider : "";
  const chatFallbacks = state.draft.modelRoles?.chat?.fallbacks?.length ?? 0;
  const chatState = chatProviderId && providerOf(chatProviderId) ? stateOf(providerOf(chatProviderId)!) : { key: "ready" as const, tone: "ready" as const, word: "使える" };
  const entries: MapEntries = {
    chat: { model: chatModelLabel, sub: chat ? `${chatProviderLabel} · ${billingKind(chat.provider, chat.model, state.draft.chatModel?.billing)} · 予備 ${chatFallbacks || "なし"}` : "", state: chatState },
    task: { enabled: activeTeam.task_dispatch?.enabled ?? true, detail: `同時 ${activeTeam.task_dispatch?.max_concurrent ?? 3} · やり直し ${activeTeam.task_dispatch?.max_auto_retries ?? 2} 回`, approval: approvalLabels[activeTeam.approval_policy ?? "assisted_only"] },
  };
  const localModel = spec?.local_route?.model ?? activeTeam.local_route?.model;
  const specialtyInfo: MapSpecialty = {
    members: (spec ? specialtyMembers(spec) : []).map(([id, name]) => {
      const st = spec ? specialtyMemberState(activeTeam, spec, id) : { key: "unknown" as const, tone: "neutral" as const, word: "未確認" };
      const note = id === "local_llm" ? ` · モデル ${localModel ? routeModelText({ kind: "llm", provider: spec?.local_route?.provider ?? "", model: localModel }, catalog) : "自動"}` : "";
      const sub = id === "deepinfra" ? SPECIALTY_PAID_NOTE : `${st.word}${note}`;
      return { id, label: id === "local_llm" ? "ローカル LLM" : id === "deepinfra" ? "DeepInfra" : name, inTeam: true, state: st, sub, title: id === "local_llm" ? spec?.local_detail : id === "deepinfra" ? `${name} · ${SPECIALTY_PAID_NOTE}` : undefined };
    }),
    paidFallback: !!spec?.paid_fallback,
    usable: spec ? specialtyUsable(activeTeam, spec) : false,
    agents: spec?.agents.length ? spec.agents.map(agent => agent.name).join(" → ") : "未登録",
  };
  const fallbacks: MapFallbacks = { agents: individualCount != null ? `${individualCount} 担当が個別の経路を持っています` : "担当が個別に持つ経路", roles: fallbackRolesSummary(state.draft.modelRoles) };

  const notify = (message: string, undoable = true) => { toastSeq.current += 1; setToast({ message, undoable, id: toastSeq.current }); };
  const change = (patch: Partial<Team>, message?: string) => { if (draftReducer(state, { type: "change", patch: patch as Partial<Draft> }) === state) return; setPending(true); setState(current => current ? draftReducer(current, { type: "change", patch }) : current); setSavedMessage(""); setError(""); if (message) notify(message); };
  const changeDraft = (patch: Partial<Draft>, message?: string) => { if (draftReducer(state, { type: "change", patch }) === state) return; setPending(true); setState(current => current ? draftReducer(current, { type: "change", patch }) : current); setSavedMessage(""); setError(""); if (message) notify(message); };
  const changeRoles = (value: ModelRoles["roles"]) => { setState(current => current ? draftReducer(current, { type: "change", patch: { modelRoles: value } }) : current); setSavedMessage(""); };
  const undo = () => { setPending(true); setState(current => current ? draftReducer(current, { type: "undo" }) : current); setSavedMessage(""); setToast(null); };
  /** Throws away every unsaved change at once (the history is dropped too); 元に戻す undoes one step. */
  const discardAll = async () => {
    const ok = await askConfirm({ title: "未保存の変更をすべて破棄しますか", description: `${changes.length} 件の未保存の変更を捨てて、保存済みの編成に戻します。`, confirmLabel: "変更を破棄", cancelLabel: "やめる", destructive: true });
    if (!ok) return;
    setPending(true); setState(current => current ? createDraftState(current.saved) : current); setSavedMessage(""); setError(""); setToast(null); setConfirm(false); setSaveRequested(false);
  };
  const cellName = (role: Role, t: Tier) => `${roles[role]}・${tiers[t]}`;
  const select = (value: AgentMapSelection | null) => {
    if (value && !selection && document.activeElement instanceof HTMLElement) focusOrigin.current = document.activeElement;
    setSelection(value);
    if (!value) {
      const card = selectionNodeId(selection), origin = focusOrigin.current;
      focusOrigin.current = null;
      window.setTimeout(() => (origin?.isConnected ? origin : card ? document.querySelector<HTMLElement>(`.react-flow__node[data-id="${card}"]`) : null)?.focus({ preventScroll: true }), 0);
    }
  };
  const close = () => select(null);
  const refresh = async () => { individual.refresh(); setChecking(true); setError(""); try { await pyFetch("/settings?refresh_agent_detection=1"); for (let i = 0; i < 10; i++) { await new Promise(resolve => window.setTimeout(resolve, 1000)); const result = await loadDetection(); if (!result.detection_refreshing) break; } } catch { setError("実行手段の状態を確かめられませんでした。"); } finally { setChecking(false); } };
  /** 「台帳でこの行を見る」: the ledger view, with that row brought into view. The panel closes. */
  const openLedger = (id?: string) => { setSelection(null); setView("ledger"); setNarrowMap(false); setLedgerFocus(id ?? null); };
  const createPriority = async (rules: PriorityCreateItem[]) => {
    setCreatingPriority(true); setError("");
    try {
      const result = await pyFetch<{ rules: ModelPriorityRule[] }>("/model-priorities", { method: "POST", body: JSON.stringify({ rules }) });
      const keys = new Set(result.rules.map(item => `${item.ledger_id}:${item.use}`));
      setTeam(current => current ? { ...current, model_priorities: [...result.rules, ...(current.model_priorities ?? []).filter(item => !keys.has(`${item.ledger_id}:${item.use}`) && !result.rules.some(saved => saved.id === item.id))] } : current);
      sentPreview.current = null;
      notify(`期間限定の優先指示を ${result.rules.length} 件登録しました`, false);
      try {
        const fresh = await loadDetection();
        setPreview(fresh.auto_routes ?? {});
        if (fresh.auto_route_uses) setRouteUses(fresh.auto_route_uses);
      } catch { /* Saved: detection reload can be retried. */ }
    } catch (error) {
      setError(error instanceof Error ? error.message : "優先指示を登録できませんでした。");
    } finally { setCreatingPriority(false); }
  };
  const clearPriorities = async (rules: ModelPriorityRule[]) => {
    setClearingPriorityId(rules[0]?.id ?? null); setError("");
    try {
      const results = await Promise.allSettled(rules.map(rule => pyFetch(`/model-priorities/\${encodeURIComponent(rule.id)}`, { method: "DELETE" })));
      const removed = new Set(rules.filter((_, index) => results[index].status === "fulfilled").map(rule => rule.id));
      setTeam(current => current ? { ...current, model_priorities: (current.model_priorities ?? []).filter(item => !removed.has(item.id)) } : current);
      sentPreview.current = null;
      if (removed.size) notify(`\${removed.size}件の優先指示を解除しました`, false);
      if (removed.size !== rules.length) setError("一部の優先指示を解除できませんでした。");
      try {
        const fresh = await loadDetection();
        setPreview(fresh.auto_routes ?? {});
        if (fresh.auto_route_uses) setRouteUses(fresh.auto_route_uses);
      } catch { /* Detection reload is best-effort after delete succeeds. */ }
    } finally { setClearingPriorityId(null); }
  };
  const save = async () => {
    const sent = structuredClone(state.draft);
    let before = state.saved;
    setBusy(true); setError(""); setSaveNotes([]);
    const done: string[] = [];
    let stage = "編成（担当・利用枠など）";
    // Going back to 「無料枠だけ」 makes the server turn that provider's paid routes (Chat・予備・主モデル) into free
    // ones; the draft follows so the next saves agree with it.
    const revoked = revokedPaidProviders(before.provider_billing, sent.provider_billing);
    if (revoked.length) { stripPaidMarks(sent, revoked); before = stripPaidMarks(structuredClone(before), revoked); }
    let rolesBase = rolesVersion;
    try {
      const teamResult = await pyFetch<{ warnings?: string[] }>("/settings", { method: "PATCH", body: JSON.stringify({ key: "agent_jobs.team", value: buildSaveValue(sent, state.saved, team.workspace_work) }) });
      setSaveNotes((teamResult?.warnings ?? []).filter(w => PAID_REMOVED.test(w)));
      if (revoked.length) {
        // The server also rewrote the stored roles (a new version); continue from what it saved.
        const latest = await modelRolesApi.get();
        rolesBase = latest.version; setRolesVersion(latest.version);
        before = { ...before, modelRoles: latest.roles };
      }
      const { chatModel, modelRoles, ...teamDraft } = sent;
      setState(current => current ? draftReducer(current, { type: "partialSaved", patch: teamDraft }) : current);
      done.push(stage);
      if (chatModel && JSON.stringify(chatModel) !== JSON.stringify(before.chatModel)) {
        stage = "Chat の主モデル";
        // Without `billing` the server keeps the main model on its free route; a 400 explains a missing permission.
        await pyFetch("/llm/engine", { method: "POST", body: JSON.stringify({ ...engineRequestFor(catalog, chatModel.provider, chatModel.model), ...(chatModel.billing === "paid" && hasRouteBilling(chatModel.provider) ? { billing: "paid" } : {}) }) });
        setState(current => current ? draftReducer(current, { type: "partialSaved", patch: { chatModel } }) : current);
        setCatalog(current => current ? { ...current, current: { ...current.current, provider: chatModel.provider, model: chatModel.model } } : current);
        done.push(stage);
      }
      if (modelRoles && JSON.stringify(modelRoles) !== JSON.stringify(before.modelRoles)) {
        stage = "Chat の予備と用途別の予備";
        let savedRoles: ModelRoles;
        try {
          savedRoles = await modelRolesApi.put(rolesBase, modelRoles);
        } catch (cause) {
          if (!(cause instanceof ModelRolesConflictError)) throw cause;
          const latest = await modelRolesApi.get();
          const merged = { ...latest.roles };
          for (const role of ["chat", ...GLOBAL_ROUTE_ROLES] as const) {
            if (modelRoles[role] === undefined) delete merged[role];
            else Object.assign(merged, { [role]: modelRoles[role] });
          }
          savedRoles = await modelRolesApi.put(latest.version, merged);
        }
        sent.modelRoles = savedRoles.roles;
        setRolesVersion(savedRoles.version);
        setState(current => current ? draftReducer(current, { type: "partialSaved", patch: { modelRoles: savedRoles.roles } }) : current);
        done.push(stage);
      }
      setState(current => current ? draftReducer(current, revoked.length ? { type: "reset", draft: sent } : { type: "savedSnapshot", draft: sent }) : current);
      setConfirm(false); setSaveRequested(false); setSavedMessage(SAVED_MESSAGE); void loadDetection();
      // Pickers elsewhere (Chat, Operations) show paid choices from the saved permission.
      void mutate(PROVIDER_BILLING_SWR_KEY);
    } catch (cause) {
      const reason = describeSettingsSaveError(cause, ""); const detail = reason ? `（${reason}）` : "";
      setError(`${done.length ? `${done.join("・")}は保存しました。` : ""}${stage}を保存できませんでした${detail}。残りは未保存のままです。`);
    } finally { setBusy(false); }
  };

  // ── パネル ──
  const selectedProvider = selection?.type === "executor" ? providerOf(selection.id) : undefined;
  const executorRoutes: ExecutorRoute[] = selectedProvider ? ROLE_IDS.flatMap(role => TIER_IDS.flatMap(t => cellRoutes(role, t).flatMap((route, index) => providerId(route) === selectedProvider.id ? [{ role, tier: t, index, label: cellName(role, t), model: routeModelText(route, catalog) }] : []))) : [];
  const routeSelection = selection?.type === "route" ? selection : null;
  const selectedRoute = routeSelection ? cellRoutes(routeSelection.role, routeSelection.tier)[routeSelection.index] : undefined;
  /** Paid routes of one provider in the draft (Chat・予備), for its 課金 panel. */
  const paidRoutesOf = (id: string): number => {
    const draftRoles = state.draft.modelRoles;
    const all: ModelRoute[] = [...(draftRoles?.chat?.fallbacks ?? []), ...GLOBAL_ROUTE_ROLES.flatMap(role => draftRoles?.[role]?.routes ?? [])];
    return all.filter(route => route.kind === "llm" && route.provider === id && route.billing === "paid").length + (state.draft.chatModel?.provider === id && state.draft.chatModel.billing === "paid" ? 1 : 0);
  };
  const openExecutor = (id: string) => setSelection({ type: "executor", id: aliases[id] ?? id });
  let panel: { kind: string; status?: ReactNode; content: ReactNode } | null = null;
  if (selectedProvider) {
    const st = stateOf(selectedProvider);
    const rows = ledger.filter(entry => entry.executor === selectedProvider.id).map(entry => ledgerRow(entry.id)!);
    panel = { kind: "担当（実行手段）", status: <StatePill state={st} />, content: <ExecutorInspector key={selectedProvider.id} provider={selectedProvider} label={executorLabel(selectedProvider)} state={st} badges={getExecutorBadges(selectedProvider, badgeContext)} team={activeTeam} catalog={catalog} routes={executorRoutes} paidRoutes={paidRoutesOf(selectedProvider.id)} workspaceWork={activeTeam.workspace_work?.[selectedProvider.id] ? { enabled: workMap[selectedProvider.id] ?? activeTeam.workspace_work[selectedProvider.id].enabled, default: activeTeam.workspace_work[selectedProvider.id].default } : undefined} onWorkspaceWorkChange={on => changeDraft({ workspaceWork: { ...workMap, [selectedProvider.id]: on } }, `${executorLabel(selectedProvider)} を${on ? "作業可能" : "作業不可"}にしました`)} specialtyMember={!!specMembers?.includes(selectedProvider.id)} ledgerRows={rows} onOpenLedger={openLedger} checking={checkingAll} onChange={patch => change(patch)} onRecheck={() => void refresh()} onMuseFinished={() => { void loadDetection(); }} onSelectRoute={route => { if (!compare) setTier(route.tier as Tier); setSelection({ type: "route", role: route.role as Role, tier: route.tier as Tier, index: route.index }); }} /> };
  } else if (routeSelection && selectedRoute) {
    const id = providerId(selectedRoute); const p = providerOf(id); const st = p ? stateOf(p) : { key: "unknown" as const, tone: "neutral" as const, word: "未確認" };
    const name = cellName(routeSelection.role, routeSelection.tier);
    panel = { kind: name, status: <StatePill state={st} />, content: <RouteInspector route={selectedRoute} index={routeSelection.index} cellLabel={name} provider={p} state={st} blocked={routeBlocked(selectedRoute, p, billing)} noWork={WORKSPACE_ROLES.includes(routeSelection.role) && noWork(id)} modelText={routeModelText(selectedRoute, catalog)} ledger={ledgerRow(selectedRoute.ledger_id)} onOpenExecutor={() => setSelection({ type: "executor", id })} onOpenLedger={openLedger} /> };
  } else if (selection?.type === "lane") {
    const lane = lanes.find(item => item.role === selection.role)!;
    panel = { kind: "工程", content: <LaneInspector role={selection.role} cells={lane.cells} onSelectRoute={(t, index) => setSelection({ type: "route", role: selection.role, tier: t, index })} onOpenLedger={() => openLedger()} /> };
  } else if (selection?.type === "entry" && selection.id === "chat" && state.draft.chatModel && state.draft.modelRoles) {
    panel = { kind: "入口", status: <StatePill state={chatState} />, content: <InspectorChat entry={individual.entry} catalog={catalog} primary={state.draft.chatModel} roles={state.draft.modelRoles} pools={poolIds} billing={billing} onOpenExecutor={openExecutor} onPrimaryChange={value => { const modelRoles = state.draft.modelRoles; const primary: ModelRoute = { kind: "llm", ...value }; setState(current => current ? draftReducer(current, { type: "change", patch: { chatModel: value, modelRoles: modelRoles ? { ...modelRoles, chat: { ...modelRoles.chat, fallbacks: (modelRoles.chat?.fallbacks ?? []).filter(r => !sameRoute(r, primary)) } } : undefined } }) : current); setSavedMessage(""); }} onRolesChange={changeRoles} /> };
  } else if (selection?.type === "entry" && selection.id === "task") {
    panel = { kind: "入口", status: <StatePill state={entries.task.enabled ? { key: "ready", tone: "ready", word: "オン" } : { key: "off", tone: "neutral", word: "オフ" }} />, content: <InspectorTask task={activeTeam.task_dispatch} approval={activeTeam.approval_policy} onTaskChange={value => change({ task_dispatch: value })} onApprovalChange={value => change({ approval_policy: value })} /> };
  } else if (selection?.type === "specialty" && spec) {
    panel = { kind: "専門チーム", status: specialtyInfo.usable ? undefined : <StatePill state={{ key: "signin", tone: "attn", word: "使える担当なし" }} />, content: <InspectorSpecialty team={activeTeam} specialty={spec} catalog={catalog} onChange={value => change({ specialty_teams: { ...activeTeam.specialty_teams, nsfw: value } })} onOpenLedger={() => openLedger()} /> };
  } else if (selection?.type === "fallback" && state.draft.modelRoles) {
    panel = { kind: "予備", content: <InspectorFallback kind={selection.id} catalog={catalog} roles={state.draft.modelRoles} pools={poolIds} billing={billing} individual={individual} onRolesChange={changeRoles} onOpenExecutor={openExecutor} /> };
  }
  const effectiveView: AgentMapViewMode = narrow ? (view === "ledger" ? "ledger" : narrowMap ? "map" : "list") : view;
  const fitKey = `${compare ? "compare" : tier}|${effectiveView}|${expanded}|${narrow}`;

  const page = <div className={`agent-map am am-page${active ? "" : " ag-hidden"}${expanded ? " expanded" : ""}${narrow ? " narrow" : ""}${pending ? " pending" : ""}`} aria-busy={pending} onKeyDown={event => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const target = event.target as HTMLElement;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) || target.isContentEditable) return;
      if (confirm || saveRequested) { setConfirm(false); setSaveRequested(false); event.stopPropagation(); return; }
      if (panel) { close(); event.stopPropagation(); }
    }}>
      <header className="am-bar">
        <PageIdentity identity={identity} summary={<AgentMapSummary readyCount={readyCount} attentionCount={attention.length} />} />
      <AgentMapToolbar view={effectiveView} onViewChange={value => { setView(value); setNarrowMap(value === "map"); if (value === "ledger") setSelection(null); else setLedgerFocus(null); }} tier={compare ? "compare" : tier} warnings={warningCounts} checking={checkingAll} dirtyCount={changes.length} savedMessage={savedMessage} canUndo={canUndo} preparing={saveRequested && pending} expanded={expanded}
        onTierChange={value => { setCompare(value === "compare"); if (value !== "compare") setTier(value); if (selection?.type === "route") setSelection(null); }}
        onRefresh={() => void refresh()} onUndo={undo} onDiscard={() => void discardAll()}
        onSave={() => { if (pending) setSaveRequested(true); else setConfirm(true); }}
        onExpand={() => setExpanded(!expanded)} />
      </header>
      {(error || restoreNote || warnings.length > 0 || saveNotes.length > 0) && <div className="am-notes">{error && <p role="alert" className="err">{error}</p>}{restoreNote && <p role="status">▲ {restoreNote}</p>}{saveNotes.map(w => <p key={w} role="status">▲ {w}（「（無料枠）」の経路に戻しました）</p>)}{warnings.map(w => <p key={w} role="status">▲ {withExecutorNames(w, providers)}</p>)}</div>}
      <div className="am-body" ref={body}>
        {effectiveView === "map" && !narrow && <AgentMapRoster items={items} selectedId={selection?.type === "executor" ? selection.id : null} onSelect={id => select({ type: "executor", id })} />}
        {effectiveView === "ledger"
          ? <AgentMapLedger ledger={ledger} providers={providers} stateOf={stateOf} focusId={ledgerFocus} priorities={team.model_priorities ?? []} clearingPriorityId={clearingPriorityId} onClearPriority={rule => void clearPriorities([rule])} onClearPriorities={rules => void clearPriorities(rules)} onCreatePriority={rules => void createPriority(rules)} creatingPriority={creatingPriority} />
          : effectiveView === "list"
          ? <AgentMapList lanes={lanes} items={items} entries={entries} specialty={specialtyInfo} fallbackRoles={fallbacks.roles} individualCount={individualCount} compare={compare} tierLabel={tiers[tier]} narrow={narrow} onSelect={select} onShowMap={() => setNarrowMap(true)} />
          : <AgentMapCanvas lanes={lanes} entries={entries} specialty={specialtyInfo} fallbacks={fallbacks} selection={selection} fitKey={fitKey} panelOpen={!!panel} compact={narrow} onSelect={select} />}
        {panel && <AgentMapInspector kind={panel.kind} status={panel.status} sheet={narrow} onClose={close}>{panel.content}</AgentMapInspector>}
        {toast && <div className="toast" role="status" key={toast.id}>{toast.message}{toast.undoable && canUndo && <button type="button" onClick={undo}>元に戻す</button>}</div>}
        {(confirm || (saveRequested && !pending)) && <div className="pop savepop" role="dialog" aria-label="保存の確認">
          <h5>保存すると、次に始まる工程から次のとおりになります</h5>
          <ul>{changes.map(item => <li key={item}>{item}</li>)}</ul>
          {attention.length > 0 && <p className="hint">▲ 要対応の担当が {attention.length} 件あります（{attention.map(item => item.label).join("、")}。保存はできます）。</p>}
          <div className="act"><button type="button" className="tb-btn primary" disabled={busy || pending} onClick={() => void save()}>{busy ? "保存中…" : "保存する"}</button><button type="button" className="tb-btn" onClick={() => { setConfirm(false); setSaveRequested(false); }}>やめる</button></div>
        </div>}
      </div>
    </div>;
  return <AgentMapLinksContext.Provider value={openSettings}>{page}</AgentMapLinksContext.Provider>;
}

/** 「‹ 設定」と見出し。設定の一覧へ戻る道は常にここ。 */
function PageIdentity({ summary, identity }: { summary?: ReactNode; identity?: ReactNode }) {
  return <div className="am-ident">
    {identity ?? <><Link href="/settings#agent-composition" className="am-back" aria-label="設定に戻る">‹ 設定</Link>
    <h1>エージェント編成</h1></>}
    {summary}
  </div>;
}
