"use client";

import { useMemo, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { jobsApi, type Job, type JobManagement } from "@/lib/jobs-api";
import { ChevronRight, CircleCheck, CircleDot, CircleAlert, Clock, ListTodo, Loader2, Workflow, Search } from "lucide-react";
import { jobStatusLabel } from "@/lib/job-display";
import type { AoiDotsJobSummary, AoiDotsStateSnapshot } from "@/lib/aoidots-api";
import { AoiDotsJobConversation } from "./aoidots-job-conversation";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";

export const isOpenJob = (job: AoiDotsJobSummary) => !["succeeded", "failed", "cancelled", "canceled"].includes(job.status);

type HistoryJob = Job & { owner_user_id?: string; updated_at?: string | null; owner_agent_name?: string | null };

/** The list endpoint can include writable project jobs. Only the signed-in owner's rows belong here. */
export function ownerHistoryJobs(items: HistoryJob[], ownerId: string): AoiDotsJobSummary[] {
  return items.filter(job => job.owner_user_id === ownerId && ["succeeded", "failed", "cancelled", "canceled"].includes(job.status)).map(job => {
    const steps = (job.steps ?? []).filter(step => step.plan_generation == null || step.plan_generation === (job.plan_generation ?? 0));
    return { id: job.id, parent_job_id: job.origin_kind === "parent_job" ? job.origin_ref : null,
      title: job.title, status: job.status, management_state: job.management_state, management_reason: job.management_reason, assignee: job.owner_agent_name ?? null, step: null,
      completed_steps: steps.filter(step => step.status === "succeeded").length, total_steps: steps.length,
      step_states: steps.map(step => ({ status: step.status, title: step.title ?? step.kind })),
      last_progress: job.result_summary ?? null, waiting_question: null, updated_at: job.updated_at ?? job.created_at ?? null };
  });
}

export function useWorkspaceHistory(enabled: boolean, ownerId?: string | null) {
  return useSWR(enabled && ownerId ? ["aoidots-owner-history", ownerId] : null, async () => {
    const pages = await Promise.all(["succeeded", "failed", "cancelled"].map(status => jobsApi.list({ status, limit: "25", management: "current" })));
    return ownerHistoryJobs(pages.flat() as HistoryJob[], ownerId!);
  }, { refreshInterval: 60000, dedupingInterval: 10000, shouldRetryOnError: false, revalidateOnFocus: true, keepPreviousData: false });
}

export function jobNeedsAttention(job: AoiDotsJobSummary) {
  return job.management_state !== "paused" && job.management_state !== "review" && job.management_state !== "archived" && (Boolean(job.waiting_question || job.unanswered_questions?.length)
    || ["failed", "waiting_human", "blocked", "uncertain", "awaiting_approval", "dead_letter"].includes(job.status));
}

export function orderedJobs(jobs: AoiDotsJobSummary[]) {
  const ids = new Set(jobs.map(job => job.id));
  const children = new Map<string, AoiDotsJobSummary[]>();
  const roots: AoiDotsJobSummary[] = [];
  for (const job of jobs) {
    if (job.parent_job_id && ids.has(job.parent_job_id)) {
      const siblings = children.get(job.parent_job_id) ?? [];
      siblings.push(job);
      children.set(job.parent_job_id, siblings);
    } else roots.push(job);
  }
  const seen = new Set<string>();
  const rows: { job: AoiDotsJobSummary; depth: number }[] = [];
  function visit(job: AoiDotsJobSummary, depth: number) {
    if (seen.has(job.id)) return;
    seen.add(job.id);
    rows.push({ job, depth });
    for (const child of children.get(job.id) ?? []) visit(child, depth + 1);
  }
  roots.forEach(job => visit(job, 0));
  jobs.forEach(job => visit(job, 0));
  return rows;
}

function Status({ status }: { status: string }) {
  const Icon = status === "succeeded" ? CircleCheck : status === "running" ? CircleDot : status === "failed" || status === "waiting_human" ? CircleAlert : Clock;
  const tone = status === "running" ? "text-primary" : status === "failed" ? "text-destructive" : status === "succeeded" ? "text-success" : "text-text-secondary";
  return <span className={"inline-flex shrink-0 items-center gap-1.5 text-xs " + tone}><Icon className="size-3.5" />{status === "paused" ? "再開予定" : jobStatusLabel(status)}</span>;
}

export function JobProgress({ job }: { job: AoiDotsJobSummary }) {
  const total = job.total_steps, done = job.completed_steps;
  if (typeof total !== "number" || typeof done !== "number" || total <= 0) return <span className="text-xs text-text-secondary">—</span>;
  return <span className="inline-flex items-center gap-2 text-xs text-text-secondary tabular-nums" title="現在の計画世代で完了した工程数 / 全工程数">
    <span className="hidden h-1.5 w-10 overflow-hidden rounded-full bg-muted-foreground/15 sm:block" aria-hidden="true"><span className="block h-full rounded-full bg-primary" style={{ width: Math.min(100, Math.max(0, done / total * 100)) + "%" }} /></span>
    {done}/{total}
  </span>;
}

export function AoiDotsWorkspaceJobs({ snapshot, loading, error, selected, onSelect, onBack, onFullPage, split = false, initialTab = "steps", initialFilter = "all", ownerId }: {
  snapshot: AoiDotsStateSnapshot | null;
  loading: boolean;
  error: string | null;
  selected: AoiDotsJobSummary | null;
  onSelect: (job: AoiDotsJobSummary, tab?: "steps" | "conversation") => void;
  onBack: () => void;
  onFullPage?: () => void;
  split?: boolean;
  initialTab?: "steps" | "conversation";
  initialFilter?: "all" | "active" | "attention" | "finished";
  ownerId?: string | null;
}) {
  const [filter, setFilter] = useState<"all" | "active" | "attention" | "finished" | "paused" | "review" | "archived">(initialFilter);
  const [page, setPage] = useState(0);
  const archived = filter === "review" || filter === "archived";
  const hidden = useSWR(archived && ownerId ? ["job-management-history", ownerId, filter, page] : null,
    async () => ownerHistoryJobs(await jobsApi.list({ management: filter as JobManagement, limit: "100", offset: String(page * 100) }) as HistoryJob[], ownerId!), { revalidateOnFocus: true });
  const jobs = useMemo(() => archived ? hidden.data ?? [] : snapshot?.jobs ?? [], [snapshot, archived, hidden.data]);
  const { mutate } = useSWRConfig();
  const [managementError, setManagementError] = useState("");
  const [changing, setChanging] = useState<string | null>(null);
  const changeManagement = async (job: AoiDotsJobSummary, state: JobManagement) => {
    setChanging(job.id); setManagementError("");
    try {
      await jobsApi.setManagement(job.id, state);
      await hidden.mutate();
      await mutate(key => Array.isArray(key) && (key[0] === "aoidots-owner-history" || key[0] === "job-management-history"));
    } catch { setManagementError("管理状態を更新できませんでした。"); }
    finally { setChanging(null); }
  };
  const [query, setQuery] = useState("");
  const rows = useMemo(() => orderedJobs(jobs), [jobs]);
  const normalized = query.trim().toLocaleLowerCase();
  const visibleRows = rows.filter(({ job }) => {
    const matchesFilter = archived ? job.management_state === filter : filter === "all" || (filter === "active" && isOpenJob(job))
      || (filter === "paused" && job.management_state === "paused")
      || (filter === "attention" && jobNeedsAttention(job)) || (filter === "finished" && !isOpenJob(job) && job.management_state !== "paused");
    return matchesFilter && (!normalized || [job.title, job.assignee, job.step].some(value => value?.toLocaleLowerCase().includes(normalized)));
  });
  const filters = [
    ["all", "すべて", jobs.length],
    ["active", "進行中", jobs.filter(isOpenJob).length],
    ["attention", "要確認", jobs.filter(jobNeedsAttention).length],
    ["paused", "再開予定", archived ? undefined : jobs.filter(job => job.management_state === "paused").length],
    ["finished", "終了", archived ? undefined : jobs.filter(job => !isOpenJob(job) && job.management_state !== "paused").length],
    ["review", "整理・要確認", filter === "review" ? jobs.length : undefined],
    ["archived", "アーカイブ", filter === "archived" ? jobs.length : undefined],
  ] as const;
  const current = jobs.find(job => job.id === selected?.id) ?? selected;
  return <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background" data-testid="aoidots-workspace-jobs">
    <div className={"flex min-h-0 flex-1 " + (!split ? "flex-col xl:flex-row" : "flex-col")}>
      <section className={"min-w-0 overflow-y-auto " + (current ? split ? "hidden" : "hidden xl:block xl:w-[min(32%,25rem)] xl:shrink-0 xl:border-r xl:border-border" : "flex-1")} aria-label="Job一覧">
        <div className="sticky top-0 z-10 space-y-2 border-b border-border bg-background px-3 py-2.5">
          <div className="flex items-center justify-between gap-2 text-sm font-semibold">
            <span className="flex items-center gap-2"><ListTodo className="size-4 text-muted-foreground" aria-hidden="true" />仕事 <span className="text-xs font-normal tabular-nums text-muted-foreground">{jobs.length}件</span></span>
            {loading && <Loader2 className="size-3.5 motion-safe:animate-spin text-muted-foreground" aria-label="取得中" />}
          </div>
          <div role="group" aria-label="仕事の状態" className="flex flex-wrap items-center gap-1">
            {filters.map(([id, label, count]) => <button key={id} type="button" aria-pressed={filter === id}
              onClick={() => { setFilter(id); setPage(0); }}
              className={"rounded px-2 py-1 text-xs tabular-nums focus-visible:outline-2 focus-visible:outline-ring " + (filter === id ? "bg-primary-container font-semibold text-on-primary-container" : "text-muted-foreground hover:bg-accent hover:text-foreground")}>{label}{count !== undefined ? " " + count : ""}</button>)}
          </div>
          <div className="relative"><Search className="pointer-events-none absolute left-2 top-2 size-4 text-muted-foreground" aria-hidden="true" /><Input aria-label="仕事を検索" placeholder="仕事名・担当・工程" value={query} onChange={event => setQuery(event.target.value)} className="pl-7" /></div>
        </div>
        {error || hidden.error || managementError ? <p role="alert" className="px-5 py-3 text-xs text-destructive">{managementError || error || "履歴を取得できませんでした。"}</p> : null}
        {!loading && !error && !visibleRows.length ? <p className="px-4 py-5 text-sm text-muted-foreground">{jobs.length ? "条件に一致する仕事はありません。" : "仕事はありません。"}</p> : null}
        <div className={current || split ? "mx-3 pb-3" : "mx-3 max-w-6xl pb-3 lg:mx-auto lg:px-5"}>
          {visibleRows.map(({ job, depth }) => <div key={job.id} className="flex items-center gap-1 border-b border-border/30"><button type="button" data-testid={"aoidots-workspace-job-" + job.id} aria-pressed={current?.id === job.id}
            onClick={() => onSelect(job, initialTab)}
            className={"group flex min-w-0 flex-1 items-start gap-2 rounded-[8px] pr-2 text-left focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-[-2px] " + (split ? "py-1.5" : "py-2.5") + " " + (current?.id === job.id ? "bg-primary-container text-on-primary-container" : "hover:bg-accent/50")}
            style={{ paddingLeft: 10 + Math.min(depth, 3) * 12 }}>
            {depth ? <Workflow className="mt-0.5 size-3.5 shrink-0 text-text-secondary" /> : null}
            <span className="min-w-0 flex-1">
              <span className="block min-w-0 text-[13px] font-medium [overflow-wrap:anywhere]" title={job.title}>{job.title}</span>
              <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <Status status={job.management_state === "paused" ? "paused" : job.status} /><JobProgress job={job} />
                {job.management_state === "review" ? <span className="text-xs text-muted-foreground">整理・要確認</span> : null}{job.management_state === "archived" ? <span className="text-xs text-muted-foreground">アーカイブ</span> : null}
              </span>
              {(job.assignee || job.step) ? <span className="mt-1 block truncate text-xs text-text-secondary" title={[job.assignee, job.step].filter(Boolean).join(" · ")}>{[job.assignee, job.step].filter(Boolean).join(" · ")}</span> : null}
              {(job.waiting_question || job.unanswered_questions?.length) ? <span className="mt-1 block text-xs font-medium text-warning">確認事項 {job.unanswered_questions?.length || 1}件</span> : null}
            </span>
            <ChevronRight className="mt-1 size-3.5 shrink-0 text-text-secondary" />
          </button>{ownerId && !isOpenJob(job) ? <AppSelect size="sm" aria-label={job.title + "の管理状態"} title={job.management_reason || "管理状態"} disabled={changing === job.id} value={job.management_state ?? "current"} onValueChange={value => void changeManagement(job, value as JobManagement)} className="max-w-28 shrink-0 text-xs">
            <option value="current">通常</option>{job.status !== "succeeded" && <option value="paused">再開予定</option>}<option value="review">要確認</option><option value="archived">アーカイブ</option>
          </AppSelect> : null}</div>)}
          {archived && <div className="flex items-center justify-center gap-4 py-3 text-xs"><button disabled={page === 0} onClick={() => setPage(p => p - 1)}>前へ</button><span>{page + 1}ページ</span><button disabled={jobs.length < 100} onClick={() => setPage(p => p + 1)}>次へ</button></div>}
        </div>
      </section>
      {current ? <AoiDotsJobConversation key={current.id + ":" + initialTab} jobId={current.id} title={current.title} initialTab={initialTab} workspace open onBack={onBack} onFullPage={onFullPage} /> : null}
    </div>
  </div>;
}
