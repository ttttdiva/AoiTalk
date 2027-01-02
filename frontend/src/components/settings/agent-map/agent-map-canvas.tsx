"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";


import "@xyflow/react/dist/style.css";
import { Background, BackgroundVariant, MarkerType, ReactFlow, ReactFlowProvider, useReactFlow, type Viewport } from "@xyflow/react";
import { useEffect, useEffectEvent, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { fitAgentMap, layoutAgentMap, type MapLane, type MapRect, type MapVariant } from "./agent-map-layout";
import { agentMapEdgeTypes, agentMapNodeTypes, type AgentMapFlowEdge, type AgentMapFlowNode } from "./agent-map-nodes";
import { roles, tiers, type ExecutorState, type ExecutorStateKey, type Role, type Tier } from "./agent-map-model";
import { StateIcon, StatePill } from "./agent-map-status";

export type AgentMapSelection =
  | { type: "executor"; id: string }
  | { type: "route"; role: Role; tier: Tier; index: number }
  | { type: "lane"; role: Role }
  | { type: "entry"; id: "chat" | "task" }
  | { type: "specialty"; member?: string }
  | { type: "fallback"; id: "agents" | "roles" | "pool" };
type PillState = Pick<ExecutorState, "key" | "tone" | "word">;
export type MapEntries = { chat: { model: string; sub: string; state: PillState }; task: { enabled: boolean; detail: string; approval: string } };
export type MapSpecialty = { members: { id: string; label: string; state: PillState; inTeam: boolean; sub: string; /** Hover text of the note (the local model's state, the full DeepInfra note). */ title?: string }[]; /** DeepInfra (従量課金) after the members. */ paidFallback: boolean; usable: boolean; agents: string };
export type MapFallbacks = { agents: string; roles: string };

/**
 * 「GPT-6 Luna（medium）」: when the card is narrow the model name is cut with an ellipsis, but the effort part
 * 「（medium）」 and what follows it stay whole.
 */
export function ModelLine({ text }: { text: string }) {
  const match = /^(.*?)(（[^）]*）.*)$/.exec(text);
  if (!match) return <div className="s">{text}</div>;
  return <div className="s split" title={text}><span className="s-name">{match[1]}</span><span className="s-eff">{match[2]}</span></div>;
}

export function selectionNodeId(selection: AgentMapSelection | null): string | null {
  if (!selection) return null;
  switch (selection.type) {
    case "route": return `route:${selection.role}:${selection.tier}:${selection.index}`;
    case "lane": return `lane:${selection.role}`;
    case "entry": return `entry:${selection.id}`;
    case "specialty": return `spec:${selection.member ?? "team"}`;
    case "fallback": return `fallback:${selection.id}`;
    default: return null;
  }
}

export type AgentMapCanvasProps = {
  lanes: MapLane[];
  entries: MapEntries;
  specialty: MapSpecialty;
  fallbacks: MapFallbacks;
  selection: AgentMapSelection | null;
  /** Changing this value fits the whole map again (difficulty, view, size). */
  fitKey: string;
  panelOpen: boolean;
  /** Narrow screens: tap to select, no side column. */
  compact?: boolean;
  onSelect: (selection: AgentMapSelection | null) => void;
};

const routeLabel = (role: Role, tier: Tier, index: number) => `${roles[role]}・${tiers[tier]}の ${index + 1} 番目`;

function CanvasBody(props: AgentMapCanvasProps) {
  const { lanes, entries, specialty, fallbacks, selection, fitKey, panelOpen, compact = false, onSelect } = props;
  const flow = useReactFlow();
  const { setViewport, getViewport, zoomIn, zoomOut } = flow;
  const container = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);
  // The arrangement chosen by the last fit (fallbacks below or beside the stages, and how far the rows stretch).
  const [arrangement, setArrangement] = useState<{ variant: MapVariant; width: number } | null>(null);
  const specialtyCount = specialty.members.length;
  const scene = useMemo(() => layoutAgentMap(lanes, { ...arrangement, specialtyCount }), [lanes, arrangement, specialtyCount]);
  const colorMode = useAppColorMode();
  // Fitting only runs on open, difficulty/view changes and resizes (not on every edit).
  const fitNow = () => {
    const el = container.current;
    if (!el || !el.clientWidth || !el.clientHeight) return;
    const result = fitAgentMap(lanes, el.clientWidth, el.clientHeight, { allowSide: !compact, specialtyCount });
    setArrangement({ variant: result.variant, width: result.width });
    void setViewport(result.viewport);
  };
  const fit = useEffectEvent(fitNow);
  useEffect(() => { if (ready) fit(); }, [ready, fitKey]);
  useEffect(() => {
    const el = container.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let last = `${el.clientWidth}x${el.clientHeight}`;
    const observer = new ResizeObserver(() => { const size = `${el.clientWidth}x${el.clientHeight}`; if (size !== last) { last = size; fit(); } });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const selectedExecutor = selection?.type === "executor" ? selection.id : null;
  const selectedId = selectionNodeId(selection);
  const rects = new Map<string, MapRect>();
  const selections = new Map<string, AgentMapSelection>();
  const nodes: AgentMapFlowNode[] = [];
  const edges: AgentMapFlowEdge[] = [];
  const add = (id: string, rect: MapRect, content: ReactNode, className: string, options: { selection?: AgentMapSelection; label?: string; z?: number; interactive?: boolean; testId?: string; extraClass?: string; focusable?: boolean } = {}) => {
    rects.set(id, rect);
    if (options.selection) selections.set(id, options.selection);
    const focusable = options.focusable ?? !!options.selection;
    nodes.push({
      id, type: "agentMap", position: { x: rect.x, y: rect.y }, width: rect.width, height: rect.height,
      style: { width: rect.width, height: rect.height, pointerEvents: options.interactive === false ? "none" : undefined },
      data: { content, className: `${className}${selectedId === id ? " is-selected" : ""}`, testId: options.testId },
      className: options.extraClass, focusable, draggable: false, selectable: false, connectable: false, deletable: false,
      ariaLabel: options.label, ariaRole: focusable ? "button" : undefined, zIndex: options.z ?? 2,
    });
  };
  const dim = (match: boolean | null) => selectedExecutor ? (match ? " is-hl" : " is-dim") : "";

  scene.labels.forEach(label => add(label.id, label.rect, label.text, "band-label", { interactive: false, z: 1 }));
  // 入口
  add("entry:chat", scene.entries.chat, <>
    <div className="k">全体の既定のモデル <StatePill state={entries.chat.state} /></div>
    <div className="t">{entries.chat.model}</div>
    <div className="s">{entries.chat.sub}</div>
  </>, `n card${dim(false)}`, { selection: { type: "entry", id: "chat" }, label: `全体の既定のモデル、${entries.chat.model}` });
  add("entry:task", scene.entries.task, <>
    <div className="k">TASK の自動着手 <StatePill state={entries.task.enabled ? { key: "ready", tone: "ready", word: "オン" } : { key: "off", tone: "neutral", word: "オフ" }} /></div>
    <div className="t">{entries.task.detail}</div>
    <div className="s">作業中の確認：{entries.task.approval}</div>
  </>, `n card${dim(false)}`, { selection: { type: "entry", id: "task" }, label: `Task の自動着手、${entries.task.enabled ? "オン" : "オフ"}、${entries.task.detail}` });
  // 専門チームの枠
  const sp = scene.specialty;
  add("spec:frame", sp.frame, null, "frame-box", { interactive: false, z: 0 });
  add("spec:title", { x: sp.title.x, y: sp.title.y, width: 728, height: 20 }, <>成人向け（NSFW）チーム{!specialty.usable && <span className="st attn"><StateIcon state="signin" /><span>使える担当なし</span></span>}<span className="badge kind">専門</span><span className="frame-desc">専門チームの担当だけで実行します</span></>, "frame-title", { interactive: false, z: 1 });
  specialty.members.forEach((member, i) => {
    const rect = sp.members[i];
    if (!rect) return;
    add(`spec:${member.id}`, rect, <>
      <div className="row"><span className="ordn">{i + 1}</span><ProviderMark id={member.id} label={member.label} className="size-4" /><span className="t">{member.label}</span><span className="ml-auto-flex"><StatePill state={member.inTeam ? member.state : { key: "off", tone: "neutral", word: "外す" }} bare /></span></div>
      <div className="s" title={member.title}>{member.sub}</div>
    </>, `n slot${member.inTeam ? "" : " off"}${dim(member.id === selectedExecutor)}`, { selection: { type: "specialty", member: member.id }, label: `成人向けチームの ${i + 1} 番目、${member.label}、${member.inTeam ? member.state.word : "チームに入れていない"}` });
  });
  add("spec:paid", sp.paid, <>最後の予備（従量課金）<br /><b>DeepInfra {specialty.paidFallback ? "使う" : "使わない"}</b></>, "share", { interactive: false, z: 1 });
  add("spec:team", { x: sp.pill.x, y: sp.pill.y, width: Math.round(24 + (4 + specialty.agents.length) * 10.6), height: 24 }, <>担当: {specialty.agents}</>, `agent-pill${dim(false)}`, { selection: { type: "specialty" }, label: `成人向けチーム、担当 ${specialty.agents}` });

  // 工程
  scene.lanes.forEach(laneLayout => {
    const lane = lanes.find(item => item.role === laneLayout.role)!;
    const warn = lane.cells.some(cell => cell.warning);
    const hasExecutor = !!selectedExecutor && lane.cells.some(cell => cell.routes.some(route => route.executor === selectedExecutor));
    add(`band:${lane.role}`, laneLayout.band, null, "lane-band", { z: 0 });
    add(`lane:${lane.role}`, laneLayout.head, <>
      <div className="k"><span className="badge kind">{lane.uses}</span>{warn && <span className="st attn"><StateIcon state="signin" /><span>候補なし</span></span>}</div>
      <div className="t">{lane.label}</div>
    </>, `n card lane-head${selectedExecutor ? hasExecutor ? " is-hl" : " is-dim" : ""}`, { selection: { type: "lane", role: lane.role }, label: `工程 ${lane.label}、${lane.uses}から選ぶ${warn ? "、候補なし" : ""}` });
    laneLayout.cells.forEach((cellLayout, ci) => {
      const cell = lane.cells[ci];
      const compactCell = lane.cells.length > 1;
      if (cellLayout.tierLabel) add(`tier:${lane.role}:${cell.tier}`, { x: cellLayout.tierLabel.x, y: cellLayout.tierLabel.y, width: 40, height: 14 }, tiers[cell.tier], "tier-lbl", { interactive: false, z: 1 });
      cellLayout.groups.forEach((group, gi) => add(`group:${lane.role}:${cell.tier}:${gi}`, group.rect, group.label ? <span className="grp-label">{group.label}</span> : null, "grp-box", { interactive: false, z: 1 }));
      if (cellLayout.empty) add(`empty:${lane.role}:${cell.tier}`, cellLayout.empty, <div className="empty-inner">▲ {cell.emptyText}</div>, "empty-cell err", { z: 2, label: cell.emptyText });
      cell.routes.forEach((route, index) => {
        const id = `route:${lane.role}:${cell.tier}:${index}`;
        const rect = cellLayout.routes[index];
        add(id, rect, <div className="slot-inner">
          <div className="row">{!compactCell && <span className="ordn">{index + 1}</span>}<ProviderMark id={route.provider ?? route.executor} label={route.label} className="size-4" /><span className="t">{route.label}</span>{compactCell && route.paid && <span className="badge warn">従量課金</span>}<span className="ml-auto-flex"><StatePill state={route.noWork ? { key: "off", tone: "neutral", word: "PC 作業不可" } : route.state} bare /></span></div>
          {!compactCell && <ModelLine text={`${route.model}${route.noWork ? " · PC 作業不可" : route.blocked ? " · 課金設定で止まる" : ""}`} />}
        </div>, `n slot auto${compactCell ? " compact" : ""}${route.reserve ? " reserve" : ""}${route.noWork ? " nowork" : ""}${route.blocked ? " blocked" : ""}${route.paid ? " paid" : ""}${dim(route.executor === selectedExecutor)}`, {
          selection: { type: "route", role: lane.role, tier: cell.tier, index },
          label: `${routeLabel(lane.role, cell.tier, index)}、${route.label}、${route.model}、${route.state.word}${route.reserve ? "、予備の段" : ""}${route.noWork ? "、PC 作業不可のため使われない" : ""}${route.blocked ? "、課金設定で止まる" : ""}`,
          extraClass: compact ? undefined : "nopan", testId: "agent-map-route",
        });
      });
    });
  });
  scene.edges.forEach(edge => edges.push({ id: edge.id, source: edge.source, target: edge.target, type: "agentPath", data: { path: edge.path, kind: edge.kind }, selectable: false, focusable: false, markerEnd: { type: MarkerType.ArrowClosed, color: "var(--map-edge)", width: 14, height: 14 }, style: { stroke: "var(--map-edge)", strokeWidth: edge.kind === "entry" ? 1.3 : 1.5, strokeDasharray: edge.kind === "entry" ? "4 3" : undefined } }));
  // 予備
  const fbItems = [{ id: "agents" as const, title: "担当ごとの経路", detail: fallbacks.agents }, { id: "roles" as const, title: "用途別の予備", detail: fallbacks.roles }, { id: "pool" as const, title: "予備の段（自動）", detail: "各工程の最後に、動くことを優先した候補" }];
  fbItems.forEach((item, i) => add(`fallback:${item.id}`, scene.fallbacks[i], <><div className="t fb-t">{item.title}</div><div className="s">{item.detail}</div></>, `n card fb${dim(false)}`, { selection: { type: "fallback", id: item.id }, label: `候補が尽きたとき、${item.title}、${item.detail}` }));

  // Selecting a node hidden behind the panel slides the map just enough (Operations Map behaviour).
  useEffect(() => {
    if (!ready || !selectedId) return;
    const rect = rects.get(selectedId);
    const el = container.current;
    if (!rect || !el) return;
    const vp = getViewport();
    const left = rect.x * vp.zoom + vp.x, right = (rect.x + rect.width) * vp.zoom + vp.x;
    const limit = el.clientWidth - (panelOpen && !compact ? 326 : 10);
    let x = vp.x;
    if (right > limit) x -= right - limit + 20;
    else if (left < 10) x += 30 - left;
    if (x !== vp.x) void setViewport({ ...vp, x });
    // rects is rebuilt each render; the selection and panel decide when to move.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, selectedId, panelOpen, compact, getViewport, setViewport]);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    const node = target.closest<HTMLElement>(".react-flow__node[tabindex]");
    if (!node) return;
    const id = node.dataset.id ?? "";
    const selected = selections.get(id);
    if (event.key === "Enter" || event.key === " ") { if (selected) { event.preventDefault(); onSelect(selected); } return; }
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key) || event.altKey) return;
    event.preventDefault();
    const from = node.getBoundingClientRect();
    const cx = from.left + from.width / 2, cy = from.top + from.height / 2;
    let best: HTMLElement | null = null, bestDistance = Infinity;
    container.current?.querySelectorAll<HTMLElement>(".react-flow__node[tabindex]").forEach(candidate => {
      if (candidate === node) return;
      const r = candidate.getBoundingClientRect();
      const dx = r.left + r.width / 2 - cx, dy = r.top + r.height / 2 - cy;
      const ok = event.key === "ArrowRight" ? dx > 8 && Math.abs(dy) < from.height : event.key === "ArrowLeft" ? dx < -8 && Math.abs(dy) < from.height : event.key === "ArrowDown" ? dy > 8 : dy < -8;
      if (!ok) return;
      const distance = Math.abs(dx) + Math.abs(dy) * 2;
      if (distance < bestDistance) { bestDistance = distance; best = candidate; }
    });
    (best as HTMLElement | null)?.focus();
  };

  return <div ref={container} className="am-canvas" role="application" aria-label="エージェント編成の図。矢印キーで選択を移動、Enter で詳細" onKeyDown={onKeyDown}>
    <ReactFlow<AgentMapFlowNode, AgentMapFlowEdge>
      nodes={nodes} edges={edges} nodeTypes={agentMapNodeTypes} edgeTypes={agentMapEdgeTypes}
      onInit={() => setReady(true)}
      onNodeClick={(_event, node) => { const next = selections.get(node.id); if (next) onSelect(next); }}
      onPaneClick={() => onSelect(null)}
      nodesFocusable nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} edgesFocusable={false}
      deleteKeyCode={null} selectionKeyCode={null} multiSelectionKeyCode={null} zoomOnDoubleClick={false}
      minZoom={.25} maxZoom={2} proOptions={{ hideAttribution: true }}
      colorMode={colorMode}
    >
      <Background variant={BackgroundVariant.Dots} gap={22} size={1.4} color="var(--map-dot)" bgColor="var(--map-canvas)" />
    </ReactFlow>
    <div className="ctrls" role="group" aria-label="表示の拡大縮小">
      <button type="button" aria-label="拡大" onClick={() => void zoomIn({ duration: 0 })}>＋</button>
      <button type="button" aria-label="縮小" onClick={() => void zoomOut({ duration: 0 })}>−</button>
      <button type="button" aria-label="全体を表示" onClick={fitNow}>⌖</button>
    </div>
    {!compact && <div className="legend" aria-label="凡例">
      {([["ready", "ready", "使える"], ["exhausted", "attn", "枠切れ"], ["signin", "attn", "要サインイン"], ["notcfg", "neutral", "未設定"], ["down", "fail", "サーバーエラー"]] as [ExecutorStateKey, string, string][]).map(([key, tone, word]) => <span key={key}><span className={`st ${tone} bare`}><StateIcon state={key} /></span>{word}</span>)}
      <span><i className="lg grp" />予備の段</span>
    </div>}
  </div>;
}

/** React Flow follows the app's own light/dark class, not a fixed dark scheme. */
export function useAppColorMode(): "light" | "dark" {
  const [mode, setMode] = useState<"light" | "dark">(() => typeof document !== "undefined" && document.documentElement.classList.contains("dark") ? "dark" : "light");
  useEffect(() => {
    const root = document.documentElement;
    const observer = new MutationObserver(() => setMode(root.classList.contains("dark") ? "dark" : "light"));
    observer.observe(root, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);
  return mode;
}

export function AgentMapCanvas(props: AgentMapCanvasProps) {  return <ReactFlowProvider><CanvasBody {...props} /></ReactFlowProvider>;
}
export type { Viewport };
