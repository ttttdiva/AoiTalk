"use client";

import { useState } from "react";
import useSWR from "swr";
import { BookOpen, ChevronRight, History, RotateCcw } from "lucide-react";

import { ExecutionView, executionTime } from "@/components/tasks/task-execution-view";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { AgentApiError } from "@/lib/agents-api";
import { withBasePath } from "@/lib/base-path";
import { jobStatusLabel, ownerJobText } from "@/lib/job-display";
import { jobsApi, type TaskRecordJob, type TaskRecords } from "@/lib/jobs-api";

/** 進捗の記録は最新のこの件数だけを先に見せる。 */
export const PROGRESS_PREVIEW_LIMIT = 8;
/** これより長い結果は折りたたむ。 */
const RESULT_PREVIEW_CHARS = 280;
/** 進行中の仕事がある間だけ読み直す間隔。 */
const ACTIVE_REFRESH_MS = 15_000;
const ACTIVE_STATUSES = new Set(["queued", "running", "waiting_human", "waiting_child"]);
const ORIGIN_LABELS: Record<string, string> = {
  chat: "会話から依頼", child: "親の仕事から", scheduler: "定期実行", recorder: "記録係",
};

export const taskRecordsKey = (taskId: string) => ["task-records", taskId] as const;

function formatTime(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function JobResult({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const long = text.length > RESULT_PREVIEW_CHARS || text.split("\n").length > 4;
  return (
    <div className="space-y-1">
      <p className="text-xs text-muted-foreground">結果</p>
      <p className={`whitespace-pre-wrap [overflow-wrap:anywhere] ${long && !expanded ? "line-clamp-4" : ""}`}>{text}</p>
      {long ? (
        <button type="button" className="text-xs text-primary hover:underline" aria-expanded={expanded} onClick={() => setExpanded((value) => !value)}>
          {expanded ? "折りたたむ" : "続きを表示"}
        </button>
      ) : null}
    </div>
  );
}

function JobRecoveryActions({ job, readOnly, onChanged }: { job: TaskRecordJob; readOnly: boolean; onChanged: () => Promise<unknown> }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const restart = async () => {
    setBusy(true);
    setFailed(false);
    try {
      // 止まっている仕事は一度止めてから、同じ仕事をやり直す。
      if (job.stalled) await jobsApi.cancel(job.job_id);
      await jobsApi.retry(job.job_id);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
      await onChanged();
    }
  };
  if (readOnly || (!job.stalled && !job.resumable)) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void restart()}>
        <RotateCcw className="size-3.5" />
        {busy ? "処理中…" : job.stalled ? "止めてやり直す" : "再開"}
      </Button>
      {failed && <span role="status" className="text-xs text-destructive">再開できませんでした。仕事の画面で状態を確認してください。</span>}
    </div>
  );
}

function JobCard({ job, readOnly, onChanged, hideRecovery = false }: { job: TaskRecordJob; readOnly: boolean; onChanged: () => Promise<unknown>; hideRecovery?: boolean }) {
  const result = ownerJobText(job.result_summary);
  const meta = [
    job.assignee_name ? `担当: ${job.assignee_name}` : null,
    ORIGIN_LABELS[job.origin] ?? null,
    formatTime(job.created_at) ? `受付 ${formatTime(job.created_at)}` : null,
  ].filter(Boolean).join(" · ");
  return (
    <li className="min-w-0 space-y-2 border-b border-border py-2.5 text-sm last:border-b-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{job.title}</span>
        <Badge variant="secondary">{jobStatusLabel(job.status)}</Badge>
        {job.stalled ? <Badge variant="outline">止まっている疑い</Badge> : null}
      </div>
      {meta ? <p className="text-xs text-muted-foreground">{meta}</p> : null}
      <nav aria-label="仕事へのリンク" className="flex flex-wrap gap-3">
        <a className="text-primary underline" href={withBasePath(`/operations?tab=work&job_id=${encodeURIComponent(job.job_id)}`)}>仕事を開く</a>
        <a className="text-primary underline" href={withBasePath(`/operations/jobs/${encodeURIComponent(job.job_id)}`)}>やり取り</a>
        {job.origin_session_id ? (
          <a className="text-primary underline" href={withBasePath(`/chat?s=${encodeURIComponent(job.origin_session_id)}`)}>依頼元の会話を開く</a>
        ) : null}
      </nav>
      {result ? <JobResult text={result} /> : null}
      {!hideRecovery && <JobRecoveryActions job={job} readOnly={readOnly} onChanged={onChanged} />}
    </li>
  );
}

/**
 * Task に結び付いた Agent の仕事と、その出来事から機械的に追記された進捗の記録。
 * セッションが消えても、Task を見れば進み具合が分かるようにする。
 */
