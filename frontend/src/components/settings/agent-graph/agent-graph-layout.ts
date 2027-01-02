/**
 * Agent Map の 4 ゾーン組織図レイアウト（素の計算）。
 *
 * あなた → AoiDots（窓口）→ AoiDots 直属（秘書・司書・統括）→ 統括の配下のチーム（3 列グリッド）→ 共有の役割 ＆ チーム未所属
 * すべての組織線は滑らかな 3 次ベジェ曲線（Cubic Bezier）で出力し、直角の配線は使わない。
 */
import type { MapGroup } from "./agent-graph-model";

export const OWNER_NODE_ID = "__owner__";
export const UNASSIGNED_DROP_ID = "g:unassigned";

export const NODE_W = 236;
export const NODE_H = 100;
export const FRONT_NODE_H = 112;
export const OWNER_H = 44;
export const TEAM_W = 336;
export const LEADER_W = 312;
export const LEADER_H = 82;
export const MEMBER_W = 144;
export const MEMBER_H = 30;
export const SIDE_W = 272;
export const SIDE_NODE_W = 244;
export const SIDE_NODE_H = 98;
export const COLLAPSED_H = 40;

const ZONE_TOP_Y = 6;
const CONTENT_TOP_Y = 40;
const PAD_X = 14;
const PAD_TOP = 26;
const PAD_BOTTOM = 14;
const GAP = 14;
const TEAM_GAP_X = 24;
const TEAM_GAP_Y = 24;
const MEMBER_GAP_X = 6;
const MEMBER_GAP_Y = 6;
const SIDE_GAP_Y = 24;

export type Rect = { x: number; y: number; width: number; height: number };
export type GroupBox = Rect & { id: string; collapsed: boolean; cols: number };
export type ZoneCaption = { id: string; x: number; y: number; title: string; badge: string };
export type OrgEdgeKind = "owner" | "direct" | "hierarchy" | "member";
export type OrgEdge = {
  id: string;
  source: string;
  target: string;
  path: string;
  color: string;
  kind: OrgEdgeKind;
  teamId?: string;
  label?: string;
  labelX?: number;
  labelY?: number;
};
export type LayoutExtra = Rect & {
  groupId: string;
  agentId?: string;
  more?: number;
  collapse?: boolean;
  label?: string;
  kind: "ref" | "more" | "less" | "empty";
};
export type GraphLayout = {
  owner: Rect | null;
  zones: ZoneCaption[];
  groups: GroupBox[];
  nodes: Map<string, Rect>;
  compactNodes: Set<string>;
  extras: Map<string, LayoutExtra>;
  orgEdges: OrgEdge[];
  unassignedDropRect: Rect | null;
  width: number;
  height: number;
};

const r = (value: number) => Math.round(value * 10) / 10;

/** 滑らかな 3 次ベジェ曲線（Cubic Bezier）。水平（h）または垂直（v）。 */
export function cubicBezier(x1: number, y1: number, x2: number, y2: number, dir: "h" | "v" = "h"): string {
  if (dir === "v") {
    const dy = Math.max(24, Math.abs(y2 - y1) * 0.5);
    return `M ${r(x1)} ${r(y1)} C ${r(x1)} ${r(y1 + dy)}, ${r(x2)} ${r(y2 - dy)}, ${r(x2)} ${r(y2)}`;
  }
  const dx = Math.max(36, Math.abs(x2 - x1) * 0.48);
  return `M ${r(x1)} ${r(y1)} C ${r(x1 + dx)} ${r(y1)}, ${r(x2 - dx)} ${r(y2)}, ${r(x2)} ${r(y2)}`;
}

export const groupCols = (count: number, maxCols = 4) => {
  if (count <= 3) return 1;
  if (count <= 8) return Math.min(2, maxCols);
  if (count <= 16) return Math.min(3, maxCols);
  return maxCols;
};

