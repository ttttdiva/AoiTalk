import type { ConversationEntry, ConversationRoute } from "@/lib/jobs-api";

export type ConversationFilter = "all" | "human" | "judge" | "route";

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

export const ROLE_TONE_CLASSES: Record<string, { bg: string; border: string; text: string }> = {
  owner: {
    bg: "bg-teal-500/10 dark:bg-teal-400/10",
    border: "border-teal-500/35 dark:border-teal-400/35",
    text: "text-teal-700 dark:text-teal-300",
  },
  lead: {
    bg: "bg-card",
    border: "border-border",
    text: "text-indigo-700 dark:text-indigo-300",
  },
  lead_child: {
    bg: "bg-card",
    border: "border-border",
    text: "text-violet-700 dark:text-violet-300",
  },
  worker: {
    bg: "bg-card",
    border: "border-border",
    text: "text-sky-700 dark:text-sky-300",
  },
  reviewer: {
    bg: "bg-card",
    border: "border-border",
    text: "text-purple-700 dark:text-purple-300",
  },
  verifier: {
    bg: "bg-card",
    border: "border-border",
    text: "text-pink-700 dark:text-pink-300",
  },
  recorder: {
    bg: "bg-card",
    border: "border-border",
    text: "text-muted-foreground",
  },
  system: {
    bg: "bg-card",
    border: "border-border",
    text: "text-muted-foreground",
  },
};

export function formatJstTime(iso: string | null | undefined, withSeconds = false): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("ja-JP", {
    timeZone: "Asia/Tokyo",
    hour: "2-digit",
    minute: "2-digit",
    ...(withSeconds ? { second: "2-digit" } : {}),
    hour12: false,
  });
}

export function formatJstDateTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString("ja-JP", {
    timeZone: "Asia/Tokyo",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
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

export function formatRouteLabel(route: ConversationRoute | null | undefined): string {
  if (!route) return "";
  return [route.provider, route.executor_label, route.model, route.effort].filter(Boolean).join(" ");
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

export function matchesSearch(entry: ConversationEntry, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const hay = [
    entry.headline,
    entry.body,
    entry.step?.title,
    entry.route?.executor_label,
    entry.route?.provider,
    entry.route?.model,
    entry.similar_reason,
    ...(entry.items ?? []).flatMap((i) => [i.location, i.description, i.basis]),
    ...(entry.plan_steps ?? []).flatMap((p) => [p.title, p.assignee]),
    ...(entry.route_changes ?? []).flatMap((h) => [h.executor_label, h.model, h.reason_label]),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return hay.includes(q);
}

export type TimelineNode =
  | { type: "entry"; entry: ConversationEntry }
  | { type: "gap"; id: string; minutes: number }
  | { type: "loop"; id: string; title: string; note: string; entries: ConversationEntry[] }
  | { type: "child"; entry: ConversationEntry; children: TimelineNode[] };

const SILENCE_GAP_MS = 5 * 60 * 1000;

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
    const curMs = cur.at ? Date.parse(cur.at) : Number.NaN;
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
      const endMs = cur.until ? Date.parse(cur.until) : curMs;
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
      const lastMs = lastEntry?.at ? Date.parse(lastEntry.at) : Number.NaN;
      if (Number.isFinite(lastMs)) prevTimeMs = lastMs;
      continue;
    }

    nodes.push({ type: "entry", entry: cur });
    const endMs = cur.until ? Date.parse(cur.until) : curMs;
    if (Number.isFinite(endMs)) prevTimeMs = endMs;
    i += 1;
  }

  return nodes;
}
