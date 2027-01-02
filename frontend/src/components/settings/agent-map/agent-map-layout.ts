import dagre from "@dagrejs/dagre";
import type { ExecutorState, Role, Tier } from "./agent-map-model";

/** Sizes in map coordinates (design §6). */
export const MAP = { headW: 156, headH: 60, slotW: 138, slotH: 50, gap: 14, rowH: 70, rowGap: 18, top: 126, laneX: 196, compareRow: 34, chipW: 120, chipH: 28, chipGap: 8, compareInset: 40, emptyW: 380, compareEmptyW: 300, entryW: 206, entryH: 88, specialtyX: 452, specialtyW: 752, specialtyH: 112, fallbackW: 260, fallbackH: 54, fallbackStep: 80, sideGap: 40, sceneTop: -30 } as const;
/** Zoom range of the fitted map. The upper bound keeps the text at a natural reading size on large monitors. */
/** Margins in pixels: the zoom buttons sit at the bottom left, the legend at the bottom right. */
export const FIT = { minZoom: .35, maxZoom: 1.25, padLeft: 52, padRight: 20, padTop: 14, padBottom: 40 } as const;

/**
 * "stack": the fallbacks sit under the stages (tall screens).
 * "side": the fallbacks sit in a column to the right of the stages (wide, short screens).
 */
export type MapVariant = "stack" | "side";
export type MapRoute = { provider?: string; executor: string; label: string; model: string; state: Pick<ExecutorState, "key" | "tone" | "word">; blocked: boolean; /** A paid (従量課金) OpenAI / OpenRouter route; the model text says so, compact cards show a badge. */ paid?: boolean; /** 作業不可 on a stage that touches files: kept in order but skipped. */ noWork?: boolean; /** The reserve stage (予備の段): tried after every main candidate. */ reserve?: boolean };
export type MapCell = { tier: Tier; routes: MapRoute[]; warning: boolean; emptyText: string; /** The uses this cell picks from, e.g. 「設計・統括」. */ uses: string };
export type MapLane = { role: Role; label: string; /** The uses of its shown cells, e.g. 「設計・統括」. */ uses: string; cells: MapCell[] };
export type MapRect = { x: number; y: number; width: number; height: number };
export type MapEdge = { id: string; source: string; target: string; path: string; kind: "next" | "flow" | "entry" };
/** `groups` frames the reserve stage (予備の段) of a cell. */
export type MapCellLayout = { tier: Tier; routes: MapRect[]; groups: { rect: MapRect; label: string }[]; empty?: MapRect; tierLabel?: { x: number; y: number } };
export type MapLaneLayout = { role: Role; band: MapRect; head: MapRect; cells: MapCellLayout[] };
export type MapScene = {
  compare: boolean; variant: MapVariant; width: number; height: number;
  /** The smallest y used by the scene (labels above the entries). */
  top: number;
  labels: { id: string; rect: MapRect; text: string }[];
  entries: { chat: MapRect; task: MapRect };
  specialty: { frame: MapRect; title: { x: number; y: number }; members: MapRect[]; paid: MapRect; pill: { x: number; y: number } };
  lanes: MapLaneLayout[];
  fallbacks: MapRect[];
  edges: MapEdge[];
};

/** Dagre gives the rank order of the stages; every card inside a row is placed deterministically. */
function laneOrder(lanes: MapLane[]): Role[] {
  const graph = new dagre.graphlib.Graph().setGraph({ rankdir: "TB" }).setDefaultEdgeLabel(() => ({}));
  ["entry", ...lanes.map(l => l.role), "fallback"].forEach(id => graph.setNode(id, { width: MAP.headW, height: MAP.headH }));
  const ids = lanes.map(l => l.role);
  const flow: [Role, Role][] = [["plan", "work_workspace"], ["plan", "work"], ["work_workspace", "review"], ["work", "review"], ["review", "return"]];
  if (ids.length) {
    graph.setEdge("entry", ids[0]);
    flow.forEach(([a, b]) => { if (ids.includes(a) && ids.includes(b)) graph.setEdge(a, b); });
    graph.setEdge(ids[ids.length - 1], "fallback");
  }
  dagre.layout(graph);
  return lanes.map((lane, index) => ({ role: lane.role, index, y: graph.node(lane.role).y as number })).sort((a, b) => a.y - b.y || a.index - b.index).map(item => item.role);
}

/**
 * Lays out the map. `width` (map units) stretches the stage rows to the right so a wide screen is
 * filled instead of leaving empty margins; it never shrinks below the natural width.
 */
