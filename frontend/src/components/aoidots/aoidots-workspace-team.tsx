"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import { Maximize2, MessageCircle } from "lucide-react";
import { ConversationRoleAvatar } from "@/components/jobs/conversation/conversation-role-avatar";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { jobsApi, type ConversationEntry, type ConversationParticipant, type JobConversation } from "@/lib/jobs-api";
import type { components } from "@/lib/api-types.gen";
import type { AoiDotsJobSummary } from "@/lib/aoidots-api";
import { isOpenJob } from "./aoidots-workspace-jobs";
import { scopedConversationEntries } from "./aoidots-job-conversation";

const clock = new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fullClock = new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
export const dateMs = (value?: string | null) => value ? Date.parse(value) : NaN;
export const formatClock = (value?: string | null, full = false) => Number.isFinite(dateMs(value)) ? (full ? fullClock : clock).format(new Date(value!)) : "時刻不明";

export function rootJobId(jobs: AoiDotsJobSummary[], id: string) {
  const byId = new Map(jobs.map(job => [job.id, job]));
  const seen = new Set<string>();
  let current = id;
  while (!seen.has(current)) {
    seen.add(current);
    const parent = byId.get(current)?.parent_job_id;
    if (!parent || !byId.has(parent)) break;
    current = parent;
  }
  return current;
}

export function scopedJobIds(jobs: AoiDotsJobSummary[], id: string) {
  const ids = new Set([id]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const job of jobs) if (job.parent_job_id && ids.has(job.parent_job_id) && !ids.has(job.id)) {
      ids.add(job.id); changed = true;
    }
  }
  return ids;
}

export type TeamEntry = { entry: ConversationEntry; rootId: string; title: string; from?: ConversationParticipant; to?: ConversationParticipant; run?: components["schemas"]["TimelineRun"] };

export function teamEntries(data: JobConversation[], jobId?: string | null, runs: components["schemas"]["TimelineRun"][] = []): TeamEntry[] {
  const rows = new Map<string, TeamEntry>();
  const runById = new Map(runs.map(run => [run.id, run]));
  for (const item of data) {
    // Different root jobs must not leak into a selected-job feed.
    if (jobId && item.job.id !== jobId && !item.threads.some(t => t.job_id === jobId)) continue;
    const scoped = jobId ? scopedConversationEntries(item, jobId) : item.entries;
    const people = new Map(item.participants.map(p => [p.key, p]));
    for (const entry of scoped) {
      const from = people.get(entry.from);
      const to = entry.to ? people.get(entry.to) : undefined;
      const recorded = entry.flags?.includes("team_message");
      const directed = entry.kind === "instruction" && !!from?.agent_id && !!to?.agent_id && !["pending", "waiting", "cancelled"].includes(entry.status ?? "");
      if (!(recorded || directed) || !entry.body?.trim()) continue;
      rows.set(entry.id, { entry, rootId: item.job.id, title: item.threads.find(t => t.job_id === entry.job_id)?.title ?? item.job.title, from, to, run: entry.attempt?.id ? runById.get(entry.attempt.id) : undefined });
    }
  }
  return [...rows.values()].sort((a, b) => (dateMs(a.entry.at) || 0) - (dateMs(b.entry.at) || 0) || a.entry.id.localeCompare(b.entry.id));
}

export function useWorkspaceConversations(enabled: boolean, jobs: AoiDotsJobSummary[], selected: AoiDotsJobSummary | null) {
  const roots = useMemo(() => [...new Set([...jobs.filter(isOpenJob).map(j => rootJobId(jobs, j.id)), ...(selected ? [rootJobId(jobs, selected.id)] : [])])].sort(), [jobs, selected]);
  return useSWR<{ data: JobConversation[]; failed: number }>(
    enabled && roots.length ? ["aoidots-workspace-conversations", ...roots] : null,
    async () => {
      const results: PromiseSettledResult<JobConversation>[] = [];
      for (let i = 0; i < roots.length; i += 4) results.push(...await Promise.allSettled(roots.slice(i, i + 4).map(id => jobsApi.conversation(id))));
      return { data: results.flatMap(result => result.status === "fulfilled" ? [result.value] : []), failed: results.filter(result => result.status === "rejected").length };
    },
    { refreshInterval: 5000, dedupingInterval: 2000, shouldRetryOnError: false },
  );
}

