"use client";

import { AlertCircle, CheckSquare, Flag, FolderOpen, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useRelatedTasks, type RelatedTaskSummary } from "@/components/chat/use-related-tasks";

export type { RelatedTaskSummary };

function statusLabel(status: string | null | undefined): string {
  const normalized = String(status ?? "").trim().toLowerCase();
  const labels: Record<string, string> = {
    running: "実行中",
    pending: "待機中",
    queued: "待機中",
    succeeded: "完了",
    completed: "完了",
    done: "完了",
    failed: "失敗",
    cancelled: "キャンセル",
    canceled: "キャンセル",
    blocked: "保留",
    in_progress: "進行中",
  };
  return labels[normalized] ?? (status || "状態不明");
}

/** The tasks tab body: related tasks for the current conversation. */
export function RelatedTasksSection({
  sessionId,
  active = true,
  polling = false,
  onTaskClick,
  onTasksChange,
}: {
  sessionId: string | null;
  active?: boolean;
  polling?: boolean;
  onTaskClick: (taskId: string) => void;
  onTasksChange?: (tasks: RelatedTaskSummary[]) => void;
}) {
  const data = useRelatedTasks(sessionId, {
    active,
    polling,
    onTasksChange,
  });
  return <RelatedTasksList {...data} onTaskClick={onTaskClick} />;
}

export function RelatedTasksList({
  tasks,
  initialLoading,
  loading,
  error,
  refresh,
  onTaskClick,
}: {
  tasks: RelatedTaskSummary[];
  initialLoading: boolean;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  onTaskClick: (taskId: string) => void;
}) {
  return (
    <section className="space-y-3 px-4 py-4" aria-busy={loading}>
      <h3 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-text-secondary">
        関連タスク <span className="ml-1 rounded bg-surface-slate px-1.5 py-0.5 font-mono text-[10px] font-normal">{tasks.length}</span>
      </h3>
      {error && (
        <div role="alert" className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-xs text-destructive">
          <div className="flex items-start gap-2">
            <AlertCircle aria-hidden="true" className="mt-0.5 size-3.5 shrink-0" />
            <div className="min-w-0 flex-1">
              <p>{error}</p>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="mt-1 h-6 px-1.5 text-xs text-destructive hover:text-destructive"
                onClick={() => { if (!loading) void refresh(); }}
                aria-disabled={loading}
                aria-label="関連タスクを再取得"
              >
                再取得
              </Button>
            </div>
          </div>
        </div>
      )}
      {initialLoading && (
        <p role="status" className="flex items-center gap-2 px-2 py-2 text-xs text-text-secondary">
          <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
          {tasks.length > 0 ? "関連タスクを更新中…" : "関連タスクを読み込み中…"}
        </p>
      )}
      {tasks.length === 0 && !initialLoading && !error ? (
        <p className="px-2 py-1 text-xs text-text-secondary">
          このチャットに関連するタスクはありません
        </p>
      ) : tasks.length > 0 ? (
        <div className="space-y-1">
          {tasks.map((task) => (
            <button
              key={task.id}
              type="button"
              className="group relative w-full rounded-md border border-border-subtle bg-surface-slate p-3 text-left transition-colors hover:border-primary/60 hover:bg-surface-container-high"
              onClick={() => onTaskClick(task.id)}
            >
              <div className="flex items-start gap-2">
                <span className="absolute inset-y-0 left-0 w-0.5 rounded-l bg-transparent transition-colors group-hover:bg-primary" />
                <CheckSquare className="mt-0.5 size-4 shrink-0 text-primary" />
                <span className="min-w-0 flex-1 truncate text-[13px] font-medium">
                  {task.title}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap gap-x-2 gap-y-1 text-[11px] text-text-secondary">
                <span>{statusLabel(task.status)}</span>
                <span>
                  <Flag className="mr-0.5 inline size-3" />
                  {task.priority || "優先度未設定"}
                </span>
                {task.project_name && (
                  <span>
                    <FolderOpen className="mr-0.5 inline size-3" />
                    {task.project_name}
                  </span>
                )}
              </div>
            </button>
          ))}
        </div>
      ) : null}
    </section>
  );
}
