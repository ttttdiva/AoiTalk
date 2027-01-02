import type {
  ConversationEntry,
  ConversationParticipant,
  ConversationRoute,
} from "../../../lib/jobs-api";

export type ConversationFilter = "all" | "human" | "judge" | "route";

/** Mobile モック準拠の Catppuccin Mocha 系配色 */
export const CONV_COLORS = {
  crust: "#11111b",
  base: "#1e1e2e",
  surface: "#262637",
  s1: "#313244",
  s2: "#45475a",
  text: "#cdd6f4",
  sub: "#a6adc8",
  ov: "#7f849c",
  blue: "#89b4fa",
  lav: "#b4befe",
  mauve: "#cba6f7",
  pink: "#f5c2e7",
  teal: "#94e2d5",
  sky: "#89dceb",
  green: "#a6e3a1",
  yellow: "#f9e2af",
  peach: "#fab387",
  red: "#f38ba8",
} as const;

export const ROLE_COLORS: Record<string, string> = {
  owner: CONV_COLORS.teal,
  lead: CONV_COLORS.lav,
  lead_child: CONV_COLORS.mauve,
  worker: CONV_COLORS.sky,
  reviewer: CONV_COLORS.mauve,
  verifier: CONV_COLORS.pink,
  recorder: CONV_COLORS.ov,
  system: CONV_COLORS.ov,
};

export function roleColor(role: string | null | undefined): string {
  return ROLE_COLORS[role ?? "system"] ?? CONV_COLORS.ov;
}

export const ENTRY_KIND_LABELS: Record<string, string> = {
  request: "依頼",
  plan: "計画",
  plan_returned: "計画の差し戻し",
  instruction: "指示",
  route: "担当の交代",
  output: "出力",
  verdict: "判定",
  rework: "差し戻しとやり直し",
  review_limit: "修正の上限",
  question: "質問",
  answer: "回答",
  amendment: "指示の修正",
  child: "子の仕事",
  recorder: "記録係",
  stall: "止まっている",
  incomplete: "やり残し",
  requeue: "中断と再開",
  result: "まとめ",
  end: "終了",
  system: "システム",
};

export function participantInitials(p: ConversationParticipant | undefined): string {
  if (!p) return "⚙";
  if (p.role === "owner") return "あ";
  if (p.role === "system") return "⚙";
  const trimmed = p.name.trim();
  const words = trimmed.split(/\s+/);
  if (words.length >= 2 && /^[A-Za-z]/.test(words[0]) && /^[A-Za-z]/.test(words[1])) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return trimmed.slice(0, 1) || "担";
}

function toJstParts(iso: string | null | undefined): {
  month: number;
  day: number;
  hour: string;
  minute: string;
  second: string;
} | null {
  if (!iso) return null;
  const raw = iso.trim();
  // DB のタイムゾーンなし ISO は UTC として扱う
  const normalized =
    /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw) ? `${raw}Z` : raw;
  const ms = Date.parse(normalized);
  if (!Number.isFinite(ms)) return null;
  const jst = new Date(ms + 9 * 60 * 60 * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return {
    month: jst.getUTCMonth() + 1,
    day: jst.getUTCDate(),
    hour: pad(jst.getUTCHours()),
    minute: pad(jst.getUTCMinutes()),
    second: pad(jst.getUTCSeconds()),
  };
}

export function formatJstTime(iso: string | null | undefined, withSeconds = false): string {
  const p = toJstParts(iso);
  if (!p) return "";
  return withSeconds ? `${p.hour}:${p.minute}:${p.second}` : `${p.hour}:${p.minute}`;
}

export function formatJstDateTime(iso: string | null | undefined): string {
  const p = toJstParts(iso);
  if (!p) return "";
  return `${p.month}/${p.day} ${p.hour}:${p.minute}`;
}

export function formatTimeSpan(at: string | null | undefined, until: string | null | undefined): string {
  const start = formatJstTime(at);
  const end = formatJstTime(until);
  if (start && end && start !== end) return `${start}〜${end}`;
  return start;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "";
  const sec = Math.max(0, Math.round(ms / 1000));
  if (sec < 60) return `${sec}秒`;
  const min = Math.floor(sec / 60);
  const remSec = sec % 60;
  if (min < 60) return remSec ? `${min}分${remSec}秒` : `${min}分`;
  const hr = Math.floor(min / 60);
  const remMin = min % 60;
  return remMin ? `${hr}時間${remMin}分` : `${hr}時間`;
}

export function formatDurationShortMinutes(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "";
  const min = Math.max(1, Math.round(ms / 60000));
  if (min < 60) return `${min} 分`;
  const hr = Math.floor(min / 60);
  const rem = min % 60;
  return rem ? `${hr} 時間 ${rem} 分` : `${hr} 時間`;
}