function sideBoxSize(count: number, collapsed: boolean, maxCols: number, hasGuide: boolean) {
  const cols = groupCols(count, maxCols);
  const rows = Math.max(1, Math.ceil(Math.max(1, count) / cols));
  const width = cols === 1 ? SIDE_W : PAD_X * 2 + cols * SIDE_NODE_W + (cols - 1) * GAP;
  const guideH = hasGuide ? 46 : 0;
  const height = collapsed ? COLLAPSED_H : PAD_TOP + rows * SIDE_NODE_H + (rows - 1) * GAP + PAD_BOTTOM + guideH;
  return { cols, width, height };
}

type TeamSlot =
  | { kind: "leader"; id: string; x: number; y: number; width: number; height: number }
  | { kind: "member"; id: string; x: number; y: number; width: number; height: number }
  | { kind: "extra"; id: string; x: number; y: number; width: number; height: number; extraKind: LayoutExtra["kind"]; agentId?: string; more?: number; collapse?: boolean; label?: string };

function layoutTeamBox(group: MapGroup, collapsed: boolean, expanded: boolean) {
  if (collapsed) {
    return { cols: 1, width: TEAM_W, height: COLLAPSED_H, slots: [] as TeamSlot[], memberRowYs: [] as number[] };
  }
  const leader = group.leaderId;
  const rolesOf = (id: string) => group.assignments.find(a => a.agentId === id)?.roles ?? [];
  const members = group.members.filter(id => id !== leader);
  const checks = members.filter(id => rolesOf(id).some(role => role.role === "reviewer" || role.role === "verifier"));
  const workers = members.filter(id => !checks.includes(id));
  const refs = group.references.filter(a => a.agentId !== leader);

  const inlineCap = refs.length > 0 ? 3 : 4;
  const canFold = workers.length > inlineCap;
  const shownWorkers = !expanded && canFold ? workers.slice(0, inlineCap) : workers;
  const hiddenCount = workers.length - shownWorkers.length;

  const slots: TeamSlot[] = [];
  let y = 20;

  if (leader && group.members.includes(leader)) {
    slots.push({ kind: "leader", id: leader, x: 12, y, width: LEADER_W, height: LEADER_H });
    y += LEADER_H + 12;
  } else if (leader && group.references.some(a => a.agentId === leader)) {
    slots.push({ kind: "extra", id: `ref:${group.id}:${leader}`, x: 12, y, width: LEADER_W, height: MEMBER_H, extraKind: "ref", agentId: leader });
    y += MEMBER_H + 12;
  } else {
    y = 24;
  }

  const pillStartX = 30;
  type PillItem =
    | { kind: "member"; id: string }
    | { kind: "extra"; id: string; extraKind: LayoutExtra["kind"]; agentId?: string; more?: number; collapse?: boolean; label?: string };
  const pills: PillItem[] = [
    ...shownWorkers.map(id => ({ kind: "member" as const, id })),
    ...(hiddenCount > 0 ? [{ kind: "extra" as const, id: `more:${group.id}`, extraKind: "more" as const, more: hiddenCount }] : []),
    ...checks.map(id => ({ kind: "member" as const, id })),
    ...refs.map(ref => ({ kind: "extra" as const, id: `ref:${group.id}:${ref.agentId}`, extraKind: "ref" as const, agentId: ref.agentId })),
    ...(expanded && canFold ? [{ kind: "extra" as const, id: `less:${group.id}`, extraKind: "less" as const, collapse: true }] : []),
  ];

  const memberRowYs: number[] = [];
  if (pills.length === 0) {
    slots.push({
      kind: "extra",
      id: `empty:${group.id}`,
      x: pillStartX,
      y,
      width: TEAM_W - pillStartX - 12,
      height: MEMBER_H,
      extraKind: "empty",
      label: leader ? "リーダー専任（メンバーをここへドラッグ）" : "メンバーをここへドラッグ",
    });
    y += MEMBER_H + 12;
  } else {
    const cols = 2;
    pills.forEach((pill, index) => {
      const col = index % cols;
      const row = Math.floor(index / cols);
      const px = pillStartX + col * (MEMBER_W + MEMBER_GAP_X);
      const py = y + row * (MEMBER_H + MEMBER_GAP_Y);
      if (col === 0) memberRowYs.push(py + MEMBER_H / 2);
      if (pill.kind === "member") {
        slots.push({ kind: "member", id: pill.id, x: px, y: py, width: MEMBER_W, height: MEMBER_H });
      } else {
        slots.push({
          kind: "extra",
          id: pill.id,
          x: px,
          y: py,
          width: MEMBER_W,
          height: MEMBER_H,
          extraKind: pill.extraKind,
          agentId: pill.agentId,
          more: pill.more,
          collapse: pill.collapse,
          label: pill.label,
        });
      }
    });
    const rows = Math.ceil(pills.length / cols);
    y += rows * MEMBER_H + (rows - 1) * MEMBER_GAP_Y + 12;
  }

  return { cols: 2, width: TEAM_W, height: Math.max(194, y), slots, memberRowYs };
}

