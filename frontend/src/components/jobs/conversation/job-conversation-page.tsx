"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import { ArrowLeft, ChevronDown, ChevronRight, Search } from "lucide-react";

import { Amendment, useJobEventRevalidate } from "@/components/jobs/job-views";
import { Checkbox } from "@/components/ui/checkbox";
import { useChatSessionsOptional } from "@/contexts/chat-session-context";
import { useWebSocket } from "@/hooks/use-websocket";
import {
  jobsApi,
  type ConversationEntry,
  type ConversationParticipant,
  type ConversationSignal,
  type Job,
  type JobConversation,
} from "@/lib/jobs-api";
import { ConversationTimelineNodes, ParticipantAvatar } from "./conversation-bubbles";
import { ConversationDetailPane } from "./conversation-detail-pane";
import {
  buildTimelineTree,
  ENTRY_KIND_LABELS,
  formatDurationShortMinutes,
  formatJstDateTime,
  formatJstTime,
  type ConversationFilter,
  type TimelineNode,
} from "./types";

const ACTIVE_STATUSES = new Set(["queued", "running", "waiting_human", "waiting_child"]);
const FILTER_OPTIONS: { id: ConversationFilter; label: string }[] = [
  { id: "all", label: "すべて" },
  { id: "human", label: "人が関わる所" },
  { id: "judge", label: "判定と差し戻し" },
  { id: "route", label: "担当の交代" },
];

const STATUS_BADGE: Record<string, string> = {
  failed: "border-destructive text-destructive",
  succeeded: "border-emerald-500 text-emerald-600 dark:text-emerald-400",
  waiting_human: "border-amber-500 text-amber-600 dark:text-amber-400",
  running: "border-sky-500 text-sky-600 dark:text-sky-400",
  queued: "border-muted-foreground text-muted-foreground",
  waiting_child: "border-violet-500 text-violet-600 dark:text-violet-400",
  cancelled: "border-muted-foreground text-muted-foreground",
};

const DOT_TONE: Record<string, string> = {
  failed: "bg-destructive",
  succeeded: "bg-emerald-500",
  waiting_human: "bg-amber-500",
  running: "bg-sky-500",
};

const OUTLINE_KINDS = new Set([
  "request",
  "plan",
  "plan_returned",
  "instruction",
  "verdict",
  "question",
  "amendment",
  "result",
  "end",
]);

function renderOutlineNodes(
  nodes: TimelineNode[],
  participants: Map<string, ConversationParticipant>,
  signalsById: Map<string, ConversationSignal>,
  onJump: (targetId: string, entry?: ConversationEntry) => void,
  depth = 0,
): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  for (const node of nodes) {
    if (node.type === "gap") continue;
    if (node.type === "loop") {
      const verdicts = node.entries.filter((e) => e.kind === "verdict").length;
      out.push(
        <button
          key={node.id}
          type="button"
          onClick={() => onJump(`loop-${node.id}`, node.entries[0])}
          className="grid w-full grid-cols-[42px_minmax(0,1fr)_10px] items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-muted/60"
        >
          <span className="tabular-nums text-muted-foreground/70">{formatJstTime(node.entries[0]?.at)}</span>
          <span className="truncate text-foreground">繰り返し: 差し戻し {Math.max(verdicts, 1)} 回</span>
          <span className="size-1.5 rounded-full bg-amber-500" />
        </button>,
      );
      continue;
    }
    if (node.type === "child") {
      out.push(
        <button
          key={node.entry.id}
          type="button"
          onClick={() => onJump(`entry-${node.entry.id}`, node.entry)}
          className="grid w-full grid-cols-[42px_minmax(0,1fr)_10px] items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-muted/60"
        >
          <span className="tabular-nums text-muted-foreground/70">{formatJstTime(node.entry.at)}</span>
          <span className="truncate text-foreground">▾ 子の仕事: {node.entry.child?.title ?? node.entry.headline}</span>
          <span />
        </button>,
      );
      out.push(...renderOutlineNodes(node.children, participants, signalsById, onJump, depth + 1));
      continue;
    }
    const e = node.entry;
    if (!OUTLINE_KINDS.has(e.kind)) continue;
    const sig = (e.signal_ids ?? []).map((id) => signalsById.get(id)).find(Boolean);
    const fromName = participants.get(e.from)?.name ?? "";
    const label =
      e.kind === "verdict"
        ? `${e.headline}（${fromName}）`
        : `${ENTRY_KIND_LABELS[e.kind] ?? e.kind}${e.step?.title && e.kind !== "plan" ? `：${e.step.title}` : ""}`;
    out.push(
      <button
        key={e.id}
        type="button"
        onClick={() => onJump(`entry-${e.id}`, e)}
        className="grid w-full grid-cols-[42px_minmax(0,1fr)_10px] items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs text-muted-foreground hover:bg-muted/60"
      >
        <span className="tabular-nums text-muted-foreground/70">{formatJstTime(e.at)}</span>
        <span className={`truncate text-foreground ${depth > 0 ? "pl-3" : ""}`}>{label}</span>
        {sig ? (
          <span
            className={`size-1.5 rounded-full ${
              sig.severity === "bad"
                ? "bg-destructive"
                : sig.severity === "warn"
                  ? "bg-amber-500"
                  : "bg-sky-500"
            }`}
          />
        ) : (
          <span />
        )}
      </button>,
    );
  }
  return out;
}