export function WorkspaceAvatar({ participant, name, size = 26 }: { participant?: ConversationParticipant; name: string; size?: number }) {
  return <ConversationRoleAvatar participant={participant} name={name} size={size} />;
}

function TeamMessage({ row, expanded, showJob, grouped }: { row: TeamEntry; expanded: boolean; showJob: boolean; grouped: boolean }) {
  const { entry, rootId, from, to } = row;
  const [full, setFull] = useState(false);
  const detail = useSWR(expanded && full && entry.body_truncated ? ["aoidots-team-entry", rootId, entry.id] : null,
    () => jobsApi.conversationEntry(rootId, entry.id), { shouldRetryOnError: false });
  const name = from?.name ?? "システム";
  const text = detail.data?.entry.body ?? entry.body ?? "";
  const observed = row.run?.model_source === "provider_response";
  const model = entry.flags?.includes("team_message") ? row.run?.model ?? entry.route?.model : undefined;
  const delegated = !entry.flags?.includes("team_message");
  const routeLabel = model ? [row.run?.executor ?? entry.route?.executor_label, model + (observed ? "" : "（経路記録）")].filter(Boolean).join(" · ") : null;
  return <article data-testid="aoidots-team-message" className={"flex min-w-0 items-start rounded-[6px] px-1 py-0.5 hover:bg-muted/25 " + (expanded ? "gap-3" : "gap-2.5")}>
    <div className="shrink-0" style={{ width: expanded ? 36 : 24 }}>{grouped ? <time className="block pt-0.5 text-center text-[10px] tabular-nums text-muted-foreground" title={formatClock(entry.at, true)}>{formatClock(entry.at)}</time> : <WorkspaceAvatar participant={from} name={name} size={expanded ? 36 : 24} />}</div>
    <div className="min-w-0 flex-1">
      {!grouped && <><div className="flex min-w-0 items-baseline gap-x-1.5">
        <span className={"shrink-0 " + (expanded ? "text-sm font-semibold" : "text-[13px] font-semibold")}>{name}</span>
        {to && <><span className="shrink-0 text-[11px] text-muted-foreground" aria-hidden="true">→</span><span className="min-w-0 truncate text-xs font-medium text-primary" title={"宛先 " + to.name}>@{to.name}</span></>}
        <time className="ml-auto shrink-0 text-[11px] tabular-nums text-muted-foreground" title={formatClock(entry.at, true)}>{formatClock(entry.at)}</time>
      </div>
      {(routeLabel || delegated) && <div className={"text-[11px] leading-4 text-muted-foreground " + (expanded ? "[overflow-wrap:anywhere]" : "truncate")} title={routeLabel ?? "委任指示"}>{routeLabel ?? "委任指示"}{routeLabel && delegated ? " · 委任指示" : ""}</div>}
      {showJob && <p className="truncate text-[11px] text-muted-foreground" title={row.title}>{row.title}</p>}</>}
      <div className={(grouped ? "pt-0 " : "pt-1 ") + "pb-1 text-foreground " + (expanded ? "text-sm leading-6" : "text-[13px] leading-5")}>
        {expanded ? <div className="prose-sm min-w-0 [overflow-wrap:anywhere]"><MarkdownContent content={text} /></div> : <div className="line-clamp-2 whitespace-pre-wrap [overflow-wrap:anywhere]" title={text.length > 120 ? text.slice(0, 400) : undefined}>{text}</div>}
        {expanded && entry.body_truncated && !detail.data && <button type="button" className="mt-1 text-xs text-primary hover:underline" onClick={() => { setFull(true); if (detail.error) void detail.mutate(); }}>{detail.isLoading ? "全文取得中…" : detail.error ? "全文を再取得" : "全文を表示"}</button>}
        {expanded && detail.error && <p role="alert" className="text-xs text-destructive">全文を取得できませんでした。</p>}
      </div>
    </div>
  </article>;
}