export function formatWaitingDuration(waitingSince: string | null | undefined, nowMs = Date.now()): string {
  if (!waitingSince) return "";
  const raw = waitingSince.trim();
  const normalized =
    /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw) ? `${raw}Z` : raw;
  const startMs = Date.parse(normalized);
  if (!Number.isFinite(startMs)) return "";
  const diffMin = Math.max(1, Math.floor((nowMs - startMs) / 60000));
  if (diffMin < 60) return `${diffMin} 分`;
  const hours = Math.floor(diffMin / 60);
  const remMin = diffMin % 60;
  if (hours < 24) return remMin ? `${hours} 時間 ${remMin} 分` : `${hours} 時間`;
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  return remHours ? `${days} 日 ${remHours} 時間` : `${days} 日`;
}

export function formatRouteLabel(route: ConversationRoute | null | undefined): string {
  if (!route) return "";
  return [route.executor_label, route.model, route.effort].filter(Boolean).join(" ");
}

export function matchesFilter(entry: ConversationEntry, filter: ConversationFilter): boolean {
  if (filter === "all") return true;
  if (entry.kind === "child" || entry.kind === "recorder") return true;
  if (filter === "human") {
    return ["request", "question", "answer", "amendment", "result", "end", "stall"].includes(entry.kind);
  }
  if (filter === "judge") {
    return ["verdict", "plan_returned", "review_limit", "end"].includes(entry.kind);
  }
  if (filter === "route") {
    return ["route", "plan_returned", "requeue", "system"].includes(entry.kind);
  }
  return true;
}

export type TimelineNode =
  | { type: "entry"; entry: ConversationEntry }
  | { type: "gap"; id: string; minutes: number }
  | { type: "loop"; id: string; title: string; note: string; entries: ConversationEntry[] }
  | { type: "child"; entry: ConversationEntry; children: TimelineNode[] };

const SILENCE_GAP_MS = 5 * 60 * 1000;

function parseIsoMs(iso: string | null | undefined): number {
  if (!iso) return Number.NaN;
  const raw = iso.trim();
  const normalized =
    /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw) ? `${raw}Z` : raw;
  return Date.parse(normalized);
}

/**
 * フラットな entries 配列（parent_entry_id と loop_group_id を持つ）を、
 * 子の仕事の入れ子・差し戻しループ帯・5分以上の沈黙区切りに組み立てる。
 */
export function buildTimelineTree(
  entries: ConversationEntry[],
  parentId: string | null = null,
): TimelineNode[] {
  const direct = entries.filter((e) => (e.parent_entry_id ?? null) === parentId);
  const nodes: TimelineNode[] = [];
  let prevTimeMs: number | null = null;
  let i = 0;

  while (i < direct.length) {
    const cur = direct[i];
    const curMs = parseIsoMs(cur.at);
    if (prevTimeMs !== null && Number.isFinite(curMs) && curMs - prevTimeMs >= SILENCE_GAP_MS) {
      const mins = Math.round((curMs - prevTimeMs) / 60000);
      nodes.push({ type: "gap", id: `gap:${cur.id}`, minutes: mins });
    }

    if (cur.kind === "child") {
      nodes.push({
        type: "child",
        entry: cur,
        children: buildTimelineTree(entries, cur.id),
      });
      const endMs = cur.until ? parseIsoMs(cur.until) : curMs;
      if (Number.isFinite(endMs)) prevTimeMs = endMs;
      i += 1;
      continue;
    }

    if (cur.loop_group_id) {
      const groupId = cur.loop_group_id;
      const groupEntries: ConversationEntry[] = [];
      while (i < direct.length && direct[i].loop_group_id === groupId) {
        groupEntries.push(direct[i]);
        i += 1;
      }
      const verdicts = groupEntries.filter((e) => e.kind === "verdict").length;
      const unchangedCount = groupEntries.filter((e) => (e.flags ?? []).includes("unchanged_output")).length;
      const span = formatTimeSpan(groupEntries[0]?.at, groupEntries[groupEntries.length - 1]?.at);
      const title = `差し戻しとやり直しの繰り返し · ${Math.max(verdicts, 1)} 回${span ? ` · ${span}` : ""}`;
      const note = unchangedCount > 0 ? "同じ指摘が続き、本文が変わっていません" : "同じ指摘が続いています";
      nodes.push({ type: "loop", id: groupId, title, note, entries: groupEntries });
      const lastEntry = groupEntries[groupEntries.length - 1];
      const lastMs = parseIsoMs(lastEntry?.at);
      if (Number.isFinite(lastMs)) prevTimeMs = lastMs;
      continue;
    }

    nodes.push({ type: "entry", entry: cur });
    const endMs = cur.until ? parseIsoMs(cur.until) : curMs;
    if (Number.isFinite(endMs)) prevTimeMs = endMs;
    i += 1;
  }

  return nodes;
}

/** 指定したエントリーの祖先にある child エントリー ID を返す（自動展開用） */
export function collectAncestorChildIds(
  entries: ConversationEntry[],
  targetEntryId: string,
): string[] {
  const byId = new Map<string, ConversationEntry>();
  for (const e of entries) byId.set(e.id, e);
  const ids: string[] = [];
  let cur = byId.get(targetEntryId);
  const visited = new Set<string>();
  while (cur?.parent_entry_id && !visited.has(cur.parent_entry_id)) {
    visited.add(cur.parent_entry_id);
    ids.push(cur.parent_entry_id);
    cur = byId.get(cur.parent_entry_id);
  }
  return ids;
}