export function TaskProgressRecords({ taskId, readOnly = false }: { taskId: string | null; readOnly?: boolean }) {
  const [showAll, setShowAll] = useState(false);
  const [showAttempts, setShowAttempts] = useState(false);
  const { data, error, mutate } = useSWR<TaskRecords>(
    taskId ? taskRecordsKey(taskId) : null,
    () => jobsApi.taskRecords(taskId!),
    {
      revalidateOnFocus: false,
      shouldRetryOnError: false,
      refreshInterval: (latest) => (latest?.jobs.some((job) => ACTIVE_STATUSES.has(job.status)) ? ACTIVE_REFRESH_MS : 30_000),
    },
  );
  if (!taskId) return null;
  if (error) {
    // 読めない Task（404）には記録を出さない。
    if (error instanceof AgentApiError && error.status === 404) return null;
    return (
      <p className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        進捗の記録を読み込めませんでした。
        <button type="button" className="text-xs text-primary hover:underline" onClick={() => void mutate()}>読み直す</button>
      </p>
    );
  }
  if (!data) return null;
  const { jobs, progress, docs } = data;
  if (!data.execution && jobs.length === 0 && progress.length === 0 && !data.attempts?.length && docs.length === 0) return null;
  const hidden = showAll ? 0 : Math.max(0, progress.length - PROGRESS_PREVIEW_LIMIT);
  const visible = progress.slice(hidden);
  const jobTitles = new Map(jobs.map((job) => [job.job_id, job.title]));
  const currentJob = jobs.find((job) => job.job_id === data.execution?.job_id);
  const attempts = data.attempts ?? [];
  const attemptLimit = data.execution ? 3 : 8;
  const historyCount = jobs.length + progress.length + docs.length;
  const history = (
    <>
      {jobs.length ? (
        <ul className="divide-y divide-border" aria-label="結び付いた仕事">
          {(data.execution ? [...jobs].reverse() : jobs).map((job) => (
            <JobCard key={job.job_id} job={job} readOnly={readOnly} onChanged={() => mutate()} hideRecovery={Boolean(data.execution && job.job_id === currentJob?.job_id)} />
          ))}
        </ul>
      ) : null}
      {progress.length ? (
        <div className="space-y-1">
          {hidden > 0 ? (
            <button type="button" className="text-xs text-primary hover:underline" onClick={() => setShowAll(true)}>
              もっと見る（古い記録 {hidden} 件）
            </button>
          ) : null}
          <ol className="divide-y divide-border" aria-label="進捗の時系列">
            {visible.map((entry) => (
              <li key={entry.id} className="py-1.5 text-sm">
                <time className="mr-2 text-xs tabular-nums text-muted-foreground" dateTime={entry.created_at ?? undefined}>{formatTime(entry.created_at)}</time>
                {jobs.length > 1 && entry.job_id && jobTitles.has(entry.job_id) ? (
                  <span className="mr-1 text-xs text-muted-foreground">[{jobTitles.get(entry.job_id)}]</span>
                ) : null}
                <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">{ownerJobText(entry.message) || entry.message}</span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}
      {docs.length ? (
        <div className="space-y-1">
          <p className="text-xs text-muted-foreground">記録係の Docs</p>
          <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            {docs.map((doc) => (
              <li key={doc.node_id}>
                <a className="inline-flex items-center gap-1 text-primary underline" href={withBasePath(`/docs/${encodeURIComponent(doc.node_id)}`)}>
                  <BookOpen className="size-3.5" />{doc.title || "無題"}
                </a>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </>
  );
  return (
    <section aria-label="進捗の記録" className="min-w-0 space-y-3">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <History className="size-4 text-muted-foreground" aria-hidden="true" />
        {data.execution ? "エージェントの実行状況" : "進捗の記録"}
      </h2>
      {data.execution && (
        <>
          <ExecutionView execution={data.execution} showSteps />
          {currentJob && <JobRecoveryActions job={currentJob} readOnly={readOnly} onChanged={() => mutate()} />}
        </>
      )}
      {attempts.length > 0 && (
        <section className="space-y-1.5 rounded-md border border-border bg-card px-3 py-2" aria-label="担当・モデルの実行履歴">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-medium">担当・モデルの実行履歴</h3>
            <span className="text-xs tabular-nums text-muted-foreground">{attempts.length}件{data.more_attempts ? "以上" : ""}</span>
          </div>
          <ol className="divide-y divide-border">
            {(showAttempts ? attempts : attempts.slice(0, attemptLimit)).map((attempt) => (
              <li key={attempt.id} className="space-y-1 py-2 text-xs">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  <time className="tabular-nums text-muted-foreground" dateTime={attempt.started_at ?? undefined}>{executionTime(attempt.started_at)}</time>
                  <span className="min-w-0 flex-1 font-medium [overflow-wrap:anywhere]">{attempt.title}</span>
                  <Badge variant="outline" className="rounded-md">{jobStatusLabel(attempt.status)}</Badge>
                </div>
                <p className="text-muted-foreground [overflow-wrap:anywhere]">{[attempt.agent, attempt.model, attempt.executor].filter(Boolean).join(" / ") || "担当不明"}{attempt.ended_at ? " · 終了 " + executionTime(attempt.ended_at) : ""}</p>
                {attempt.reason && <p className="whitespace-pre-wrap text-destructive [overflow-wrap:anywhere]">{attempt.reason}</p>}
              </li>
            ))}
          </ol>
          {attempts.length > attemptLimit && (
            <button type="button" aria-expanded={showAttempts} className="rounded py-1 text-xs font-medium text-foreground underline underline-offset-2" onClick={() => setShowAttempts(!showAttempts)}>
              {showAttempts ? "折りたたむ" : "さらに表示（" + (attempts.length - attemptLimit) + "件）"}
            </button>
          )}
          {data.more_attempts && <p className="text-xs text-muted-foreground">最新100試行を表示。全履歴はJobの実行詳細で確認できます。</p>}
        </section>
      )}
      {historyCount > 0 && (data.execution ? (
        <details className="group/history rounded-md border border-border bg-card px-3 py-2">
          <summary className="flex cursor-pointer list-none items-center gap-2 rounded py-1 text-sm font-medium focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight className="size-4 shrink-0 text-muted-foreground group-open/history:rotate-90" aria-hidden="true" />
            <span className="min-w-0 flex-1">Jobの履歴・結果・進捗記録</span>
            <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{historyCount}件</span>
          </summary>
          <div className="mt-2 space-y-3 border-t border-border pt-2">{history}</div>
        </details>
      ) : <div className="space-y-3">{history}</div>)}
    </section>
  );
}
