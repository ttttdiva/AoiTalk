"use client";

import { useMemo } from "react";
import {
  AlertCircle,
  CheckCircle2,
  CircleSlash2,
  Loader2,
  XCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAgentRun } from "@/hooks/use-agent-run";
import {
  extractSubagentSummaries,
  type SubagentRunStatus,
} from "@/lib/agent-run-timeline-rows";

const SUBAGENT_STATUS_LABELS: Record<SubagentRunStatus, string> = {
  running: "実行中",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "キャンセル",
};

function SubagentStatusIcon({ status }: { status: SubagentRunStatus }) {
  if (status === "running") {
    return <Loader2 className="size-4 shrink-0 animate-spin text-primary" />;
  }
  if (status === "succeeded") {
    return <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />;
  }
  if (status === "failed") {
    return <XCircle className="size-4 shrink-0 text-destructive" />;
  }
  return <CircleSlash2 className="size-4 shrink-0 text-amber-600" />;
}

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

/** The execution tab's lower half: the recorded subagent runs of the current AgentRun. */
export function ExecutionRecordSection({
  agentRunId,
  active = true,
}: {
  agentRunId?: string | null;
  active?: boolean;
}) {
  const {
    run: agentRun,
    error: agentRunError,
    loading: agentRunLoading,
    refresh: refreshAgentRun,
  } = useAgentRun(active ? agentRunId ?? null : null, {
    poll: Boolean(active && agentRunId),
  });
  const subagents = useMemo(
    () => extractSubagentSummaries(agentRun?.timeline ?? []),
    [agentRun?.timeline],
  );
  return (
    <section className="space-y-3 border-b border-border-subtle px-4 py-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-text-secondary">
          旧実行の記録
          {subagents.length > 0 && (
            <span className="ml-1 font-normal">({subagents.length})</span>
          )}
        </h3>
        {agentRun?.status && (
          <span className="text-[10px] text-text-secondary">
            状態: {statusLabel(agentRun.status)}
          </span>
        )}
      </div>

      {agentRunError ? (
        <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-xs text-destructive">
          <div className="flex items-start gap-2">
            <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
            <div className="min-w-0 flex-1">
              <p>旧実行の記録を取得できませんでした</p>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="mt-1 h-6 px-1.5 text-xs text-destructive hover:text-destructive"
                onClick={() => void refreshAgentRun()}
                disabled={agentRunLoading}
              >
                再取得
              </Button>
            </div>
          </div>
        </div>
      ) : !agentRunId ? (
        <p className="py-2 text-xs text-text-secondary">
          このChatに旧実行の記録はありません
        </p>
      ) : agentRunLoading && !agentRun ? (
        <p className="flex items-center gap-2 py-2 text-xs text-text-secondary">
          <Loader2 className="size-3.5 animate-spin" />
          旧実行の記録を読み込み中…
        </p>
      ) : subagents.length === 0 ? (
        <p className="py-2 text-xs text-text-secondary">
          この実行には旧実行の記録がありません
        </p>
      ) : (
        <div className="space-y-2">
          {subagents.map((subagent) => {
            const providerModel = [subagent.provider, subagent.model]
              .filter(Boolean)
              .join(" / ");
            return (
              <div
                key={subagent.key}
                data-subagent-status={subagent.status}
                className="rounded-md border border-border-subtle bg-surface-slate px-3 py-2.5"
              >
                <div className="flex min-w-0 items-start gap-2">
                  <SubagentStatusIcon status={subagent.status} />
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-center justify-between gap-2">
                      <span className="min-w-0 truncate text-xs font-medium">
                        {subagent.name}
                      </span>
                      <span
                        className="shrink-0 text-[10px] text-text-secondary"
                        title={subagent.status}
                      >
                        {SUBAGENT_STATUS_LABELS[subagent.status]}
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] leading-relaxed text-text-secondary [overflow-wrap:anywhere]">
                      {subagent.action}
                    </p>
                    {providerModel && (
                      <p className="mt-1 truncate text-[10px] text-text-secondary/70">
                        {providerModel}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