/** 4 ゾーン構成（窓口 → 直属 → チーム 3 列グリッド → 共有の役割 ＆ チーム未所属）を算出する。 */
export function layoutGraph(
  groups: MapGroup[],
  collapsed: Set<string>,
  aspect = 2.2,
  expanded = new Set<string>(),
): GraphLayout {
  const nodes = new Map<string, Rect>();
  const compactNodes = new Set<string>();
  const extras = new Map<string, LayoutExtra>();
  const boxes: GroupBox[] = [];
  const zones: ZoneCaption[] = [];
  const orgEdges: OrgEdge[] = [];

  if (groups.length === 0) {
    return { owner: null, zones, groups: boxes, nodes, compactNodes, extras, orgEdges, unassignedDropRect: null, width: 1, height: 1 };
  }

  const entryGroup = groups.find(g => g.kind === "entry") ?? null;
  const directGroup = groups.find(g => g.kind === "direct") ?? null;
  const teamGroups = groups.filter(g => g.kind === "user");
  const sharedGroup = groups.find(g => g.kind === "shared") ?? null;
  const unassignedGroup = groups.find(g => g.kind === "unassigned") ?? null;
  const inactiveGroup = groups.find(g => g.kind === "inactive") ?? null;

  let cursorX = 24;
  let maxX = 24;
  let maxY = 480;
  let owner: Rect | null = null;

  // ── Zone 1: 窓口（あなた ⇅ AoiDots） ──
  const entryId = entryGroup?.members[0] ?? null;
  if (entryGroup && entryGroup.members.length > 0) {
    zones.push({ id: "zone:entry", x: cursorX, y: ZONE_TOP_Y, title: "窓口", badge: "直接対話" });
    owner = { x: cursorX, y: 82, width: NODE_W, height: OWNER_H };
    let ey = 174;
    entryGroup.members.forEach((id, idx) => {
      const rect: Rect = { x: cursorX, y: ey, width: NODE_W, height: FRONT_NODE_H };
      nodes.set(id, rect);
      if (idx === 0 && owner) {
        const cx = owner.x + owner.width / 2;
        const sy = owner.y + owner.height;
        const ty = rect.y;
        orgEdges.push({
          id: `org:owner:${id}`,
          source: OWNER_NODE_ID,
          target: id,
          path: cubicBezier(cx, sy, cx, ty, "v"),
          color: "var(--map-sel)",
          kind: "owner",
          label: "⇅ 会話",
          labelX: cx,
          labelY: (sy + ty) / 2,
        });
      }
      ey += FRONT_NODE_H + 18;
    });
    maxX = Math.max(maxX, cursorX + NODE_W);
    maxY = Math.max(maxY, ey + 180); // 左下の凡例領域ぶんの余白
    cursorX += NODE_W + 52;
  }

  // ── Zone 2: AoiDots 直属（秘書・司書・統括） ──
  const commanderId = directGroup?.commanderId ?? null;
  if (directGroup && directGroup.members.length > 0) {
    const entryName = entryGroup ? "AoiDots 直属" : "直属";
    zones.push({ id: "zone:direct", x: cursorX, y: ZONE_TOP_Y, title: entryName, badge: `${directGroup.members.length} 役` });
    const staffIds = directGroup.members.filter(id => id !== commanderId);
    let dy = CONTENT_TOP_Y;
    for (const id of staffIds) {
      nodes.set(id, { x: cursorX, y: dy, width: NODE_W, height: NODE_H });
      dy += NODE_H + 22;
    }
    if (commanderId) {
      const cmdY = staffIds.length > 0 ? Math.max(dy + 40, 344) : 204;
      nodes.set(commanderId, { x: cursorX, y: cmdY, width: NODE_W, height: FRONT_NODE_H });
      dy = cmdY + FRONT_NODE_H + 22;
    }
    const frontRect = entryId ? nodes.get(entryId) : undefined;
    if (frontRect && entryId) {
      const total = directGroup.members.length;
      directGroup.members.forEach((id, idx) => {
        const targetRect = nodes.get(id);
        if (!targetRect) return;
        const sy = total === 1 ? frontRect.y + frontRect.height / 2 : frontRect.y + 28 + (idx * (frontRect.height - 56)) / (total - 1);
        orgEdges.push({
          id: `org:direct:${entryId}>${id}`,
          source: entryId,
          target: id,
          path: cubicBezier(frontRect.x + frontRect.width, sy, targetRect.x, targetRect.y + targetRect.height / 2, "h"),
          color: "var(--map-sel)",
          kind: "direct",
        });
      });
    }
    maxX = Math.max(maxX, cursorX + NODE_W);
    maxY = Math.max(maxY, dy);
    cursorX += NODE_W + 60;
  }

  // ── Zone 3: 統括の配下 — チーム（3 列グリッド） ──
  const teamStartX = cursorX;
  if (teamGroups.length > 0) {
    const teamCols = teamGroups.length <= 2 ? teamGroups.length : aspect < 1.35 ? 2 : 3;
    zones.push({
      id: "zone:teams",
      x: teamStartX,
      y: ZONE_TOP_Y,
      title: commanderId ? `統括の配下 — ${teamGroups.length} チーム` : `チーム — ${teamGroups.length}`,
      badge: "リーダー → メンバー",
    });

    const sized = teamGroups.map(group => ({
      group,
      collapsed: collapsed.has(group.id),
      ...layoutTeamBox(group, collapsed.has(group.id), expanded.has(group.id)),
    }));

    const rows: (typeof sized)[] = [];
    for (let i = 0; i < sized.length; i += teamCols) rows.push(sized.slice(i, i + teamCols));

    const placedTeams: { item: (typeof sized)[number]; col: number; box: GroupBox }[] = [];
    let ty = CONTENT_TOP_Y;
    rows.forEach((rowItems) => {
      const rowHeight = Math.max(...rowItems.map(item => item.height));
      let tx = teamStartX;
      rowItems.forEach((item, colIndex) => {
        const height = item.collapsed ? COLLAPSED_H : rowHeight;
        const box: GroupBox = { id: item.group.id, x: tx, y: ty, width: item.width, height, cols: item.cols, collapsed: item.collapsed };
        boxes.push(box);
        placedTeams.push({ item, col: colIndex, box });

        for (const slot of item.slots) {
          const rect: Rect = { x: box.x + slot.x, y: box.y + slot.y, width: slot.width, height: slot.height };
          if (slot.kind === "leader") {
            nodes.set(slot.id, rect);
          } else if (slot.kind === "member") {
            nodes.set(slot.id, rect);
            compactNodes.add(slot.id);
          } else {
            extras.set(slot.id, {
              ...rect,
              groupId: item.group.id,
              agentId: slot.agentId,
              more: slot.more,
              collapse: slot.collapse,
              label: slot.label,
              kind: slot.extraKind,
            });
          }
        }
        tx += item.width + TEAM_GAP_X;
      });
      maxX = Math.max(maxX, tx - TEAM_GAP_X);
      ty += rowHeight + TEAM_GAP_Y;
    });
    maxY = Math.max(maxY, ty);

    // 統括 → 各チーム（すべて滑らかな Cubic Bezier）
    const cmdRect = commanderId ? nodes.get(commanderId) : undefined;
    if (cmdRect && commanderId) {
      const total = placedTeams.length;
      placedTeams.forEach(({ item, col, box }, idx) => {
        const g = item.group;
        const sx = cmdRect.x + cmdRect.width;
        const sy = total === 1 ? cmdRect.y + cmdRect.height / 2 : cmdRect.y + 18 + (idx * (cmdRect.height - 36)) / (total - 1);
        const tx = box.x;
        const tyPos = box.collapsed ? box.y + box.height / 2 : box.y + Math.min(58, box.height / 2);
        let path: string;
        if (col === 0) {
          path = cubicBezier(sx, sy, tx, tyPos, "h");
        } else {
          // 2 列目・3 列目へは行間チャネルを滑らかに弧を描いて繋ぐ
          const laneY = Math.max(18, box.y - 16);
          const c1x = sx + 64 + col * 32;
          const c2x = tx - 64;
          path = `M ${r(sx)} ${r(sy)} C ${r(c1x)} ${r(laneY)}, ${r(c2x)} ${r(laneY)}, ${r(tx)} ${r(tyPos)}`;
        }
        const targetId = box.collapsed ? box.id : g.leaderId && nodes.has(g.leaderId) ? g.leaderId : box.id;
        orgEdges.push({
          id: `org:team:${commanderId}>${box.id}`,
          source: commanderId,
          target: targetId,
          path,
          color: g.color,
          kind: "hierarchy",
          teamId: g.id,
        });
      });
    }

    // チーム内: リーダー → メンバー領域（チーム色の滑らかな曲線ブランチ）
    for (const { item, box } of placedTeams) {
      if (box.collapsed) continue;
      const g = item.group;
      const leaderId = g.leaderId;
      const leaderRect = leaderId ? nodes.get(leaderId) ?? extras.get(`ref:${g.id}:${leaderId}`) : undefined;
      if (!leaderId || !leaderRect || item.memberRowYs.length === 0) continue;
      const bx1 = leaderRect.x + 14;
      const by1 = leaderRect.y + leaderRect.height;
      const bx2 = box.x + 28;
      item.memberRowYs.forEach((relMidY, rowIdx) => {
        const by2 = box.y + relMidY;
        const path = `M ${r(bx1)} ${r(by1)} C ${r(bx1)} ${r(Math.min(by2, by1 + 26))}, ${r(bx1 + 2)} ${r(by2)}, ${r(bx2)} ${r(by2)}`;
        orgEdges.push({
          id: `org:branch:${g.id}:${rowIdx}`,
          source: leaderId,
          target: box.id,
          path,
          color: g.color,
          kind: "member",
          teamId: g.id,
        });
      });
    }

    cursorX = maxX + 44;
  }

  // ── Zone 4: 共有の役割 ＆ チーム未所属 ＆ 停止中 ──
  const sideGroups = [sharedGroup, unassignedGroup, inactiveGroup].filter((g): g is MapGroup => g !== null);
  let sideY = CONTENT_TOP_Y;
  const sideX = cursorX;
  if (sideGroups.length > 0) {
    zones.push({
      id: "zone:side",
      x: sideX,
      y: ZONE_TOP_Y,
      title: "共有の役割 ＆ 未所属",
      badge: "自動グループなし",
    });
  }

  for (const group of sideGroups) {
    const isCollapsed = collapsed.has(group.id);
    const maxCols = group.kind === "shared" ? 2 : aspect >= 1.8 ? 4 : 3;
    const hasGuide = group.kind === "unassigned" && !isCollapsed && group.members.length <= 3;
    const size = sideBoxSize(group.members.length, isCollapsed, maxCols, hasGuide);
    const box: GroupBox = { id: group.id, x: sideX, y: sideY, width: size.width, height: size.height, cols: size.cols, collapsed: isCollapsed };
    boxes.push(box);
    if (!isCollapsed) {
      group.members.forEach((id, idx) => {
        const col = idx % box.cols;
        const row = Math.floor(idx / box.cols);
        nodes.set(id, {
          x: box.x + PAD_X + col * (SIDE_NODE_W + GAP),
          y: box.y + PAD_TOP + row * (SIDE_NODE_H + GAP),
          width: SIDE_NODE_W,
          height: SIDE_NODE_H,
        });
      });
    }
    maxX = Math.max(maxX, box.x + box.width);
    sideY += box.height + SIDE_GAP_Y;
    maxY = Math.max(maxY, sideY);
  }

  const unassignedDropRect: Rect | null = unassignedGroup
    ? null
    : { x: sideX, y: sideY, width: SIDE_W, height: 112 };

  return {
    owner,
    zones,
    groups: boxes,
    nodes,
    compactNodes,
    extras,
    orgEdges,
    unassignedDropRect,
    width: Math.max(maxX + 20, 360),
    height: Math.max(maxY + 12, 480),
  };
}