export function layoutAgentMap(lanes: MapLane[], options: { variant?: MapVariant; width?: number; /** Cards in the 成人向けチーム frame (its members, from the ledger). */ specialtyCount?: number } = {}): MapScene {
  const variant = options.variant ?? "stack";
  const compare = lanes.some(lane => lane.cells.length > 1);
  const order = laneOrder(lanes);
  const sorted = order.map(role => lanes.find(lane => lane.role === role)!);
  const rowH = compare ? MAP.compareRow * 3 + 16 : MAP.rowH;
  const step = rowH + MAP.rowGap;
  const slotW = compare ? MAP.chipW : MAP.slotW, slotH = compare ? MAP.chipH : MAP.slotH, gap = compare ? MAP.chipGap : MAP.gap;
  const maxSlots = Math.max(3, ...sorted.flatMap(lane => lane.cells.map(cell => cell.routes.length)));
  const naturalBandW = Math.max(856 - MAP.laneX + 12, (compare ? MAP.compareInset : 0) + maxSlots * (slotW + gap) + 24);
  const bandX = MAP.laneX - 12;
  const sideW = variant === "side" ? MAP.sideGap + MAP.fallbackW : 0;
  const target = options.width ?? 0;
  const bandW = Math.max(naturalBandW, target - sideW - bandX);
  const bandRight = bandX + bandW;
  const width = Math.max(MAP.specialtyX + MAP.specialtyW, bandRight + sideW);
  const edges: MapEdge[] = [];
  const laneLayouts: MapLaneLayout[] = sorted.map((lane, i) => {
    const ry = MAP.top + i * step;
    const cells = lane.cells.map((cell, ti): MapCellLayout => {
      const cy = compare ? ry + ti * MAP.compareRow + 4 : ry + (rowH - slotH) / 2;
      const x0 = MAP.laneX + (compare ? MAP.compareInset : 0);
      const routes = cell.routes.map((_, idx) => ({ x: x0 + idx * (slotW + gap), y: cy, width: slotW, height: slotH }));
      const groups: MapCellLayout["groups"] = [];
      const first = cell.routes.findIndex(route => route.reserve);
      if (first >= 0) {
        const a = routes[first], b = routes[routes.length - 1];
        groups.push({ rect: { x: a.x - 5, y: cy - 5, width: b.x + slotW - a.x + 10, height: slotH + 10 }, label: compare ? "" : "予備の段" });
      }
      cell.routes.forEach((_, idx) => {
        if (!idx) return;
        const from = routes[idx - 1], to = routes[idx];
        edges.push({ id: `next-${lane.role}-${cell.tier}-${idx}`, source: `route:${lane.role}:${cell.tier}:${idx - 1}`, target: `route:${lane.role}:${cell.tier}:${idx}`, kind: "next", path: `M${from.x + from.width} ${cy + slotH / 2}H${to.x - 2}` });
      });
      const emptyW = compare ? MAP.compareEmptyW : MAP.emptyW;
      return {
        tier: cell.tier, routes, groups,
        empty: cell.routes.length ? undefined : { x: x0, y: cy, width: emptyW, height: slotH },
        tierLabel: compare ? { x: MAP.laneX - 6, y: cy + 7 } : undefined,
      };
    });
    return { role: lane.role, band: { x: bandX, y: ry - 6, width: bandW, height: rowH + 12 }, head: { x: 0, y: ry + (rowH - MAP.headH) / 2, width: MAP.headW, height: MAP.headH }, cells };
  });
  // Stage flow between the row headings: straight down, or a curve on the left when a row is skipped.
  const headMid = (role: Role) => { const index = order.indexOf(role); return MAP.top + index * step + rowH / 2; };
  const flow: [Role, Role][] = [["plan", "work_workspace"], ["plan", "work"], ["work_workspace", "review"], ["work", "review"], ["review", "return"]];
  flow.forEach(([a, b]) => {
    if (!order.includes(a) || !order.includes(b)) return;
    const ya = headMid(a) + MAP.headH / 2, yb = headMid(b) - MAP.headH / 2;
    const skip = order.indexOf(b) - order.indexOf(a) > 1;
    edges.push({ id: `flow-${a}-${b}`, source: `lane:${a}`, target: `lane:${b}`, kind: "flow", path: skip ? `M30 ${ya}C-14 ${ya + 30} -14 ${yb - 30} 30 ${yb}` : `M78 ${ya}V${yb - 2}` });
  });
  const firstTop = order.length ? headMid(order[0]) - MAP.headH / 2 : MAP.top;
  if (order.length) {
    edges.push({ id: "entry-chat", source: "entry:chat", target: `lane:${order[0]}`, kind: "entry", path: `M114 ${MAP.entryH}C114 ${MAP.entryH + 20} 78 ${firstTop - 20} 78 ${firstTop - 2}` });
    edges.push({ id: "entry-task", source: "entry:task", target: `lane:${order[0]}`, kind: "entry", path: `M358 ${MAP.entryH}C358 ${MAP.entryH + 20} 120 ${firstTop - 20} 120 ${firstTop - 2}` });
  }
  const lanesBottom = MAP.top + sorted.length * step - MAP.rowGap + 6;
  let fallbacks: MapRect[];
  let fallbackLabel: MapRect;
  let bottom: number;
  if (variant === "side") {
    const fx = bandRight + MAP.sideGap;
    fallbacks = [0, 1, 2].map(i => ({ x: fx, y: MAP.top + i * MAP.fallbackStep, width: MAP.fallbackW, height: MAP.fallbackH }));
    fallbacks.slice(1).forEach((rect, i) => edges.push({ id: `fallback-${i + 1}`, source: `fallback:${["agents", "roles"][i]}`, target: `fallback:${["roles", "pool"][i]}`, kind: "next", path: `M${fx + MAP.fallbackW / 2} ${fallbacks[i].y + MAP.fallbackH}V${rect.y - 2}` }));
    fallbackLabel = { x: fx, y: MAP.top - 26, width: MAP.fallbackW, height: 20 };
    bottom = Math.max(lanesBottom, fallbacks[2].y + MAP.fallbackH);
  } else {
    const fy = lanesBottom + 30;
    fallbacks = [{ x: 0, y: fy, width: 250, height: MAP.fallbackH }, { x: 290, y: fy, width: 280, height: MAP.fallbackH }, { x: 610, y: fy, width: 250, height: MAP.fallbackH }];
    edges.push({ id: "fallback-1", source: "fallback:agents", target: "fallback:roles", kind: "next", path: `M250 ${fy + 27}H288` });
    edges.push({ id: "fallback-2", source: "fallback:roles", target: "fallback:pool", kind: "next", path: `M570 ${fy + 27}H608` });
    fallbackLabel = { x: 0, y: fy - 22, width: width, height: 20 };
    bottom = fy + MAP.fallbackH + 6;
  }
  const sx = MAP.specialtyX;
  // The members share the frame left of the DeepInfra box; more than four get narrower cards.
  const memberCount = Math.max(1, options.specialtyCount ?? 4);
  const memberStep = Math.min(150, Math.floor(608 / memberCount));
  return {
    compare, variant, width, top: MAP.sceneTop, height: bottom - MAP.sceneTop,
    labels: [
      { id: "label:entry", rect: { x: 0, y: -26, width: 426, height: 20 }, text: "入口（仕事が始まるところ）" },
      { id: "label:lanes", rect: { x: 0, y: MAP.top - 26, width: bandRight, height: 20 }, text: "工程（上から順に流れます。各行は台帳から選ばれる見込みの順で、左から試します）" },
      { id: "label:fallback", rect: fallbackLabel, text: "候補が尽きたとき（予備・この順に使います）" },
    ],
    entries: { chat: { x: 0, y: 0, width: MAP.entryW, height: MAP.entryH }, task: { x: 220, y: 0, width: MAP.entryW, height: MAP.entryH } },
    specialty: { frame: { x: sx, y: -12, width: MAP.specialtyW, height: MAP.specialtyH }, title: { x: sx + 12, y: -4 }, members: Array.from({ length: memberCount }, (_, i) => ({ x: sx + 12 + i * memberStep, y: 22, width: memberStep - 12, height: 50 })), paid: { x: sx + 620, y: 22, width: 120, height: 50 }, pill: { x: sx + 12, y: 78 } },
    lanes: laneLayouts, fallbacks, edges,
  };
}

