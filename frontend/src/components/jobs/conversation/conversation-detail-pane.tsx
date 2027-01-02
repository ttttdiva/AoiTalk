"use client";

import useSWR from "swr";
import { ExternalLink } from "lucide-react";

import {
  jobsApi,
  type ConversationEntry,
  type ConversationEntryDetail,
  type ConversationParticipant,
  type ConversationSignal,
  type JobAttemptTranscript,
} from "@/lib/jobs-api";
import { RouteChain, RouteChips } from "./conversation-bubbles";
import { ENTRY_KIND_LABELS, formatTimeSpan } from "./types";
import { ModelIdentity, ReadableBody, ReviewFindings, TranscriptContent } from "./conversation-content";

const SIGNAL_BORDER: Record<string, string> = {
  bad: "border-l-destructive",
  warn: "border-l-amber-500",
  info: "border-l-sky-500",
  ok: "border-l-emerald-500",
};

export function ConversationDetailPane({
  rootJobId,
  signals,
  selectedEntry,
  participants,
  onJumpSignal,
  compact = false,
  active = false,
}: {
  rootJobId: string;
  signals: ConversationSignal[];
  selectedEntry: ConversationEntry | null;
  participants: Map<string, ConversationParticipant>;
  onJumpSignal: (signal: ConversationSignal) => void;
  compact?: boolean;
  active?: boolean;
}) {
  const detailQuery = useSWR<ConversationEntryDetail>(
    selectedEntry ? ["job-conversation-entry", rootJobId, selectedEntry.id] : null,
    () => jobsApi.conversationEntry(rootJobId, selectedEntry!.id),
    { revalidateOnFocus: false, shouldRetryOnError: false, refreshInterval: active ? 5000 : 0 },
  );

  const attemptJobId = selectedEntry?.progress?.job_id ?? selectedEntry?.job_id ?? rootJobId;
  const attemptId = selectedEntry?.progress?.attempt_id ?? selectedEntry?.attempt?.id ?? null;

  const transcriptQuery = useSWR<JobAttemptTranscript>(
    attemptId ? ["job-attempt-transcript", attemptJobId, attemptId] : null,
    () => jobsApi.attemptTranscript(attemptJobId, attemptId!, { detail: "full", limit: 200 }),
    { revalidateOnFocus: false, shouldRetryOnError: false, refreshInterval: active ? 5000 : 0 },
  );

  const warnCount = signals.filter((s) => s.severity === "warn" || s.severity === "bad").length;
  const displayEntry = detailQuery.data?.entry ?? selectedEntry;
  const fromName = displayEntry ? participants.get(displayEntry.from)?.name ?? "システム" : "";
  const toName =
    displayEntry?.to === "all"
      ? "全員"
      : displayEntry?.to
        ? participants.get(displayEntry.to)?.name ?? null
        : null;
  const kindLabel = displayEntry ? ENTRY_KIND_LABELS[displayEntry.kind] ?? displayEntry.kind : "";
  const compareRows = detailQuery.data?.compare ?? [];
  const promptUrl = detailQuery.data?.prompt_url ?? null;
  const promptManifest = detailQuery.data?.prompt_manifest ?? null;
  const artifacts = detailQuery.data?.artifacts ?? [];
  const tx = transcriptQuery.data;

  return (
    <aside className={compact ? "flex min-h-0 flex-1 flex-col overflow-y-auto bg-muted/20 p-3 text-[13px]" : "flex min-h-0 flex-col overflow-y-auto border-l bg-muted/20 p-3 text-[13px]"}>
      {!compact ? <div>
        <div className="mb-1.5 text-[11px] tracking-wide text-muted-foreground">
          気づき（{signals.length} 件{warnCount > 0 ? ` · 注意 ${warnCount}` : ""}）
        </div>
        {signals.length === 0 ? (
          <p className="rounded-lg border bg-card px-2.5 py-2 text-xs text-muted-foreground">
            目立った異常は見つかっていません。
          </p>
        ) : (
          <div className="space-y-1.5" data-testid="conversation-signals">
            {signals.map((sig) => (
              <button
                key={sig.id}
                type="button"
                onClick={() => onJumpSignal(sig)}
                className={`block w-full rounded-lg border border-l-[3px] bg-card px-2.5 py-2 text-left transition-colors hover:bg-muted/50 ${
                  SIGNAL_BORDER[sig.severity] ?? SIGNAL_BORDER.info
                }`}
              >
                <b className="block text-[13px] text-foreground">{sig.title}</b>
                <p className="mt-0.5 text-xs text-muted-foreground">{sig.summary}</p>
              </button>
            ))}
          </div>
        )}
      </div> : null}

      {displayEntry ? (
        <div className={compact ? "min-w-0" : "mt-4 border-t pt-3"} data-testid="conversation-detail-pane">
          <div className="mb-1 text-[11px] tracking-wide text-muted-foreground">選んだ発言</div>
          <div className="flex flex-wrap items-baseline gap-1.5 text-xs text-muted-foreground">
            <b className="text-sm text-foreground">
              {kindLabel}
              {displayEntry.headline && displayEntry.headline !== kindLabel ? ` · ${displayEntry.headline}` : ""}
            </b>
            <span>
              {fromName}
              {toName ? ` → ${toName}` : ""}
            </span>
            {displayEntry.step?.title ? <span>· {displayEntry.step.title}</span> : null}
            <span>· {formatTimeSpan(displayEntry.at, displayEntry.until)}</span>
          </div>

          {compact && displayEntry.route ? <div className="mt-2"><ModelIdentity provider={displayEntry.route.provider} model={displayEntry.route.model} effort={displayEntry.route.effort} executor={displayEntry.route.executor_label} unknown /></div> : <RouteChips route={displayEntry.route} />}
          {detailQuery.isLoading ? <p className="mt-1 text-xs text-muted-foreground">全文を読み込み中…</p> : null}
          {detailQuery.error ? <p role="alert" className="mt-1 text-xs text-destructive">全文を取得できませんでした。 <button type="button" className="underline" onClick={() => void detailQuery.mutate()}>再取得</button></p> : null}

          {displayEntry.body ? (
            <div className="mt-2 whitespace-pre-wrap [overflow-wrap:anywhere] rounded-lg border bg-card px-2.5 py-2 text-[13px]">
              <ReadableBody body={displayEntry.body} compact={false} verbatim={displayEntry.flags?.includes("team_message")} />
            </div>
          ) : null}

          {(displayEntry.route_changes ?? []).length > 0 ? (
            <div className="mt-2">
              <RouteChain hops={displayEntry.route_changes ?? []} />
            </div>
          ) : null}

          {compareRows.length > 0 ? (
            <details className="mt-3 rounded-md border px-2 py-1.5" data-testid="conversation-compare" open={!compact || undefined}>
              <summary className="cursor-pointer text-[11px] tracking-wide text-muted-foreground">依頼と指示を並べる</summary>
              <div className="space-y-1.5">
                {compareRows.map((row, idx) => (
                  <div key={idx} className="grid grid-cols-[84px_minmax(0,1fr)] items-start gap-2 text-xs">
                    <span className="pt-1 text-right text-muted-foreground">{row.label}</span>
                    <div
                      className={`rounded-md border bg-card px-2 py-1 whitespace-pre-wrap [overflow-wrap:anywhere] ${
                        row.kind === "request"
                          ? "border-l-[3px] border-l-teal-500"
                          : row.kind === "system"
                            ? "border-l-[3px] border-l-amber-500"
                            : ""
                      }`}
                    >
                      {row.text}
                    </div>
                  </div>
                ))}
              </div>
            </details>
          ) : null}

          <ReviewFindings entry={displayEntry} compact={false} />

          {attemptId && transcriptQuery.isLoading ? <p className="mt-3 text-xs text-muted-foreground">実行記録を読み込み中…</p> : null}
          {attemptId && transcriptQuery.error ? <p role="alert" className="mt-3 text-xs text-destructive">実行記録を読み込めませんでした。 <button type="button" className="underline" onClick={() => void transcriptQuery.mutate()}>再取得</button></p> : null}
          {attemptId && tx && !tx.items?.length ? <p className="mt-3 text-xs text-muted-foreground">まだ記録された途中経過はありません。</p> : null}
          {tx && (tx.items?.length ?? 0) > 0 ? (
            <div className="mt-3">
              <h3 className="mb-2 text-xs font-medium text-muted-foreground">実行ログ</h3>
              <TranscriptContent data={tx} compact={compact} />
            </div>
          ) : null}

          {promptUrl || artifacts.length > 0 ? (
            <div className="mt-3 flex flex-wrap gap-2">
              {promptUrl ? (
                <a
                  href={jobsApi.artifactProxyUrl(promptUrl)}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 rounded-md border bg-card px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                >
                  渡した全文を見る
                  <ExternalLink className="size-3" />
                </a>
              ) : null}
              {artifacts.map((art) => (
                <a
                  key={art.id}
                  href={jobsApi.artifactProxyUrl(art.url)}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 rounded-md border bg-card px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                >
                  成果物: {art.title}
                  <ExternalLink className="size-3" />
                </a>
              ))}
            </div>
          ) : null}

          {promptManifest && Array.isArray(promptManifest.sections) && promptManifest.sections.length > 0 ? (
            <details className="mt-2 text-xs text-muted-foreground">
              <summary className="cursor-pointer">渡した文脈の構成を見る</summary>
              <ul className="mt-1 space-y-0.5 pl-4">
                {(promptManifest.sections as { name?: string; bytes?: number }[]).map((sec, idx) => (
                  <li key={idx}>
                    {sec.name}: {Math.max(1, Math.round((sec.bytes ?? 0) / 1024))}KB
                  </li>
                ))}
              </ul>
            </details>
          ) : null}

          <p className="mt-3 text-[11px] text-muted-foreground/80">
            内部の ID や工程キーは出していません。モデル名と effort は記録のまま表示しています。
          </p>
        </div>
      ) : null}
    </aside>
  );
}