export type Side = "left" | "right" | "top" | "bottom";
export type EdgeEnds = { sx: number; sy: number; source: Side; tx: number; ty: number; target: Side; backward: boolean };
/**
 * Where a line leaves and enters the boxes, by direction: to a box on the right it leaves the right side and enters the
 * left one; to a box on the left (a backward line) it leaves the left side and enters the right one; within a column it
 * goes between the bottom and the top. So a line never runs across the two boxes it joins. `offset` keeps the two
 * lines of a mutual pair apart.
 */
export function edgeEnds(s: Rect, t: Rect, offset = 0): EdgeEnds {
  const scy = s.y + s.height / 2, tcy = t.y + t.height / 2;
  if (t.x >= s.x + s.width + 4) return { sx: s.x + s.width, sy: scy - offset, source: "right", tx: t.x, ty: tcy - offset, target: "left", backward: false };
  if (t.x + t.width <= s.x - 4) return { sx: s.x, sy: scy + offset, source: "left", tx: t.x + t.width, ty: tcy + offset, target: "right", backward: true };
  const scx = s.x + s.width / 2, tcx = t.x + t.width / 2;
  if (tcy >= scy) return { sx: scx - offset, sy: s.y + s.height, source: "bottom", tx: tcx - offset, ty: t.y, target: "top", backward: false };
  return { sx: scx + offset, sy: s.y, source: "top", tx: tcx + offset, ty: t.y + t.height, target: "bottom", backward: true };
}

/** The box (an Agent) under a point of the map, for the end of a drawn line. */
export function boxAt(layout: GraphLayout, ids: Iterable<string>, x: number, y: number): string | null {
  for (const id of ids) {
    const rect = layout.nodes.get(id);
    if (rect && x >= rect.x && x <= rect.x + rect.width && y >= rect.y && y <= rect.y + rect.height) return id;
  }
  return null;
}

/** The group whose frame holds the point (for dropping a box into a team or the unassigned tray). */
export function groupAt(layout: GraphLayout, x: number, y: number, includeUnassignedDrop = false): string | null {
  const hit = layout.groups.find(box => x >= box.x && x <= box.x + box.width && y >= box.y && y <= box.y + box.height);
  if (hit) return hit.id;
  if (includeUnassignedDrop && layout.unassignedDropRect) {
    const drop = layout.unassignedDropRect;
    if (x >= drop.x && x <= drop.x + drop.width && y >= drop.y && y <= drop.y + drop.height) return UNASSIGNED_DROP_ID;
  }
  return null;
}
