"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { ChevronDown, ChevronRight, FileText, Settings } from "lucide-react";
import { ConversationRoleAvatar } from "./conversation-role-avatar";

import { Approval, Question, QuestionFollowup } from "@/components/jobs/job-views";
import type {
  ConversationEntry,
  ConversationParticipant,
  ConversationRoute,
  ConversationRouteHop,
  Job,
} from "@/lib/jobs-api";
import {
  formatDuration,
  formatDurationShortMinutes,
  formatJstDateTime,
  formatJstTime,
  formatTimeSpan,
  matchesFilter,
  matchesSearch,
  ROLE_TONE_CLASSES,
  type ConversationFilter,
  type TimelineNode,
} from "./types";

export function ParticipantAvatar({
  participant,
  size = 30,
}: {
  participant: ConversationParticipant | undefined;
  size?: number;
}) {
  return <ConversationRoleAvatar participant={participant} size={size} />;
}

export function RouteChips({ route }: { route: ConversationRoute | null | undefined }) {
  if (!route || !route.executor_label) return null;
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      <span className="rounded border border-border/70 bg-muted/60 px-1.5 py-0.5 font-mono text-[11px] text-foreground">
        {route.provider ? [route.provider, route.executor_label].filter((value, index, values) => values.indexOf(value) === index).join(" · ") : route.executor_label}
      </span>
      {route.model ? (
        <span className="rounded border border-border/70 bg-muted/60 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
          {route.model}
        </span>
      ) : null}
      {route.effort ? (
        <span className="rounded border border-border/70 bg-muted/60 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
          {route.effort}
        </span>
      ) : null}
    </div>
  );
}

export function RouteChain({ hops }: { hops: ConversationRouteHop[] }) {
  if (!hops.length) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      {hops.map((hop, idx) => (
        <span key={`${hop.executor}-${hop.model ?? ""}-${idx}`} className="inline-flex items-center gap-1">
          {idx > 0 ? <span className="text-muted-foreground/60">→</span> : null}
          <span
            className={`inline-flex flex-wrap items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11.5px] ${
              hop.ok
                ? "border-emerald-500/50 bg-card text-foreground"
                : "border-border bg-card text-muted-foreground"
            }`}
          >
            <span className={hop.ok ? "" : "line-through decoration-destructive/60"}>
              {hop.provider ? [hop.provider, hop.executor_label].filter((value, index, values) => values.indexOf(value) === index).join(" · ") : hop.executor_label}
              {hop.model ? ` ${hop.model}` : ""}
              {hop.effort ? ` ${hop.effort}` : ""}
            </span>
            {hop.ok ? <span className="text-emerald-600 dark:text-emerald-400">✓</span> : null}
            {!hop.ok && hop.reason_label ? (
              <span className="text-destructive">✕ {hop.reason_label}</span>
            ) : null}
            {hop.duration_ms != null ? (
              <span className="text-[10.5px] text-muted-foreground/80">{formatDuration(hop.duration_ms)}</span>
            ) : null}
          </span>
        </span>
      ))}
    </span>
  );
}

const FLAG_TONE: Record<string, string> = {
  warn: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  bad: "border-destructive/50 bg-destructive/10 text-destructive",
  info: "border-sky-500/50 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  ok: "border-emerald-500/50 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
};

export function FlagPills({ entry }: { entry: ConversationEntry }) {
  const list = entry.flag_labels ?? [];
  if (!list.length) return null;
  return (
    <div className="mt-1.5 flex flex-wrap gap-1.5">
      {list.map((flag, idx) => (
        <span
          key={`${flag.code}-${idx}`}
          className={`rounded-full border px-2 py-0.5 text-[11.5px] ${FLAG_TONE[flag.tone] ?? FLAG_TONE.info}`}
        >
          {flag.label}
        </span>
      ))}
    </div>
  );
}

export function HighlightText({ text, mark }: { text: string; mark?: string | null }): ReactNode {
  if (!mark || !mark.trim()) return text;
  const idx = text.toLowerCase().indexOf(mark.trim().toLowerCase());
  if (idx < 0) return text;
  const end = idx + mark.trim().length;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="rounded-sm bg-amber-400/30 px-0.5 text-inherit">{text.slice(idx, end)}</mark>
      {text.slice(end)}
    </>
  );
}