export type MapFit = { variant: MapVariant; width: number; viewport: { x: number; y: number; zoom: number } };

/**
 * Fits the whole map (from the entry labels to the last fallback) into the canvas, top-aligned.
 * Wide, short canvases put the fallbacks beside the stages when that gives a larger zoom; the
 * stage rows then stretch to the right edge so the canvas width is used.
 */
export function fitAgentMap(lanes: MapLane[], width: number, height: number, options: { allowSide?: boolean; specialtyCount?: number } = {}): MapFit {
  const availableW = Math.max(1, width - FIT.padLeft - FIT.padRight), availableH = Math.max(1, height - FIT.padTop - FIT.padBottom);
  const zoomFor = (scene: MapScene) => Math.min(FIT.maxZoom, availableW / scene.width, availableH / scene.height);
  const stack = zoomFor(layoutAgentMap(lanes, { variant: "stack", specialtyCount: options.specialtyCount }));
  const side = options.allowSide === false ? 0 : zoomFor(layoutAgentMap(lanes, { variant: "side", specialtyCount: options.specialtyCount }));
  const variant: MapVariant = side > stack + .02 ? "side" : "stack";
  const zoom = Math.max(FIT.minZoom, Math.min(FIT.maxZoom, variant === "side" ? side : stack));
  const sceneWidth = availableW / zoom;
  const scene = layoutAgentMap(lanes, { variant, width: sceneWidth, specialtyCount: options.specialtyCount });
  return { variant, width: sceneWidth, viewport: { zoom, x: FIT.padLeft + Math.max(0, (availableW - scene.width * zoom) / 2), y: FIT.padTop - scene.top * zoom } };
}
