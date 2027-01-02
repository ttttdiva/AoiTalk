"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { billingTag } from "@/components/chat/chat-model-picker";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { useConfirm } from "@/hooks/use-confirm";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { useRouteOptions } from "@/components/operations/agents/route-options";
import { agentKey } from "@/lib/agents-api";
import { modelRouteDisplayClass } from "@/lib/model-role-billing";
import type { ModelRoute } from "@/lib/model-roles-api";
import { effortLabel } from "@/lib/effort-labels";
import { routeFallbackEndLabel } from "@/lib/route-fallback";
import { AgentMapInspector } from "@/components/settings/agent-map/agent-map-inspector";
import { useLeaveGuard } from "@/components/settings/agent-map/agent-map-leave-guard";
import { readEditable, runSavePlan, useGraphData, useSpecialtyTeam, type SaveFailure } from "./agent-graph-data";
import { layoutGraph, UNASSIGNED_DROP_ID } from "./agent-graph-layout";
import {
  buildSavePlan, concurrencyLabel, connect, delegateMode, describeChanges, disconnect, editAgent, effectiveAgents, emptyDraft, graphEdges, groupAgents, isNewId, moveToTeam, nextTeamColor,
  chatRouteMore, chatRouteOrder, roleRoutes, effectiveChatRoutes, automaticSupervisor, globalChatRoute, globalChatRoutes, lockReason, ownChatRoutes, withChatRoutes, modelSource, reachable, RedactedTextError, setDelegateScope, stateLabel, withoutPrimaryRoute,
  type AgentEdit, type ChatRouteList, type ConnectResult, type Effective, type GraphDraft, type GraphEdge, type MapTeam,
} from "./agent-graph-model";
import { AgentGraphCanvas, type AgentBox, type AgentCardKind, type EdgeMode, type ModelChip } from "./agent-graph-canvas";
import { AddAgentDialog, AgentInspector, PromptEditor, TeamInspector, ToolsEditor } from "./agent-graph-inspector";
import { specialtyRouteOrder, specialtyRouteRows, type RouteView } from "./agent-graph-chat-routes";
import { AgentGraphList } from "./agent-graph-list";
import "./agent-graph.css";

type Selection = { type: "agent" | "team"; id: string } | null;
type DraftState = { draft: GraphDraft; history: GraphDraft[] };
const DRAFT_KEY = "agent-map-agents-draft-v2";
const PREF_KEY = "agent-map-agents-view";
const narrowQuery = "(max-width: 700px)";
const readPref = (): { collapsed?: string[]; fold?: boolean } => { try { return JSON.parse(window.localStorage.getItem(PREF_KEY) ?? "{}") ?? {}; } catch { return {}; } };
const writePref = (value: { collapsed: string[]; fold: boolean }) => { try { window.localStorage.setItem(PREF_KEY, JSON.stringify(value)); } catch { /* optional */ } };
const searchable = (value: string) => value.normalize("NFKC").toLocaleLowerCase("ja");

/** The baseline a kept draft was made on: it comes back only while the server still has the same versions. */
const baseline = (agents: { id: string; revision: { id: string } | null; state: string }[], teams: MapTeam[]) => JSON.stringify([agents.map(agent => [agent.id, agent.revision?.id ?? null, agent.state]), teams]);