function progressSummaryText(entry: ConversationEntry): string | null {
  const p = entry.progress;
  if (!p || p.total <= 0) return null;
  const parts: string[] = [];
  if (p.messages > 0) parts.push(`発言 ${p.messages}`);
  if (p.commands > 0) parts.push(`コマンド ${p.commands}`);
  if (p.tools > 0) parts.push(`ツール ${p.tools}`);
  return `途中経過 ${p.total} 件${parts.length ? `（${parts.join("・")}）` : ""}`;
}

export interface TimelineRenderProps {
  nodes: TimelineNode[];
  participants: Map<string, ConversationParticipant>;
  selectedId: string | null;
  flashId: string | null;
  filter: ConversationFilter;
  search: string;
  showProgressCounts: boolean;
  closedChildren: Set<string>;
  onToggleChild: (id: string) => void;
  onSelect: (entry: ConversationEntry) => void;
  liveJob: Job | null;
  onRefreshJob: () => void;
  onNotice: (text: string) => void;
  approvalBusy: boolean;
  onApprovalAction: (fn: () => Promise<unknown>) => Promise<void>;
}

function ParticipantName({ participant }: { participant: ConversationParticipant | undefined }) {
  const name = participant?.name ?? "システム";
  if (participant?.agent_id) {
    return (
      <Link
        href={`/operations?tab=agents&agent_id=${encodeURIComponent(participant.agent_id)}`}
        className="font-semibold text-foreground hover:underline"
        onClick={(e) => e.stopPropagation()}
      >
        {name}
      </Link>
    );
  }
  return <b className="font-semibold text-foreground">{name}</b>;
}

