"use client";

import useSWR from "swr";
import { ArrowUpRight, BookOpen, CircleAlert, ListTodo, RefreshCw } from "lucide-react";
import { jobsApi, type ExecutionSummary } from "@/lib/jobs-api";
import { ExecutionView, executionLabel, executionNeedsAttention, executionTime } from "@/components/tasks/task-execution-view";
import { withBasePath } from "@/lib/base-path";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const taskStatus: Record<string, string> = {
  open: "未着手", todo: "未着手", in_progress: "作業中", blocked: "停止中", on_hold: "保留", review: "レビュー中",
};
function JobLink({ row, projectId, taskBrowseOnly }: { row: ExecutionSummary; projectId: string; taskBrowseOnly?: boolean }) {
  const scope = taskBrowseOnly ? "browse_project_id" : "project_id";
  const href = row.task_id
    ? "/tasks?detail=" + encodeURIComponent(row.task_id) + "&" + scope + "=" + encodeURIComponent(projectId)
    : "/operations/jobs/" + encodeURIComponent(row.job_id);
  return <a className="min-w-0 text-sm font-semibold underline-offset-2 [overflow-wrap:anywhere] hover:underline" href={withBasePath(href)}>{row.title}</a>;
}
function WorkGroup({ title, rows, projectId, taskBrowseOnly, attention = false }: {
  title: string; rows: ExecutionSummary[]; projectId: string; taskBrowseOnly?: boolean; attention?: boolean;
}) {
  if (!rows.length) return null;
  return <section aria-label={title} className="space-y-2">
    <h3 className={cn("flex items-center gap-1.5 text-sm font-semibold", attention && "text-destructive")}>
      {attention && <CircleAlert className="size-4" aria-hidden="true" />}
      {title} <span className="text-xs font-normal tabular-nums text-muted-foreground">{rows.length}件</span>
    </h3>
    <ul className="space-y-3">{rows.map((row) => <li key={row.job_id} className="min-w-0 space-y-1.5">
      <JobLink row={row} projectId={projectId} taskBrowseOnly={taskBrowseOnly} />
      <ExecutionView execution={row} />
    </li>)}</ul>
  </section>;
}