/** Agent Map › Agent とつながり: AoiDots → Agent Team → Agent on one map, configured on the map. */
export function AgentGraphView({ identity, active, onDirtyChange, focusAgent = null }: { identity: ReactNode; active: boolean; /** Tells the page (the view tabs) whether this view has unsaved changes. */ onDirtyChange?: (dirty: boolean) => void; /** Selects this Agent (`?agent=<id>`, or a link of 経路と実行手段); a new `key` asks again. */ focusAgent?: { id: string; key: number } | null }) {
  const { data, status, reload } = useGraphData();
  // 成人向けチームの経路（経路と実行手段と同じ GET /api/settings）。読めないときは先頭のモデルの表示のまま。
  const specialtyTeam = useSpecialtyTeam(active);
  const askConfirm = useConfirm();
  const { permissions } = useProviderBilling(true);
  const billingContext = useFreeTeamBillingContext(true);
  const { models } = useRouteOptions();
  const [state, setState] = useState<DraftState>({ draft: emptyDraft(), history: [] });
  const loadedTeams = useRef<string | null>(null);
  const [owner, setOwner] = useState<string | null>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [focusKey, setFocusKey] = useState(0);
  const [query, setQuery] = useState("");
  const [edgeMode, setEdgeMode] = useState<EdgeMode>("both");
  // 使っていない Agent（停止中・下書き）のまとまりは、はじめは畳んでおく。
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set(typeof window === "undefined" ? ["g:inactive"] : readPref().collapsed ?? ["g:inactive"]));
  const [fold, setFold] = useState(() => typeof window === "undefined" ? true : readPref().fold ?? true);
  const [narrow, setNarrow] = useState(false);
  const [narrowMap, setNarrowMap] = useState(false);
  const returnToList = useRef(false);
  // `undoable`: the toast tells of a change to the draft (it offers 元に戻す); `action`: a step the message suggests.
  const [toast, setToast] = useState<{ message: string; warning?: string; id: number; undoable?: boolean; action?: { label: string; run: () => void } } | null>(null);
  const [nameFocus, setNameFocus] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failures, setFailures] = useState<SaveFailure[]>([]);
  const [savedMessage, setSavedMessage] = useState("");
  const [conflicts, setConflicts] = useState<string[]>([]);
  const [reloadNeeded, setReloadNeeded] = useState(false);
  const savedTeamIds = useRef<string[]>([]);
  const [promptOpen, setPromptOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [restoreNote, setRestoreNote] = useState("");
  const toastSeq = useRef(0);
  const createdIds = useRef(new Map<string, string>());

  useEffect(() => { if (typeof window.matchMedia !== "function") return; const media = window.matchMedia(narrowQuery); const update = () => setNarrow(media.matches); update(); media.addEventListener?.("change", update); return () => media.removeEventListener?.("change", update); }, []);
  useEffect(() => { writePref({ collapsed: [...collapsed], fold }); }, [collapsed, fold]);
  useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(null), toast.action ? 9000 : toast.warning ? 7000 : 4200); return () => window.clearTimeout(timer); }, [toast]);

  // The first read sets the saved teams; a kept draft of this tab comes back when the baseline is unchanged.
  useEffect(() => {
    if (!data || loadedTeams.current !== null) return;
    loadedTeams.current = JSON.stringify(data.teams);
    const stored = window.sessionStorage.getItem(DRAFT_KEY);
    // Applied right after this render (the kept draft lives outside React, in sessionStorage).
    void Promise.resolve().then(() => {
      setOwner(current => current ?? data.me?.id ?? null);
      try {
        const raw = stored;
        const kept = raw ? JSON.parse(raw) as { base: string; state: DraftState } : null;
        if (kept && kept.base === baseline(data.agents, data.teams)) { setState(kept.state); setRestoreNote("保存していなかった変更を戻しました。"); return; }
        if (kept) setRestoreNote("前回の保存していない変更は、そのあと Agent が変わったため戻していません。");
      } catch { /* storage is optional */ }
      setState({ draft: emptyDraft(data.teams), history: [] });
    });
  }, [data]);

  const agents = useMemo(() => data?.agents ?? [], [data]);
  const savedTeams = useMemo(() => data?.teams ?? [], [data]);
  const draft = state.draft;
  const modelName = useCallback((route: ModelRoute | null | undefined) => {
    if (!route) return "全体の表";
    if (route.kind === "pool") return `共有枠 ${route.pool_id}`;
    const label = models.data?.providers.find(item => item.id === route.provider)?.models.find(item => item.id === route.model)?.label || route.model;
    return `${label}${route.effort ? `（${effortLabel(route.effort)}）` : ""}${route.billing === "paid" ? "・従量課金" : ""}`;
  }, [models.data]);
  const changes = useMemo(() => data ? describeChanges(agents, draft, savedTeams, modelName) : [], [data, agents, draft, savedTeams, modelName]);
  const dirty = changes.length > 0;
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => { if (!data || loadedTeams.current === null) return; try { if (dirty && !conflicts.length && !reloadNeeded) window.sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ base: baseline(data.agents, data.teams), state: { draft, history: state.history.slice(-20) } })); else window.sessionStorage.removeItem(DRAFT_KEY); } catch { /* optional */ } }, [data, draft, dirty, state.history, conflicts, reloadNeeded]);
  const discardStored = useCallback(() => { try { window.sessionStorage.removeItem(DRAFT_KEY); } catch { /* optional */ } }, []);
  useLeaveGuard(dirty, discardStored, "このまま移動すると、Agent Map（Agent とつながり）の未保存の変更は失われます。");

  const all = useMemo(() => effectiveAgents(agents, draft), [agents, draft]);
  const owners = useMemo(() => {
    const ids = [...new Set(all.filter(item => item.state !== "retired").map(item => item.owner))];
    return ids.map(id => ({ id, name: id === data?.me?.id ? `自分（${data?.users[id] ?? ""}）` : data?.users[id] ?? "持ち主", count: all.filter(item => item.owner === id && item.state !== "retired").length }));
  }, [all, data]);
  const ownerId = owner ?? data?.me?.id ?? owners[0]?.id ?? "";
  const list = useMemo(() => all.filter(item => item.owner === ownerId && item.state !== "retired"), [all, ownerId]);
  const retiredCount = all.filter(item => item.owner === ownerId && item.state === "retired").length;
  const groups = useMemo(() => groupAgents(list, ownerId === data?.me?.id ? draft.teams : [], { foldInactive: fold }), [list, draft.teams, fold, ownerId, data?.me?.id]);
  const [aspect, setAspect] = useState(2.4);
  const wrap = useRef<HTMLDivElement | null>(null);
  // The columns follow the canvas shape (wide screens get more columns), re-arranged only on a clear change.
  useEffect(() => {
    const element = wrap.current; if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => { if (!element.clientHeight) return; const next = Math.max(1.2, Math.min(3.2, element.clientWidth / element.clientHeight)); setAspect(current => Math.abs(next - current) > 0.3 ? next : current); });
    observer.observe(element); return () => observer.disconnect();
  }, [data, narrow, narrowMap]);
  const layout = useMemo(() => layoutGraph(groups, collapsed, aspect), [groups, collapsed, aspect]);
  const visible = useMemo(() => new Set(list.map(item => item.id)), [list]);
  const edges = useMemo(() => graphEdges(list, visible), [list, visible]);
  const byId = useMemo(() => new Map(list.map(item => [item.id, item])), [list]);
  const revisionOf = (id: string) => agents.find(agent => agent.id === id)?.revision ?? null;
  const catalog = models.data;
  const chipOf = useCallback((route: ModelRoute | null, own: boolean): ModelChip | null => {
    if (!route) return null;
    if (route.kind === "pool") return { providerId: "pool", providerLabel: "Free Team の共有枠", name: route.pool_id, effort: null, tag: { label: "無料枠", tone: "free" }, own };
    const provider = catalog?.providers.find(item => item.id === route.provider);
    const name = provider?.models.find(item => item.id === route.model)?.label || route.model;
    const tag = billingTag({ display: modelRouteDisplayClass(route, { permissions, context: billingContext }) });
    return { providerId: route.provider, providerLabel: provider?.label ?? route.provider, name, effort: route.effort ? effortLabel(route.effort) : null, tag, own };
  }, [catalog, permissions, billingContext]);
  // The chat model of the global rules (経路と実行手段): the same for every Agent that has no model of its own.
  const globalRoute = useMemo(() => globalChatRoute(agents.map(agent => agent.revision)), [agents]);
  const modelOf = useCallback((item: Effective) => modelSource(item, agents.find(agent => agent.id === item.id)?.revision ?? null, globalRoute), [agents, globalRoute]);
  const specialtyRows = useMemo(() => specialtyTeam ? specialtyRouteRows(specialtyTeam, (provider, model) => catalog?.providers.find(item => item.id === provider)?.models.find(item => item.id === model)?.label || model) : null, [specialtyTeam, catalog]);
  // Use the server's existing standard-plan preview (allocation=supervisor), not the global Chat route.
  // It is owner-specific and a reference only: each Job is resolved again against live quota/load.
  const supervisorPreview = useMemo(() => specialtyTeam?.team.auto_routes?.plan?.standard ?? [], [specialtyTeam]);
  const supervisorRoutesOf = (item: Effective) => item.owner === data?.me?.id ? supervisorPreview : [];
  // An Agent of the 成人向けチーム runs the team's routes: 「成人向けチーム（N 担当）」, the whole order in its title.
  const modelChip = useCallback((item: Effective, roleList: ChatRouteList | null = null): ModelChip | null => {
    if (item.specialty && specialtyRows) return { providerId: "specialty", providerLabel: "成人向けチーム", name: `成人向けチーム（${specialtyRows.length} 担当）`, effort: null, tag: null, own: false, title: specialtyRouteOrder(specialtyRows) };
    if (automaticSupervisor(item)) {
      const routes = item.owner === data?.me?.id ? supervisorPreview : [];
      const title = `統括のJobモデルは適性・一時優先・利用枠・稼働状況で自動選択します。${routes.length ? ` 標準Jobの参考候補: ${routes.slice(0, 5).map((route, index) => `${index + 1}. ${modelName(route)}`).join(" → ")}` : " 参考候補は取得できていません。"} 実際のモデルは実行時に変わります。会話の経路とは別です。`;
      const first = chipOf(routes[0] ?? null, false);
      return first ? { ...first, tag: { label: "自動候補", tone: "app" }, title } : { providerId: "auto", providerLabel: "モデル台帳", name: "統括・自動選択", effort: null, tag: null, own: false, title };
    }
    if (roleList) return chipOf(roleList.routes[0], true);
    const source = modelOf(item); return chipOf(source.route, source.own);
  }, [modelOf, chipOf, specialtyRows, supervisorPreview, data?.me?.id, modelName]);
  // 会話の経路: each row named as the chat model picker names it (提供元 · モデル), with its strength and 課金 mark.
  const describeRoute = useCallback((route: ModelRoute): RouteView => {
    const chip = chipOf(route, true)!;
    const label = route.kind === "pool" ? `${chip.providerLabel} · ${chip.name}` : routeFallbackEndLabel({ provider: route.provider, model: route.model }, catalog?.providers);
    return { ...chip, label };
  }, [chipOf, catalog]);
  const routeText = useCallback((route: ModelRoute) => { const view = describeRoute(route); return `${view.label}${view.effort ? `（${view.effort}）` : ""}`; }, [describeRoute]);
  const globalRoutes = useMemo(() => globalChatRoutes(agents.map(agent => agent.revision)), [agents]);
  /** The lists of 会話の経路 for one Agent (see `ChatRoutesSection`). */
  const chatRoutesOf = (item: Effective): { own: ChatRouteList | null; inherited: ChatRouteList | null; initial: ChatRouteList | null } => {
    const revision = revisionOf(item.id);
    const savedOwn = !!revision?.model_overrides?.chat?.routes?.length;
    const saved = effectiveChatRoutes(revision);
    return { own: ownChatRoutes(item.modelOverrides), inherited: !savedOwn && saved ? saved : globalRoutes, initial: saved ?? globalRoutes };
  };
  // The chip after the first route of an Agent with its own routes: 「＋3 ／ 予備 5」, the whole order in its title.
  const moreOf = useCallback((item: Effective, roleList: ChatRouteList | null = null) => {
    if (item.specialty || automaticSupervisor(item)) return null;
    const own = roleList ?? ownChatRoutes(item.modelOverrides); const label = chatRouteMore(own);
    return own && label ? { label, title: chatRouteOrder(own, routeText) } : null;
  }, [routeText]);
  const boxes = useMemo(() => new Map<string, AgentBox>(list.map(item => {
    const mode = delegateMode(item);
    const group = groups.find(group => group.members.includes(item.id));
    const roles = group?.assignments.find(assignment => assignment.agentId === item.id)?.roles ?? [];
    const roleList = roleRoutes(item, roles);
    const more = moreOf(item, roleList);
    const chip = modelChip(item, roleList);
    if (chip && roleList) chip.title = `所属する役割のレビュー・検証の経路${more ? `（${more.label}）` : ""}: ${chatRouteOrder(roleList, routeText)}`;
    else if (chip && new Set(roles.map(role => role.role)).size > 1 && !item.specialty) chip.title = `兼任の代表: リーダー・作業を優先し会話の経路を表示（${chip.providerLabel} · ${chip.name}${chip.effort ? `（${chip.effort}）` : ""}）`;
    const directRole = group?.directRoles?.[item.id] ?? null;
    const cardKind: AgentCardKind = item.isDefault
      ? "frontdesk"
      : directRole === "commander"
        ? "commander"
        : group?.kind === "direct"
          ? "staff"
          : group?.kind === "shared"
            ? "shared"
            : group?.kind === "unassigned"
              ? "unassigned"
              : group?.leaderId === item.id
                ? "leader"
                : "member";
    const summaryBase = item.summary.split("\n")[0] ?? "";
    const summary = item.isDefault && item.characterName && !summaryBase.includes(item.characterName)
      ? `${summaryBase || "持ち主と直接話す窓口"}（キャラ: ${item.characterName}）`
      : summaryBase;
    return [item.id, {
      id: item.id, name: item.name, summary, model: chip, more, state: item.state, stateWord: stateLabel(item.state),
      scope: item.isDefault && mode.kind !== "list" ? "lock" : mode.kind === "any" ? "any" : mode.kind === "legacy" ? "legacy" : mode.kind === "none" ? "none" : "list",
      listCount: mode.kind === "list" ? mode.agents.filter(id => visible.has(id)).length : 0,
      dirty: !!draft.edits[item.id] && changes.some(change => change.id === item.id),
      isNew: item.isNew,
      cardKind,
      concurrency: concurrencyLabel(item.concurrencyPolicy),
    }];
  })), [list, groups, modelChip, moreOf, routeText, draft.edits, changes, visible]);
  const selected = selection?.type === "agent" ? byId.get(selection.id) : undefined;
  const implicit = useMemo(() => {
    if (!selected) return [];
    const mode = delegateMode(selected);
    return mode.kind === "any" || mode.kind === "legacy" ? reachable(selected, list) : [];
  }, [selected, list]);
  const matches = useMemo(() => {
    const needle = searchable(query.trim());
    if (!needle) return new Set<string>();
    const hit = new Set(list.filter(item => searchable(`${item.name} ${item.slug} ${item.summary}`).includes(needle)).map(item => item.id));
    for (const group of groups) {
      if (group.kind === "user" && searchable(`${group.name} ${group.note}`).includes(needle)) {
        for (const id of group.members) hit.add(id);
      }
    }
    return hit;
  }, [query, list, groups]);
  const groupOf = (id: string) => groups.find(group => group.members.includes(id));

  // ── 下書き ──
  const notify = (message: string, options: { warning?: string; undoable?: boolean; action?: { label: string; run: () => void } } = {}) => { toastSeq.current += 1; setToast({ message, ...options, id: toastSeq.current }); };
  const changed = (message: string, warning?: string) => notify(message, { warning, undoable: true });
  const apply = (next: GraphDraft) => { setState(current => ({ draft: next, history: [...current.history, current.draft].slice(-50) })); setSavedMessage(""); setFailures([]); };
  const applyResult = (result: ConnectResult) => { if (result.ok) { apply(result.draft); changed(result.message, result.warning); } else notify(result.message); };
  // The toast's own step runs later: it reads the draft of that moment.
  const latest = useRef({ draft, list });
  useEffect(() => { latest.current = { draft, list }; });
  const undo = () => setState(current => current.history.length ? { draft: current.history[current.history.length - 1], history: current.history.slice(0, -1) } : current);
  useEffect(() => {
    if (!active || !state.history.length) return;
    const key = (event: KeyboardEvent) => { const target = event.target as HTMLElement; if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !event.shiftKey && !["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) && !target.isContentEditable) { event.preventDefault(); undo(); } };
    window.addEventListener("keydown", key); return () => window.removeEventListener("keydown", key);
  }, [active, state.history.length]);
  const edit = (id: string, patch: Partial<AgentEdit>) => apply(editAgent(draft, id, patch));
  const select = (value: Selection, jump = false, fromListTeam = false) => { returnToList.current = fromListTeam; setSelection(value); setSelectedEdge(null); if (value && narrow) setNarrowMap(true); if (jump) setFocusKey(key => key + 1); };
  const closePanel = () => { setSelection(null); if (narrow && returnToList.current) setNarrowMap(false); returnToList.current = false; };
  const ensureVisible = (id: string) => { const group = groupOf(id); if (group && collapsed.has(group.id)) setCollapsed(current => { const next = new Set(current); next.delete(group.id); return next; }); };
  const jumpTo = (id: string) => { ensureVisible(id); select({ type: "agent", id }, true); };
  // `?agent=<id>` or 「窓口の経路を見る・変える →」: select that Agent once the map is read (showing its owner's Agents).
  const focused = useRef(0);
  useEffect(() => {
    if (!focusAgent || !data || focused.current === focusAgent.key) return;
    const target = all.find(item => item.id === focusAgent.id && item.state !== "retired");
    if (!target) return;
    focused.current = focusAgent.key;
    void Promise.resolve().then(() => { if (target.owner !== ownerId) setOwner(target.owner); jumpTo(target.id); });
  });
  const toggleGroup = (id: string) => setCollapsed(current => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const onConnect = (source: string, target: string) => {
    const result = connect(draft, list, source, target);
    const from = byId.get(source); const mode = from ? delegateMode(from) : null;
    // 「誰にでも」の Agent から線を引いたとき: その場で「線でつないだ相手だけ」に切り替えられる（いまの相手がそのまま線になる）。
    if (!result.ok && from && !lockReason(from) && (mode?.kind === "any" || mode?.kind === "legacy")) {
      notify(result.message, { action: { label: "線でつないだ相手だけに切り替える", run: () => { const now = latest.current; applyResult(setDelegateScope(now.draft, now.list, source, "list")); } } });
      return;
    }
    applyResult(result);
  };
  const onRemoveEdge = (edge: GraphEdge) => { applyResult(disconnect(draft, list, edge.source, edge.target)); setSelectedEdge(null); };
  const onMoveToGroup = (agentId: string, groupId: string) => {
    if (ownerId !== data?.me?.id) return;
    const currentGroup = groupOf(agentId);
    const fromTeamId = currentGroup?.kind === "user" ? currentGroup.id.slice(5) : null;
    if (groupId === UNASSIGNED_DROP_ID) {
      if (!fromTeamId) return;
      apply(moveToTeam(draft, agentId, null, fromTeamId));
      changed(`${byId.get(agentId)?.name} を「チーム未所属」へ戻しました`);
      return;
    }
    const group = groups.find(item => item.id === groupId);
    if (!group) return;
    if (group.locked) { notify(`「${group.name}」は役割で決まるまとまりです。ここへは入れられません。`); return; }
    if (group.kind !== "user") { notify("チーム枠または「チーム未所属」へドラッグして配置できます。"); return; }
    const teamId = groupId.slice(5);
    apply(moveToTeam(draft, agentId, teamId, fromTeamId));
    changed(`${byId.get(agentId)?.name} を「${group.name}」に入れました`);
  };
  const addTeam = () => {
    if (ownerId !== data?.me?.id) return;
    const id = agentKey();
    const team: MapTeam = { id, key: null, name: `新しいチーム ${draft.teams.length + 1}`, description: null, sort_order: draft.teams.length, updated_at: null, color: nextTeamColor(draft.teams), members: selected && !groupOf(selected.id)?.locked ? [{ agent_id: selected.id, role: "worker", label: null, sort_order: 0 }] : [] };
    apply({ ...draft, teams: [...draft.teams, team] });
    select({ type: "team", id: `team:${id}` }, true);
    // 置いた直後に名前の編集へ入る。間違えて押したときは、トーストの「元に戻す」かパネルの「取り消す」で消せる。
    setNameFocus(id);
    changed(`チーム「${team.name}」を図に置きました。名前を付け、箱をこの枠へドラッグすると入れられます。`);
  };
  const addAgent = async (value: { name: string; teamId: string | null; copyOf: string | null; activate: boolean }) => {
    const id = `new:${agentKey()}`;
    let base = { mission: "", responsibility_summary: "", operational_instructions: "", capability_ceiling: [] as string[], model_overrides: {}, tool_ids: [] as string[], delegate_policy: { agents: [] as string[] } as { agents: string[] | "any_owned" }, budget_policy: {}, concurrency_policy: {} };
    if (value.copyOf) {
      const source = byId.get(value.copyOf); const revision = revisionOf(value.copyOf);
      if (!source || !revision) { notify("複製元の版が見つかりません。"); return; }
      try {
        const texts = await readEditable(source.id, revision.id);
        base = { mission: texts.mission, responsibility_summary: texts.responsibility_summary, operational_instructions: texts.operational_instructions, capability_ceiling: revision.capability_ceiling ?? [], model_overrides: source.modelOverrides ?? {}, tool_ids: source.toolIds ?? [], delegate_policy: source.delegate ?? { agents: [] }, budget_policy: revision.budget_policy ?? {}, concurrency_policy: revision.concurrency_policy ?? {} };
      } catch { notify("複製元の本文を読み込めませんでした。少し待ってからやり直してください。"); return; }
    }
    const next: GraphDraft = { ...draft, created: [...draft.created, { id, name: value.name, owner: data?.me?.id ?? ownerId, activate: value.activate, ...(value.copyOf ? { copyOf: value.copyOf } : {}), base, createKey: agentKey() }] };
    apply(value.teamId ? moveToTeam(next, id, value.teamId) : next);
    select({ type: "agent", id }, true);
    changed(`${value.name} を図に置きました（保存すると作られます）`);
  };
  const duplicate = (source: Effective) => { void addAgent({ name: `${source.name} のコピー`, teamId: draft.teams.find(team => team.members.some(member => member.agent_id === source.id))?.id ?? null, copyOf: source.id, activate: false }); };
  const discardAll = async () => {
    const ok = await askConfirm({ title: "未保存の変更をすべて破棄しますか", description: `${changes.length} 件の Agent・チームの未保存の変更を捨てます。`, confirmLabel: "変更を破棄", cancelLabel: "やめる", destructive: true });
    if (ok) { setState({ draft: emptyDraft(savedTeams), history: [] }); setConfirm(false); setFailures([]); setConflicts([]); }
  };

  // ── 保存 ──
  const save = async () => {
    if (!data || conflicts.length || reloadNeeded) return;
    let plan;
    try { plan = buildSavePlan(agents, draft, savedTeams); }
    catch (cause) { if (cause instanceof RedactedTextError) { setFailures([{ key: "", kind: "revision", agent: "本文", item: "システムプロンプト", reason: cause.message }]); setConfirm(false); return; } throw cause; }
    setBusy(true); setFailures([]);
    const outcome = await runSavePlan(plan, createdIds.current);
    savedTeamIds.current = plan.flatMap(step => step.kind === "team-create" || step.kind === "team-patch" || step.kind === "team-delete" ? outcome.failures.some(item => item.teamId === step.team.id) ? [] : [step.team.id] : []);
    let fresh = data;
    try { fresh = await reload(); } catch { setReloadNeeded(true); }
    setConflicts(outcome.failures.filter(item => item.conflict && item.teamId).map(item => item.teamId!));
    const failed = new Set(outcome.failures.map(item => item.key));
    const failedKind = (id: string, kind: string) => outcome.failures.some(item => item.key === id && item.kind === kind);
    // What went through is now saved; only what failed stays in the draft (against the new versions).
    const keepEdits = Object.fromEntries(Object.entries(draft.edits).filter(([id]) => failed.has(id)).map(([id, value]) => {
      const revision = fresh.agents.find(agent => agent.id === id)?.revision;
      const kept: AgentEdit = failedKind(id, "revision") ? { ...value, state: failedKind(id, "state") ? value.state : undefined } : { state: value.state };
      return [id, kept.textRevision && revision && kept.textRevision !== revision.id ? { ...kept, texts: undefined, textBase: undefined, textRevision: undefined } : kept];
    }));
    const keepCreated = draft.created.filter(item => failed.has(item.id) && !outcome.created.has(item.id));
    const failedTeamIds = new Set(outcome.failures.flatMap(item => item.teamId ? [item.teamId] : []));
    const teams = failed.has("teams") ? [...fresh.teams.filter(team => !failedTeamIds.has(team.id)), ...draft.teams.filter(team => failedTeamIds.has(team.id)).map(team => ({ ...team, members: team.members.map(member => ({ ...member, agent_id: outcome.created.get(member.agent_id) ?? member.agent_id })) }))] : fresh.teams;
    setState({ draft: { edits: keepEdits, created: keepCreated, teams }, history: [] });
    loadedTeams.current = JSON.stringify(fresh.teams);
    if (selection?.type === "agent" && isNewId(selection.id) && outcome.created.has(selection.id)) setSelection({ type: "agent", id: outcome.created.get(selection.id)! });
    createdIds.current = new Map([...outcome.created].filter(([temp]) => keepCreated.some(item => item.id === temp)));
    setFailures(outcome.failures); setBusy(false); setConfirm(false);
    setSavedMessage(outcome.failures.length ? "" : "保存しました。新しい版は次に始まる仕事から使われます。");
  };

  if (!data) return <div className={`agent-map am am-page ag-view${active ? "" : " ag-hidden"}`}>
    <header className="am-bar">{identity}</header>
    <div className="am-loading" role="status">{status === "offline" ? "サーバーの応答を待っています。つながると自動で読み込みます…" : "読み込み中…"}</div>
  </div>;

  const sel = selection?.type === "agent" ? byId.get(selection.id) : undefined;
  const selGroup = selection?.type === "team" ? groups.find(group => group.id === selection.id) : undefined;
  const isMine = ownerId === data.me?.id;
  let panel: { kind: string; content: ReactNode; status?: ReactNode } | null = null;
  if (sel) {
    const selGroupOf = groupOf(sel.id);
    const directRole = selGroupOf?.directRoles?.[sel.id] ?? null;
    const panelKind = sel.isDefault
      ? "窓口"
      : directRole === "commander"
        ? "直属・統括"
        : selGroupOf?.kind === "direct"
          ? "直属スタッフ"
          : selGroupOf?.kind === "shared"
            ? "共有の役割"
            : selGroupOf?.kind === "unassigned"
              ? "チーム未所属"
              : "AGENT";
    const currentTeamId = draft.teams.find(team => team.members.some(member => member.agent_id === sel.id))?.id ?? null;
    panel = { kind: panelKind, status: <span className={`st ${sel.state === "active" ? "ready" : "neutral"}`}>{stateLabel(sel.state)}</span>, content: <AgentInspector key={sel.id}
      agent={sel} revision={revisionOf(sel.id)} edit={draft.edits[sel.id]} list={list} group={selGroupOf} teams={isMine ? draft.teams : []} route={modelOf(sel).route} specialtyRows={specialtyRows} tools={data.tools}
      chatRoutes={chatRoutesOf(sel)} supervisorRoutes={automaticSupervisor(sel) ? supervisorRoutesOf(sel) : null} describeRoute={describeRoute} onChatRoutes={next => edit(sel.id, { modelOverrides: withChatRoutes(sel.modelOverrides, next) })}
      onClearModel={() => { edit(sel.id, { modelOverrides: withoutPrimaryRoute(sel.modelOverrides, sel.isNew ? draft.created.find(item => item.id === sel.id)?.base.model_overrides : revisionOf(sel.id)?.model_overrides) }); changed(`${sel.name} のモデルを全体の決まりに戻しました（保存で新しい版になります）`); }} ownerName={data.users[sel.owner] ?? "持ち主"}
      onEdit={patch => edit(sel.id, patch)} onScope={scope => applyResult(setDelegateScope(draft, list, sel.id, scope))} onRemoveTarget={target => applyResult(disconnect(draft, list, sel.id, target))}
      onTeam={teamId => {
        if (!isMine) return;
        apply(moveToTeam(draft, sel.id, teamId, currentTeamId));
        if (teamId) {
          const teamName = draft.teams.find(t => t.id === teamId)?.name ?? "チーム";
          changed(`${sel.name} を「${teamName}」に入れました`);
        } else {
          changed(`${sel.name} を「チーム未所属」へ戻しました`);
        }
      }} onDuplicate={() => duplicate(sel)} onSelectAgent={jumpTo} onOpenPrompt={() => setPromptOpen(true)} onOpenTools={() => setToolsOpen(true)} /> };
  }
  else if (selGroup) { const team = draft.teams.find(item => `team:${item.id}` === selGroup.id); panel = { kind: "チーム", content: <TeamInspector key={selGroup.id} group={selGroup} team={team} teams={draft.teams} unsaved={!!team && !savedTeams.some(item => item.id === team.id)} focusName={!!team && nameFocus === team.id} onNameFocused={() => setNameFocus(null)} collapsed={collapsed.has(selGroup.id)} names={new Map(list.map(item => [item.id, item.name]))} retiredNames={new Map(all.filter(item => item.owner === ownerId && item.state === "retired").map(item => [item.id, item.name]))} models={new Map(list.map(item => {
      const roles = selGroup.assignments.find(assignment => assignment.agentId === item.id)?.roles ?? [];
      const routes = roleRoutes(item, roles);
      const chip = modelChip(item, routes);
      if (chip && routes) chip.title = `このチームのレビュー・検証の経路（${chatRouteMore(routes) ?? "通常 1 本"}）: ${chatRouteOrder(routes, routeText)}`;
      return [item.id, chip];
    }))} onToggle={() => toggleGroup(selGroup.id)} onSelectAgent={jumpTo}
    onChange={next => apply({ ...draft, teams: draft.teams.map(item => item.id === next.id ? next : item) })} onRemove={() => { if (team) { apply({ ...draft, teams: draft.teams.filter(item => item.id !== team.id) }); setSelection(null); } }} /> }; }

  const showMap = !narrow || narrowMap;
  const totalChanges = changes.reduce((sum, group) => sum + group.items.length, 0);
  return <div className={`agent-map am am-page ag-view${active ? "" : " ag-hidden"}${narrow ? " narrow" : ""}`} onKeyDown={event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    // Esc inside a popover or dialog (portaled out of the page) closes only that.
    if (!event.currentTarget.contains(event.target as Node)) return;
    const target = event.target as HTMLElement; if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
    if (confirm) { setConfirm(false); event.stopPropagation(); return; }
    if (panel) { closePanel(); event.stopPropagation(); }
  }}>
    <header className="am-bar">
      {identity}
      <div className="am-toolbar ag-toolbar" role="toolbar" aria-label="Agent Map の操作">
        <input type="search" className="ag-search" aria-label="Agent を探す" placeholder="Agent・チームを探す…" value={query} onChange={event => setQuery(event.target.value)} onKeyDown={event => { if (event.key === "Enter") { const first = [...matches][0]; if (first) jumpTo(first); } }} />
        {query && <span className="hint ag-match">{matches.size} 件</span>}
        <div className="seg ag-edge-mode" role="radiogroup" aria-label="表示する線の種類">
          <button type="button" role="radio" aria-checked={edgeMode === "both"} onClick={() => setEdgeMode("both")}>両方</button>
          <button type="button" role="radio" aria-checked={edgeMode === "org"} onClick={() => setEdgeMode("org")}>組織の線</button>
          <button type="button" role="radio" aria-checked={edgeMode === "delegate"} onClick={() => setEdgeMode("delegate")}>依頼の線</button>
        </div>
        {owners.length > 1 && <AppSelect className="am-select" aria-label="持ち主" value={ownerId} onValueChange={value => { setOwner(value); setSelection(null); }}>{owners.map(item => <option key={item.id} value={item.id}>持ち主: {item.name}（{item.count}）</option>)}</AppSelect>}
        <label className="ag-check tb-btn" title="停止中・下書きの Agent を 1 つの枠に畳みます"><Checkbox checked={fold} onCheckedChange={value => setFold(value === true)} /><span className="ag-full">停止中を畳む</span><span className="ag-brief">停止中</span></label>
        <button type="button" className="tb-btn" disabled={!isMine} title={isMine ? "新しい Agent を図に置きます" : "Agent を作ると持ち主はあなたになります。自分の Agent を表示しているときに足せます"} onClick={() => setAddOpen(true)}>＋ Agent</button>
        <button type="button" className="tb-btn" disabled={!isMine} onClick={addTeam}>＋ チーム</button>
        <span className="tb-sp" />
        {/* 狭いときは、右の操作の言葉を縮める（検索の欄と持ち主も縮む）。「保存」は常に右端。 */}
        {dirty ? <span className="dirty-pill" role="status" title={`未保存の変更 ${totalChanges}`}><span className="ag-full">未保存の変更</span><span className="ag-brief">未保存</span> {totalChanges}</span> : savedMessage ? <span className="saved-msg" role="status" title={savedMessage}>{savedMessage}</span> : null}
        <button type="button" className="tb-btn ag-undo" disabled={!state.history.length} aria-label="元に戻す" title="1つ前に戻す (Ctrl+Z)" onClick={undo}>↶ <span className="tb-label">元に戻す</span></button>
        {dirty && <button type="button" className="tb-btn" aria-label="変更を破棄" title="未保存の変更をすべて捨てます" onClick={() => void discardAll()}><span className="ag-full">変更を破棄</span><span className="ag-brief">破棄</span></button>}
        <button type="button" className="tb-btn primary" disabled={!dirty || busy || conflicts.length > 0 || reloadNeeded} onClick={() => setConfirm(true)}>{busy ? "保存中…" : "保存"}</button>
      </div>
    </header>
    {(failures.length > 0 || restoreNote || conflicts.length > 0 || reloadNeeded) && <div className="am-notes">
      {(conflicts.length > 0 || reloadNeeded) && <div>{reloadNeeded ? "保存後に最新を読み込めませんでした。再読み込みしてください。" : "別のタブでチームが変更されました。最新を読み直してから再編集してください。"} <button type="button" className="tb-btn" onClick={() => void (async () => { try { const fresh = await reload(); setState(current => ({ draft: { ...current.draft, teams: [...current.draft.teams.filter(team => !conflicts.includes(team.id) && !savedTeamIds.current.includes(team.id) && (fresh.teams.some(t => t.id === team.id) || !team.updated_at)), ...fresh.teams.filter(team => conflicts.includes(team.id) || savedTeamIds.current.includes(team.id))] }, history: [] })); setConflicts([]); setReloadNeeded(false); setFailures([]); } catch { setReloadNeeded(true); } })()}>最新を読み直す</button></div>}
      {restoreNote && <p role="status">▲ {restoreNote} <button type="button" className="linkbtn" onClick={() => setRestoreNote("")}>閉じる</button></p>}
      {failures.length > 0 && <div role="alert" className="ag-failures"><b>保存できなかった項目があります（ほかは保存しました）。下書きに残しています。</b><ul>{failures.map((item, index) => <li key={index}>{item.agent} の{item.item}: {item.reason}</li>)}</ul></div>}
    </div>}
    <div className="am-body">
      {showMap ? <div className="ag-canvas-wrap" ref={wrap}>
        {narrow && <button type="button" className="tb-btn ag-back-list" onClick={() => setNarrowMap(false)}>一覧に戻る</button>}
        <AgentGraphCanvas layout={layout} groups={groups} collapsed={collapsed} boxes={boxes} edges={edges} implicit={implicit} selected={selection} selectedEdge={selectedEdge} matches={matches} edgeMode={edgeMode} ownerLabel={isMine ? "あなた（持ち主）" : data.users[ownerId] ?? "持ち主"} focusKey={focusKey} panelOpen={!!panel} active={active}
          onToggleGroup={toggleGroup} onSelect={value => select(value)} onSelectEdge={setSelectedEdge} onConnect={onConnect} onRemoveEdge={onRemoveEdge} onMoveToGroup={onMoveToGroup} />
        {list.length === 0 && <p className="ag-empty">この持ち主の Agent はありません。</p>}
        {retiredCount > 0 && <p className="ag-retired">退職 {retiredCount} 件は表示していません</p>}
      </div> : <AgentGraphList onSelectTeam={groupId => select({ type: "team", id: groupId }, false, true)} groups={groups} boxes={boxes} edges={edges} collapsed={collapsed} onToggle={toggleGroup} onSelect={id => select({ type: "agent", id })} onShowMap={() => setNarrowMap(true)} />}
      {panel && <AgentMapInspector kind={panel.kind} status={panel.status} sheet={narrow} onClose={closePanel}>{panel.content}</AgentMapInspector>}
      {toast && <div className="toast" role="status" key={toast.id}><span>{toast.message}{toast.warning && <span className="ag-toast-warn">▲ {toast.warning}</span>}</span>
        {toast.action && <button type="button" className="ag-toast-action" onClick={() => { const run = toast.action!.run; setToast(null); run(); }}>{toast.action.label}</button>}
        {toast.undoable && state.history.length > 0 && <button type="button" onClick={() => { undo(); setToast(null); }}>元に戻す</button>}</div>}
      {confirm && <div className="pop savepop ag-savepop" role="dialog" aria-label="保存の確認">
        <h5>保存すると、次のとおり変わります（{changes.length} 件）</h5>
        <ul>{changes.map(group => <li key={group.id}><b>{group.title}</b><ul>{group.items.map(item => <li key={item}>{item}</li>)}</ul>{group.warnings.map(item => <p key={item} className="hint ag-warn">▲ {item}</p>)}</li>)}</ul>
        <p className="hint">実行中の仕事は、いまの版を使い続けます。</p>
        <div className="act"><button type="button" className="tb-btn primary" disabled={busy} onClick={() => void save()}>{busy ? "保存中…" : "保存する"}</button><button type="button" className="tb-btn" onClick={() => setConfirm(false)}>やめる</button></div>
      </div>}
    </div>
    {sel && promptOpen && <PromptEditor agent={sel} newBase={draft.created.find(item => item.id === sel.id)?.base} revision={revisionOf(sel.id)} edit={draft.edits[sel.id]} onClose={() => setPromptOpen(false)} onApply={patch => {
      const base = draft.edits[sel.id];
      const texts = Object.keys(patch.texts ?? {}).length ? patch.texts : undefined;
      if (!texts && !base?.texts) return;
      edit(sel.id, { texts, textBase: patch.textBase, textRevision: patch.textRevision });
      changed(texts ? `${sel.name} の指示文を図に反映しました（保存で新しい版になります）` : `${sel.name} の指示文の変更を取り消しました`);
    }} />}
    {sel && toolsOpen && <ToolsEditor agent={sel} onClose={() => setToolsOpen(false)} onApply={toolIds => { edit(sel.id, { toolIds }); changed(`${sel.name} の道具を変えました`); }} />}
    {addOpen && <AddAgentDialog teams={draft.teams} owners={owners} defaultOwner={data.me?.id ?? ""} sources={list} onClose={() => setAddOpen(false)} onAdd={value => void addAgent(value)} />}
  </div>;
}