function EntryView({
  entry,
  inLoop,
  props,
}: {
  entry: ConversationEntry;
  inLoop: boolean;
  props: TimelineRenderProps;
}) {
  const {
    participants,
    selectedId,
    flashId,
    filter,
    search,
    showProgressCounts,
    onSelect,
    liveJob,
    onRefreshJob,
    onNotice,
    approvalBusy,
    onApprovalAction,
  } = props;

  if (!matchesFilter(entry, filter) || !matchesSearch(entry, search)) {
    return null;
  }

  const isSelected = selectedId === entry.id;
  const isFlashing = flashId === entry.id;
  const selRing = isSelected ? "ring-2 ring-primary ring-offset-1 ring-offset-background" : "";
  const flashRing = isFlashing ? "ring-2 ring-amber-400 transition-shadow duration-700" : "";
  const highlightMark = search.trim() || entry.mark || null;

  // Compact mini rows inside loop band for repeated verdict or unchanged output
  if (inLoop && entry.kind === "verdict" && entry.similar_reason) {
    const p = participants.get(entry.from);
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        data-testid="conversation-mini-row"
        onClick={() => onSelect(entry)}
        className={`ml-10 flex cursor-pointer items-center gap-2 rounded-lg px-2 py-1 text-xs text-muted-foreground hover:bg-muted/60 ${selRing} ${flashRing}`}
      >
        <ParticipantAvatar participant={p} size={22} />
        <b className="text-amber-600 dark:text-amber-400">{entry.headline}</b>
        <span>
          {p?.name ?? "検証担当"} · {entry.step?.title ?? ""}
        </span>
        <span className="rounded-full border border-amber-500/50 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-700 dark:text-amber-300">
          {entry.similar_reason}
        </span>
        <span className="ml-auto tabular-nums text-muted-foreground/70">{formatJstTime(entry.at)}</span>
      </div>
    );
  }

  if (inLoop && entry.kind === "output" && (entry.flags ?? []).includes("unchanged_output")) {
    const p = participants.get(entry.from);
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        data-testid="conversation-mini-row"
        onClick={() => onSelect(entry)}
        className={`ml-10 flex cursor-pointer items-center gap-2 rounded-lg px-2 py-1 text-xs text-muted-foreground hover:bg-muted/60 ${selRing} ${flashRing}`}
      >
        <ParticipantAvatar participant={p} size={22} />
        <b className="text-foreground">{entry.step?.title ?? "やり直し"}</b>
        {entry.route ? (
          <span className="font-mono text-[11px]">
            {entry.route.executor_label} {entry.route.model ?? ""}
          </span>
        ) : null}
        <span className="rounded-full border border-amber-500/50 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-700 dark:text-amber-300">
          前回と同じ本文
        </span>
        <span className="ml-auto tabular-nums text-muted-foreground/70">{formatJstTime(entry.at)}</span>
      </div>
    );
  }

  // Route hop divider
  if (entry.kind === "route") {
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`flex cursor-pointer flex-col items-center gap-1 py-0.5 text-xs text-muted-foreground ${flashRing}`}
      >
        <div className={`flex w-full items-center gap-2 rounded-md px-2 py-1 ${selRing}`}>
          <span className="h-px flex-1 bg-border/70" />
          <span className="flex max-w-[740px] flex-wrap items-center justify-center gap-1.5">
            {entry.step?.title ? <span>{entry.step.title} の担当:</span> : null}
            <RouteChain hops={entry.route_changes ?? []} />
            <span className="tabular-nums text-muted-foreground/70">{formatTimeSpan(entry.at, entry.until)}</span>
          </span>
          <span className="h-px flex-1 bg-border/70" />
        </div>
        {(entry.detail_rows ?? []).length > 0 ? (
          <div className="w-full max-w-[720px] rounded-md border bg-card/70 p-2 text-[11px]">
            <p className="mb-1 font-medium text-muted-foreground">候補の表（route_balanced）</p>
            <div className="grid grid-cols-3 gap-1 font-mono">
              {(entry.detail_rows ?? []).map((row, idx) => (
                <div key={idx} className="truncate rounded border border-border/60 px-1.5 py-0.5">
                  {String(row.executor ?? "")} {String(row.model ?? "")}
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </div>
    );
  }

  // System single-line rows
  if (entry.kind === "system" || entry.kind === "review_limit" || entry.kind === "requeue") {
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`flex cursor-pointer items-center gap-2 py-0.5 text-xs text-muted-foreground ${selRing} ${flashRing}`}
      >
        <span className="h-px flex-1 bg-border/70" />
        <span className="inline-flex items-center gap-1.5">
          <Settings className="size-3" />
          <span>{entry.headline}</span>
          <span className="tabular-nums text-muted-foreground/70">{formatJstTime(entry.at)}</span>
        </span>
        <span className="h-px flex-1 bg-border/70" />
      </div>
    );
  }

  // Plan returned dashed warning box
  if (entry.kind === "plan_returned") {
    const toName = entry.to ? participants.get(entry.to)?.name ?? "統括" : "統括";
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`ml-10 max-w-[760px] cursor-pointer rounded-xl border border-dashed border-amber-500/60 bg-amber-500/10 p-3 text-[13px] ${selRing} ${flashRing}`}
      >
        <div className="flex flex-wrap items-baseline gap-2 text-xs text-muted-foreground">
          <b className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-300">
            <Settings className="size-3.5" />
            システム → {toName}
          </b>
          {entry.step?.title ? <span className="text-foreground/85">{entry.step.title}</span> : null}
          <span className="ml-auto tabular-nums text-muted-foreground/80">
            {formatTimeSpan(entry.at, entry.until)}
          </span>
        </div>
        <div className="mt-1 font-bold text-foreground">{entry.headline}</div>
        {(entry.route_changes ?? []).length > 0 ? (
          <div className="mt-1.5">
            <RouteChain hops={entry.route_changes ?? []} />
          </div>
        ) : null}
        {entry.body ? (
          <div className="mt-1.5 line-clamp-5 whitespace-pre-wrap [overflow-wrap:anywhere] text-foreground/90">
            <HighlightText text={entry.body} mark={highlightMark} />
          </div>
        ) : null}
        <FlagPills entry={entry} />
      </div>
    );
  }

  // Terminal end banner
  if (entry.kind === "end") {
    const toneClass =
      entry.status === "failed"
        ? "border-destructive/40 bg-destructive/10 text-destructive"
        : entry.status === "succeeded"
          ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
          : "border-border bg-muted/40 text-muted-foreground";
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`cursor-pointer rounded-xl border px-4 py-2.5 text-center font-semibold ${toneClass} ${selRing} ${flashRing}`}
      >
        <div>{entry.headline}</div>
        {entry.body ? <div className="mt-0.5 text-xs font-normal text-muted-foreground">{entry.body}</div> : null}
      </div>
    );
  }

  // Stall pulsing banner
  if (entry.kind === "stall") {
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`cursor-pointer rounded-xl border border-amber-500/60 bg-amber-500/10 px-4 py-2.5 text-center text-sm font-medium text-amber-700 shadow-sm dark:text-amber-300 ${selRing} ${flashRing}`}
      >
        {entry.headline}
      </div>
    );
  }

  // Recorder compact row
  if (entry.kind === "recorder") {
    return (
      <div
        id={`entry-${entry.id}`}
        data-entry-id={entry.id}
        onClick={() => onSelect(entry)}
        className={`ml-10 max-w-[760px] cursor-pointer rounded-lg border border-dashed bg-muted/30 px-3 py-2 text-xs text-muted-foreground ${selRing} ${flashRing}`}
      >
        <div className="flex items-center justify-between gap-2">
          <span className="font-medium text-foreground">{entry.headline}</span>
          <span className="tabular-nums">{formatJstTime(entry.at)}</span>
        </div>
        {entry.body ? <p className="mt-1 line-clamp-2 whitespace-pre-wrap">{entry.body}</p> : null}
      </div>
    );
  }

  // Standard chat bubble
  const fromP = participants.get(entry.from);
  const toP = entry.to && entry.to !== "all" ? participants.get(entry.to) : undefined;
  const toLabel = entry.to === "all" ? "全員" : toP?.name ?? null;
  const isOwner = entry.from === "owner";
  const isQuestion = entry.kind === "question";
  const tone = ROLE_TONE_CLASSES[fromP?.role ?? "system"] ?? ROLE_TONE_CLASSES.system;

  const verdictColor =
    entry.verdict === "approved"
      ? "text-emerald-600 dark:text-emerald-400"
      : entry.verdict === "changes_requested"
        ? "text-amber-600 dark:text-amber-400"
        : entry.verdict === "accepted_at_limit"
          ? "text-destructive"
          : "text-foreground";

  const progText = showProgressCounts ? progressSummaryText(entry) : null;

  // Match live JobStep for inline Question / Approval reuse
  const answerableStep =
    isQuestion && entry.question?.answerable && liveJob
      ? (liveJob.steps ?? []).find((s) => s.id === entry.question?.step_id) ?? null
      : null;

  return (
    <div
      id={`entry-${entry.id}`}
      className={`flex items-start gap-2.5 scroll-mt-24 ${isOwner ? "flex-row-reverse" : ""}`}
    >
      <ParticipantAvatar participant={fromP} size={30} />
      <div
        data-entry-id={entry.id}
        data-testid={`conversation-entry-${entry.kind}`}
        onClick={() => onSelect(entry)}
        className={`min-w-0 cursor-pointer rounded-xl border px-3 py-2 text-[13px] transition-colors hover:border-muted-foreground/50 ${
          isOwner
            ? `max-w-[620px] flex-initial ${tone.bg} ${tone.border}`
            : `max-w-[760px] flex-1 bg-card ${isQuestion && entry.question?.answerable ? "border-amber-500/70" : "border-border"}`
        } ${selRing} ${flashRing}`}
      >
        <div className="flex flex-wrap items-baseline gap-1.5 text-xs text-muted-foreground">
          <ParticipantName participant={fromP} />
          {fromP?.role_label ? (
            <span className="rounded bg-muted px-1.5 py-0.5 text-[11px]">{fromP.role_label}</span>
          ) : null}
          {toLabel ? <span>→ {toLabel}</span> : null}
          {entry.step?.title ? (
            <>
              <span>·</span>
              <span className="text-foreground/85">{entry.step.title}</span>
            </>
          ) : null}
          <span className="ml-auto tabular-nums text-muted-foreground/75">
            {entry.kind === "request" ? formatJstDateTime(entry.at) : formatJstTime(entry.at)}
          </span>
        </div>

        <RouteChips route={entry.route} />

        <div className={`mt-1.5 font-bold ${verdictColor}`}>
          {entry.headline}
          {isQuestion && entry.question?.answerable ? (
            <span className="ml-2 rounded-full border border-amber-500/50 bg-amber-500/10 px-2 py-0.5 text-[11px] font-normal text-amber-700 dark:text-amber-300">
              {entry.question.waiting_since ? "回答待ち" : "後から回答できます"}
            </span>
          ) : null}
        </div>

        {entry.body ? (
          <div
            className={`mt-1 whitespace-pre-wrap [overflow-wrap:anywhere] text-foreground/90 ${
              isQuestion ? "" : "line-clamp-5"
            }`}
          >
            <HighlightText text={entry.body} mark={highlightMark} />
          </div>
        ) : null}

        {(entry.plan_steps ?? []).length > 0 ? (
          <ol className="mt-1.5 list-decimal space-y-0.5 pl-5 text-[13px]">
            {(entry.plan_steps ?? []).map((ps, idx) => (
              <li key={idx}>
                <span>{ps.title}</span>
                {ps.assignee ? <span className="ml-2 text-xs text-muted-foreground">{ps.assignee}</span> : null}
              </li>
            ))}
          </ol>
        ) : null}

        {(entry.items ?? []).length > 0 ? (
          <ul className="mt-1.5 space-y-1">
            {(entry.items ?? []).map((item, idx) => (
              <li
                key={idx}
                className={`border-l-2 pl-2 text-[12.5px] ${
                  item.severity === "major" || item.severity === "blocker"
                    ? "border-amber-500"
                    : "border-border"
                }`}
              >
                <span className="mr-1.5 text-[11px] text-muted-foreground">
                  {item.kind_label}
                  {item.location ? ` · ${item.location}` : ""}
                </span>
                <span>{item.description}</span>
                {item.basis ? (
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    根拠: <mark className="rounded-sm bg-amber-400/25 px-0.5 text-inherit">{item.basis}</mark>
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}

        {(entry.files ?? []).length > 0 ? (
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <FileText className="size-3.5" />
            <span>{(entry.files ?? []).join(" · ")}</span>
          </div>
        ) : null}

        {isQuestion && entry.question?.hidden_reason ? (
          <div className="mt-2 rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">
            {entry.question.hidden_reason}
          </div>
        ) : null}

        {isQuestion && entry.question?.followup_job_id ? (
          <div className="mt-2" onClick={event => event.stopPropagation()}>
            <QuestionFollowup jobId={entry.question.followup_job_id} />
          </div>
        ) : null}

        {isQuestion && entry.question?.answerable && liveJob && answerableStep ? (
          <div className="mt-2" onClick={(e) => e.stopPropagation()} data-testid="conversation-question-form">
            {entry.question.kind === "wait_approval" ? (
              <Approval job={liveJob} step={answerableStep} busy={approvalBusy} action={onApprovalAction} />
            ) : (
              <Question job={liveJob} step={answerableStep} refresh={onRefreshJob} onNotice={onNotice} />
            )}
          </div>
        ) : null}

        <FlagPills entry={entry} />

        {progText ? (
          <div className="mt-1.5 text-xs text-sky-600 dark:text-sky-400">▸ {progText}</div>
        ) : null}
      </div>
    </div>
  );
}

export function ConversationTimelineNodes(props: TimelineRenderProps) {
  const { nodes, participants, closedChildren, onToggleChild, onSelect, selectedId, flashId } = props;
  return (
    <>
      {nodes.map((node) => {
        if (node.type === "gap") {
          if (props.filter !== "all") return null;
          return (
            <div
              key={node.id}
              className="flex items-center gap-2 py-0.5 text-xs text-amber-600 dark:text-amber-400"
            >
              <span className="flex-1 border-t border-dashed border-amber-500/50" />
              <span>（{node.minutes} 分）</span>
              <span className="flex-1 border-t border-dashed border-amber-500/50" />
            </div>
          );
        }

        if (node.type === "loop") {
          const visibleItems = node.entries.filter(
            (e) => matchesFilter(e, props.filter) && matchesSearch(e, props.search),
          );
          if (!visibleItems.length) return null;
          return (
            <section
              key={node.id}
              id={`loop-${node.id}`}
              data-testid="conversation-loop-band"
              className="flex flex-col gap-2 rounded-r-xl border-l-4 border-amber-500 bg-amber-500/5 py-2 pl-3 pr-1 scroll-mt-24"
            >
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="font-bold text-amber-700 dark:text-amber-300">{node.title}</span>
                <span className="text-xs text-muted-foreground">{node.note}</span>
              </div>
              {node.entries.map((item) => (
                <EntryView key={item.id} entry={item} inLoop={true} props={props} />
              ))}
            </section>
          );
        }

        if (node.type === "child") {
          const entry = node.entry;
          const isClosed = closedChildren.has(entry.id);
          const fromP = participants.get(entry.from);
          const toP = entry.to ? participants.get(entry.to) : undefined;
          const childInfo = entry.child;
          const durText = formatDurationShortMinutes(childInfo?.duration_ms);
          const isFlashing = flashId === entry.id;
          const isSelected = selectedId === entry.id;
          const indentClass = entry.depth === 0 ? "ml-10" : "";
          return (
            <section
              key={entry.id}
              id={`entry-${entry.id}`}
              data-entry-id={entry.id}
              data-testid="conversation-child-section"
              className={`rounded-xl border border-violet-500/35 bg-violet-500/5 scroll-mt-24 ${indentClass} ${
                isSelected ? "ring-2 ring-primary" : ""
              } ${isFlashing ? "ring-2 ring-amber-400" : ""}`}
            >
              <button
                type="button"
                aria-expanded={!isClosed}
                onClick={() => {
                  onToggleChild(entry.id);
                  onSelect(entry);
                }}
                className="flex w-full items-center gap-2 border-b border-border/60 px-3 py-2 text-left text-xs hover:bg-violet-500/10"
              >
                {isClosed ? <ChevronRight className="size-4 shrink-0" /> : <ChevronDown className="size-4 shrink-0" />}
                <span className="shrink-0 rounded border border-violet-500/50 px-1.5 py-0.5 text-[11px] text-violet-700 dark:text-violet-300">
                  {entry.depth >= 1 ? `子の仕事（第 ${entry.depth + 1} 階層）` : "子の仕事"}
                </span>
                <b className="min-w-0 truncate text-[13px] text-foreground">{childInfo?.title ?? entry.headline}</b>
                <span className="shrink-0 text-emerald-600 dark:text-emerald-400">
                  {childInfo?.status_label ?? ""}
                  {durText ? ` · ${durText}` : ""}
                  {childInfo?.entry_count ? ` · ${childInfo.entry_count} 件` : ""}
                </span>
                <span className="ml-auto min-w-0 truncate text-muted-foreground">
                  {fromP?.name ?? "統括"} → {toP?.name ?? "子の統括"} · {formatTimeSpan(entry.at, entry.until)}
                </span>
              </button>
              {!isClosed ? (
                <div className="flex flex-col gap-2.5 p-3">
                  {childInfo?.instruction ? (
                    <details className="border-l-2 border-violet-500 pl-2.5 text-xs text-muted-foreground">
                      <summary className="cursor-pointer">渡した目標（展開）</summary>
                      <div className="mt-1 max-h-52 overflow-y-auto whitespace-pre-wrap [overflow-wrap:anywhere]">{childInfo.instruction}</div>
                    </details>
                  ) : null}
                  <ConversationTimelineNodes {...props} nodes={node.children} />
                </div>
              ) : null}
            </section>
          );
        }

        return <EntryView key={node.entry.id} entry={node.entry} inLoop={false} props={props} />;
      })}
    </>
  );
}
