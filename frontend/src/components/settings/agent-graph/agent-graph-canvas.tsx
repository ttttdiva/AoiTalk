"use client";

import "@xyflow/react/dist/style.css";
import { Background, BackgroundVariant, BaseEdge, EdgeLabelRenderer, getBezierPath, Handle, MarkerType, Position, ReactFlow, ReactFlowProvider, useInternalNode, useReactFlow, type Edge, type EdgeProps, type InternalNode, type Node, type NodeChange, type NodeProps } from "@xyflow/react";
import { memo, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { ProviderMark } from "@/components/chat/chat-model-picker";
import { useAppColorMode } from "@/components/settings/agent-map/agent-map-canvas";
import { boxAt, edgeEnds, groupAt, layoutGraph, NODE_H, NODE_W, OWNER_NODE_ID, UNASSIGNED_DROP_ID, type GraphLayout, type Side } from "./agent-graph-layout";
import type { DirectRole, GraphEdge, MapGroup } from "./agent-graph-model";

export type EdgeMode = "both" | "org" | "delegate";

/** `own`: the Agent's own model (この Agent だけの指定); otherwise the model of the global rules (全体の決まり). */
export type ModelChip = { providerId: string; providerLabel: string; name: string; effort: string | null; tag: { label: string; tone: string } | null; own: boolean; /** Replaces the hover text (e.g. the 成人向けチーム's whole order). */ title?: string };
export type AgentCardKind = "frontdesk" | "staff" | "commander" | "leader" | "member" | "shared" | "unassigned";
export type AgentBox = {
  id: string; name: string; summary: string; model: ModelChip | null;
  /** After the first route of an Agent with its own routes: 「＋3 ／ 予備 5」 and the whole order. */
  more?: { label: string; title: string } | null;
  state: string; stateWord: string;
  /** any: 誰にでも / legacy: 旧い版で誰にでも / lock: 固定 / none: 依頼できない */
  scope: "any" | "legacy" | "lock" | "none" | "list"; listCount: number; dirty: boolean; isNew: boolean;
  cardKind?: AgentCardKind;
  concurrency?: string | null;
};
type AgentData = AgentBox & {
  roles: string[];
  labels: string[];
  uses: number;
  compact: boolean;
  directRole: DirectRole | null;
  dim: boolean;
  hl: boolean;
  selected: boolean;
  matched: boolean;
};
type TeamData = {
  group: MapGroup;
  collapsed: boolean;
  selected: boolean;
  dropping: boolean;
  dropHint: string;
  showGuide: boolean;
  onToggle: () => void;
};
type ExtraData = {
  label: string;
  role: string;
  roleLabels: string[];
  kind: "ref" | "more" | "less" | "empty";
  teamColor: string;
  selected: boolean;
  onClick: () => void;
};
type OwnerData = { label: string; initial: string };
type ZoneData = { title: string; badge: string };
type FlowNode =
  | Node<AgentData, "agent">
  | Node<TeamData, "team">
  | Node<ExtraData, "extra">
  | Node<OwnerData, "owner">
  | Node<ZoneData, "zone">;

type EdgeData = {
  path?: string;
  kind: "org" | "delegate" | "shared" | "implicit";
  inert: boolean;
  mutual: boolean;
  hl: boolean;
  dim: boolean;
  selected: boolean;
  label?: string;
  labelX?: number;
  labelY?: number;
  onRemove?: () => void;
  count?: number;
};
type FlowEdge = Edge<EdgeData, "relation">;

const ROLE_JA: Record<string, string> = { leader: "リーダー", worker: "作業", reviewer: "レビュー", verifier: "検証" };

const OwnerNode = memo(function OwnerNode({ data }: NodeProps<Node<OwnerData, "owner">>) {
  return (
    <div className="ag-owner-pill" data-testid="agent-graph-owner">
      <span className="ag-owner-avatar" aria-hidden="true">{data.initial}</span>
      <span>{data.label}</span>
      <Handle type="source" position={Position.Bottom} className="ag-shared-handle" isConnectable={false} />
    </div>
  );
});

const ZoneNode = memo(function ZoneNode({ data }: NodeProps<Node<ZoneData, "zone">>) {
  return (
    <div className="ag-zone-cap">
      <span>{data.title}</span>
      <span className="ag-zone-sub">{data.badge}</span>
    </div>
  );
});

const AgentNode = memo(function AgentNode({ data }: NodeProps<Node<AgentData, "agent">>) {
  const kind = data.cardKind ?? "member";
  const roleTag = kind === "frontdesk"
    ? <span className="ag-role front">窓口</span>
    : kind === "commander"
      ? <span className="ag-role cmd">直属・統括</span>
      : kind === "staff"
        ? <span className="ag-role staff">直属</span>
        : kind === "unassigned" && !data.roles.length
          ? <span className="ag-role unassigned">未所属</span>
          : null;

  const badge = data.scope === "any" ? <span className="ag-scope any" title="自分の Agent なら誰にでも依頼できる">誰にでも</span>
    : data.scope === "legacy" ? <span className="ag-scope any" title="旧い版のため、誰にでも依頼できる">誰にでも（旧い版）</span>
    : data.scope === "lock" ? <span className="ag-scope lock" title="依頼先は固定（自分の Agent なら誰にでも）">🔒 誰にでも</span>
    : data.scope === "list" && data.listCount ? <span className="ag-scope list" title="線でつないだ相手に依頼できる">→ {data.listCount}</span> : null;

  if (data.compact) {
    const roleSummary = [...data.roles.map(role => ROLE_JA[role] ?? role), ...data.labels].join("・");
    const modelSummary = data.model ? `・${data.model.name}` : "";
    return (
      <div
        className={`ag-node is-compact${data.selected ? " is-selected" : ""}${data.dim ? " is-dim" : ""}${data.hl ? " is-hl" : ""}${data.state !== "active" ? " is-off" : ""}${data.matched ? " is-match" : ""}${data.isNew ? " is-new" : ""}`}
        data-testid="agent-graph-node"
        data-agent-id={data.id}
        title={`${data.name}${roleSummary ? `（${roleSummary}${modelSummary}）` : modelSummary ? `（${modelSummary.slice(1)}）` : ""}`}
      >
        <Handle type="target" position={Position.Left} className="ag-handle in" isConnectableStart={false} />
        <div className="ag-compact-row">
          <span className={`ag-dot ${data.state}`} title={data.stateWord} aria-label={data.stateWord} />
          <span className="ag-name" title={data.name}>{data.name}</span>
          {data.dirty && <span className="ag-dirty" title="未保存の変更" />}
          {data.labels.slice(0, 1).map(label => <span className="ag-label" title={label} key={label}>{label}</span>)}
          {data.roles.filter(role => role !== "worker").map(role => <span className={`ag-role ${role}`} key={role}>{ROLE_JA[role] ?? role}</span>)}
        </div>
        <Handle type="source" position={Position.Right} className="ag-handle out" title="ここから相手へドラッグすると、依頼できる線を引きます" />
      </div>
    );
  }

  return (
    <div
      className={`ag-node${kind === "frontdesk" ? " is-frontdesk" : ""}${kind === "commander" ? " is-commander" : ""}${data.selected ? " is-selected" : ""}${data.dim ? " is-dim" : ""}${data.hl ? " is-hl" : ""}${data.state !== "active" ? " is-off" : ""}${data.matched ? " is-match" : ""}${data.isNew ? " is-new" : ""}`}
      data-testid="agent-graph-node"
      data-agent-id={data.id}
    >
      <Handle type="target" position={Position.Left} className="ag-handle in" isConnectableStart={false} />
      <div className="ag-t">
        <span className={`ag-dot ${data.state}`} title={data.stateWord} aria-label={data.stateWord} />
        <span className="ag-name" title={data.name}>{data.name}</span>
        {data.dirty && <span className="ag-dirty" title="未保存の変更" />}
        {data.roles.map(role => <span className={`ag-role ${role}`} key={role}>{ROLE_JA[role] ?? role}</span>)}
        {data.roles.length > 1 && <span className="ag-role">兼任</span>}
        {!data.roles.length && roleTag}
        {!data.roles.length && (kind !== "frontdesk" || data.scope === "lock") && badge}
      </div>
      <div className="ag-detail">
        {data.uses > 0 && <span className="ag-uses">{data.uses} チームで使用</span>}
        {data.labels.map(label => <span className="ag-label" title={label} key={label}>{label}</span>)}
        <span className="ag-s" title={data.summary}>{data.summary || (data.isNew ? "新しい Agent（保存すると作られます）" : "役割の要約はまだありません")}</span>
      </div>
      <div className="ag-chip-row">
        {data.model ? (
          <>
            <div
              className={`ag-chip ${data.model.own ? "own" : "inherit"}${data.model.providerId === "specialty" ? " nsfw" : ""}`}
              data-model-source={data.model.own ? "agent" : "global"}
              title={data.model.title ?? `${data.model.providerLabel} · ${data.model.name}${data.model.effort ? `（${data.model.effort}）` : ""}${data.model.own ? "（この Agent だけの指定）" : "（全体の決まりから）"}`}
            >
              <ProviderMark id={data.model.providerId} label={data.model.providerLabel} className="size-4 text-[9px]" />
              <span className="ag-chip-name">{data.model.name}</span>
              {data.model.effort && <span className="ag-chip-eff">{data.model.effort}</span>}
              {data.model.tag && <span className={`ag-tag ${data.model.tag.tone}`}>{data.model.tag.label}</span>}
            </div>
            {data.model.own && data.more && <span className="ag-chip-more" data-testid="agent-route-more" title={data.more.title}>{data.more.label}</span>}
          </>
        ) : (
          <div className="ag-chip none" data-model-source="global">モデルは全体の決まりから</div>
        )}
        {data.concurrency && <span className="ag-chip-cap" title="同時実行上限">{data.concurrency}</span>}
      </div>
      <Handle type="source" position={Position.Right} className="ag-handle out" title="ここから相手へドラッグすると、依頼できる線を引きます" />
    </div>
  );
});

const TeamNode = memo(function TeamNode({ data }: NodeProps<Node<TeamData, "team">>) {
  const { group } = data;
  const count = new Set([...group.members, ...group.references.map(ref => ref.agentId)]).size;
  const kindCls = group.kind === "shared" ? " is-shared" : group.kind === "unassigned" ? " is-unassigned" : group.kind === "inactive" ? " is-inactive" : "";
  return (
    <div
      className={`ag-team${kindCls}${data.collapsed ? " collapsed" : ""}${data.selected ? " is-selected" : ""}${data.dropping ? " is-drop" : ""}`}
      style={{ ["--c" as string]: group.color }}
      data-testid="agent-graph-team"
      data-group-kind={group.kind}
    >
      <Handle type="target" position={Position.Left} className="ag-shared-handle" isConnectable={false} />
      <div className="ag-team-head">
        <button type="button" className="ag-fold nodrag" aria-expanded={!data.collapsed} aria-label={`${group.name}を${data.collapsed ? "開く" : "畳む"}`} onClick={event => { event.stopPropagation(); data.onToggle(); }}>
          {data.collapsed ? "▸" : "▾"}
        </button>
        <span className="ag-team-name">{group.name}</span>
        <span className="ag-team-note">· {count}</span>
      </div>
      {data.dropping && <div className="ag-team-drop-hint">{data.dropHint}</div>}
      {data.showGuide && !data.collapsed && (
        <div className="ag-unassigned-guide">未所属はここへ集約。チーム枠へドラッグして所属させられます。</div>
      )}
      <Handle type="source" position={Position.Right} className="ag-shared-handle" isConnectable={false} />
    </div>
  );
});

const SIDE: Record<Side, Position> = { left: Position.Left, right: Position.Right, top: Position.Top, bottom: Position.Bottom };
const rectOf = (node: InternalNode) => ({ x: node.internals.positionAbsolute.x, y: node.internals.positionAbsolute.y, width: node.measured.width ?? node.width ?? NODE_W, height: node.measured.height ?? node.height ?? NODE_H });

/** すべての線を滑らかな 3 次ベジェ曲線で描画する。 */
function RelationEdge(props: EdgeProps<FlowEdge>) {
  const source = useInternalNode(props.source);
  const target = useInternalNode(props.target);
  const data = props.data!;
  if (data.path) {
    return (
      <>
        <BaseEdge path={data.path} markerEnd={props.markerEnd} style={props.style} interactionWidth={0} />
        {data.label && data.labelX != null && data.labelY != null && (
          <EdgeLabelRenderer>
            <div className="ag-conv-badge nodrag nopan" style={{ transform: `translate(-50%, -50%) translate(${data.labelX}px, ${data.labelY}px)` }}>
              {data.label}
            </div>
          </EdgeLabelRenderer>
        )}
      </>
    );
  }
  if (!source || !target) return null;
  const ends = edgeEnds(rectOf(source), rectOf(target), data.mutual ? 7 : 0);
  const [path, x, y] = getBezierPath({ sourceX: ends.sx, sourceY: ends.sy, sourcePosition: SIDE[ends.source], targetX: ends.tx, targetY: ends.ty, targetPosition: SIDE[ends.target] });
  return (
    <>
      <BaseEdge path={path} markerEnd={props.markerEnd} style={props.style} interactionWidth={data.kind === "implicit" ? 0 : 14} />
      {(data.selected && data.onRemove) || (data.count ?? 0) > 1 ? (
        <EdgeLabelRenderer>
          <div className="ag-edge-label nodrag nopan" style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}>
            {(data.count ?? 0) > 1 && <span className="ag-edge-count">{data.count}</span>}
            {data.selected && data.onRemove && <button type="button" className="ag-edge-remove" aria-label="この線を外す" onClick={data.onRemove}>✕ 外す</button>}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
}

const ExtraNode = memo(function ExtraNode({ data }: NodeProps<Node<ExtraData, "extra">>) {
  if (data.kind === "empty") return <div className="ag-team-empty">{data.label}</div>;
  const cls = data.kind === "ref" ? `ag-extra is-ref${data.selected ? " is-selected" : ""}` : data.kind === "more" || data.kind === "less" ? "ag-extra is-more" : "ag-extra";
  return (
    <div className="ag-extra-wrap" style={{ ["--c" as string]: data.teamColor }}>
      {data.kind === "ref" && <Handle type="source" position={Position.Right} className="ag-shared-handle" isConnectable={false} />}
      <button type="button" className={`${cls} nodrag`} onClick={event => { event.stopPropagation(); data.onClick(); }}>
        {data.role && data.kind === "ref" && <span className={`ag-role ${data.role}`}>{ROLE_JA[data.role] ?? data.role}</span>}
        {data.roleLabels.slice(0, 1).map(label => <span className="ag-label" title={label} key={label}>{label}</span>)}
        <span className="ag-extra-name" title={data.label}>{data.label}</span>
      </button>
    </div>
  );
});

const nodeTypes = { agent: AgentNode, team: TeamNode, extra: ExtraNode, owner: OwnerNode, zone: ZoneNode };
const edgeTypes = { relation: RelationEdge };

export type GraphCanvasProps = {
  layout: GraphLayout;
  groups: MapGroup[];
  collapsed: Set<string>;
  boxes: Map<string, AgentBox>;
  edges: GraphEdge[];
  /** Implicit targets of the selected `誰にでも` Agent (drawn faint, only while it is selected). */
  implicit: string[];
  selected: { type: "agent" | "team"; id: string } | null;
  selectedEdge: string | null;
  matches: Set<string>;
  /** 表示する線の切り替え: 両方 / 組織の線 / 依頼の線 */
  edgeMode?: EdgeMode;
  ownerLabel?: string;
  /** Changing it centres the selected box (search, list → map). */
  focusKey: number;
  panelOpen: boolean;
  /** False while the view is hidden: the keys (Delete) are not taken. */
  active?: boolean;
  onToggleGroup: (id: string) => void;
  onSelect: (value: { type: "agent" | "team"; id: string } | null) => void;
  onSelectEdge: (id: string | null) => void;
  onConnect: (source: string, target: string) => void;
  onRemoveEdge: (edge: GraphEdge) => void;
  onMoveToGroup: (agentId: string, groupId: string) => void;
};

export function AgentGraphCanvas(props: GraphCanvasProps) {
  return <ReactFlowProvider><CanvasBody {...props} /></ReactFlowProvider>;
}

function CanvasBody({
  layout: parentLayout,
  groups,
  collapsed,
  boxes,
  edges,
  implicit,
  selected,
  selectedEdge,
  matches,
  edgeMode = "both",
  ownerLabel = "あなた（持ち主）",
  focusKey,
  panelOpen,
  active = true,
  onToggleGroup,
  onSelect,
  onSelectEdge,
  onConnect,
  onRemoveEdge,
  onMoveToGroup,
}: GraphCanvasProps) {
  const { setCenter, getViewport, zoomIn, zoomOut, screenToFlowPosition } = useReactFlow();
  const colorMode = useAppColorMode();
  const container = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);
  const [viewport, setViewport] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const el = container.current;
    if (!el) return;
    const update = () => setViewport({ width: el.clientWidth, height: el.clientHeight });
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const layout = useMemo(
    () => layoutGraph(
      groups,
      collapsed,
      viewport.width ? Math.max(200, viewport.width - (panelOpen ? 372 : 0)) / Math.max(200, viewport.height - 30) : parentLayout.width / Math.max(1, parentLayout.height),
      expanded,
    ),
    [groups, collapsed, parentLayout, expanded, viewport, panelOpen],
  );
  const [drag, setDrag] = useState<{ id: string; x: number; y: number; width: number; height: number } | null>(null);
  const [connecting, setConnecting] = useState(false);
  const groupOf = useMemo(() => new Map(groups.flatMap(group => group.members.map(id => [id, group] as const))), [groups]);
  const selectedId = selected?.type === "agent" ? selected.id : null;
  const neighbours = useMemo(() => {
    if (!selectedId) return null;
    const set = new Set<string>([selectedId, ...implicit]);
    edges.forEach(edge => {
      if (edge.source === selectedId) set.add(edge.target);
      if (edge.target === selectedId) set.add(edge.source);
    });
    for (const line of layout.orgEdges) {
      if (line.source === selectedId) set.add(line.target);
      if (line.target === selectedId) set.add(line.source);
    }
    for (const group of groups) {
      if (group.leaderId === selectedId) {
        group.members.forEach(id => set.add(id));
        group.references.forEach(ref => set.add(ref.agentId));
      } else if (group.members.includes(selectedId) && group.leaderId) {
        set.add(group.leaderId);
      } else if (group.references.some(ref => ref.agentId === selectedId)) {
        if (group.leaderId) set.add(group.leaderId);
      }
    }
    return set;
  }, [selectedId, edges, implicit, layout.orgEdges, groups]);

  /** A member of a collapsed group is drawn as its group. */
  const visual = (id: string) => {
    const group = groupOf.get(id);
    return group && collapsed.has(group.id) ? group.id : id;
  };

  const showOrg = edgeMode === "both" || edgeMode === "org";
  const showDel = edgeMode === "both" || edgeMode === "delegate";
  const showUnassignedDrop = !!drag && !!layout.unassignedDropRect && groupOf.get(drag.id)?.kind === "user";

  const nodes: FlowNode[] = [];
  const dropGroup = drag ? groupAt(layout, drag.x + drag.width / 2, drag.y + drag.height / 2, showUnassignedDrop) : null;

  for (const zone of layout.zones) {
    nodes.push({
      id: zone.id,
      type: "zone",
      position: { x: zone.x, y: zone.y },
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      zIndex: 0,
      data: { title: zone.title, badge: zone.badge },
    });
  }

  if (layout.owner) {
    nodes.push({
      id: OWNER_NODE_ID,
      type: "owner",
      position: { x: layout.owner.x, y: layout.owner.y },
      width: layout.owner.width,
      height: layout.owner.height,
      draggable: false,
      selectable: false,
      connectable: false,
      focusable: false,
      zIndex: 2,
      data: { label: ownerLabel, initial: ownerLabel.slice(0, 1) || "あ" },
    });
  }

  for (const box of layout.groups) {
    const group = groups.find(item => item.id === box.id);
    if (!group) continue;
    const isDropTarget = !!drag && dropGroup === box.id && groupOf.get(drag.id)?.id !== box.id && !group.locked && (group.kind === "user" || group.kind === "unassigned");
    nodes.push({
      id: box.id,
      type: "team",
      position: { x: box.x, y: box.y },
      width: box.width,
      height: box.height,
      draggable: false,
      selectable: false,
      connectable: false,
      zIndex: 0,
      ariaLabel: `${group.name}、${new Set([...group.members, ...group.references.map(ref => ref.agentId)]).size} 件`,
      data: {
        group,
        collapsed: box.collapsed,
        selected: selected?.type === "team" && selected.id === box.id,
        dropping: isDropTarget,
        dropHint: group.kind === "unassigned" ? "チームから外して未所属へ戻す" : `「${group.name}」チームへ所属させる`,
        showGuide: group.kind === "unassigned" && group.members.length <= 3,
        onToggle: () => onToggleGroup(box.id),
      },
    });
  }

  // 未所属 0 件のときにチームメンバーをドラッグ中だけ現れるドロップ受け皿
  if (showUnassignedDrop && layout.unassignedDropRect) {
    const dropRect = layout.unassignedDropRect;
    const placeholderGroup: MapGroup = {
      id: UNASSIGNED_DROP_ID,
      kind: "unassigned",
      name: "チーム未所属",
      note: "ここへドロップでチームから外す",
      color: "#64748b",
      members: [],
      locked: false,
      assignments: [],
      references: [],
      leaderId: null,
      relations: [],
    };
    nodes.push({
      id: UNASSIGNED_DROP_ID,
      type: "team",
      position: { x: dropRect.x, y: dropRect.y },
      width: dropRect.width,
      height: dropRect.height,
      draggable: false,
      selectable: false,
      connectable: false,
      zIndex: 0,
      ariaLabel: "チーム未所属（ドロップで外す）",
      data: {
        group: placeholderGroup,
        collapsed: false,
        selected: false,
        dropping: dropGroup === UNASSIGNED_DROP_ID,
        dropHint: "チームから外して未所属へ戻す",
        showGuide: true,
        onToggle: () => {},
      },
    });
  }

  boxes.forEach((box, id) => {
    const rect = layout.nodes.get(id);
    if (!rect) return;
    const group = groupOf.get(id);
    const position = drag?.id === id ? { x: drag.x, y: drag.y } : { x: rect.x, y: rect.y };
    const compact = layout.compactNodes.has(id);
    const roles = [...new Set(group?.assignments.find(a => a.agentId === id)?.roles.map(r => r.role) ?? [])];
    const labels = [...new Set(group?.assignments.find(a => a.agentId === id)?.roles.map(r => r.label).filter((label): label is string => !!label) ?? [])];
    const directRole = group?.directRoles?.[id] ?? null;
    const derivedKind: AgentCardKind = box.cardKind
      ?? (group?.kind === "entry" ? "frontdesk"
        : directRole === "commander" ? "commander"
        : group?.kind === "direct" ? "staff"
        : group?.kind === "shared" ? "shared"
        : group?.kind === "unassigned" ? "unassigned"
        : group?.leaderId === id ? "leader"
        : "member");
    nodes.push({
      id,
      type: "agent",
      position,
      width: rect.width,
      height: rect.height,
      zIndex: drag?.id === id ? 20 : 2,
      draggable: !group?.locked,
      ariaLabel: `${box.name}、${box.stateWord}`,
      data: {
        ...box,
        cardKind: derivedKind,
        compact,
        directRole,
        roles,
        labels,
        uses: group?.kind === "shared" ? new Set(group.assignments.find(a => a.agentId === id)?.teamIds ?? []).size : 0,
        selected: selectedId === id,
        dim: !!neighbours && !neighbours.has(id),
        hl: !!neighbours && neighbours.has(id) && selectedId !== id,
        matched: matches.has(id),
      },
    });
  });

  for (const [id, extra] of layout.extras) {
    const group = groups.find(g => g.id === extra.groupId);
    const assignment = group?.references.find(a => a.agentId === extra.agentId);
    const label = extra.kind === "empty"
      ? (extra.label ?? "")
      : extra.kind === "more"
        ? `+ ほか ${extra.more} 名を開く`
        : extra.kind === "less"
          ? "メンバーを折りたたむ"
          : `${boxes.get(extra.agentId ?? "")?.name ?? "（不明な Agent）"} ↗`;
    nodes.push({
      id,
      type: "extra",
      position: { x: extra.x, y: extra.y },
      width: extra.width,
      height: extra.height,
      draggable: false,
      selectable: false,
      zIndex: 2,
      data: {
        kind: extra.kind,
        label,
        role: assignment?.roles[0]?.role ?? "",
        roleLabels: [...new Set(assignment?.roles.map(r => r.label).filter((lbl): lbl is string => !!lbl) ?? [])],
        teamColor: group?.color ?? "var(--map-sel)",
        selected: !!extra.agentId && selectedId === extra.agentId,
        onClick: () => {
          if (extra.kind === "more") setExpanded(current => new Set([...current, extra.groupId]));
          else if (extra.kind === "less") setExpanded(current => { const next = new Set(current); next.delete(extra.groupId); return next; });
          else if (extra.agentId) onSelect({ type: "agent", id: extra.agentId });
        },
      },
    });
  }

  const flowEdges: FlowEdge[] = [];
  const merged = new Map<string, FlowEdge>();

  // 1. 組織の線（すべて滑らかな 3 次ベジェ曲線・実線）
  if (showOrg) {
    for (const line of layout.orgEdges) {
      const isRel = !selectedId
        || selectedId === line.source
        || selectedId === line.target
        || (!!line.teamId && groupOf.get(selectedId)?.id === line.teamId);
      const stroke = line.kind === "hierarchy"
        ? (selectedId && isRel ? line.color : "var(--map-edge)")
        : line.color;
      const strokeWidth = line.kind === "owner"
        ? 2.2
        : line.kind === "direct"
          ? (selectedId && isRel ? 2.4 : 1.9)
          : line.kind === "hierarchy"
            ? (selectedId && isRel ? 2.2 : 1.4)
            : 1.5;
      const opacity = selectedId
        ? (isRel ? 0.92 : 0.14)
        : (line.kind === "hierarchy" ? 0.58 : line.kind === "member" ? 0.68 : 0.88);
      flowEdges.push({
        id: line.id,
        source: line.source,
        target: line.target,
        type: "relation",
        selectable: false,
        focusable: false,
        zIndex: 1,
        style: { stroke, strokeWidth, opacity },
        data: {
          path: line.path,
          kind: "org",
          inert: false,
          mutual: false,
          hl: !!selectedId && isRel,
          dim: !!selectedId && !isRel,
          selected: false,
          label: line.label,
          labelX: line.labelX,
          labelY: line.labelY,
        },
      });
    }
  }

  // 2. 共有の参照（点線・選択時に強調）
  if (edgeMode !== "delegate" && selectedId && groups.some(group => group.kind === "shared" && group.members.includes(selectedId))) {
    const target = visual(selectedId);
    const sharedRect = layout.nodes.get(target) ?? layout.groups.find(box => box.id === target);
    if (sharedRect) {
      for (const group of groups) {
        if (!group.references.some(ref => ref.agentId === selectedId)) continue;
        const entry = [...layout.extras].find(([, ref]) => ref.groupId === group.id && ref.agentId === selectedId);
        const source = collapsed.has(group.id) ? group.id : entry?.[0];
        const ref = collapsed.has(group.id) ? layout.groups.find(box => box.id === group.id) : entry?.[1];
        if (!source || !ref || source === target) continue;
        const sx = ref.x + ref.width;
        const sy = ref.y + ref.height / 2;
        const tx = sharedRect.x;
        const ty = sharedRect.y + sharedRect.height / 2;
        const dx = Math.max(80, Math.abs(tx - sx) * 0.45);
        flowEdges.push({
          id: `shared:${group.id}:${selectedId}`,
          source,
          target,
          type: "relation",
          selectable: false,
          focusable: false,
          zIndex: 1,
          style: { stroke: group.color || "var(--map-sel)", strokeWidth: 1.8, strokeDasharray: "2 4", opacity: 0.9 },
          data: { path: `M${sx} ${sy} C${sx + dx} ${sy} ${tx - dx} ${ty} ${tx} ${ty}`, kind: "shared", inert: false, mutual: false, hl: true, dim: false, selected: false },
        });
      }
    }
  }

  // 3. 依頼できる線（破線＋矢印、delegate 道具なしは点線＋グレー）
  if (showDel) {
    for (const edge of edges) {
      const source = visual(edge.source);
      const target = visual(edge.target);
      if (source === target) continue;
      const hl = !!selectedId && (edge.source === selectedId || edge.target === selectedId);
      const outgoing = hl && edge.source === selectedId;
      const isSelected = selectedEdge === edge.id;
      const key = source !== edge.source || target !== edge.target ? `m:${source}>${target}` : edge.id;
      const existing = merged.get(key);
      if (existing) {
        existing.data!.count = (existing.data!.count ?? 1) + 1;
        existing.data!.hl ||= hl;
        continue;
      }
      const color = isSelected
        ? "var(--map-sel)"
        : outgoing
          ? "var(--ag-out)"
          : hl
            ? "var(--ag-in)"
            : edge.inert
              ? "var(--t-neutral)"
              : edgeMode === "delegate"
                ? "var(--ag-out)"
                : "var(--map-edge)";
      const dash = edge.inert ? "2 4" : "6 4";
      const opacity = selectedId ? (hl ? 0.96 : 0.14) : (edgeMode === "delegate" ? 0.78 : 0.5);
      const item: FlowEdge = {
        id: key,
        source,
        target,
        type: "relation",
        selectable: key === edge.id,
        focusable: key === edge.id,
        zIndex: 1,
        markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
        style: { stroke: color, strokeWidth: isSelected ? 2.8 : hl ? 2.3 : 1.5, strokeDasharray: dash, opacity },
        ariaLabel: `${boxes.get(edge.source)?.name ?? "依頼元"} から ${boxes.get(edge.target)?.name ?? "相手"} へ依頼できる`,
        data: { kind: "delegate", inert: edge.inert, mutual: edge.mutual, hl, dim: !!selectedId && !hl, selected: isSelected, count: 1, onRemove: key === edge.id ? () => onRemoveEdge(edge) : undefined },
      };
      merged.set(key, item);
      flowEdges.push(item);
    }
    if (selectedId) {
      for (const target of implicit) {
        const to = visual(target);
        if (to === selectedId) continue;
        const key = `i:${selectedId}>${to}`;
        if (merged.has(key)) continue;
        const item: FlowEdge = {
          id: key,
          source: selectedId,
          target: to,
          type: "relation",
          selectable: false,
          focusable: false,
          zIndex: 1,
          markerEnd: { type: MarkerType.ArrowClosed, color: "var(--ag-out)", width: 12, height: 12 },
          style: { stroke: "var(--ag-out)", strokeWidth: 1.3, strokeDasharray: "2 4", opacity: 0.55 },
          data: { kind: "implicit", inert: false, mutual: false, hl: true, dim: false, selected: false },
        };
        merged.set(key, item);
        flowEdges.push(item);
      }
    }
  }

  // Fit on open and on a new arrangement; never below a readable size (the map can be moved instead).
  const fit = () => {
    const el = container.current;
    if (!el) return;
    const width = Math.max(200, el.clientWidth - (panelOpen ? 372 : 0));
    const height = Math.max(200, el.clientHeight - 24);
    const zoom = Math.max(0.15, Math.min(1, width / (layout.width + 20), height / (layout.height + 24)));
    void setCenter(layout.width / 2 + (panelOpen ? 186 / zoom : 0), layout.height / 2, { zoom, duration: 0 });
  };
  const layoutKey = `${layout.width}x${layout.height}|${layout.groups.length}|${panelOpen}|${viewport.width}x${viewport.height}`;
  const fitted = useRef("");
  useEffect(() => {
    if (ready && active && fitted.current !== layoutKey) {
      fitted.current = layoutKey;
      window.setTimeout(fit, 0);
    }
  });
  useEffect(() => {
    if (!ready || !selected || focusKey === 0) return;
    const rect = selected.type === "agent"
      ? layout.nodes.get(selected.id) ?? layout.groups.find(box => box.id === groupOf.get(selected.id)?.id)
      : layout.groups.find(box => box.id === selected.id);
    if (!rect) return;
    const zoom = Math.max(getViewport().zoom, 0.85);
    const shift = panelOpen && container.current ? Math.min(190, container.current.clientWidth / 4) / zoom : 0;
    void setCenter(rect.x + rect.width / 2 + shift, rect.y + Math.min(rect.height, 240) / 2, { zoom, duration: 200 });
    // Only a new focus request moves the view.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusKey, ready]);

  const onNodesChange = (changes: NodeChange<FlowNode>[]) => {
    for (const change of changes) {
      if (change.type !== "position" || !boxes.has(change.id)) continue;
      if (change.dragging && change.position) {
        const rect = layout.nodes.get(change.id);
        setDrag({ id: change.id, x: change.position.x, y: change.position.y, width: rect?.width ?? NODE_W, height: rect?.height ?? NODE_H });
      }
    }
  };

  const removeRef = useRef<() => boolean>(() => false);
  useEffect(() => {
    removeRef.current = () => {
      const edge = selectedEdge ? edges.find(item => item.id === selectedEdge) : undefined;
      if (!edge) return false;
      onRemoveEdge(edge);
      return true;
    };
  });
  useEffect(() => {
    if (!active || !selectedEdge) return;
    const key = (event: globalThis.KeyboardEvent) => {
      if ((event.key !== "Delete" && event.key !== "Backspace") || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (target && (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) || target.isContentEditable || target.closest("[role=dialog], [role=menu], [role=listbox]"))) return;
      if (removeRef.current()) event.preventDefault();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [active, selectedEdge]);

  const endConnection = (event: MouseEvent | TouchEvent, from: string | undefined) => {
    setConnecting(false);
    if (!from || !boxes.has(from)) return;
    const point = "changedTouches" in event ? event.changedTouches[0] : event;
    if (!point) return;
    const at = screenToFlowPosition({ x: point.clientX, y: point.clientY });
    const target = boxAt(layout, boxes.keys(), at.x, at.y);
    if (target && target !== from) onConnect(from, target);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
    const node = target.closest<HTMLElement>(".react-flow__node");
    if (node && (event.key === "Enter" || event.key === " ") && boxes.has(node.dataset.id ?? "")) {
      event.preventDefault();
      onSelect({ type: "agent", id: node.dataset.id! });
    }
  };

  return (
    <div ref={container} className={`ag-canvas${connecting ? " ag-connecting" : ""}`} role="application" aria-label="Agent Map の図。箱の右の丸から相手へドラッグすると依頼できる線を引きます。線を選んで Delete で外します。" onKeyDown={onKeyDown}>
      <ReactFlow<FlowNode, FlowEdge>
        nodes={nodes}
        edges={flowEdges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onInit={() => setReady(true)}
        onNodesChange={onNodesChange}
        onNodeDragStop={(_, node) => {
          const current = drag;
          setDrag(null);
          if (!current || node.type !== "agent") return;
          const allowUnassigned = !!layout.unassignedDropRect && groupOf.get(node.id)?.kind === "user";
          const target = groupAt(layout, current.x + current.width / 2, current.y + current.height / 2, allowUnassigned);
          if (target && target !== groupOf.get(node.id)?.id) onMoveToGroup(node.id, target);
        }}
        onNodeClick={(_, node) => {
          if (node.type === "agent") onSelect({ type: "agent", id: node.id });
          else if (node.type === "team" && node.id !== UNASSIGNED_DROP_ID) onSelect({ type: "team", id: node.id });
          onSelectEdge(null);
        }}
        onEdgeClick={(_, edge) => { if (edge.selectable !== false) onSelectEdge(edge.id); }}
        onPaneClick={() => { onSelect(null); onSelectEdge(null); }}
        onConnectStart={() => setConnecting(true)}
        onConnectEnd={(event, state) => endConnection(event, state.fromNode?.id)}
        isValidConnection={connection => connection.source !== connection.target && boxes.has(connection.source) && boxes.has(connection.target)}
        connectionLineStyle={{ stroke: "var(--ag-out)", strokeWidth: 2, strokeDasharray: "6 4" }}
        connectionRadius={0}
        nodesFocusable
        edgesFocusable
        nodesConnectable
        elementsSelectable={false}
        selectNodesOnDrag={false}
        deleteKeyCode={null}
        selectionKeyCode={null}
        multiSelectionKeyCode={null}
        zoomOnDoubleClick={false}
        minZoom={0.15}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
        colorMode={colorMode}
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1.3} color="var(--map-dot)" bgColor="var(--map-canvas)" />
      </ReactFlow>
      <div className="ctrls" role="group" aria-label="表示の拡大縮小">
        <button type="button" aria-label="拡大" onClick={() => void zoomIn({ duration: 0 })}>＋</button>
        <button type="button" aria-label="縮小" onClick={() => void zoomOut({ duration: 0 })}>−</button>
        <button type="button" aria-label="全体を表示" onClick={fit}>⌖</button>
      </div>
      <aside className="ag-legend-card" aria-label="凡例">
        <div className="ag-legend-title">線の見分け方（すべて曲線）</div>
        <div className="ag-lg-row">
          <svg className="ag-lg-svg" viewBox="0 0 32 12" aria-hidden="true">
            <path d="M1 9 C11 9, 21 3, 31 3" fill="none" stroke="var(--map-sel)" strokeWidth="2" strokeLinecap="round" />
          </svg>
          <span><b>所属・直属</b>（実線・チーム色）</span>
        </div>
        <div className="ag-lg-row">
          <svg className="ag-lg-svg" viewBox="0 0 32 12" aria-hidden="true">
            <path d="M1 9 C11 9, 21 3, 27 3" fill="none" stroke="var(--ag-out)" strokeWidth="1.8" strokeDasharray="5 3" strokeLinecap="round" />
            <path d="M25 0.5 L31 3 L25 5.5 Z" fill="var(--ag-out)" />
          </svg>
          <span><b>依頼できる</b>（破線矢印・delegate）</span>
        </div>
        <div className="ag-lg-row">
          <svg className="ag-lg-svg" viewBox="0 0 32 12" aria-hidden="true">
            <path d="M1 9 C11 9, 21 3, 31 3" fill="none" stroke="#5b8fb9" strokeWidth="1.5" strokeDasharray="2 3" strokeLinecap="round" />
          </svg>
          <span><b>共有の参照</b>（点線・選択時に強調）</span>
        </div>
        <div className="ag-lg-hint">
          ・未所属カードを<b>チーム枠へドラッグ</b>で所属<br />
          ・カード右端の <b className="ag-lg-dot">●</b> をドラッグで依頼線を追加<br />
          ・線を選んで <b>Delete</b> または「✕ 外す」で解除
        </div>
      </aside>
    </div>
  );
}
