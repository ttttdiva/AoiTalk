"use client";

import useSWR from "swr";
import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { ArrowUpRight, ChevronRight, CircleAlert, MessageSquare } from "lucide-react";
import { withBasePath } from "@/lib/base-path";
import { jobsApi, type ExecutionSummary, type ExecutionStep } from "@/lib/jobs-api";

const labels: Record<string, string> = {
  queued: "着手待ち", running: "実行中", waiting_human: "回答待ち",
  waiting_child: "子Job待ち", succeeded: "完了", failed: "失敗", cancelled: "中止",
  pending: "未着手", claimed: "着手中", waiting: "待機中", retry_wait: "再試行待ち",
  blocked: "停止中", uncertain: "要確認", awaiting_approval: "承認待ち", dead_letter: "失敗",
};
export function executionLabel(row: ExecutionSummary) {
  if (row.stalled) return "停滞の疑い";
  if (row.status === "succeeded" && row.reason) return "残件あり";
  if (row.status === "running" && row.current?.length &&
      !row.current.some((step) => ["running", "claimed"].includes(step.status))) return "待機中";
  return labels[row.status] ?? row.status;
}
export function stepLabel(step: ExecutionStep) { return labels[step.status] ?? step.status; }
export function executionTime(value?: string | null) {
  if (!value) return "不明";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "不明" : date.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
export function executionActor(step: ExecutionStep, fallback?: string | null) {
  return [step.agent || fallback, step.model, step.executor].filter(Boolean).join(" / ") || "担当未確定";
}
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function useTaskExecutionMap(ids: string[]) {
  const key = [...new Set(ids.filter((id) => uuid.test(id)))].sort().join(",");
  return useSWR<Record<string, ExecutionSummary>>(
    key ? ["task-execution", key] : null,
    async () => {
      const result: Record<string, ExecutionSummary> = {};
      const taskIds = key.split(",");
      for (let i = 0; i < taskIds.length; i += 200) {
        Object.assign(result, (await jobsApi.taskExecution(taskIds.slice(i, i + 200))).tasks);
      }
      return result;
    }, { refreshInterval: 15_000, dedupingInterval: 5_000, keepPreviousData: false },
  );
}
export function TaskExecutionBadge({ execution }: { execution?: ExecutionSummary }) {
  if (!execution) return null;
  const step = execution.current?.[0];
  const text = [executionLabel(execution), step?.agent || execution.owner_agent,
    execution.total_steps ? `${execution.completed_steps}/${execution.total_steps}工程` : null].filter(Boolean).join(" · ");
  const alert = execution.stalled || ["failed", "waiting_human", "cancelled"].includes(execution.status);
  return <span className={`min-w-0 max-w-[55%] truncate rounded border px-1.5 py-0.5 text-[11px] ${alert ? "border-destructive/40 text-destructive" : "border-border text-muted-foreground"}`}
    title={[text, step?.title, step?.model, execution.reason, `最終活動 ${executionTime(execution.last_activity_at)}`].filter(Boolean).join("\n")}>{text}</span>;
}
/** Used by detail/project views; Task-list badges remain unchanged. */
export function executionNeedsAttention(row: ExecutionSummary): boolean {
  return row.stalled || ["failed", "waiting_human"].includes(row.status)
    || (row.status === "succeeded" && Boolean(row.reason))
    || Boolean(row.current?.some((step) =>
      ["blocked", "uncertain", "awaiting_approval", "dead_letter"].includes(step.status)));
}

export function ExecutionView({ execution, showSteps = false }: { execution: ExecutionSummary; showSteps?: boolean }) {
  const attention = executionNeedsAttention(execution);
  const total = execution.total_steps;
  const completed = execution.completed_steps;
  const hasProgress = Number.isFinite(total) && total > 0 && Number.isFinite(completed);
  const current = execution.current ?? [];
  const jobId = encodeURIComponent(execution.job_id);
  return (
    <section aria-label="実行状況" data-testid="task-execution-current" className="min-w-0 space-y-3 rounded-md border border-border bg-card px-3 py-3">
      <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Badge variant={attention ? "destructive" : "outline"} className={cn(
            "h-auto min-h-6 gap-1.5 rounded-md px-2 py-0.5 text-xs font-semibold",
            !attention && execution.status === "running" && "border-info/35 bg-info/10 text-info",
            !attention && execution.status === "succeeded" && "border-success/35 bg-success/10 text-success",
          )}>
            {attention && <CircleAlert aria-hidden="true" />}
            {executionLabel(execution)}
          </Badge>
          {execution.owner_agent && <span className="text-xs text-muted-foreground [overflow-wrap:anywhere]">責任者: {execution.owner_agent}</span>}
        </div>
        <time dateTime={execution.last_activity_at ?? undefined} className="text-xs tabular-nums text-muted-foreground">
          最終活動 {executionTime(execution.last_activity_at)}
        </time>
      </header>
      {hasProgress && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <progress aria-label="工程の完了状況" max={total} value={Math.max(0, Math.min(total, completed))}
            className="h-2 min-w-24 flex-1 overflow-hidden rounded-full accent-primary [&::-webkit-progress-bar]:rounded-full [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:rounded-full [&::-webkit-progress-value]:bg-primary" />
          <span className="text-xs font-medium tabular-nums text-foreground">{completed} / {total} 工程完了</span>
        </div>
      )}
      {(execution.reason || execution.next_action) && (
        <div className={cn("space-y-2 rounded-md border px-3 py-2.5", attention ? "border-destructive/30 bg-destructive/5" : "border-border bg-muted/40")}>
          {execution.reason && (
            <div className="space-y-0.5">
              <p className="text-xs font-semibold text-foreground">{attention ? "要確認・停止理由" : "状況・結果"}</p>
              <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{execution.reason}</p>
            </div>
          )}
          {execution.next_action && (
            <div className="space-y-0.5">
              <p className="text-xs font-semibold text-foreground">次に必要な対応</p>
              <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{execution.next_action}</p>
            </div>
          )}
        </div>
      )}
      {current.length > 0 && (
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted-foreground">現在の工程・担当</p>
          <ul className="divide-y divide-border">
            {current.map((step) => (
              <li key={step.id} className="min-w-0 space-y-1 py-2 first:pt-1 last:pb-0">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                  <span className="min-w-0 flex-1 text-sm font-medium [overflow-wrap:anywhere]">{step.title}</span>
                  <Badge variant={["blocked", "uncertain", "awaiting_approval", "dead_letter", "failed"].includes(step.status) ? "destructive" : "secondary"} className="rounded-md">{stepLabel(step)}</Badge>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground [overflow-wrap:anywhere]">
                  <span>担当: <span className="text-foreground">{step.agent || execution.owner_agent || "未確定"}</span></span>
                  {step.model && <span>モデル: <span className="text-foreground">{step.model}</span></span>}
                  {step.executor && <span>実行環境: {step.executor}</span>}
                </div>
                {step.reason && <p className="whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{step.reason}</p>}
                {step.next_attempt_at && <p className="text-xs tabular-nums text-muted-foreground">次回試行 {executionTime(step.next_attempt_at)}</p>}
                {step.job_id !== execution.job_id && <a className="inline-flex items-center gap-1 text-xs font-medium text-foreground underline underline-offset-2" href={withBasePath("/operations/jobs/" + encodeURIComponent(step.job_id))}>子Jobを開く <ArrowUpRight className="size-3" aria-hidden="true" /></a>}
              </li>
            ))}
          </ul>
        </div>
      )}
      <nav aria-label="実行に関する操作" className="flex flex-wrap items-center gap-2 border-t border-border pt-2">
        <a className={buttonVariants({ variant: attention ? "default" : "outline", size: "sm" })} href={withBasePath("/operations/jobs/" + jobId)}><MessageSquare aria-hidden="true" /> 会話・追加指示・回答</a>
        <a className={buttonVariants({ variant: "ghost", size: "sm" })} href={withBasePath("/operations?tab=work&job_id=" + jobId)}>実行詳細 <ArrowUpRight aria-hidden="true" /></a>
        {execution.origin_session_id && <a className={buttonVariants({ variant: "ghost", size: "sm" })} href={withBasePath("/chat?s=" + encodeURIComponent(execution.origin_session_id))}>依頼元</a>}
      </nav>
      {showSteps && !!execution.steps?.length && (
        <details className="group/steps border-t border-border pt-2">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded py-1 text-sm font-medium focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight className="size-4 text-muted-foreground group-open/steps:rotate-90" aria-hidden="true" /> 工程一覧 <span className="text-xs tabular-nums text-muted-foreground">({execution.steps.length})</span>
          </summary>
          <ol className="mt-1 divide-y divide-border">{execution.steps.map((step) => <li key={step.id} className="flex flex-wrap items-baseline gap-x-2 gap-y-1 py-1.5 text-xs">
            <span className="text-muted-foreground">{stepLabel(step)}</span><span className="font-medium [overflow-wrap:anywhere]">{step.title}</span>
            <span className="text-muted-foreground [overflow-wrap:anywhere]">{executionActor(step)}{step.started_at ? " · " + executionTime(step.started_at) : ""}</span>
          </li>)}</ol>
        </details>
      )}
    </section>
  );
}