export function ProjectExecutionDashboard({ projectId, name, description, taskBrowseOnly, onOpenKnowledge }: {
  projectId: string; name: string; description?: string | null; taskBrowseOnly?: boolean; onOpenKnowledge: () => void;
}) {
  const { data, error, mutate, isLoading, isValidating } = useSWR(["project-execution", projectId], () => jobsApi.projectExecution(projectId),
    { refreshInterval: 30_000, keepPreviousData: false });
  const active = data?.active ?? [];
  const needsAttention = active.filter(executionNeedsAttention);
  const otherActive = active.filter((row) => !executionNeedsAttention(row));
  const scope = taskBrowseOnly ? "browse_project_id" : "project_id";
  const taskUrl = withBasePath("/tasks?" + scope + "=" + encodeURIComponent(projectId));
  return (
    <div className="mx-auto min-w-0 max-w-[100rem] space-y-5 p-3 md:p-4">
      <header className="space-y-3 border-b border-border pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold leading-snug [overflow-wrap:anywhere]">{name}</h2>
            {description && (description.length > 240 || description.split("\n").length > 3 ? (
              <details className="mt-1 text-sm text-muted-foreground">
                <summary className="cursor-pointer rounded py-1 text-xs font-medium focus-visible:outline-2 focus-visible:outline-ring">プロジェクトの説明</summary>
                <p className="mt-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{description}</p>
              </details>
            ) : <p className="mt-1 whitespace-pre-wrap text-sm text-muted-foreground [overflow-wrap:anywhere]">{description}</p>)}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <a href={taskUrl} className={buttonVariants({ variant: "outline", size: "sm" })}><ListTodo aria-hidden="true" /> Task一覧</a>
            <Button type="button" variant="outline" size="sm" onClick={onOpenKnowledge}><BookOpen aria-hidden="true" /> 関連Docs</Button>
            <Button type="button" variant="ghost" size="icon-sm" title="実行状況を更新" aria-label="実行状況を更新" disabled={isValidating} onClick={() => void mutate()}>
              <RefreshCw className={cn(isValidating && "motion-safe:animate-spin")} aria-hidden="true" />
            </Button>
          </div>
        </div>
        {data && <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-sm">
          <span>現在の仕事 <strong className="tabular-nums">{data.active_count}件</strong></span>
          <span>未完了Task <strong className="tabular-nums">{data.open_task_count}件</strong></span>
          {!!needsAttention.length && <span className="inline-flex items-center gap-1.5 font-semibold text-destructive">
            <CircleAlert className="size-4" aria-hidden="true" />
            {active.length < data.active_count ? "表示中の要対応" : "要対応"} {needsAttention.length}件
          </span>}
        </div>}
      </header>
      {error && <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm">
        <span className="text-destructive">実行状況を取得できませんでした。{data ? " 前回取得した情報を表示しています。" : ""}</span>
        <Button size="sm" variant="outline" onClick={() => void mutate()}>再取得</Button>
      </div>}
      {!data && isLoading && <div aria-label="実行状況を取得中" role="status" className="space-y-2">
        <Skeleton className="h-5 w-32" /><Skeleton className="h-28 w-full" />
      </div>}
      {data && <>
        <div className="space-y-4">
          <WorkGroup title="要対応・停止中" rows={needsAttention} projectId={projectId} taskBrowseOnly={taskBrowseOnly} attention />
          <WorkGroup title="現在の仕事" rows={otherActive} projectId={projectId} taskBrowseOnly={taskBrowseOnly} />
          {!active.length && <div className="rounded-md border border-border bg-card px-3 py-3 text-sm">
            <h3 className="font-semibold">現在の仕事</h3>
            <p className="mt-1 text-muted-foreground">実行中・待機中のJobはありません。</p>
          </div>}
          {data.active_count > active.length && <p className="text-xs text-muted-foreground">最新 {active.length} / {data.active_count} 件を表示</p>}
        </div>
        <div className="grid min-w-0 grid-cols-[repeat(auto-fit,minmax(min(100%,22rem),1fr))] gap-4 border-t border-border pt-4">
          <section aria-label="未完了Task" className="min-w-0 space-y-2">
            <div className="flex min-h-7 flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">未完了Task <span className="text-xs tabular-nums text-muted-foreground">{data.open_task_count}件</span></h3>
              <a href={taskUrl} className="inline-flex items-center gap-1 text-xs font-medium text-foreground underline underline-offset-2">すべて見る <ArrowUpRight className="size-3" aria-hidden="true" /></a>
            </div>
            {data.open_tasks.length ? <ul className="divide-y divide-border rounded-md border border-border bg-card px-3">
              {data.open_tasks.map((task) => <li key={task.id} className="flex min-w-0 items-baseline justify-between gap-2 py-2">
                <a className="min-w-0 flex-1 text-sm font-medium [overflow-wrap:anywhere] hover:underline" href={withBasePath("/tasks?detail=" + encodeURIComponent(task.id) + "&" + scope + "=" + encodeURIComponent(projectId))}>{task.title}</a>
                <span className="shrink-0 text-xs text-muted-foreground">{taskStatus[task.status] ?? task.status}</span>
              </li>)}
            </ul> : <p className="text-sm text-muted-foreground">未完了のTaskはありません。</p>}
          </section>
          <section aria-label="最近の結果" className="min-w-0 space-y-2">
            <h3 className="flex min-h-7 items-center text-sm font-semibold">最近の結果</h3>
            {data.recent.length ? <ul className="divide-y divide-border rounded-md border border-border bg-card px-3">
              {data.recent.map((row) => <li key={row.job_id} className="min-w-0 space-y-1 py-2">
                <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
                  <JobLink row={row} projectId={projectId} taskBrowseOnly={taskBrowseOnly} />
                  <span className="text-xs tabular-nums text-muted-foreground">{executionTime(row.last_activity_at)}</span>
                </div>
                <p className={cn("text-xs font-medium", executionNeedsAttention(row) ? "text-destructive" : "text-muted-foreground")}>{executionLabel(row)}</p>
                {row.reason && <p className="line-clamp-2 text-xs text-muted-foreground [overflow-wrap:anywhere]">{row.reason}</p>}
              </li>)}
            </ul> : <p className="text-sm text-muted-foreground">記録なし</p>}
          </section>
        </div>
        <section className="space-y-2 border-t border-border pt-4" aria-label="エージェント・モデルの使用実績">
          <h3 className="text-sm font-semibold">エージェント・モデルの使用実績</h3>
          <p className="text-xs text-muted-foreground">全期間の終了済みJob試行の累計時間（並列実行を含む）。トークンは記録された値のみ。</p>
          {!data.usage.length ? <p className="text-sm text-muted-foreground">実行記録なし</p> : <div className="overflow-x-auto rounded-md border border-border bg-card">
            <table className="w-full min-w-[32rem] text-left text-xs">
              <thead className="border-b border-border bg-muted/50 text-muted-foreground"><tr>
                {["担当 / モデル", "試行", "時間", "入力", "出力"].map((label, i) => <th scope="col" key={label} className={cn("px-3 py-2 font-medium", i > 0 && "text-right")}>{label}</th>)}
              </tr></thead>
              <tbody className="divide-y divide-border">{data.usage.map((row, index) => <tr key={row.agent + "/" + row.model + "/" + row.executor + "/" + index}>
                <td className="px-3 py-2"><span className="font-medium">{row.agent}</span><br/><span className="text-muted-foreground [overflow-wrap:anywhere]">{row.model} · {row.executor}</span></td>
                <td className="px-3 py-2 text-right tabular-nums">{row.attempts}</td><td className="whitespace-nowrap px-3 py-2 text-right tabular-nums">{(row.seconds / 3600).toFixed(2)}h</td>
                <td className="px-3 py-2 text-right tabular-nums">{row.input_tokens == null ? "不明" : (row.tokens_complete ? "" : "≥") + row.input_tokens.toLocaleString()}</td>
                <td className="px-3 py-2 text-right tabular-nums">{row.output_tokens == null ? "不明" : (row.tokens_complete ? "" : "≥") + row.output_tokens.toLocaleString()}</td>
              </tr>)}</tbody>
            </table>
          </div>}
        </section>
      </>}
    </div>
  );
}