export function JobConversationPage({ jobId }: { jobId: string }) {
  const searchParams = useSearchParams();
  const focusParam = searchParams?.get("focus") ?? null;

  const [filter, setFilter] = useState<ConversationFilter>("all");
  const [search, setSearch] = useState("");
  const [showProgressCounts, setShowProgressCounts] = useState(true);
  const [showDetails, setShowDetails] = useState(false);
  const [requestCollapsed, setRequestCollapsed] = useState(true);
  const [closedChildren, setClosedChildren] = useState<Set<string>>(() => new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [flashId, setFlashId] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [showAmend, setShowAmend] = useState(false);
  const focusApplied = useRef(false);

  const convQuery = useSWR<JobConversation>(
    ["job-conversation", jobId, showDetails],
    () => jobsApi.conversation(jobId, { include_details: showDetails }),
    {
      revalidateOnFocus: false,
      errorRetryInterval: 5000,
      errorRetryCount: 10,
      refreshInterval: (latest) => (latest && ACTIVE_STATUSES.has(latest.job.status) ? 15000 : 0),
    },
  );

  const data = convQuery.data ?? null;
  const rootJobId = data?.job.id ?? jobId;

  // Incremental revalidation via WebSocket `job.updated`
  const sessions = useChatSessionsOptional();
  const { lastMessage } = useWebSocket(sessions?.sessions[0]?.id ?? null);
  const incrementalRefresh = useCallback(async () => {
    const current = convQuery.data;
    if (!current || !current.cursor) {
      await convQuery.mutate();
      return;
    }
    try {
      const delta = await jobsApi.conversation(jobId, { after: current.cursor, include_details: showDetails });
      const seen = new Set(current.entries.map((e) => e.id));
      const merged = [...current.entries, ...delta.entries.filter((e) => !seen.has(e.id))];
      await convQuery.mutate({ ...delta, entries: merged }, { revalidate: false });
    } catch {
      await convQuery.mutate();
    }
  }, [convQuery, jobId, showDetails]);

  useJobEventRevalidate(lastMessage, rootJobId, incrementalRefresh);

  // Load live Job object when there is an open question or the user opens Amendment
  const hasAnswerableQuestion = useMemo(
    () => (data?.entries ?? []).some((e) => e.kind === "question" && e.question?.answerable),
    [data],
  );
  const questionJobId = useMemo(
    () => (data?.entries ?? []).find((e) => e.kind === "question" && e.question?.answerable)?.question?.job_id ?? rootJobId,
    [data, rootJobId],
  );
  const liveJobQuery = useSWR<Job>(
    hasAnswerableQuestion || showAmend ? ["job", questionJobId] : null,
    () => jobsApi.get(questionJobId),
    { revalidateOnFocus: false },
  );

  const participants = useMemo(() => {
    const map = new Map<string, ConversationParticipant>();
    for (const p of data?.participants ?? []) map.set(p.key, p);
    return map;
  }, [data]);

  const signalsById = useMemo(() => {
    const map = new Map<string, ConversationSignal>();
    for (const s of data?.signals ?? []) map.set(s.id, s);
    return map;
  }, [data]);

  const entriesById = useMemo(() => {
    const map = new Map<string, ConversationEntry>();
    for (const e of data?.entries ?? []) map.set(e.id, e);
    return map;
  }, [data]);

  const timelineTree = useMemo(() => buildTimelineTree(data?.entries ?? []), [data]);

  const jumpToTarget = useCallback(
    (domId: string, entry?: ConversationEntry) => {
      if (entry?.parent_entry_id) {
        setClosedChildren((prev) => {
          if (!prev.has(entry.parent_entry_id!)) return prev;
          const next = new Set(prev);
          next.delete(entry.parent_entry_id!);
          return next;
        });
      }
      if (entry) {
        setSelectedId(entry.id);
        setFlashId(entry.id);
      }
      window.setTimeout(() => {
        const el = document.getElementById(domId);
        el?.scrollIntoView?.({ block: "center", behavior: "smooth" });
      }, 30);
    },
    [],
  );

  // Derive initial selection without calling setState in an effect
  const defaultSelectedEntry = useMemo(() => {
    if (!data || !data.entries.length) return null;
    const targetKey = focusParam ? `child:${focusParam}` : data.focus_entry_id;
    if (targetKey) {
      const matched =
        entriesById.get(targetKey) ??
        data.entries.find((e) => e.id === focusParam || e.child?.job_id === focusParam);
      if (matched) return matched;
    }
    const firstWarn = data.signals.find((s) => s.severity === "warn" || s.severity === "bad");
    return (firstWarn?.jump_entry_id ? entriesById.get(firstWarn.jump_entry_id) : undefined) ?? data.entries[0];
  }, [data, entriesById, focusParam]);

  // DOM scroll synchronization only when `?focus=` or `focus_entry_id` targets an entry
  useEffect(() => {
    if (!data || focusApplied.current) return;
    const targetKey = focusParam ? `child:${focusParam}` : data.focus_entry_id;
    if (!targetKey) return;
    const matched =
      entriesById.get(targetKey) ??
      data.entries.find((e) => e.id === focusParam || e.child?.job_id === focusParam);
    if (!matched) return;
    focusApplied.current = true;
    const timer = window.setTimeout(() => {
      document.getElementById(`entry-${matched.id}`)?.scrollIntoView?.({ block: "center", behavior: "smooth" });
    }, 30);
    return () => window.clearTimeout(timer);
  }, [data, entriesById, focusParam]);

  const effectiveSelectedId = selectedId ?? defaultSelectedEntry?.id ?? null;
  const selectedEntry = effectiveSelectedId ? entriesById.get(effectiveSelectedId) ?? null : null;
  const waitingSignal = data?.signals.find((s) => s.kind === "waiting_human") ?? null;

  const handleApprovalAction = async (fn: () => Promise<unknown>) => {
    setApprovalBusy(true);
    try {
      await fn();
      await Promise.all([convQuery.mutate(), liveJobQuery.mutate()]);
    } finally {
      setApprovalBusy(false);
    }
  };

  const handleToggleChild = (id: string) => {
    setClosedChildren((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const metaParts = data
    ? [
        data.job.created_at ? `依頼 ${formatJstDateTime(data.job.created_at)}` : null,
        data.job.duration_ms != null ? `所要 ${formatDurationShortMinutes(data.job.duration_ms)}` : null,
        data.job.autonomy === "autonomous" ? "確認なし（自律）" : null,
        data.job.origin.label,
      ].filter(Boolean)
    : [];

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-background text-foreground" data-testid="job-conversation-page">
      {/* Top bar (48px) */}
      <header className="flex h-12 shrink-0 items-center gap-3 border-b bg-muted/30 px-4">
        <Link
          href="/operations?tab=work"
          className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-3.5" />
          仕事
        </Link>
        <h1 className="min-w-0 truncate text-[15px] font-semibold">
          {data?.job.title ?? "仕事のやり取り"}
        </h1>
        {data ? (
          <span
            className={`shrink-0 rounded-full border px-2.5 py-0.5 text-xs ${
              STATUS_BADGE[data.job.status] ?? STATUS_BADGE.queued
            }`}
          >
            {data.job.status_label}
          </span>
        ) : null}
        {metaParts.length > 0 ? (
          <span className="hidden shrink-0 text-xs text-muted-foreground xl:inline">{metaParts.join(" · ")}</span>
        ) : null}
        <div className="hidden shrink-0 items-center gap-0.5 lg:flex">
          {(data?.participants ?? [])
            .filter((p) => p.role !== "system")
            .slice(0, 6)
            .map((p) => (
              <ParticipantAvatar key={p.key} participant={p} size={24} />
            ))}
        </div>
        <div className="flex-1" />
        <div className="flex shrink-0 overflow-hidden rounded-lg border bg-background text-xs" role="group" aria-label="絞り込み">
          {FILTER_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setFilter(opt.id)}
              aria-pressed={filter === opt.id}
              className={`px-2.5 py-1 whitespace-nowrap transition-colors ${
                filter === opt.id ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <label className="relative hidden shrink-0 items-center xl:flex">
          <Search className="pointer-events-none absolute left-2.5 size-3.5 text-muted-foreground" />
          <input
            type="search"
            aria-label="やり取りを検索"
            placeholder="やり取りを検索"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="h-7 w-44 rounded-lg border bg-card pl-8 pr-2.5 text-xs placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
          />
        </label>
      </header>

      {/* Fixed waiting-human bar under header */}
      {waitingSignal ? (
        <div className="flex shrink-0 items-center justify-between border-b border-amber-500/40 bg-amber-500/10 px-4 py-1.5 text-xs text-amber-800 dark:text-amber-300">
          <span>{waitingSignal.summary}</span>
          <button
            type="button"
            className="font-medium underline"
            onClick={() => {
              const target = waitingSignal.jump_entry_id ? entriesById.get(waitingSignal.jump_entry_id) : undefined;
              if (target) jumpToTarget(`entry-${target.id}`, target);
            }}
          >
            質問へ移動
          </button>
        </div>
      ) : null}

      {/* 3-column body */}
      <div className="grid min-h-0 flex-1 grid-cols-[240px_minmax(0,1fr)_360px] 2xl:grid-cols-[280px_minmax(0,1fr)_440px]">
        {/* Left column: Job tree, Outline, Toggles */}
        <nav aria-label="仕事の目次" className="min-h-0 overflow-y-auto border-r bg-muted/20 p-3">
          <div className="mb-1.5 text-[11px] tracking-wide text-muted-foreground">仕事</div>
          <div className="space-y-0.5">
            {(data?.threads ?? []).map((t) => (
              <button
                key={t.job_id}
                type="button"
                style={{ paddingLeft: `${6 + t.depth * 14}px` }}
                onClick={() => {
                  const target = t.parent_entry_id ? entriesById.get(t.parent_entry_id) : data?.entries[0];
                  if (target) jumpToTarget(`entry-${target.id}`, target);
                }}
                className="flex w-full items-center gap-2 rounded-md py-1 pr-2 text-left text-xs hover:bg-muted/60"
              >
                <span className={`size-2 shrink-0 rounded-full ${DOT_TONE[t.status] ?? "bg-muted-foreground"}`} />
                <span className="truncate">{t.title}</span>
              </button>
            ))}
          </div>

          <div className="mt-4">
            <div className="mb-1.5 text-[11px] tracking-wide text-muted-foreground">流れ</div>
            <div className="space-y-0.5">
              {renderOutlineNodes(timelineTree, participants, signalsById, jumpToTarget)}
            </div>
          </div>

          <div className="mt-4 space-y-2 border-t pt-3 text-xs text-muted-foreground">
            <label className="flex cursor-pointer items-center gap-2">
              <Checkbox
                checked={showProgressCounts}
                onCheckedChange={(checked) => setShowProgressCounts(checked === true)}
              />
              <span>途中経過の件数を出す</span>
            </label>
            <label className="flex cursor-pointer items-center gap-2">
              <Checkbox
                checked={showDetails}
                onCheckedChange={(checked) => setShowDetails(checked === true)}
              />
              <span>システムの細かい記録（候補の表など）</span>
            </label>
          </div>

          {data && ACTIVE_STATUSES.has(data.job.status) ? (
            <div className="mt-4 border-t pt-3">
              <button
                type="button"
                className="text-xs text-primary underline"
                onClick={() => setShowAmend((v) => !v)}
              >
                {showAmend ? "修正指示を閉じる" : "指示を修正する"}
              </button>
              {showAmend && liveJobQuery.data && liveJobQuery.data.dossier?.engine !== "aoidots_assignments" ? (
                <p role="status">旧方式の記録には指示を追加できません。</p>
              ) : showAmend && liveJobQuery.data ? (
                <div className="mt-2">
                  <Amendment
                    job={liveJobQuery.data}
                    refresh={() => {
                      void convQuery.mutate();
                      void liveJobQuery.mutate();
                    }}
                  />
                </div>
              ) : null}
            </div>
          ) : null}
        </nav>

        {/* Center column: Pinned request + Chat timeline */}
        <main className="min-h-0 overflow-y-auto px-6 pb-10">
          {data ? (
            <div className={requestCollapsed ? "sticky top-0 z-10 bg-background pb-2.5 pt-3" : "bg-background pb-2.5 pt-3"}>
              <div className="mx-auto flex max-w-[900px] items-start gap-2.5 rounded-lg border border-l-[3px] border-l-teal-500 bg-card px-3 py-2 text-[13px]">
                <button
                  type="button"
                  onClick={() => setRequestCollapsed((v) => !v)}
                  aria-expanded={!requestCollapsed}
                  className="inline-flex shrink-0 items-center gap-1 text-xs font-semibold text-teal-700 dark:text-teal-300"
                >
                  {requestCollapsed ? <ChevronRight className="size-3.5" /> : <ChevronDown className="size-3.5" />}
                  依頼の原文
                </button>
                <div className={`min-w-0 flex-1 whitespace-pre-wrap [overflow-wrap:anywhere] ${requestCollapsed ? "line-clamp-1" : "max-h-[35vh] overflow-y-auto overscroll-contain"}`}>
                  {data.job.goal}
                </div>
              </div>
            </div>
          ) : null}

          <div className="mx-auto flex max-w-[900px] flex-col gap-2.5 pt-1" data-testid="conversation-timeline">
            {notice ? <p role="status" className="rounded-md border bg-card px-3 py-1.5 text-xs">{notice}</p> : null}

            {/* Calm inline error state inside timeline — never a red top banner */}
            {convQuery.error && !data ? (
              <div
                data-testid="conversation-inline-error"
                className="my-8 rounded-xl border bg-card px-5 py-6 text-center text-sm text-muted-foreground"
              >
                <p>やり取りを読み込めませんでした。自動で読み直します。</p>
                <button
                  type="button"
                  onClick={() => void convQuery.mutate()}
                  className="mt-2 text-xs text-primary underline"
                >
                  今すぐ読み直す
                </button>
              </div>
            ) : null}

            {convQuery.isLoading && !data ? (
              <div className="my-8 text-center text-sm text-muted-foreground">やり取りを読み込んでいます…</div>
            ) : null}

            {data ? (
              <ConversationTimelineNodes
                nodes={timelineTree}
                participants={participants}
                selectedId={effectiveSelectedId}
                flashId={flashId}
                filter={filter}
                search={search}
                showProgressCounts={showProgressCounts}
                closedChildren={closedChildren}
                onToggleChild={handleToggleChild}
                onSelect={(entry) => setSelectedId(entry.id)}
                liveJob={liveJobQuery.data ?? null}
                onRefreshJob={() => {
                  void convQuery.mutate();
                  void liveJobQuery.mutate();
                }}
                onNotice={setNotice}
                approvalBusy={approvalBusy}
                onApprovalAction={handleApprovalAction}
              />
            ) : null}
          </div>
        </main>

        {/* Right column: Signals + Selected entry detail */}
        <ConversationDetailPane
          rootJobId={rootJobId}
          signals={data?.signals ?? []}
          selectedEntry={selectedEntry}
          active={Boolean(data && ACTIVE_STATUSES.has(data.job.status))}
          participants={participants}
          onJumpSignal={(sig) => {
            const target = sig.jump_entry_id ? entriesById.get(sig.jump_entry_id) : undefined;
            if (sig.meta && typeof (sig.meta as { loop_group_id?: unknown }).loop_group_id === "string") {
              jumpToTarget(`loop-${String((sig.meta as { loop_group_id: string }).loop_group_id)}`, target);
            } else if (target) {
              jumpToTarget(`entry-${target.id}`, target);
            }
          }}
        />
      </div>
    </div>
  );
}