export function TeamFeed({ rows, selected, scope, setScope, loading, failed, expanded, onExpand }: { rows: TeamEntry[]; selected: AoiDotsJobSummary | null; scope: "selected" | "all"; setScope: (scope: "selected" | "all") => void; loading: boolean; failed: number; expanded?: boolean; onExpand?: () => void }) {
  const scroll = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const lastId = rows.at(-1)?.entry.id;
  useEffect(() => {
    if (pinned.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [lastId, expanded, scope, selected?.id]);
  const visible = expanded ? rows : rows.slice(-40);
  return <section aria-label="エージェント間の会話" data-testid={expanded ? "aoidots-team-chat-expanded" : "aoidots-team-chat"} className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
    {!expanded && <div className="flex shrink-0 items-center gap-2 px-3 pb-1.5 pt-3"><MessageCircle className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" /><h2 className="min-w-0 flex-1 truncate text-sm font-semibold">エージェント間の会話</h2><button type="button" onClick={onExpand} className="inline-flex items-center gap-1 rounded-full px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">詳細 <Maximize2 className="size-3" /></button></div>}
    <div className="flex shrink-0 items-center gap-1.5 px-3 pb-2 pt-1 text-[11px]">
      <div className="inline-flex rounded-full bg-muted p-0.5">
        {(["selected", "all"] as const).map(value => <button type="button" key={value} aria-pressed={scope === value} onClick={() => { pinned.current = true; setScope(value); }} disabled={value === "selected" && !selected} className={"rounded-full px-2.5 py-1 focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-40 " + (scope === value ? "bg-background font-semibold text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>{value === "selected" ? "選択Job" : "すべて"}</button>)}
      </div>
      <span className="ml-auto shrink-0 tabular-nums text-muted-foreground">{rows.length}件</span>
    </div>
    <div ref={scroll} role="log" aria-label="エージェント間の発言" aria-live="off" onScroll={e => { const node = e.currentTarget; pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 60; }} className={"min-h-0 flex-1 overflow-y-auto overscroll-contain " + (expanded ? "px-5 py-4" : "px-3 pb-3")}>
      {failed > 0 && <p role="alert" className="text-xs text-destructive">{failed}件の仕事の会話を取得できませんでした。</p>}
      {loading && !rows.length && <p className="text-xs text-muted-foreground">会話を読み込み中…</p>}
      {!loading && !rows.length && <p className="py-3 text-xs text-muted-foreground">記録されたエージェント間の発言はありません。</p>}
      {visible.map((row, index) => {
        const prev = visible[index - 1];
        const grouped = Boolean(prev && prev.entry.from === row.entry.from && prev.entry.to === row.entry.to && prev.rootId === row.rootId &&
          prev.entry.job_id === row.entry.job_id && prev.entry.route?.model === row.entry.route?.model &&
          prev.entry.route?.executor_label === row.entry.route?.executor_label && prev.run?.model === row.run?.model &&
          prev.run?.executor === row.run?.executor && prev.run?.model_source === row.run?.model_source &&
          prev.entry.flags?.includes("team_message") === row.entry.flags?.includes("team_message") &&
          dateMs(row.entry.at) - dateMs(prev.entry.at) >= 0 && dateMs(row.entry.at) - dateMs(prev.entry.at) < 5 * 60_000);
        return <div key={row.entry.id} className={grouped ? "mt-0.5" : index ? "mt-3" : ""}><TeamMessage row={row} expanded={Boolean(expanded)} showJob={scope === "all"} grouped={grouped} /></div>;
      })}
    </div>
  </section>;
}
