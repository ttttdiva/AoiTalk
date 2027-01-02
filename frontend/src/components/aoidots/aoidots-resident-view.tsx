"use client";

import Link from "next/link";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  AlertCircle,
  BellRing,
  Bot,
  Briefcase,
  ChevronRight,
  CornerUpLeft,
  Eye,
  EyeOff,
  Loader2,
  RefreshCcw,
  Send,
} from "lucide-react";
import {
  getAoiDotsStatus,
  getAoiDotsThread,
  postAoiDotsMessage,
  resetAoiDotsThread,
  type AoiDotsJobSummary,
  type AoiDotsMessage,
  type AoiDotsStateSnapshot,
} from "@/lib/aoidots-api";
import { jobStatusLabel } from "@/lib/job-display";
import { useWebSocket } from "@/hooks/use-websocket";
import { ChatComposerInput } from "@/components/chat/chat-composer-input";
import { CHAT_COMPOSER_FRAME, ChatUserBubble, ChatAssistantBody } from "@/components/chat/chat-surface";
import {
  ExternalModelPromptDialog,
  parseExternalModelPromptRequestData,
  ToolPermissionDialog,
  type ExternalModelPromptRequest,
  type ToolPermissionRequest,
  type ToolPermissionScope,
} from "@/components/chat/chat-permission-dialogs";
import { MarkdownContent as SharedMarkdownContent } from "@/components/ui/markdown-content";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { pendingAoiDotsRequests } from "./aoidots-thread-state";
import { AoiDotsJobConversation } from "./aoidots-job-conversation";
import { AoiDotsModeControl } from "./aoidots-control-settings";
import { AoiDotsTaskDispatch, AoiDotsTaskDispatchToggle } from "./aoidots-task-dispatch";

export type AoiDotsResidentHeader = {
  sessionId: string | null;
  busy: boolean;
  connected: boolean;
};

export type AoiDotsResidentViewProps = {
  open: boolean;
  onHeaderChange?: (header: AoiDotsResidentHeader) => void;
  onAttentionChange?: (attention: boolean) => void;
  /** パネルヘッダーの「新しい会話」操作を受け取るためのカウンタ */
  resetSignal?: number;
  onOpenJobFullPage?: () => void;
  /** Full workspace uses a separate Job inspector without replacing this conversation. */
  workspace?: boolean;
  onWorkspaceJob?: (job: AoiDotsJobSummary) => void;
  onSnapshotChange?: (snapshot: AoiDotsStateSnapshot | null, loading: boolean, error: string | null) => void;
};

type LocalMessageState = AoiDotsMessage & {
  localKey: string;
  deliveryState?: "pending" | "accepted" | "failed";
  deliveryError?: string | null;
};

type StreamingMessage = {
  id: string;
  content: string;
  createdAt: string;
};

type ApprovalDelivery = { expiresAt: number | null; connectionGeneration: number };
type ResidentPermission = ToolPermissionRequest & ApprovalDelivery;
type ExternalReview = ExternalModelPromptRequest & ApprovalDelivery & { draft: string };

function permissionExpiry(data: Record<string, unknown>): number | null {
  return typeof data.expires_at === "string" ? Date.parse(data.expires_at) || null : null;
}

function createClientMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `aoidots-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

function formatMessageTime(value?: string | null): string | null {
  if (!value) return null;
  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) return null;
  return timestamp.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function formatJobStatusLabel(status: string): string {
  if (status === "waiting" || status === "waiting_for_user") return "回答待ち";
  if (status === "pending") return "待機中";
  if (status === "completed") return "完了";
  return jobStatusLabel(status);
}

function jobStatusToneClass(status: string): string {
  if (status === "running") {
    return "border-primary/40 bg-primary/10 text-primary";
  }
  if (status === "waiting_human" || status === "waiting" || status === "waiting_for_user") {
    return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
  }
  if (status === "failed") {
    return "border-destructive/40 bg-destructive/10 text-destructive";
  }
  if (status === "succeeded" || status === "completed") {
    return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
  }
  return "border-border-subtle bg-surface-charcoal text-text-secondary";
}

function toLocalMessage(
  msg: AoiDotsMessage,
  deliveryState?: LocalMessageState["deliveryState"],
): LocalMessageState {
  const localKey =
    msg.role === "user" && msg.client_message_id
      ? `client:${msg.client_message_id}`
      : msg.id;
  return {
    ...msg,
    localKey,
    ...(deliveryState ? { deliveryState } : {}),
  };
}

function upsertMessageList(
  prev: LocalMessageState[],
  incoming: AoiDotsMessage,
  deliveryState?: LocalMessageState["deliveryState"],
): LocalMessageState[] {
  const byIdIndex = prev.findIndex((item) => item.id === incoming.id);
  if (byIdIndex >= 0) {
    const next = [...prev];
    next[byIdIndex] = {
      ...next[byIdIndex],
      ...incoming,
      deliveryState: deliveryState ?? next[byIdIndex].deliveryState,
      deliveryError: null,
    };
    return next;
  }

  if (incoming.role === "user" && incoming.client_message_id) {
    const byClientIndex = prev.findIndex(
      (item) =>
        item.client_message_id === incoming.client_message_id ||
        item.localKey === `client:${incoming.client_message_id}`,
    );
    if (byClientIndex >= 0) {
      const next = [...prev];
      next[byClientIndex] = {
        ...incoming,
        localKey: next[byClientIndex].localKey,
        deliveryState: deliveryState ?? "accepted",
        deliveryError: null,
      };
      return next;
    }
  }

  return [...prev, toLocalMessage(incoming, deliveryState)];
}

function orderMessages(messages: LocalMessageState[]): LocalMessageState[] {
  return messages.sort((left, right) => (Date.parse(left.created_at ?? "") || 0) - (Date.parse(right.created_at ?? "") || 0));
}

function TypingIndicator() {
  return (
    <span className="inline-flex items-center gap-1" aria-label="応答を生成中">
      <span className="size-1.5 animate-bounce rounded-full bg-muted-foreground [animation-delay:0ms]" />
      <span className="size-1.5 animate-bounce rounded-full bg-muted-foreground [animation-delay:150ms]" />
      <span className="size-1.5 animate-bounce rounded-full bg-muted-foreground [animation-delay:300ms]" />
    </span>
  );
}

function JobStatusStrip({
  snapshot,
  loading,
  error,
  onRetry,
  onOpenJob,
}: {
  snapshot: AoiDotsStateSnapshot | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onOpenJob: (job: AoiDotsJobSummary) => void;
}) {
  const jobs = snapshot?.jobs ?? [];
  const unreported = snapshot?.unreported ?? [];
  const waitingCount = jobs.filter((job) => Boolean(job.waiting_question)).length;

  return (
    <section
      aria-label="いま裏で動いている仕事"
      data-testid="aoidots-status-strip"
      className="shrink-0 border-b border-border-subtle bg-surface-container-low px-3 py-2"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-on-surface">
          <Briefcase className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
          <span className="truncate">いま裏で動いている仕事</span>
          <span
            data-testid="aoidots-status-job-count"
            className="rounded-full border border-border-subtle bg-background px-1.5 py-px text-[10px] font-medium text-text-secondary"
          >
            {jobs.length}件
          </span>
          {waitingCount > 0 ? (
            <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-1.5 py-px text-[10px] font-medium text-amber-700 dark:text-amber-300">
              質問 {waitingCount}件
            </span>
          ) : null}
          {unreported.length > 0 ? (
            <span className="rounded-full border border-primary/40 bg-primary/10 px-1.5 py-px text-[10px] font-medium text-primary">
              未報告 {unreported.length}件
            </span>
          ) : null}
        </div>
        {loading ? (
          <Loader2
            className="size-3.5 shrink-0 animate-spin text-muted-foreground"
            aria-label="状態を読み込み中"
          />
        ) : null}
      </div>

      {error ? (
        <div className="mt-1.5 flex items-center justify-between gap-2 text-xs text-destructive">
          <span className="truncate">{error}</span>
          <Button type="button" variant="ghost" size="sm" onClick={onRetry} className="h-6 px-2 text-xs">
            <RefreshCcw className="mr-1 size-3" aria-hidden="true" />
            再取得
          </Button>
        </div>
      ) : jobs.length === 0 ? (
        <p className="mt-1 text-xs text-muted-foreground">
          裏で動いている仕事はありません。
        </p>
      ) : (
        <ul className="mt-1.5 max-h-36 space-y-1.5 overflow-y-auto pr-0.5">
          {jobs.map((job) => (
            <JobStatusStripRow key={job.id} job={job} onOpen={() => onOpenJob(job)} />
          ))}
        </ul>
      )}
    </section>
  );
}

function JobStatusStripRow({ job, onOpen }: { job: AoiDotsJobSummary; onOpen: () => void }) {
  return (
    <li
      data-testid={`aoidots-job-item-${job.id}`}
      className="rounded-md border border-border-subtle bg-background text-xs"
    >
      <button type="button" onClick={onOpen} aria-label={job.title + " のエージェント間の会話を開く"}
        className="block w-full rounded-md px-2.5 py-1.5 text-left transition-colors hover:bg-primary/5 focus-visible:ring-2 focus-visible:ring-primary">
      <span className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate font-medium text-on-surface">
          {job.title}
        </span>
        <span
          className={cn(
            "shrink-0 rounded-full border px-1.5 py-px text-[10px] font-medium",
            jobStatusToneClass(job.status),
          )}
        >
          {formatJobStatusLabel(job.status)}
        </span>
        <ChevronRight className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
      </span>
      <span className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-text-secondary">
        {job.assignee ? <span>担当: {job.assignee}</span> : null}
        {job.step ? <span>工程: {job.step}</span> : null}
      </span>
      {job.last_progress ? (
        <span className="mt-0.5 line-clamp-2 text-[11px] text-muted-foreground">
          {job.last_progress}
        </span>
      ) : null}
      {job.waiting_question ? (
        <span
          role="status"
          className="mt-1 block rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-800 dark:text-amber-200"
        >
          待っている質問: {job.waiting_question}
        </span>
      ) : null}
      <span className="mt-0.5 block text-[10px] text-primary">エージェント間の会話を見る</span>
      </button>
      {job.unanswered_questions?.length ? <div className="space-y-1 border-t border-border-subtle px-2.5 py-2">
        <p className="text-[11px] text-muted-foreground">{job.status === "succeeded" ? "完了後も回答できます" : "回答を待たずに進行中"} · 確認事項 {job.unanswered_questions.length}件</p>
        <p className="line-clamp-2">{job.unanswered_questions[0].question}</p>
        <Link className="inline-block text-primary underline" href={"/operations/jobs/" + encodeURIComponent(job.id)}>確認事項に回答</Link>
      </div> : null}
    </li>
  );
}

/**
 * AoiDots の常駐会話ビュー。
 * Chat の ConversationSession・useChatMessaging・ChatComposer から独立し、
 * 専用 API (/api/python-proxy/aoidots/*) と WebSocket (aoidots.*) で動く。
 */
export function AoiDotsResidentView({
  open,
  onHeaderChange,
  onAttentionChange,
  resetSignal = 0,
  onOpenJobFullPage,
  workspace = false,
  onWorkspaceJob,
  onSnapshotChange,
}: AoiDotsResidentViewProps) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const threadRequestRef = useRef(0);
  const statusRequestRef = useRef(0);
  const resettingRef = useRef(false);
  const mountedRef = useRef(false);
  const inFlightSends = useRef(new Set<string>());
  const closedApprovals = useRef(new Set<string>());

  const [messages, setMessages] = useState<LocalMessageState[]>([]);
  const [showReports, setShowReports] = useState(true);
  const [dispatchOpen, setDispatchOpen] = useState(false);
  const [streamingById, setStreamingById] = useState<Record<string, StreamingMessage>>({});
  const [statusSnapshot, setStatusSnapshot] = useState<AoiDotsStateSnapshot | null>(null);

  const [isLoadingThread, setIsLoadingThread] = useState(true);
  const [threadError, setThreadError] = useState<string | null>(null);
  const [isLoadingStatus, setIsLoadingStatus] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [isResetting, setIsResetting] = useState(false);
  useEffect(() => { onSnapshotChange?.(statusSnapshot, isLoadingStatus, statusError); }, [onSnapshotChange, statusSnapshot, isLoadingStatus, statusError]);

  const [draft, setDraft] = useState("");
  const [leanSuggestionDismissed, setLeanSuggestionDismissed] = useState(false);
  const slashPrefix = draft.trimStart().toLowerCase();
  const showLeanSuggestion = !leanSuggestionDismissed && slashPrefix.startsWith("/") && "/lean".startsWith(slashPrefix);
  const completeLeanCommand = useCallback(() => {
    setDraft("/lean ");
    setLeanSuggestionDismissed(false);
  }, []);
  const [selectedJob, setSelectedJob] = useState<AoiDotsJobSummary | null>(null);
  const [permissions, setPermissions] = useState<ResidentPermission[]>([]);
  const [externalReviews, setExternalReviews] = useState<ExternalReview[]>([]);

  const containerRef = useRef<HTMLDivElement>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const processedWsMessagesRef = useRef(new WeakSet<object>());

  const applyThreadData = useCallback(
    (data: { session_id: string; messages: AoiDotsMessage[] }) => {
      if (sessionIdRef.current !== data.session_id) {
        sessionIdRef.current = data.session_id;
        setSessionId(data.session_id);
        setMessages(data.messages.map((msg) => toLocalMessage(msg)));
        setStreamingById({});
        setPermissions([]);
        setExternalReviews([]);
        closedApprovals.current.clear();
        return;
      }
      // The GET snapshot can predate a socket result or POST completion.
      setMessages((previous) => orderMessages(data.messages.reduce(
        (merged, message) => upsertMessageList(merged, message, message.role === "user" ? "accepted" : undefined),
        previous,
      ).slice()));
    },
    [],
  );

  const loadThread = useCallback(async (background = false) => {
    if (resettingRef.current) return false;
    const generation = ++threadRequestRef.current;
    if (!background) setIsLoadingThread(true);
    try {
      const data = await getAoiDotsThread();
      if (!mountedRef.current || generation !== threadRequestRef.current) return false;
      applyThreadData(data);
      setThreadError(null);
      return true;
    } catch (error) {
      if (mountedRef.current && generation === threadRequestRef.current) {
        setThreadError(error instanceof Error ? error.message : "会話を読み込めませんでした");
      }
      return false;
    } finally {
      if (mountedRef.current && generation === threadRequestRef.current) setIsLoadingThread(false);
    }
  }, [applyThreadData]);

  const loadStatus = useCallback(async () => {
    const generation = ++statusRequestRef.current;
    setIsLoadingStatus(true);
    setStatusError(null);
    try {
      const snapshot = await getAoiDotsStatus();
      if (mountedRef.current && generation === statusRequestRef.current) setStatusSnapshot(snapshot);
    } catch (error) {
      if (mountedRef.current && generation === statusRequestRef.current) {
        setStatusError(error instanceof Error ? error.message : "状態を取得できませんでした");
      }
    } finally {
      if (mountedRef.current && generation === statusRequestRef.current) setIsLoadingStatus(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      void loadThread();
      void loadStatus();
    });
    return () => {
      cancelled = true;
      mountedRef.current = false;
    };
  }, [loadStatus, loadThread]);

  useEffect(() => {
    const refresh = () => { if (open) void loadStatus(); };
    window.addEventListener("aoidots-job-questions-updated", refresh);
    return () => window.removeEventListener("aoidots-job-questions-updated", refresh);
  }, [loadStatus, open]);
  // 親パネルの「新しい会話」操作（resetSignal 増加）で常駐スレッドをリセットする。
  const prevResetSignalRef = useRef(resetSignal);
  useEffect(() => {
    if (resetSignal === prevResetSignalRef.current) return;
    prevResetSignalRef.current = resetSignal;
    setSelectedJob(null);
    let cancelled = false;
    const performReset = async () => {
      resettingRef.current = true;
      ++threadRequestRef.current;
      setIsResetting(true);
      setIsLoadingThread(false);
      setThreadError(null);
      try {
        const result = await resetAoiDotsThread();
        if (cancelled) return;
        applyThreadData({ session_id: result.session_id, messages: [] });
        setDraft("");
        void loadStatus();
        requestAnimationFrame(() => {
          containerRef.current
            ?.querySelector<HTMLElement>("[data-chat-composer-input]")
            ?.focus();
        });
      } catch (error) {
        if (!cancelled) {
          setThreadError(
            error instanceof Error ? error.message : "会話をリセットできませんでした",
          );
        }
      } finally {
        if (!cancelled) {
          resettingRef.current = false;
          setIsResetting(false);
        }
      }
    };
    void performReset();
    return () => {
      cancelled = true;
    };
  }, [applyThreadData, loadStatus, resetSignal]);

  const {
    isConnected,
    lastMessage,
    pendingMessages,
    acknowledgeMessages,
    sendPermissionResponse,
    sendExternalModelPromptResponse,
    connectionGeneration,
    resyncRevision,
    completeResync,
  } = useWebSocket(sessionId, null, null, undefined, true);

  const handleWsEvent = useCallback((raw: Record<string, unknown>) => {
    const type = typeof raw.type === "string" ? raw.type : "";
    const currentSession = sessionIdRef.current;
    if (!currentSession || (raw.__connection_session_id && raw.__connection_session_id !== currentSession) ||
        (typeof raw.__connection_generation === "number" && raw.__connection_generation !== connectionGeneration)) return;
    const eventSessionId = typeof raw.session_id === "string" ? raw.session_id : null;

    if (type === "aoidots.state") {
      if (eventSessionId && eventSessionId !== currentSession) return;
      const nextState = raw.state as AoiDotsStateSnapshot | undefined;
      if (nextState && Array.isArray(nextState.jobs)) {
        ++statusRequestRef.current;
        setStatusSnapshot(nextState);
        setIsLoadingStatus(false);
        setStatusError(null);
      }
      return;
    }

    if (type === "external_llm_permission_request") {
      const data = raw.data as Record<string, unknown> | undefined;
      if (data?.session_id !== currentSession || typeof data.request_id !== "string" || !data.request_id) return;
      const expiresAt = permissionExpiry(data);
      if (closedApprovals.current.has(data.request_id) || (expiresAt !== null && expiresAt <= Date.now())) return;
      const scopeOptions: ToolPermissionScope[] = ["once"];
      if (Array.isArray(data.scope_options) && data.scope_options.includes("session")) scopeOptions.push("session");
      const request: ResidentPermission = {
        sessionId: currentSession,
        requestId: data.request_id,
        expiresAt,
        connectionGeneration,
        toolName: String(data.tool_name || "tool"),
        description: String(data.description || "ツール実行を許可しますか？"),
        toolArgs: data.tool_args && typeof data.tool_args === "object" ? data.tool_args as Record<string, unknown> : {},
        scopeOptions,
      };
      setPermissions((previous) => {
        const current = previous.filter((item) => item.connectionGeneration === connectionGeneration);
        return current.some((item) => item.requestId === request.requestId) ? previous : [...current, request];
      });
      return;
    }

    if (type === "external_model_prompt_request") {
      const data = raw.data as Record<string, unknown> | undefined;
      if (data?.session_id !== currentSession) return;
      const parsed = parseExternalModelPromptRequestData(data);
      if (!parsed || typeof data.request_id !== "string") return;
      const expiresAt = permissionExpiry(data);
      if (closedApprovals.current.has(data.request_id) || (expiresAt !== null && expiresAt <= Date.now())) return;
      setExternalReviews((previous) => {
        const current = previous.filter((item) => item.connectionGeneration === connectionGeneration);
        const review = previous.find((item) => item.requestId === data.request_id && item.bindingDigest === parsed.bindingDigest);
        if (review?.connectionGeneration === connectionGeneration) return previous;
        return [...current, {
          ...parsed, requestId: String(data.request_id), sessionId: currentSession,
          draft: review?.draft ?? parsed.candidatePayload, expiresAt, connectionGeneration,
        }];
      });
      return;
    }

    if (type === "aoidots.permission_resolved") {
      const data = raw.data as Record<string, unknown> | undefined;
      if (data?.session_id !== currentSession || typeof data.request_id !== "string") return;
      closedApprovals.current.add(data.request_id);
      setPermissions((previous) => previous.filter((item) => item.requestId !== data.request_id));
      setExternalReviews((previous) => previous.filter((item) => item.requestId !== data.request_id));
      return;
    }

    if (eventSessionId !== currentSession) return;
    if (type === "aoidots.stream") {
      const messageId =
        typeof raw.message_id === "string" ? raw.message_id : null;
      const delta = typeof raw.delta === "string" ? raw.delta : "";
      if (!messageId || !delta) return;

      setStreamingById((prev) => {
        const existing = prev[messageId];
        return {
          ...prev,
          [messageId]: {
            id: messageId,
            content: `${existing?.content ?? ""}${delta}`,
            createdAt: existing?.createdAt ?? new Date().toISOString(),
          },
        };
      });
      return;
    }

    if (type === "aoidots.message") {
      const incoming = raw.message as AoiDotsMessage | undefined;
      if (!incoming || typeof incoming.id !== "string" || typeof incoming.content !== "string") return;

      setStreamingById((prev) => {
        if (!(incoming.id in prev)) return prev;
        const next = { ...prev };
        delete next[incoming.id];
        return next;
      });
      setMessages((prev) => orderMessages(upsertMessageList(prev, incoming)));
    }
  }, [connectionGeneration]);

  useEffect(() => {
    if (pendingMessages.length > 0) {
      const processed: typeof pendingMessages = [];
      for (const msg of pendingMessages) {
        if (processedWsMessagesRef.current.has(msg)) {
          processed.push(msg);
          continue;
        }
        processedWsMessagesRef.current.add(msg);
        handleWsEvent(msg as Record<string, unknown>);
        processed.push(msg);
      }
      acknowledgeMessages(processed);
      return;
    }

    if (lastMessage && !processedWsMessagesRef.current.has(lastMessage)) {
      processedWsMessagesRef.current.add(lastMessage);
      handleWsEvent(lastMessage as Record<string, unknown>);
    }
  }, [acknowledgeMessages, handleWsEvent, lastMessage, pendingMessages]);

  useEffect(() => {
    if (!sessionId || !isConnected) return;
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      void loadThread(true).then((loaded) => {
        if (loaded && !cancelled) completeResync?.(resyncRevision);
      });
      void loadStatus();
    });
    return () => { cancelled = true; };
  }, [completeResync, connectionGeneration, isConnected, loadStatus, loadThread, resyncRevision, sessionId]);

  useEffect(() => {
    if (!open) return;
    const refreshVisible = () => {
      if (document.visibilityState !== "visible") return;
      void loadThread(true);
      void loadStatus();
    };
    document.addEventListener("visibilitychange", refreshVisible);
    return () => document.removeEventListener("visibilitychange", refreshVisible);
  }, [loadStatus, loadThread, open]);

  // メッセージやストリームで確定済みと重複したバッファがあれば除去する。
  const messageIds = useMemo(
    () => new Set(messages.map((item) => item.id)),
    [messages],
  );
  const streamingEntries = useMemo(
    () =>
      Object.values(streamingById).filter((entry) => !messageIds.has(entry.id)),
    [messageIds, streamingById],
  );

  const awaitingReplyCount = useMemo(() => pendingAoiDotsRequests(messages), [messages]);
  useEffect(() => {
    if (!open || !sessionId || isConnected || awaitingReplyCount === 0) return;
    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void loadThread(true).finally(() => { inFlight = false; });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [awaitingReplyCount, isConnected, loadThread, open, sessionId]);

  const permission = permissions.find((item) => item.connectionGeneration === connectionGeneration);
  const externalReview = externalReviews.find((item) => item.connectionGeneration === connectionGeneration);
  useEffect(() => {
    const expiresAt = Math.min(...[...permissions, ...externalReviews].map((item) => item.expiresAt ?? Infinity));
    if (!Number.isFinite(expiresAt)) return;
    const timer = window.setTimeout(() => {
      const now = Date.now();
      setPermissions((previous) => previous.filter((item) => item.expiresAt === null || item.expiresAt > now));
      setExternalReviews((previous) => previous.filter((item) => item.expiresAt === null || item.expiresAt > now));
    }, Math.max(0, expiresAt - Date.now()));
    return () => window.clearTimeout(timer);
  }, [externalReviews, permissions]);

  const handlePermissionDecision = useCallback((approved: boolean, scope: ToolPermissionScope = "once") => {
    if (!permission || permission.sessionId !== sessionIdRef.current || !isConnected || resettingRef.current ||
        closedApprovals.current.has(permission.requestId) || (permission.expiresAt !== null && permission.expiresAt <= Date.now())) return;
    try {
      sendPermissionResponse(permission.requestId, approved, scope, permission.sessionId);
    } catch {
      return; // The scoped request can be replayed when the socket reconnects.
    }
    setPermissions((previous) => previous.filter((item) => item.requestId !== permission.requestId));
  }, [isConnected, permission, sendPermissionResponse]);

  const handleExternalReviewDecision = useCallback((approved: boolean) => {
    if (!externalReview || externalReview.sessionId !== sessionIdRef.current || !isConnected || resettingRef.current ||
        closedApprovals.current.has(externalReview.requestId) || (externalReview.expiresAt !== null && externalReview.expiresAt <= Date.now())) return;
    const sent = sendExternalModelPromptResponse({
      requestId: externalReview.requestId,
      approved,
      finalPayload: approved ? externalReview.draft : "",
      targetSessionId: externalReview.sessionId,
      reviewNonce: externalReview.reviewNonce,
      bindingDigest: externalReview.bindingDigest,
    });
    if (sent) setExternalReviews((previous) => previous.filter((item) => item.requestId !== externalReview.requestId));
  }, [externalReview, isConnected, sendExternalModelPromptResponse]);

  const busy = awaitingReplyCount > 0 || streamingEntries.length > 0;
  const hasWaitingQuestion = Boolean(
    statusSnapshot?.jobs.some((job) => Boolean(job.waiting_question)),
  );
  const hasUnreported = (statusSnapshot?.unreported.length ?? 0) > 0;

  useEffect(() => {
    onHeaderChange?.({ sessionId, busy, connected: isConnected });
  }, [busy, isConnected, onHeaderChange, sessionId]);

  useEffect(() => {
    onAttentionChange?.(busy || Boolean(permission || externalReview) || hasWaitingQuestion || hasUnreported);
  }, [busy, externalReview, hasUnreported, hasWaitingQuestion, onAttentionChange, permission]);

  useEffect(() => () => onAttentionChange?.(false), [onAttentionChange]);

  // メッセージ・ストリーム更新時は末尾へ追従する。
  useEffect(() => {
    const container = scrollContainerRef.current;
    if (!container) return;
    container.scrollTop = container.scrollHeight;
  }, [messages.length, streamingEntries, awaitingReplyCount, open]);

  const submitMessageContent = useCallback(
    async (content: string, existingClientMessageId?: string) => {
      const trimmed = content.trim();
      const targetSession = sessionIdRef.current;
      if (!trimmed || !targetSession || resettingRef.current) return;

      const clientMessageId = existingClientMessageId ?? createClientMessageId();
      if (inFlightSends.current.has(clientMessageId)) return;
      inFlightSends.current.add(clientMessageId);
      const optimistic: LocalMessageState = {
        id: `client:${clientMessageId}`,
        localKey: `client:${clientMessageId}`,
        role: "user",
        content: trimmed,
        kind: "message",
        job_id: null,
        created_at: new Date().toISOString(),
        client_message_id: clientMessageId,
        deliveryState: "pending",
        deliveryError: null,
      };

      setMessages((prev) => {
        const idx = prev.findIndex(
          (item) =>
            item.localKey === optimistic.localKey ||
            item.client_message_id === clientMessageId,
        );
        if (idx >= 0) {
          const next = [...prev];
          next[idx] = optimistic;
          return next;
        }
        return [...prev, optimistic];
      });
      try {
        const result = await postAoiDotsMessage(trimmed, clientMessageId, targetSession);
        if (!mountedRef.current || sessionIdRef.current !== targetSession) return;
        if (result.session_id && result.session_id !== targetSession) {
          throw new Error("会話が切り替わりました。再読み込みしてください。");
        }
        setMessages((prev) => {
          let next = upsertMessageList(prev, result.user_message, "accepted");
          if (result.reply_message) {
            next = upsertMessageList(next, {
              ...result.reply_message,
              reply_to_client_message_id: result.reply_message.reply_to_client_message_id ?? clientMessageId,
            });
          }
          return orderMessages(next);
        });
      } catch (error) {
        if (!mountedRef.current || sessionIdRef.current !== targetSession) return;
        const message =
          error instanceof Error ? error.message : "送信できませんでした";
        setMessages((prev) =>
          prev.map((item) =>
            item.localKey === optimistic.localKey && item.deliveryState !== "accepted"
              ? { ...item, deliveryState: "failed", deliveryError: message }
              : item,
          ),
        );
        void loadThread(true);
      } finally {
        inFlightSends.current.delete(clientMessageId);
      }
    },
    [loadThread],
  );

  const handleSend = useCallback(() => {
    const trimmed = draft.trim();
    if (!trimmed || !sessionIdRef.current || resettingRef.current) return;
    setDraft("");
    void submitMessageContent(trimmed);
  }, [draft, submitMessageContent]);

  const handleComposerKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
      if (event.nativeEvent.isComposing || event.keyCode === 229) return;
      if (showLeanSuggestion && event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setLeanSuggestionDismissed(true);
        return;
      }
      if (showLeanSuggestion && (event.key === "Tab" || event.key === "Enter") &&
          !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey) {
        event.preventDefault();
        completeLeanCommand();
        return;
      }
      if (
        event.key === "Enter" &&
        !event.shiftKey &&
        !event.altKey &&
        !event.ctrlKey &&
        !event.metaKey
      ) {
        event.preventDefault();
        handleSend();
      }
    },
    [handleSend, showLeanSuggestion, completeLeanCommand],
  );

  const jobTitleById = useMemo(() => {
    const map = new Map<string, string>();
    for (const job of statusSnapshot?.jobs ?? []) {
      map.set(job.id, job.title);
    }
    return map;
  }, [statusSnapshot]);
  const reportCount = useMemo(() => messages.filter(msg => msg.kind === "report" && !msg.action_id).length, [messages]);
  const visibleMessages = useMemo(() => messages.filter(msg => !workspace || showReports || msg.kind !== "report" || !!msg.action_id), [messages, workspace, showReports]);

  return (
    <div
      ref={containerRef}
      data-testid="aoidots-resident-view"
      className="flex min-h-0 flex-1 flex-col overflow-hidden"
    >
      {selectedJob && !workspace ? <AoiDotsJobConversation key={selectedJob.id}
        jobId={selectedJob.id} title={selectedJob.title} open={open}
        onBack={() => setSelectedJob(null)} onFullPage={onOpenJobFullPage} /> : null}
      <div className={cn("min-h-0 flex-1 flex-col overflow-hidden", selectedJob && !workspace ? "hidden" : "flex")} inert={Boolean(selectedJob && !workspace)}>
      {!workspace && <AoiDotsModeControl enabled={open} />}
      {!workspace ? <JobStatusStrip
        snapshot={statusSnapshot}
        loading={isLoadingStatus}
        error={statusError}
        onRetry={() => void loadStatus()}
        onOpenJob={setSelectedJob}
      /> : null}

      {workspace && reportCount > 0 && <div className="flex h-8 shrink-0 items-center justify-end bg-background px-4 text-[11px] text-muted-foreground">
        <button type="button" data-testid="aoidots-report-toggle" aria-pressed={showReports} aria-label={(showReports ? "自発報告を非表示にする" : "自発報告を表示する") + "（" + reportCount + "件）"} onClick={() => setShowReports(value => !value)} className="inline-flex items-center gap-1.5 rounded-[6px] px-2 py-1 hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
          {showReports ? <Eye className="size-3.5" aria-hidden="true" /> : <EyeOff className="size-3.5" aria-hidden="true" />}自発報告 <span className="tabular-nums">{reportCount}</span><span aria-hidden="true">·</span>{showReports ? "表示中" : "非表示"}
        </button>
      </div>}
      <div
        ref={scrollContainerRef}
        data-testid="aoidots-messages"
        role="feed"
        aria-busy={isLoadingThread || isResetting || undefined}
        className={cn("min-h-0 flex-1 overflow-y-auto overscroll-contain", !workspace && "px-4 py-4")}
      >
        {isLoadingThread && messages.length === 0 ? (
          <div className="flex h-full min-h-32 items-center justify-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            <span>会話を読み込み中…</span>
          </div>
        ) : threadError && messages.length === 0 ? (
          <div className="flex h-full min-h-32 items-center justify-center">
            <div className="flex max-w-sm flex-col items-center gap-3 rounded-md border border-border-subtle bg-surface-container-low px-5 py-4 text-center">
              <AlertCircle className="size-6 text-destructive" aria-hidden="true" />
              <div className="text-sm font-medium">会話を開けませんでした</div>
              <div className="text-xs text-muted-foreground">{threadError}</div>
              <Button type="button" variant="outline" size="sm" onClick={() => void loadThread()}>
                <RefreshCcw className="mr-1 size-3.5" aria-hidden="true" />
                再読み込み
              </Button>
            </div>
          </div>
        ) : messages.length === 0 && streamingEntries.length === 0 && !busy ? (
          <div className="flex justify-center py-12">
            <div className="max-w-md rounded-md border border-border-subtle bg-surface-container-low px-5 py-4 text-center text-sm text-text-secondary">
              AoiDots に話しかけて会話を始めましょう。裏で進んでいる仕事の報告や質問も、この画面に届きます。
            </div>
          </div>
        ) : (
          <div className={cn("flex flex-col", workspace && "mx-auto w-full max-w-4xl px-5 py-5")}>
            {threadError ? (
              <div
                role="alert"
                className="flex items-center justify-between gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
              >
                <span>{threadError}</span>
                <Button type="button" variant="ghost" size="sm" onClick={() => void loadThread()}>
                  再読み込み
                </Button>
              </div>
            ) : null}

            {visibleMessages.map((msg, index) => {
              const messageTime = formatMessageTime(msg.created_at);
              const previous = index > 0 ? visibleMessages[index - 1] : null;
              const spacing = index === 0 ? (threadError ? "mt-4" : "") : workspace ? "mt-4" : "mt-5";
              if (msg.role === "user") {
                return (
                  <div
                    key={msg.localKey}
                    id={msg.client_message_id ? `aoidots-request-${msg.client_message_id}` : undefined}
                    data-testid="aoidots-user-message"
                    data-message-id={msg.id}
                    data-delivery-state={msg.deliveryState ?? "accepted"}
                    className={cn("flex flex-col items-end gap-1", spacing)}
                  >
                    <div className="flex max-w-[80%] flex-col items-end gap-1">
                      <span className="text-[11px] font-medium text-text-secondary">
                        You
                        {messageTime ? (
                          <span className="ml-2 font-normal">{messageTime}</span>
                        ) : null}
                      </span>
                      <ChatUserBubble>{msg.content}</ChatUserBubble>
                      {msg.deliveryState === "pending" ? (
                        <span className="text-[11px] text-muted-foreground">
                          送信中…
                        </span>
                      ) : null}
                      {msg.deliveryState === "failed" ? (
                        <span className="flex items-center gap-2 text-[11px] text-destructive">
                          <span>{msg.deliveryError || "送信できませんでした"}</span>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-6 px-2 text-[11px]"
                            onClick={() =>
                              void submitMessageContent(
                                msg.content,
                                msg.client_message_id ?? undefined,
                              )
                            }
                          >
                            再試行
                          </Button>
                        </span>
                      ) : null}
                    </div>
                  </div>
                );
              }

              const isReport = msg.kind === "report";
              const originId = msg.reply_to_client_message_id;
              const origin = originId && messages.find((item) => item.role === "user" && item.client_message_id === originId);
              const label = isReport ? (msg.action_id && originId ? "実行結果" : "自発報告") : null;
              const previousLabel = previous && previous.role !== "user" && previous.kind === "report" ? (previous.action_id && previous.reply_to_client_message_id ? "実行結果" : "自発報告") : null;
              // Consecutive self reports about the same job within five minutes share one header.
              const grouped = Boolean(previous && previous.role !== "user" && isReport && previous.kind === "report" && label === previousLabel &&
                (!origin || previous.reply_to_client_message_id === originId) &&
                (previous.job_id ?? null) === (msg.job_id ?? null) && Number.isFinite(Date.parse(msg.created_at ?? "")) && Number.isFinite(Date.parse(previous.created_at ?? "")) &&
                Date.parse(msg.created_at ?? "") - Date.parse(previous.created_at ?? "") >= 0 && Date.parse(msg.created_at ?? "") - Date.parse(previous.created_at ?? "") < 5 * 60_000);
              const sameJobAsPrevious = Boolean(msg.job_id && previous && previous.role !== "user" && previous.job_id === msg.job_id);
              const jobTitle = msg.job_id && !sameJobAsPrevious ? jobTitleById.get(msg.job_id) ?? (workspace ? "関連Job" : null) : null;
              const originText = origin ? origin.content.trim().replace(/\s+/g, " ") : "";
              const originExcerpt = originText.slice(0, 22) + (originText.length > 22 ? "…" : "");

              return (
                <div
                  key={msg.localKey}
                  data-testid={isReport ? "aoidots-report-message" : "aoidots-assistant-message"}
                  data-message-id={msg.id}
                  data-message-kind={msg.kind}
                  data-grouped={grouped ? "true" : undefined}
                  className={cn("flex justify-start gap-3", grouped ? "mt-1.5" : spacing)}
                >
                  {grouped ? <div className="w-8 shrink-0" aria-hidden="true" /> : <div
                    className={cn(
                      "mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-[9px]",
                      isReport
                        ? "bg-muted text-muted-foreground"
                        : "bg-primary-container text-on-primary-container",
                    )}
                    aria-hidden="true"
                  >
                    {isReport ? <BellRing className="size-4" /> : <Bot className="size-4" />}
                  </div>}
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    {grouped ? <span className="sr-only">AoiDots {label} {messageTime}</span> : <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px]">
                      <span className="text-[13px] font-semibold text-foreground">
                        AoiDots
                      </span>
                      {label ? (
                        <span
                          data-testid="aoidots-report-badge"
                          className={cn("inline-flex items-center rounded-[5px] px-1.5 py-px text-[10px] font-medium", label === "実行結果" ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground")}
                        >
                          {label}
                        </span>
                      ) : null}
                      {origin ? (
                        <button
                          type="button"
                          aria-label={`元の依頼を表示: ${originExcerpt}`}
                          title={`元の依頼: ${originText.slice(0, 120)}${originText.length > 120 ? "…" : ""}`}
                          className="inline-flex shrink-0 items-center gap-0.5 rounded px-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                          onClick={() => document.getElementById(`aoidots-request-${originId}`)?.scrollIntoView({ block: "nearest" })}
                        >
                          <CornerUpLeft className="size-3" aria-hidden="true" />依頼
                        </button>
                      ) : null}
                      {jobTitle ? (
                        workspace && msg.job_id ? <button type="button" title={`Job を開く: ${jobTitle}`} className="max-w-[min(100%,24rem)] truncate rounded px-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring" onClick={() => { if (!msg.job_id) return; const job = statusSnapshot?.jobs.find(item => item.id === msg.job_id); onWorkspaceJob?.(job ?? { id: msg.job_id, title: "関連Job", status: "", assignee: null, step: null, last_progress: null, waiting_question: null, updated_at: null }); }}>{jobTitle}</button> : <span className="truncate text-[11px] text-text-secondary">{jobTitle}</span>
                      ) : null}
                      {messageTime ? (
                        <span className="text-[11px] font-normal text-text-secondary">
                          {messageTime}
                        </span>
                      ) : null}
                    </div>}
                    <ChatAssistantBody className={isReport ? workspace ? "border-l-2 border-border-subtle pl-3" : "rounded-md border border-primary/35 bg-primary/5 px-3.5 py-2.5" : undefined}>
                      <SharedMarkdownContent content={msg.content} />
                    </ChatAssistantBody>
                  </div>
                </div>
              );
            })}

            {streamingEntries.map((entry) => (
              <div
                key={`stream:${entry.id}`}
                data-testid="aoidots-streaming-message"
                data-message-id={entry.id}
                className={cn("flex justify-start gap-3", workspace ? "mt-4" : "mt-5")}
              >
                <div
                  className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-[9px] bg-primary-container text-on-primary-container"
                  aria-hidden="true"
                >
                  <Bot className="size-4" />
                </div>
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <span className="text-[13px] font-semibold text-foreground">
                    AoiDots
                  </span>
                  <ChatAssistantBody>
                    <SharedMarkdownContent content={entry.content} />
                    <TypingIndicator />
                  </ChatAssistantBody>
                </div>
              </div>
            ))}

            {awaitingReplyCount > 0 && streamingEntries.length === 0 ? (
              <div
                data-testid="aoidots-waiting-indicator"
                className={cn("flex justify-start gap-3", workspace ? "mt-4" : "mt-5")}
              >
                <div
                  className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-[9px] bg-primary-container text-on-primary-container"
                  aria-hidden="true"
                >
                  <Bot className="size-4" />
                </div>
                <div className="flex items-center gap-2 rounded-md border border-border-subtle bg-surface-container-low px-3 py-2 text-xs text-muted-foreground">
                  <TypingIndicator />
                  <span>応答を待っています…</span>
                </div>
              </div>
            ) : null}
          </div>
        )}
      </div>

      <div
        data-testid="aoidots-composer"
        className={cn("shrink-0 bg-background p-3", workspace ? "mx-auto w-full max-w-4xl border-0 px-5 pb-3" : "border-t border-border-subtle")}
      >
        {showLeanSuggestion && (
          <div className="mb-1 rounded-md border border-border-subtle bg-surface-container-low p-1">
            <Button type="button" variant="ghost" data-testid="aoidots-lean-option"
              className="h-auto w-full justify-start gap-2 px-2 py-1.5 text-left"
              onMouseDown={(event) => event.preventDefault()} onClick={completeLeanCommand}>
              <span className="font-mono text-sm font-medium">/lean</span>
              <span className="min-w-0 whitespace-normal text-xs text-muted-foreground">Lean 4 形式仕様策定・検証</span>
            </Button>
          </div>
        )}
        <div data-chat-composer-shell className={cn(CHAT_COMPOSER_FRAME, "flex min-w-0 flex-col gap-1 p-1.5")}>
          <AoiDotsTaskDispatch sessionId={sessionId} disabled={isResetting} open={dispatchOpen} onOpenChange={setDispatchOpen}
            className="mx-1 mt-1 border-b border-border-subtle pb-2"
            onStarted={() => { void loadThread(true); void loadStatus(); }} />
          <div className="min-w-0 flex-1">
            <ChatComposerInput
              embedded
              value={draft}
              placeholder="メッセージを入力..."
              placeholderVariants={["メッセージを入力..."]}
              onValueChange={(nextValue) => { setDraft(nextValue); setLeanSuggestionDismissed(false); }}
              onKeyDown={handleComposerKeyDown}
            />
          </div>
          <div className="flex min-w-0 items-center gap-2 px-1 pb-0.5" data-testid="aoidots-composer-toolbar">
          <AoiDotsTaskDispatchToggle open={dispatchOpen} onOpenChange={setDispatchOpen} />
          <span className="ml-auto hidden truncate text-[11px] text-muted-foreground @md/composer:inline" aria-hidden="true">Enter で送信 · Shift+Enter で改行</span>
          <Button
            type="button"
            size="icon"
            data-testid="aoidots-send"
            onMouseDown={(event) => event.preventDefault()}
            onClick={handleSend}
            disabled={!draft.trim() || !sessionId || isResetting}
            className="shrink-0"
            title="送信"
            aria-label="送信"
          >
            <Send className="size-4" />
          </Button>
          </div>
        </div>
      </div>
      </div>
      <ToolPermissionDialog
        request={open && isConnected && !isResetting && !externalReview ? permission ?? null : null}
        onDecision={handlePermissionDecision}
      />
      <ExternalModelPromptDialog
        request={open && isConnected && !isResetting ? externalReview ?? null : null}
        draft={externalReview?.draft ?? ""}
        onDraftChange={(value) => setExternalReviews((previous) => previous.map((item) => item.requestId === externalReview?.requestId ? { ...item, draft: value } : item))}
        onKeyDown={(event) => {
          if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !event.nativeEvent.isComposing) {
            event.preventDefault();
            handleExternalReviewDecision(true);
          }
        }}
        onDecision={handleExternalReviewDecision}
      />
    </div>
  );
}
