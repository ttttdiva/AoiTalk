"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import type { useRouter } from "next/navigation";
import { ChatApiError, chatApi } from "@/lib/chat-api";
import type {
  ChatCommandCapability,
  ChatResponseModelSelection,
  ConversationMessage,
  ConversationSession,
} from "@/lib/chat-api";
import {
  attachmentsFromMessageMetadata,
  createLocalMessage,
  createLocalUserMessage,
} from "@/lib/chat-local-messages";
import { clientMessageId as getMessageClientId, dispatchIdentity } from "@/lib/chat-timeline";
import {
  createChatSendOutboxRecord,
  deleteChatSendOutboxRecord,
  getChatSendOutboxRecord,
  listChatSendOutboxRecords,
  outboxAttachmentMetadata,
  requestChatSendRestore,
  saveChatSendOutboxRecord,
  updateChatSendOutboxRecord,
  type ChatSendDeliveryState,
  type ChatSendOutboxRecord,
} from "@/lib/chat-send-outbox";
import { commandCapabilitiesFromMessageMetadata } from "@/lib/chat-commands";
import { loadStoredPlanningPolicy } from "@/lib/planning-policy";
import {
  CHAT_SESSION_NAVIGATION_EVENT,
  navigateChatSessionInPlace,
} from "@/lib/chat-navigation";
import type { createTimelineStore } from "@/lib/chat-timeline";
import type { ChatGenerationEvent } from "@/lib/chat-generation-state";
import type {
  ChatComposerSendResult,
  ChatComposerSendOptions,
  SubmittedSteeringInstruction,
} from "@/components/chat/chat-composer";
import type { MentionItem } from "@/components/chat/mention-menu";
import type { ChatAppContextSelection } from "@/components/chat/app-context-picker";
import type { JobQuestionReply } from "@/lib/job-question-reply";
import { useChatPersistence } from "@/hooks/use-chat-persistence";
import { useDeepResearchMessage } from "@/hooks/use-deep-research-message";
import { useGroupChatCreate } from "@/hooks/use-group-chat-create";
import { resolveMessageProjectId } from "@/lib/project-message-routing";
import {
  applyPendingNewChatLlmSettingsToSession,
  getPendingNewChatLlmSettingsSnapshot,
  hydratePendingNewChatLlmSettings,
  type PendingNewChatLlmSettingsSnapshot,
} from "@/lib/new-chat-llm-settings-store";
import { PendingLlmHandoffError } from "@/lib/chat-session-route-handoff";
import {
  NewChatSendRouteError,
  resolveNewChatSendRoute,
} from "@/lib/new-chat-send-route";
import { awaitSessionLlmSettingsReady } from "@/lib/session-llm-settings-save-queue";
import { sessionSettingsRejectionMessage } from "@/lib/chat-llm-settings";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import { toast } from "sonner";
import {
  DEFAULT_GENERATION_PROFILE,
  normalizeGenerationProfile,
  type GenerationProfile,
} from "@/lib/generation-profile";

const LLM_HANDOFF_FAILURE_MESSAGE =
  "選択した Provider / Model 設定を会話へ適用できなかったため、応答生成を開始しませんでした。Chat settings を確認してからもう一度送信してください。";


/**
 * Surface the server's sanitized 4xx envelope when an explicit runtime was
 * rejected. The caller keeps the original outbox record: no other profile and
 * no legacy fallback is ever dispatched on the user's behalf.
 */
function notifyRuntimeRejection(err: unknown) {
  if (!(err instanceof ChatApiError)) return;
  if (err.status == null || err.status < 400 || err.status >= 500) return;
  toast.error(err.message || "送信を開始できませんでした");
}

function isNonRetryableClientError(error: unknown): boolean {
  return (
    error instanceof ChatApiError &&
    error.status != null &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

function isRetryableBeforeCreateError(error: unknown): boolean {
  if (isNonRetryableClientError(error)) return false;
  if (error instanceof TypeError) return true;
  const name = error instanceof Error ? error.name : "";
  if (name === "AbortError" || name === "TimeoutError") return true;
  return error instanceof ChatApiError;
}

function classifyCharacterLookupError(error: unknown): unknown {
  if (error instanceof ChatApiError) return error;
  if (error instanceof TypeError) return error;
  const name = error instanceof Error ? error.name : "";
  if (name === "AbortError" || name === "TimeoutError") return error;
  const message =
    describeSettingsSaveError(error, "キャラクター名を取得できませんでした。");
  return new ChatApiError(message, 400);
}

import { DispatchCancelledError, retryDispatch } from "@/lib/chat-send-retry";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

type SendFlight = {
  token: symbol;
  draftView: symbol | null;
  userId: string | null;
  sessionId: string | null;
  agentId: string | null;
  fingerprint: string;
};

export type PendingMessage = {
  sessionId: string;
  content: string;
  clientMessageId: string;
  /** null explicitly suppresses the selected Project for Help turns. */
  projectId?: string | null;
  files?: File[];
  mentions?: MentionItem[];
  generationProfile?: string;
  includeProjectContext?: boolean;
  appContext?: ChatAppContextSelection | null;
  commandCapabilities?: ChatCommandCapability[];
  toolsRequired?: boolean;
  freeModelsOnly?: boolean;
  /** Explicit reply to a delegated Job's question ("この質問に回答"). */
  jobQuestionReply?: JobQuestionReply;
  /** Runtime chosen when this request was first submitted. */
  /** WebSocket 再接続後の最終 dispatch 結果を composer へ通知する。 */
  settle?: (result: ChatComposerSendResult) => void;
  signal?: AbortSignal;
  dispatching?: boolean;
  setWaiting?: (waiting: boolean) => void;
};

const PENDING_DISPATCH_TIMEOUT_MS = 20_000;
const PENDING_UPLOAD_TIMEOUT_MS = 120_000;
const PENDING_ACK_TIMEOUT_MS = 30_000;

function createClientMessageId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `client-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function createSendFingerprint(input: {
  content: string;
  files?: File[];
  mentions?: MentionItem[];
  generationProfile?: string;
  commandCapabilities?: ChatCommandCapability[];
  toolsRequired?: boolean;
  freeModelsOnly?: boolean;
  generationProfileChangedByUser?: boolean;
  appContext?: ChatAppContextSelection | null;
  effectiveProjectId?: string;
  includeProjectContext: boolean;
}): string {
  return JSON.stringify({
    content: input.content,
    files: input.files?.map((file) => ({
      name: file.name,
      size: file.size,
      type: file.type,
      lastModified: file.lastModified,
    })) ?? [],
    mentions: input.mentions ?? [],
    generationProfile: input.generationProfile ?? null,
    generationProfileChangedByUser: input.generationProfileChangedByUser ?? false,
    commandCapabilities: input.commandCapabilities ?? [],
    toolsRequired: input.toolsRequired ?? null,
    freeModelsOnly: input.freeModelsOnly === true,
    appContext: input.appContext ?? null,
    effectiveProjectId: input.effectiveProjectId ?? null,
    includeProjectContext: input.includeProjectContext,
  });
}

const UUID_MESSAGE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/iu;

function createClientSessionId(clientMessageId: string): string {
  if (UUID_MESSAGE_ID.test(clientMessageId)) return clientMessageId;
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return "00000000-0000-4000-8000-" + Math.random().toString(16).slice(2, 14).padEnd(12, "0");
}

/**
 * Resolve the mode that a branch/rerun should use without promoting it to
 * autonomous work implicitly.
 *
 * The user-message row is the most specific source.  Older rows may not have
 * a persisted profile yet, so accept the session's server-owned context as a
 * compatibility fallback and finally use the bounded chat default.  Every
 * candidate is validated against the known profile enum; arbitrary metadata
 * must never select a more privileged execution mode.
 */
export function resolveBranchGenerationProfile(
  sourceMessage: Pick<ConversationMessage, "metadata">,
  session?: Pick<ConversationSession, "context"> | null,
): GenerationProfile {
  const metadata = sourceMessage?.metadata;
  const metadataRecord =
    metadata && typeof metadata === "object"
      ? (metadata as Record<string, unknown>)
      : {};
  const generationMetrics =
    metadataRecord.generation_metrics &&
    typeof metadataRecord.generation_metrics === "object" &&
    !Array.isArray(metadataRecord.generation_metrics)
      ? (metadataRecord.generation_metrics as Record<string, unknown>)
      : {};
  const generation =
    metadataRecord.generation &&
    typeof metadataRecord.generation === "object" &&
    !Array.isArray(metadataRecord.generation)
      ? (metadataRecord.generation as Record<string, unknown>)
      : {};

  const candidates: unknown[] = [
    metadataRecord.generation_profile,
    metadataRecord.generationProfile,
    generation.generation_profile,
    generation.generationProfile,
    generation.profile,
    generationMetrics.generation_profile,
    generationMetrics.generationProfile,
  ];

  const context = session?.context;
  if (context && typeof context === "object" && !Array.isArray(context)) {
    const contextRecord = context as Record<string, unknown>;
    const chat =
      contextRecord.chat &&
      typeof contextRecord.chat === "object" &&
      !Array.isArray(contextRecord.chat)
        ? (contextRecord.chat as Record<string, unknown>)
        : {};
    const chatLlmSettings =
      contextRecord.chat_llm_settings &&
      typeof contextRecord.chat_llm_settings === "object" &&
      !Array.isArray(contextRecord.chat_llm_settings)
        ? (contextRecord.chat_llm_settings as Record<string, unknown>)
        : {};
    candidates.push(
      contextRecord.generation_profile,
      contextRecord.generationProfile,
      chat.generation_profile,
      chat.generationProfile,
      chatLlmSettings.generation_profile,
      chatLlmSettings.generationProfile,
    );
  }

  for (const candidate of candidates) {
    const normalized = normalizeGenerationProfile(candidate);
    if (normalized) return normalized;
  }
  return DEFAULT_GENERATION_PROFILE;
}

type UseChatMessagingArgs = {
  // ナビゲーション・コンテキスト値
  router: ReturnType<typeof useRouter>;
  activeSessionId: string | null;
  activeSessionIdRef: RefObject<string | null>;
  activateSession: (sessionId: string) => void;
  allProjects: Array<{
    id: string;
    name: string;
    slug?: string;
    aliases?: string[];
    metadata?: Record<string, unknown>;
  }>;
  effectiveProjectId: string | undefined;
  isGroupChat: boolean;
  includeProjectContext: boolean;
  deepResearchEnabled: boolean;
  sessionLoadAttempt: number;

  // 観測値
  messages: ConversationMessage[];
  currentSession: ConversationSession | null;
  isSending: boolean;
  isConnected: boolean;
  resumeReady: boolean;
  lastEventAt: number | null;
  resyncRevision: number;
  completeResync: (revision: number) => void;
  requestResync: () => void;
  isStreaming: boolean;
  displayIsWaitingResponse: boolean;

  // refs
  pendingMessageRef: RefObject<PendingMessage | null>;

  // Chat セッション context
  addSession: (session: ConversationSession) => void;
  upsertSession: (session: ConversationSession) => void;
  bumpSession: (sessionId: string) => void;
  updateSidebarTitle: (sessionId: string, title: string) => void;

  // WebSocket
  sendMessage: ReturnType<
    typeof import("@/hooks/use-websocket").useWebSocket
  >["sendMessage"];

  stopGeneration?: (sessionId: string, runId?: string | null, clientMessageId?: string | null) => boolean;

  // dispatch / setters
  timelineStore: ReturnType<typeof createTimelineStore>;
  dispatchGeneration: Dispatch<ChatGenerationEvent>;
  markWaitingResponse: (
    sessionId: string | null,
    clientMessageId?: string | null,
  ) => void;
  setSteeringInstructions: Dispatch<
    SetStateAction<SubmittedSteeringInstruction[]>
  >;
  setIsLoadingMessages: Dispatch<SetStateAction<boolean>>;
  setSessionLoadError: Dispatch<SetStateAction<string | null>>;
  /** Pending session-scoped Agent selected on the blank Chat route. */
  newSessionAgentId?: string | null;
  onSessionAgentConsumed?: () => void;
  /**
   * Timeline/socket id of a new chat.  ``connect: false`` shows the optimistic
   * rows under the client id without opening a WebSocket for a session the
   * server has not created yet (it would be rejected with 403).
   */
  onPendingSessionId?: (sessionId: string | null, options?: { connect?: boolean }) => void;
  onPendingSessionDisconnected?: () => void;
  /**
   * 会話タブ（/chat の URL）が表示中の会話を持つか。既定は true。
   * false（AoiDots のパネルなど、ページの外に埋め込んだ会話）のときは、新しい
   * 会話を作っても URL を移さず、会話タブの移動・ブラウザの戻るで下書きの所有を
   * 失わず、会話タブの「最後に開いた会話」も書き換えない。
   */
  routeOwned?: boolean;
};

/**
 * チャットのメッセージ送信・分岐・DeepResearch・グループ作成・永続化ポーリング・
 * セッションロードのロジックを担うフック。
 * `page.tsx` の該当 useCallback / useEffect を挙動不変で移設したもの。
 * 依存配列は元コードと同一に保つ。state / ref は `page.tsx` が保持し、引数で渡す。
 */
export function useChatMessaging({
  router,
  activeSessionId,
  activeSessionIdRef,
  activateSession,
  allProjects,
  effectiveProjectId,
  isGroupChat,
  includeProjectContext,
  deepResearchEnabled,
  sessionLoadAttempt,
  messages,
  currentSession,
  isSending,
  isConnected,
  resumeReady,
  lastEventAt,
  resyncRevision,
  completeResync,
  requestResync,
  isStreaming,
  displayIsWaitingResponse,
  pendingMessageRef,
  addSession,
  upsertSession,
  bumpSession,
  updateSidebarTitle,
  sendMessage,
  stopGeneration,
  timelineStore,
  dispatchGeneration,
  markWaitingResponse,
  setSteeringInstructions,
  setIsLoadingMessages,
  setSessionLoadError,
  newSessionAgentId = null,
  onSessionAgentConsumed,
  onPendingSessionId,
  onPendingSessionDisconnected,
  routeOwned = true,
}: UseChatMessagingArgs) {
  const draftUserId = useCurrentUserId();
  const normalizedNewSessionAgentId = newSessionAgentId?.trim() || null;
  const draftUserIdRef = useRef(draftUserId);
  useLayoutEffect(() => { draftUserIdRef.current = draftUserId; }, [draftUserId]);
  // React state (`isSending`) may still be stale for two same-tick composer
  // events. Keep ownership by draft/user/session scope so an old draft that
  // is still waiting for defaults cannot block a newly visible chat.
  const sendInFlightRef = useRef<SendFlight | null>(null);
  // The in-memory copy is only a fast path. The durable source is the
  // user-scoped IndexedDB outbox; keeping the original client id here lets a
  // retry reuse it even while a previous async attempt is settling.
  const outboxRecordsRef = useRef<Map<string, ChatSendOutboxRecord>>(new Map());
  const reconciledClientMessageIdsRef = useRef<Set<string>>(new Set());
  const dispatchInFlightRef = useRef<Set<string>>(new Set());
  const creatingInitialMessageRef = useRef(new Set<string>());
  const ackDeadlineTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const mountedRef = useRef(true);
  const wsRetryRef = useRef(new Map<string, () => Promise<boolean>>());
  const sendWithReplay = useCallback(async (...args: Parameters<typeof sendMessage>) => {
    const clientId = args[10];
    if (clientId) {
      const sessionId = args[9];
      if (sessionId) timelineStore.dispatch({ type: "trackDispatch", sessionId, clientMessageId: clientId });
      const retryArgs: Parameters<typeof sendMessage> = [...args];
      retryArgs[14] = undefined;
      wsRetryRef.current.set(clientId, () => sendMessage(...retryArgs));
    }
    return sendMessage(...args);
  }, [sendMessage, timelineStore]);
  // A session id alone cannot distinguish draft -> B -> a new draft, or
  // navigating away and Back. Every committed view lifecycle owns its work.
  const draftViewRef = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    draftViewRef.current = Symbol("chat-draft-view");
    if (!routeOwned) {
      return () => {
        draftViewRef.current = null;
      };
    }
    const invalidateDraftView = () => {
      draftViewRef.current = Symbol("chat-navigation");
    };
    window.addEventListener(CHAT_SESSION_NAVIGATION_EVENT, invalidateDraftView);
    window.addEventListener("popstate", invalidateDraftView);
    return () => {
      draftViewRef.current = null;
      window.removeEventListener(CHAT_SESSION_NAVIGATION_EVENT, invalidateDraftView);
      window.removeEventListener("popstate", invalidateDraftView);
    };
  }, [activeSessionId, draftUserId, normalizedNewSessionAgentId, routeOwned]);
  const {
    maybeGenerateLoadedSessionTitle,
    refreshPersistedMessages,
    bumpSessionForAssistant,
    loadOlderMessages,
    hasMoreMessages,
    isLoadingOlderMessages,
    messageHistoryGeneration,
    messageHistoryEpoch,
    messageHistoryIndex,
  } = useChatPersistence({
    router,
    activeSessionId,
    activeSessionIdRef,
    sessionLoadAttempt,
    currentSession,
    isConnected,
    resumeReady,
    lastEventAt,
    resyncRevision,
    completeResync,
    requestResync,
    generationRunning: isSending || isStreaming || displayIsWaitingResponse,
    updateSidebarTitle,
    timelineStore,
    dispatchGeneration,
    upsertSession,
    bumpSession,
    setSteeringInstructions,
    setIsLoadingMessages,
    setSessionLoadError,
    rememberLastSession: routeOwned,
  });
  const branchSwitchInFlightRef = useRef<string | null>(null);

  const updateClientDeliveryState = useCallback(
    (
      sessionId: string,
      clientMessageId: string,
      state: ChatSendDeliveryState,
      error?: string,
      attachmentsReselectRequired = false,
    ) => {
      const row = timelineStore.getState().rows.find((item) => item.message.session_id === sessionId && getMessageClientId(item.message) === clientMessageId);
      timelineStore.dispatch({ type: state === "accepted" ? "sendAccepted" : state === "failed" ? "sendRejected" : state === "uncertain" ? "sendUncertain" : "sendRetry", sessionId, clientMessageId });
      if (row) timelineStore.dispatch({
        type: "edit", key: row.key,
        message: {
          ...row.message,
          client_message_id: clientMessageId,
          metadata: {
            ...row.message.metadata,
            client_message_id: clientMessageId,
            delivery_state: state,
            ...(error ? { delivery_error: error } : {}),
            ...(attachmentsReselectRequired
              ? { attachments_reselect_required: true }
              : {}),
          },
        },
      });
    },
    [timelineStore],
  );

  const saveOutboxForSubmission = useCallback(
    (
      clientMessageId: string,
      sessionId: string,
      content: string,
      files?: File[],
      mentions?: MentionItem[],
      commandCapabilities?: ChatCommandCapability[],
      generationProfile?: string,
      projectId?: string | null,
      includeProjectContext?: boolean,
      appContext?: ChatAppContextSelection | null,
      toolsRequired?: boolean,
      generationProfileChangedByUser?: boolean,
      jobQuestionReply?: JobQuestionReply,
      freeModelsOnly?: boolean,
    ) => {
      const userId = draftUserIdRef.current;
      if (!userId) return;
      const record = {
        ...createChatSendOutboxRecord({
        userId,
        clientMessageId,
        sessionId,
        content,
        files,
        mentions,
        commandCapabilities,
        generationProfile,
        generationProfileChangedByUser,
        projectId,
        includeProjectContext,
        appContext,
        toolsRequired,
        jobQuestionReply,
        freeModelsOnly,
        }),
        ...(outboxRecordsRef.current.get(clientMessageId)?.persistedUserMessageId
          ? { persistedUserMessageId: outboxRecordsRef.current.get(clientMessageId)!.persistedUserMessageId }
          : {}),
        ...(outboxRecordsRef.current.get(clientMessageId)?.awaitingInitialDispatch
          ? { awaitingInitialDispatch: true }
          : {}),
      };
      outboxRecordsRef.current.set(clientMessageId, record);
      // Persist without delaying the optimistic append or route lookup.
      void saveChatSendOutboxRecord(record);
    },
    [],
  );

  const settleOutbox = useCallback(
    (
      sessionId: string,
      clientMessageId: string,
      state: ChatSendDeliveryState,
      error?: string,
      attachmentsReselectRequired = false,
    ) => {
      const ackTimer = ackDeadlineTimersRef.current.get(clientMessageId);
      if (ackTimer) {
        clearTimeout(ackTimer);
        ackDeadlineTimersRef.current.delete(clientMessageId);
      }
      if (
        state !== "accepted" &&
        reconciledClientMessageIdsRef.current.has(clientMessageId)
      ) {
        // History/ACK already proved delivery. A late transport rejection
        // must not downgrade that row or recreate its outbox record.
        updateClientDeliveryState(sessionId, clientMessageId, "accepted");
        return;
      }
      if (state === "accepted") {
        wsRetryRef.current.delete(clientMessageId);
        const ownerUserId =
          outboxRecordsRef.current.get(clientMessageId)?.userId ??
          draftUserIdRef.current;
        outboxRecordsRef.current.delete(clientMessageId);
        void deleteChatSendOutboxRecord(ownerUserId, clientMessageId);
      } else {
        const record = outboxRecordsRef.current.get(clientMessageId);
        if (record) {
          const next = {
            ...record,
            sessionId,
            status: state,
            ...(error ? { error } : {}),
            updatedAt: Date.now(),
          };
          outboxRecordsRef.current.set(clientMessageId, next);
          void saveChatSendOutboxRecord(next);
        } else if (draftUserIdRef.current) {
          void updateChatSendOutboxRecord(draftUserIdRef.current, clientMessageId, {
            sessionId,
            status: state,
            error,
          });
        }
      }
      updateClientDeliveryState(
        sessionId,
        clientMessageId,
        state,
        error,
        attachmentsReselectRequired,
      );
      if ((state === "accepted" || state === "failed") && !dispatchInFlightRef.current.has(clientMessageId)) {
        timelineStore.dispatch({ type: "clearDispatch", sessionId, clientMessageId });
      }
    },
    [timelineStore, updateClientDeliveryState],
  );

  const scheduleAckDeadline = useCallback(
    (
      sessionId: string,
      clientMessageId: string,
      delayMs = 5_000,
    ) => {
      timelineStore.dispatch({ type: "trackDispatch", sessionId, clientMessageId });
      const previous = ackDeadlineTimersRef.current.get(clientMessageId);
      if (previous) clearTimeout(previous);
      const deadline = Date.now() + 90_000;
      const tick = async () => {
        ackDeadlineTimersRef.current.delete(clientMessageId);
        // A definitive rejection or an explicit cancellation must not be
        // overwritten by an older acknowledgement timer.
        if (outboxRecordsRef.current.get(clientMessageId)?.status === "failed") return;
        const state = timelineStore.getState();
        if (reconciledClientMessageIdsRef.current.has(clientMessageId) ||
            state.acceptedDispatches[dispatchIdentity(sessionId, clientMessageId)] ||
            state.rows.some((row) => row.message.session_id === sessionId &&
              getMessageClientId(row.message) === clientMessageId && row.confirmed)) {
          settleOutbox(sessionId, clientMessageId, "accepted");
          if (!dispatchInFlightRef.current.has(clientMessageId)) {
            timelineStore.dispatch({ type: "clearDispatch", sessionId, clientMessageId });
          }
          return;
        }
        const resend = wsRetryRef.current.get(clientMessageId);
        if (Date.now() >= deadline) {
          wsRetryRef.current.delete(clientMessageId);
          settleOutbox(sessionId, clientMessageId, "failed", "送信できませんでした。");
          dispatchGeneration({ type: "failed", sessionId, clientMessageId,
            statusMessage: "送信できませんでした。", eventId: `dispatch:${sessionId}:${clientMessageId}:failed` });
          return;
        }
        settleOutbox(
          sessionId,
          clientMessageId,
          "uncertain",
          "送信結果を確認中です。",
        );
        if (resend) {
          try { await resend(); } catch { /* Reconnect or try again within the budget. */ }
        }
        if (!mountedRef.current) return;
        const timer = setTimeout(() => { void tick(); }, Math.min(5_000, Math.max(1, deadline - Date.now())));
        ackDeadlineTimersRef.current.set(clientMessageId, timer);
      };
      const timer = setTimeout(() => { void tick(); }, Math.max(1, delayMs));
      ackDeadlineTimersRef.current.set(clientMessageId, timer);
    },
    [dispatchGeneration, settleOutbox, timelineStore],
  );

  useEffect(
    () => {
      mountedRef.current = true;
      const timers = ackDeadlineTimersRef.current;
      const retries = wsRetryRef.current;
      return () => {
        mountedRef.current = false;
        for (const timer of timers.values()) {
          clearTimeout(timer);
        }
        timers.clear();
        retries.clear();
      };
    },
    [],
  );

  // Rehydrate unresolved sends after a reload/navigation. A persisted server
  // row wins immediately when its stable client id is present, so the outbox
  // record is removed and cannot create a duplicate delivered bubble.
  useEffect(() => {
    let cancelled = false;
    void listChatSendOutboxRecords(draftUserId).then((records) => {
      if (cancelled) return;
      for (const storedRecord of records) {
        // The asynchronous read can finish after a send has already been
        // rejected. Keep the more recent in-memory result authoritative.
        const record = outboxRecordsRef.current.get(storedRecord.clientMessageId) ?? storedRecord;
        const agedPending =
          record.status === "pending" &&
          Date.now() - record.updatedAt >= PENDING_ACK_TIMEOUT_MS;
        const effectiveRecord = agedPending
          ? {
              ...record,
              status: "uncertain" as const,
              error:
                "送信結果を確認できませんでした。会話を再読み込みするか、同じ内容で再試行してください。",
              updatedAt: Date.now(),
            }
          : record;
        if (agedPending) {
          outboxRecordsRef.current.set(effectiveRecord.clientMessageId, effectiveRecord);
          void saveChatSendOutboxRecord(effectiveRecord);
        }
        const matching = timelineStore.getState().rows.map((row) => row.message).find(
          (message) => getMessageClientId(message) === effectiveRecord.clientMessageId,
        );
        if (matching && !matching.id.startsWith("temp-") && !effectiveRecord.awaitingInitialDispatch) {
          void deleteChatSendOutboxRecord(draftUserId, effectiveRecord.clientMessageId);
          continue;
        }
        const provisional = effectiveRecord.sessionId === effectiveRecord.clientMessageId;
        const visible = activeSessionId
          ? effectiveRecord.sessionId === activeSessionId
          : provisional;
        if (!visible) continue;
        outboxRecordsRef.current.set(effectiveRecord.clientMessageId, effectiveRecord);
        if (effectiveRecord.status === "pending") {
          scheduleAckDeadline(
            effectiveRecord.sessionId,
            effectiveRecord.clientMessageId,
            PENDING_ACK_TIMEOUT_MS -
              Math.max(0, Date.now() - effectiveRecord.updatedAt),
          );
        }
        const files = effectiveRecord.files?.filter(
          (file): file is File => typeof File !== "undefined" && file instanceof File,
        );
        const message = createLocalUserMessage(
          effectiveRecord.sessionId,
          effectiveRecord.content,
          effectiveRecord.clientMessageId,
          files,
          effectiveRecord.commandCapabilities,
          {
            delivery_state: effectiveRecord.status,
            ...(effectiveRecord.error ? { delivery_error: effectiveRecord.error } : {}),
            ...(effectiveRecord.attachments.length > 0 && !files?.length
              ? {
                  attachments: outboxAttachmentMetadata(effectiveRecord),
                  attachments_reselect_required: true,
                }
              : {}),
          },
        );
        timelineStore.dispatch({ type: "localSend", message });
        if (effectiveRecord.awaitingInitialDispatch) {
          timelineStore.dispatch({ type: "dispatchPending", sessionId: effectiveRecord.sessionId, clientMessageId: effectiveRecord.clientMessageId });
          if (effectiveRecord.status === "failed") timelineStore.dispatch({ type: "sendRejected", sessionId: effectiveRecord.sessionId, clientMessageId: effectiveRecord.clientMessageId });
          if (effectiveRecord.status === "uncertain") timelineStore.dispatch({ type: "sendUncertain", sessionId: effectiveRecord.sessionId, clientMessageId: effectiveRecord.clientMessageId });
        }
      }
    });
    return () => {
      cancelled = true;
    };
  }, [
    activeSessionId,
    timelineStore,
    draftUserId,
      scheduleAckDeadline,
  ]);

  // A WebSocket send returning true only means that a frame was handed to the
  // browser socket. Reconcile that pending row when the authoritative history
  // later contains the same client id. The idempotency key makes this safe
  // across refreshes and late ACK/history races.
  useEffect(() => {
    for (const message of messages) {
      if (message.id.startsWith("temp-")) continue;
      const clientMessageId = getMessageClientId(message);
      if (!clientMessageId || reconciledClientMessageIdsRef.current.has(clientMessageId)) {
        continue;
      }
      if (creatingInitialMessageRef.current.has(clientMessageId)) continue;
      if (outboxRecordsRef.current.get(clientMessageId)?.awaitingInitialDispatch &&
          !timelineStore.getState().acceptedDispatches[dispatchIdentity(message.session_id, clientMessageId)]) continue;
      const deliveryState = message.metadata?.delivery_state;
      const isKnownUnresolvedSend =
        outboxRecordsRef.current.has(clientMessageId) ||
        deliveryState === "pending" ||
        deliveryState === "uncertain" ||
        deliveryState === "failed";
      if (!isKnownUnresolvedSend) continue;
      reconciledClientMessageIdsRef.current.add(clientMessageId);
      const ownerUserId =
        outboxRecordsRef.current.get(clientMessageId)?.userId ??
        draftUserIdRef.current;
      const ackTimer = ackDeadlineTimersRef.current.get(clientMessageId);
      if (ackTimer) {
        clearTimeout(ackTimer);
        ackDeadlineTimersRef.current.delete(clientMessageId);
      }
      outboxRecordsRef.current.delete(clientMessageId);
      void deleteChatSendOutboxRecord(ownerUserId, clientMessageId);
      if (deliveryState !== "accepted") {
        updateClientDeliveryState(message.session_id, clientMessageId, "accepted");
      }
      if (!dispatchInFlightRef.current.has(clientMessageId)) {
        timelineStore.dispatch({ type: "clearDispatch", sessionId: message.session_id, clientMessageId });
      }
    }
  }, [messages, timelineStore, updateClientDeliveryState]);

  const {
    handleDeepResearchMessage,
    retryDeepResearchAssistantPersistence,
  } = useDeepResearchMessage({
    router,
    activeSessionId,
    activeSessionIdRef,
    activateSession,
    includeProjectContext,
    addSession,
    bumpSession,
    updateSidebarTitle,
    timelineStore,
    dispatchGeneration,
    upsertSession,
    newSessionAgentId: normalizedNewSessionAgentId,
    onSessionAgentConsumed,
    onPendingSessionId,
    onPendingSessionDisconnected,
  });

  const dispatchMessageWithoutWebSocket = useCallback(
    async (
      sessionId: string,
      content: string,
      projectId?: string,
      generationProfile?: string,
      responseModel?: ChatResponseModelSelection,
      clientMessageId?: string,
      commandCapabilities?: ChatCommandCapability[],
      persistence?: {
        skipUserPersistence?: boolean;
        persistedUserMessageId?: string;
      },
      toolsRequired?: boolean,
      appContext?: ChatAppContextSelection | null,
      mentions?: MentionItem[],
      includeProjectContextOverride?: boolean,
      jobQuestionReply?: JobQuestionReply,
    ) => {
      const helpSubmission = commandCapabilities?.includes("aoitalk_help") === true;
      const payload: Parameters<typeof chatApi.dispatchMessage>[1] = {
        message: content,
        project_id: projectId,
        app_id: helpSubmission ? null : appContext?.appId ?? null,
        app_target_id: helpSubmission ? null : appContext?.targetId ?? null,
        generation_profile: generationProfile,
        planning_policy: loadStoredPlanningPolicy(
          typeof window !== "undefined" ? window.localStorage : null,
        ),
        include_project_context: helpSubmission
          ? false
          : includeProjectContextOverride ?? includeProjectContext,
        response_model: responseModel,
        client_message_id: clientMessageId,
        command_capabilities: commandCapabilities,
        tools_required: toolsRequired,
        skip_user_persistence: persistence?.skipUserPersistence,
        persisted_user_message_id: persistence?.persistedUserMessageId,
        mentions,
        ...(jobQuestionReply ? { job_question_reply: jobQuestionReply } : {}),
        ...(currentSession?.agent_id || normalizedNewSessionAgentId
          ? { expected_agent_id: currentSession?.agent_id ?? normalizedNewSessionAgentId }
          : {}),
      };
      // A row created by createSession predates dispatch and cannot prove
      // generation was accepted; other persisted events can stop retries.
      if (clientMessageId) {
        dispatchInFlightRef.current.add(clientMessageId);
        timelineStore.dispatch({ type: "trackDispatch", sessionId, clientMessageId });
      }
      const result: Awaited<ReturnType<typeof chatApi.dispatchMessage>> = await retryDispatch(
        () => chatApi.dispatchMessage(sessionId, payload),
        () => Boolean(clientMessageId && (
          timelineStore.getState().acceptedDispatches[dispatchIdentity(sessionId, clientMessageId)] ||
          (!persistence?.skipUserPersistence && (reconciledClientMessageIdsRef.current.has(clientMessageId) ||
            timelineStore.getState().rows.some((row) => row.message.session_id === sessionId &&
              getMessageClientId(row.message) === clientMessageId && row.confirmed))))),
        () => { if (clientMessageId) settleOutbox(sessionId, clientMessageId, "uncertain", "送信結果を確認中です。"); },
        Boolean(clientMessageId),
        clientMessageId ? { sessionId, clientMessageId } : undefined,
        (result) => {
          if (clientMessageId) {
            reconciledClientMessageIdsRef.current.add(clientMessageId);
            timelineStore.dispatch({ type: "dispatchAccepted", sessionId, clientMessageId });
            settleOutbox(sessionId, clientMessageId, "accepted");
            // The user stopped before the POST returned, so the stop may have
            // reached the server before this run existed. Stop it now; the
            // REST endpoint covers a closed WebSocket.
            const stoppedRunId = result.agent_run_id;
            if (stoppedRunId) {
              // Bind the run to the stopped generation and fence its live
              // stream, so late events neither show it as running nor as a
              // different participant's run.
              timelineStore.dispatch({ type: "clearRun", sessionId, runId: stoppedRunId });
              dispatchGeneration({
                type: "cancelled",
                sessionId,
                clientMessageId,
                agentRunId: stoppedRunId,
                eventId: `dispatch:${sessionId}:${clientMessageId}:cancelled`,
              });
              if (!stopGeneration?.(sessionId, stoppedRunId, clientMessageId)) {
                void Promise.resolve().then(() => chatApi.stopGeneration(sessionId)).catch((error: unknown) => {
                  console.warn("取り消した送信の生成停止に失敗:", error);
                });
              }
            }
          }
        },
      ).finally(() => {
        if (clientMessageId) {
          dispatchInFlightRef.current.delete(clientMessageId);
          timelineStore.dispatch({ type: "clearDispatch", sessionId, clientMessageId });
        }
      }) ?? { success: true, queued: true, session_id: sessionId };
      if (clientMessageId && result.user_message_id) {
        const row = timelineStore.getState().rows.find((item) => item.message.session_id === sessionId && getMessageClientId(item.message) === clientMessageId);
        if (row) timelineStore.dispatch({ type: "edit", key: row.key, message: { ...row.message, id: result.user_message_id } });
      }
      if (clientMessageId) {
        timelineStore.dispatch({ type: "dispatchAccepted", sessionId, clientMessageId });
        settleOutbox(sessionId, clientMessageId, "accepted");
        timelineStore.dispatch({ type: "clearDispatch", sessionId, clientMessageId });
      }
      if (result.agent_run_id) {
        dispatchGeneration({
          type: "dispatch_accepted",
          sessionId,
          clientMessageId,
          agentRunId: result.agent_run_id,
          statusMessage: "応答をキューに追加しました",
        });
      }
      bumpSession(sessionId);
      return result;
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      bumpSession,
      currentSession?.agent_id,
      dispatchGeneration,
      includeProjectContext,
      normalizedNewSessionAgentId,
      settleOutbox,
    ],
  );

  const [pendingVersion, setPendingVersion] = useState(0);
  const connectionRevisionRef = useRef(0);
  useLayoutEffect(() => { connectionRevisionRef.current += 1; }, [activeSessionId, isConnected]);

  // Only one attempt may own a pending client_message_id. The queue's abort
  // signal fences a slow attachment upload after timeout/navigation/unmount.
  useEffect(() => {
    const pending = pendingMessageRef.current;
    if (!isConnected || !pending || pending.sessionId !== activeSessionId) return;
    if (pending.dispatching) return;
    const connectionRevision = connectionRevisionRef.current;
    pending.dispatching = true;
    pending.setWaiting?.(false);
    void (async () => {
      try {
        const accepted = await sendWithReplay(
          pending.content,
          pending.projectId === null ? undefined : pending.projectId ?? effectiveProjectId,
          pending.files, pending.mentions, pending.generationProfile,
          loadStoredPlanningPolicy(typeof window !== "undefined" ? window.localStorage : null),
          pending.includeProjectContext, undefined, pending.freeModelsOnly ? { provider: "routing-profile", model: "free-models-only" } : undefined,
          pending.sessionId, pending.clientMessageId, pending.commandCapabilities,
          pending.toolsRequired,
          pending.appContext ? { appId: pending.appContext.appId, targetId: pending.appContext.targetId } : null,
          pending.signal,
          pending.jobQuestionReply,
        );
        if (!accepted || pending.signal?.aborted || pendingMessageRef.current !== pending) return;
        pendingMessageRef.current = null;
        markWaitingResponse(pending.sessionId, pending.clientMessageId);
        pending.settle?.("accepted");
      } catch {
        if (pendingMessageRef.current === pending) pending.settle?.("failed");
      } finally {
        pending.dispatching = false;
        if (!pending.signal?.aborted && pendingMessageRef.current === pending) pending.setWaiting?.(true);
        if (connectionRevisionRef.current !== connectionRevision && !pending.signal?.aborted && pendingMessageRef.current === pending) {
          setPendingVersion((version) => version + 1);
        }
      }
    })();
  }, [activeSessionId, effectiveProjectId, isConnected, markWaitingResponse,
    pendingMessageRef, pendingVersion, sendWithReplay]);

  useEffect(() => () => {
    pendingMessageRef.current?.settle?.("failed");
  }, [pendingMessageRef]);

  const { handleCreateGroupChat } = useGroupChatCreate({
    router,
    activateSession,
    addSession,
    upsertSession,
    timelineStore,
  });

  const queuePendingMessage = useCallback(
    (message: Omit<PendingMessage, "settle" | "signal" | "dispatching" | "setWaiting">): Promise<ChatComposerSendResult> =>
      new Promise((resolve) => {
        pendingMessageRef.current?.settle?.("failed");
        const controller = new AbortController();
        const deadline = Date.now() + PENDING_DISPATCH_TIMEOUT_MS + PENDING_UPLOAD_TIMEOUT_MS;
        let settled = false;
        let timedOut = false;
        let timeout: ReturnType<typeof setTimeout>;
        const pending: PendingMessage = {
          ...message,
          signal: controller.signal,
          setWaiting: (waiting) => {
            clearTimeout(timeout);
            timeout = setTimeout(() => { timedOut = true; pending.settle?.("failed"); },
              Math.min(waiting ? PENDING_DISPATCH_TIMEOUT_MS : PENDING_UPLOAD_TIMEOUT_MS,
                Math.max(0, deadline - Date.now())));
          },
          settle: (result) => {
            if (settled) return;
            settled = true;
            clearTimeout(timeout);
            controller.abort();
            if (pendingMessageRef.current === pending) pendingMessageRef.current = null;
            if (result === "failed") {
              settleOutbox(
                pending.sessionId,
                pending.clientMessageId,
                timedOut ? "failed" : "uncertain",
                timedOut ? "送信できませんでした。" : "送信結果を確認中です。",
              );
              if (timedOut) {
                wsRetryRef.current.delete(pending.clientMessageId);
                dispatchGeneration({ type: "failed", sessionId: pending.sessionId, clientMessageId: pending.clientMessageId,
                  statusMessage: "送信できませんでした。", eventId: `dispatch:${pending.sessionId}:${pending.clientMessageId}:failed` });
              } else {
                scheduleAckDeadline(pending.sessionId, pending.clientMessageId);
              }
              resolve("retained");
              return;
            }
            if (result === "accepted") {
              scheduleAckDeadline(pending.sessionId, pending.clientMessageId);
            }
            resolve(result);
          },
        };
        pending.setWaiting?.(true);
        pendingMessageRef.current = pending;
        setPendingVersion((version) => version + 1);
      }),
    [dispatchGeneration, pendingMessageRef, scheduleAckDeadline, settleOutbox],
  );

  // ─── メッセージ送信 ───
  const handleSendMessage = useCallback(
    async (
      content: string,
      files?: File[],
      mentions?: MentionItem[],
      generationProfile?: string,
      commandCapabilities?: ChatCommandCapability[],
      toolsRequired?: boolean,
      appContext?: ChatAppContextSelection | null,
      options?: ChatComposerSendOptions,
    ) => {
      const sendDraftView = draftViewRef.current;
      const sendUserId = draftUserIdRef.current ?? null;
      const sendSessionId = activeSessionIdRef.current;
      const sendAgentId = normalizedNewSessionAgentId;
      const submittedPendingSnapshot: PendingNewChatLlmSettingsSnapshot | null =
        sendSessionId
          ? null
          : (() => {
              hydratePendingNewChatLlmSettings(sendUserId);
              return getPendingNewChatLlmSettingsSnapshot(sendUserId);
            })();
      let freeModelsOnly = options?.freeModelsOnly === true;
      const fingerprint = createSendFingerprint({
        content,
        files,
        mentions,
        generationProfile,
        commandCapabilities,
        toolsRequired,
        freeModelsOnly,
        appContext,
        generationProfileChangedByUser:
          options?.generationProfileChangedByUser === true,
        effectiveProjectId,
        includeProjectContext,
      });
      const currentFlight = sendInFlightRef.current;
      const sameScope =
        currentFlight?.draftView === sendDraftView &&
        currentFlight.userId === sendUserId &&
        currentFlight.sessionId === sendSessionId &&
        currentFlight.agentId === sendAgentId;
      // 連打防止。A flight from another draft/user/session is allowed to
      // finish independently and must not block the newly visible scope.
      if (sameScope) {
        return currentFlight?.fingerprint === fingerprint
          ? ("retained" as ChatComposerSendResult)
          : ("failed" as ChatComposerSendResult);
      }
      if (isSending) {
        return "failed" as ChatComposerSendResult;
      }
      const sendFlightToken = Symbol("chat-send-flight");
      sendInFlightRef.current = {
        token: sendFlightToken,
        draftView: sendDraftView,
        userId: sendUserId,
        sessionId: sendSessionId,
        agentId: sendAgentId,
        fingerprint,
      };
      try {
      const requestedClientMessageId =
        options?.clientMessageId?.trim() || createClientMessageId();
      const requestedOutboxRecord = outboxRecordsRef.current.get(requestedClientMessageId);
      const clientMessageId = requestedClientMessageId;
      // A composer restore after an IndexedDB/File recovery path retains only
      // the stable client id and asks the user to reselect File bytes. Recover
      // the original immutable send options from the outbox before rebuilding
      // its record, so a current composer mode/project cannot change the
      // meaning of a retry.
      const restoredOutboxRecord =
        outboxRecordsRef.current.get(clientMessageId) ?? requestedOutboxRecord;
      // The runtime is frozen at the first submit: a retry replays the stored
      // value and never reads the composer's current selection.
      let generationProfileChangedByUser =
        options?.generationProfileChangedByUser === true;
      // The question this send answers is frozen with the submission: a retry
      // replays the stored reference, never the composer's current mode.
      let jobQuestionReply = options?.jobQuestionReply;
      if (restoredOutboxRecord) {
        jobQuestionReply = restoredOutboxRecord.jobQuestionReply;
        content = restoredOutboxRecord.content;
        files = files?.length ? files : restoredOutboxRecord.files;
        mentions = restoredOutboxRecord.mentions;
        generationProfile = restoredOutboxRecord.generationProfile;
        commandCapabilities = restoredOutboxRecord.commandCapabilities;
        toolsRequired = restoredOutboxRecord.toolsRequired;
        freeModelsOnly = restoredOutboxRecord.freeModelsOnly === true;
        appContext = restoredOutboxRecord.appContext;
        generationProfileChangedByUser =
          restoredOutboxRecord.generationProfileChangedByUser === true;
      }
      const responseModel: ChatResponseModelSelection | undefined = freeModelsOnly
        ? { provider: "routing-profile", model: "free-models-only" }
        : undefined;
      const clientSessionId = restoredOutboxRecord?.sessionId &&
        UUID_MESSAGE_ID.test(restoredOutboxRecord.sessionId)
        ? restoredOutboxRecord.sessionId
        : createClientSessionId(clientMessageId);
      const hasCommandCapabilities = Boolean(commandCapabilities?.length);
      const isHelpSubmission = commandCapabilities?.includes("aoitalk_help") === true;
      // Deep Research returns before creating a regular-send outbox record.
      // Composer retries also carry their persisted mode; an outbox record is
      // authoritative for Chat even if a stale composer option says otherwise.
      const isDeepResearchSubmission =
        !freeModelsOnly &&
        !restoredOutboxRecord &&
        !hasCommandCapabilities &&
        (options?.dispatchMode
          ? options.dispatchMode === "deep_research"
          : deepResearchEnabled);
      if (activeSessionId && !isDeepResearchSubmission) {
        dispatchGeneration({
          type: "dispatch_started",
          sessionId: activeSessionId,
          clientMessageId,
        });
      }
      const messageProjectId = isHelpSubmission
        ? undefined
        : restoredOutboxRecord
          ? restoredOutboxRecord.projectId ?? undefined
          : resolveMessageProjectId({
            content,
            projects: allProjects,
            sessionProjectId: currentSession?.project_id,
            fallbackProjectId: effectiveProjectId,
          });
      const messageIncludeProjectContext = isHelpSubmission
        ? false
        : restoredOutboxRecord
          ? restoredOutboxRecord.includeProjectContext ?? includeProjectContext
          : includeProjectContext;
      const messageAppContext = isHelpSubmission
        ? null
        : restoredOutboxRecord
          ? restoredOutboxRecord.appContext
          : appContext;
      if (isDeepResearchSubmission) {
        if (files?.length) {
          if (activeSessionId) {
            timelineStore.dispatch({
              type: "localMessage",
              message: createLocalMessage(
                activeSessionId,
                "assistant",
                "Deep Researchではファイル添付をまだ送信できません。通常チャットに切り替えて送信してください。",
              ),
            });
          }
          if (activeSessionId) {
            dispatchGeneration({
              type: "failed",
              sessionId: activeSessionId,
              clientMessageId,
              statusMessage: "Deep Researchではファイル添付を送信できません",
              eventId: `dispatch:${activeSessionId}:${clientMessageId}:failed`,
            });
          }
          return "failed" as ChatComposerSendResult;
        }
        return (
          await handleDeepResearchMessage(
            content,
            messageProjectId,
            clientMessageId,
          )
        )
          ? ("accepted" as ChatComposerSendResult)
          : ("failed" as ChatComposerSendResult);
      }

      // セッション未選択時は自動作成（選択中のプロジェクトを紐付け）
      let sessionId = activeSessionId;
      const submittedDraftView = sendDraftView;
      const submittedHref = window.location.href;
      const submittedUserId = sendUserId;
      const submittedAgentId = sendAgentId;
      const ownsSubmittedDraftView = () =>
        submittedDraftView !== null &&
        draftViewRef.current === submittedDraftView &&
        draftUserIdRef.current === submittedUserId &&
        activeSessionIdRef.current === null &&
        (!routeOwned || window.location.href === submittedHref);
      const ownsSubmittedUserScope = () =>
        (draftUserIdRef.current ?? null) === submittedUserId;
      let generationReadyMain = null as {
        provider?: string;
        model?: string;
        effort?: string;
        billing?: "paid";
      } | null;
      const provisionalSessionId = clientSessionId;
      let optimisticSessionId = sessionId ?? provisionalSessionId;
      if (!sessionId) onPendingSessionId?.(clientSessionId, { connect: false });
      const optimisticGenerationProfile = normalizeGenerationProfile(
        generationProfile,
      );

      // Register before any route/defaults/session/attachment await. The
      // record is the recovery source when an acknowledgement is ambiguous or
      // the page is reloaded while the request is in flight.
      saveOutboxForSubmission(
        clientMessageId,
        optimisticSessionId,
        content,
        files,
        mentions,
        commandCapabilities,
        generationProfile,
        isHelpSubmission ? null : messageProjectId,
        messageIncludeProjectContext,
        messageAppContext,
        toolsRequired,
        generationProfileChangedByUser,
        jobQuestionReply,
        freeModelsOnly || undefined,
      );

      // 送信処理が REST / WebSocket / 設定保存のいずれを選ぶ場合でも、
      // 最初の server await より前にこの submission 専用の user bubble を
      // 1 件だけ追加する。新規チャットは createSession にも同じ
      // クライアント生成 session id を渡す。
      timelineStore.dispatch({
        type: "localSend",
        message: createLocalUserMessage(
          optimisticSessionId,
          content,
          clientMessageId,
          files,
          commandCapabilities,
          optimisticGenerationProfile
            ? { generation_profile: optimisticGenerationProfile }
            : {},
        ),
      });

      // Character lookup and route resolution are independent. Keep their
      // errors in the promise result so an abandoned draft cannot produce an
      // unhandled rejection while route resolution is still pending.
      const characterNameResult = !sessionId
        ? chatApi.getCurrentCharacterName().then(
            (value) => ({ value }),
            (error: unknown) => ({ error }),
          )
        : null;

      if (!sessionId && !sendAgentId) {
        try {
          // Resolve from the captured user/draft scope: composer clear may bump
          // the pending revision; creation still uses this snapshot. No pick
          // in the draft is おまかせ: the conversation is created without a
          // route and the agent's route answers.
          generationReadyMain = resolveNewChatSendRoute(
            submittedUserId,
            submittedPendingSnapshot ?? undefined,
          ).route;
        } catch (error) {
          if (!ownsSubmittedDraftView()) {
            settleOutbox(optimisticSessionId, clientMessageId, "failed", describeSettingsSaveError(error, "Provider / Model を確定できませんでした。"));
            return "retained" as ChatComposerSendResult;
          }
          if (ownsSubmittedDraftView()) onPendingSessionDisconnected?.();
          if (error instanceof NewChatSendRouteError) {
            toast.error(error.message);
          } else {
            toast.error(
              "Provider / Model を確定できなかったため送信できませんでした。設定を確認してから再試行してください。",
            );
          }
          // No create or dispatch was attempted, so restore the user's draft
          // instead of retaining a failed bubble with a second retry path.
          const row = timelineStore.getState().rows.find((item) => item.message.session_id === optimisticSessionId && getMessageClientId(item.message) === clientMessageId);
          if (row) timelineStore.dispatch({ type: "delete", keys: [row.key] });
          outboxRecordsRef.current.delete(clientMessageId);
          void deleteChatSendOutboxRecord(submittedUserId, clientMessageId);
          if (ownsSubmittedDraftView()) onPendingSessionId?.(null);
          return "failed" as ChatComposerSendResult;
        }
      }

      if (!sessionId) {
        let attemptedSessionCreate = false;
        try {
          const canPersistInitialMessage =
                !files?.length &&
            !mentions?.length &&
            !hasCommandCapabilities;
          const firstCharacterName = await characterNameResult;
          let createCharacterName: string | null =
            firstCharacterName && "value" in firstCharacterName
              ? firstCharacterName.value
              : null;
          if (!createCharacterName) {
            const firstError = classifyCharacterLookupError(
              firstCharacterName && "error" in firstCharacterName
                ? firstCharacterName.error
                : new Error("キャラクター名を取得できませんでした。"),
            );
            if (isNonRetryableClientError(firstError)) throw firstError;
            createCharacterName = await retryDispatch(
              async () => {
                try {
                  return await chatApi.getCurrentCharacterName();
                } catch (error) {
                  throw classifyCharacterLookupError(error);
                }
              },
              () => false,
              () =>
                settleOutbox(
                  optimisticSessionId,
                  clientMessageId,
                  "uncertain",
                  "新規会話の作成結果を確認中です。",
                ),
              true,
              { sessionId: optimisticSessionId, clientMessageId },
            );
            if (!createCharacterName) {
              throw firstError instanceof Error
                ? firstError
                : new Error("キャラクター名を取得できませんでした。");
            }
          }
          const createInitialMessage = canPersistInitialMessage
            ? { content, client_message_id: clientMessageId }
            : undefined;
          const createAppContext = messageAppContext
            ? { appId: messageAppContext.appId, targetId: messageAppContext.targetId }
            : null;
          // Keep session creation idempotent for every new-chat shape. A
          // request can be accepted by the server while its response is lost
          // before the client learns the durable session id; retries must
          // replay the same canonical session aggregate as well as the same
          // initial message id.
          const createClientSessionIdForRequest = clientSessionId;
          if (createInitialMessage) {
            creatingInitialMessageRef.current.add(clientMessageId);
            timelineStore.dispatch({ type: "trackDispatch", sessionId: optimisticSessionId, clientMessageId });
            timelineStore.dispatch({ type: "dispatchPending", sessionId: optimisticSessionId, clientMessageId });
            const record = outboxRecordsRef.current.get(clientMessageId);
            if (record) {
              const updated = { ...record, awaitingInitialDispatch: true };
              outboxRecordsRef.current.set(clientMessageId, updated);
              void saveChatSendOutboxRecord(updated);
            }
          }
          attemptedSessionCreate = true;
          const data = await retryDispatch(
            () => chatApi.createSession(
              createCharacterName,
              messageProjectId,
              createInitialMessage,
              createAppContext,
              generationReadyMain,
              submittedAgentId ?? undefined,
              createClientSessionIdForRequest,
            ),
            () => false,
            () => settleOutbox(optimisticSessionId, clientMessageId, "uncertain", "会話の作成結果を確認中です。"),
            true,
            { sessionId: optimisticSessionId, clientMessageId },
          );
          if (!data) throw new Error("会話の作成結果を確認できませんでした。");
          if (
            submittedAgentId &&
            data.session.agent_id !== submittedAgentId
          ) {
            throw new Error(
              "サーバーでAgent bindingを確認できなかったため、応答生成を開始しませんでした。",
            );
          }
          if (!ownsSubmittedUserScope()) {
            settleOutbox(
              optimisticSessionId,
              clientMessageId,
              "uncertain",
              "表示中の利用者が変わったため、送信結果を確認してください。",
            );
            return "retained" as ChatComposerSendResult;
          }
          sessionId = data.session.id;
          const outboxRecord = outboxRecordsRef.current.get(clientMessageId);
          if (outboxRecord) {
            const reboundOutboxRecord = {
              ...outboxRecord,
              sessionId,
              updatedAt: Date.now(),
            };
            outboxRecordsRef.current.set(clientMessageId, reboundOutboxRecord);
            void saveChatSendOutboxRecord(reboundOutboxRecord);
          }
          // Registration and server dispatch belong to the submitted message;
          // activation/navigation belong only to the still-visible draft.
          addSession(data.session);
          if (submittedAgentId && data.session.agent_id === submittedAgentId && ownsSubmittedDraftView()) {
            onSessionAgentConsumed?.();
          }
          // The session exists now: connect its WebSocket before dispatch.
          if (ownsSubmittedDraftView()) onPendingSessionId?.(sessionId);
          if (sessionId !== provisionalSessionId) {
            timelineStore.dispatch({ type: "rebindSession", fromSessionId: provisionalSessionId, toSessionId: sessionId });
          }
          optimisticSessionId = sessionId;
          if (data.initial_message) {
            const record = outboxRecordsRef.current.get(clientMessageId);
            if (record) {
              const updated = { ...record, persistedUserMessageId: data.initial_message.id };
              outboxRecordsRef.current.set(clientMessageId, updated);
              void saveChatSendOutboxRecord(updated);
            }
          }
          creatingInitialMessageRef.current.delete(clientMessageId);
          if (!submittedAgentId) {
            await awaitSessionLlmSettingsReady(sessionId);
            if (
              !ownsSubmittedUserScope()
            ) {
              settleOutbox(
                optimisticSessionId,
                clientMessageId,
                "uncertain",
                "送信中に利用者が切り替わったため、送信結果を確認してください。",
              );
              return "retained" as ChatComposerSendResult;
            }
            try {
              // おまかせ (no pick) has nothing to hand over: the conversation stays without a route.
              const applied = generationReadyMain
                ? await applyPendingNewChatLlmSettingsToSession(
                    sessionId,
                    submittedUserId,
                    generationReadyMain,
                    submittedPendingSnapshot ?? undefined,
                  )
                : true;
              if (!applied) {
                throw new PendingLlmHandoffError(
                  "表示中の Provider / Model をセッションへ確定できませんでした。",
                );
              }
            } catch (error) {
              console.error("Failed to apply pending new-chat LLM settings:", error);
              settleOutbox(
                optimisticSessionId,
                clientMessageId,
                "uncertain",
                error instanceof Error ? error.message : LLM_HANDOFF_FAILURE_MESSAGE,
              );
              if (!ownsSubmittedUserScope() || !ownsSubmittedDraftView()) {
                return "retained" as ChatComposerSendResult;
              }
              options?.onSessionPromoted?.(sessionId);
              activateSession(sessionId);
              onPendingSessionId?.(null);
              const href = `/chat?s=${encodeURIComponent(sessionId)}`;
              if (routeOwned && !navigateChatSessionInPlace(href)) {
                router.push(href);
              }
              dispatchGeneration({
                type: "failed",
                sessionId,
                clientMessageId,
                // The server's own reason (e.g. 従量課金が許可されていない) is shown as is.
                statusMessage:
                  sessionSettingsRejectionMessage(error) ?? LLM_HANDOFF_FAILURE_MESSAGE,
                eventId: `dispatch:${sessionId}:${clientMessageId}:handoff-failed`,
              });
              return "retained" as ChatComposerSendResult;
            }
            if (
              !ownsSubmittedUserScope()
            ) {
              settleOutbox(
                optimisticSessionId,
                clientMessageId,
                "uncertain",
                "送信中に利用者が切り替わったため、送信結果を確認してください。",
              );
              return "retained" as ChatComposerSendResult;
            }
          }
          if (data.initial_message) {
            // createSession が初回メッセージを同時保存した場合は、既存の
            // optimistic bubble を server id へ昇格させるだけで再 append
            // しない。REST dispatch の skipUserPersistence とも対応する。
            timelineStore.dispatch({ type: "dispatchPending", sessionId, clientMessageId });
            timelineStore.dispatch({ type: "applyEvent", message: data.initial_message });
          }
          const activateCreatedSession = ownsSubmittedDraftView();
          if (activateCreatedSession) {
            dispatchGeneration({ type: "reset", sessionId });
            dispatchGeneration({
              type: "dispatch_started",
              sessionId,
              clientMessageId,
            });
            options?.onSessionPromoted?.(sessionId);
            activateSession(sessionId);
            onPendingSessionId?.(null);
            const href = `/chat?s=${encodeURIComponent(sessionId)}`;
            if (routeOwned && !navigateChatSessionInPlace(href)) {
              router.push(href);
            }
          }
          // 添付は WebSocket 側でアップロード処理が必要なためキューへ保持する。
          // メンションだけなら REST dispatch でも同じ構造化 payload を送れるので、
          // 新規セッション直後や WS 未接続でも ID の意味を失わない。
          if (files?.length) {
            if (!activateCreatedSession) {
              // The current view may already own a different pending send.
              // A live socket can target the created session explicitly, but
              // never enqueue this stale submission in the new view's slot.
              const accepted = await sendWithReplay(
                content,
                messageProjectId,
                files,
                mentions,
                generationProfile,
                loadStoredPlanningPolicy(window.localStorage),
                messageIncludeProjectContext,
                undefined,
                responseModel,
                sessionId,
                clientMessageId,
                commandCapabilities,
                toolsRequired,
                messageAppContext
                  ? { appId: messageAppContext.appId, targetId: messageAppContext.targetId }
                  : null,
                undefined,
              );
              if (accepted) {
                bumpSession(sessionId);
                scheduleAckDeadline(sessionId, clientMessageId);
                return "accepted" as ChatComposerSendResult;
              }
              settleOutbox(
                optimisticSessionId,
                clientMessageId,
                "uncertain",
                "添付の送信結果を確認できませんでした。",
              );
              toast.error("会話の切替後に添付付きメッセージを送信できませんでした。作成された会話で再度送信してください。");
              return "retained" as ChatComposerSendResult;
            }
            return queuePendingMessage({
              sessionId,
              content,
              clientMessageId,
              projectId: isHelpSubmission ? null : messageProjectId,
              files,
              mentions,
              generationProfile,
              includeProjectContext: messageIncludeProjectContext,
              commandCapabilities,
              toolsRequired,
              freeModelsOnly: freeModelsOnly || undefined,
              appContext: messageAppContext,
              jobQuestionReply,
            });
          } else {
            try {
              await dispatchMessageWithoutWebSocket(
                sessionId,
                content,
                messageProjectId,
                generationProfile,
                responseModel,
                clientMessageId,
                commandCapabilities,
                data.initial_message
                  ? {
                      skipUserPersistence: true,
                      persistedUserMessageId: data.initial_message.id,
                    }
                  : undefined,
                toolsRequired,
                messageAppContext,
                mentions,
                messageIncludeProjectContext,
                jobQuestionReply,
              );
              markWaitingResponse(sessionId, clientMessageId);
            } catch (err) {
              if (err instanceof DispatchCancelledError) { settleOutbox(optimisticSessionId, clientMessageId, "failed", "送信できませんでした。"); return "retained" as ChatComposerSendResult; }
              console.error("新規セッションのREST送信失敗:", err);
              notifyRuntimeRejection(err);
              settleOutbox(optimisticSessionId, clientMessageId, "failed", "送信できませんでした。");
              dispatchGeneration({
                type: "failed",
                sessionId,
                clientMessageId,
                statusMessage: "送信できませんでした。",
                eventId: `dispatch:${sessionId}:${clientMessageId}:failed`,
              });
              return "retained" as ChatComposerSendResult;
            }
          }

          return files?.length
            ? ("pending" as ChatComposerSendResult)
            : ("accepted" as ChatComposerSendResult);
        } catch (err) {
          creatingInitialMessageRef.current.delete(clientMessageId);
          if (err instanceof DispatchCancelledError) { settleOutbox(optimisticSessionId, clientMessageId, "failed", "送信できませんでした。"); return "retained" as ChatComposerSendResult; }
          console.error("セッション自動作成失敗:", err);
          const retryableBeforeCreate =
            !attemptedSessionCreate && isRetryableBeforeCreateError(err);
          if (ownsSubmittedDraftView()) onPendingSessionDisconnected?.();
          settleOutbox(
            optimisticSessionId,
            clientMessageId,
            retryableBeforeCreate ? "uncertain" : "failed",
            retryableBeforeCreate
              ? "新規会話の作成結果を確認中です。"
              : attemptedSessionCreate
                ? "送信できませんでした。"
                : "新規会話を開始できませんでした。入力内容は下書きに保持しています。",
          );
          if (sessionId && files?.length && wsRetryRef.current.has(clientMessageId)) {
            scheduleAckDeadline(sessionId, clientMessageId);
          }
          if (
            !sessionId &&
            ownsSubmittedUserScope() &&
            ownsSubmittedDraftView() &&
            !retryableBeforeCreate
          ) {
            toast.error(
              "新規会話を開始できませんでした。入力内容は下書きに保持しています。",
            );
          }
          if (sessionId) {
            dispatchGeneration({
              type: "failed",
              sessionId,
              clientMessageId,
              statusMessage: "セッション自動作成に失敗しました",
              eventId: `dispatch:${sessionId}:${clientMessageId}:failed`,
            });
          }
          return "retained" as ChatComposerSendResult;
        }
      }
      try {
        await awaitSessionLlmSettingsReady(sessionId);
      } catch (err) {
        console.error("セッション設定の反映待機に失敗しました:", err);
        settleOutbox(
          optimisticSessionId,
          clientMessageId,
          "failed",
          "送信できませんでした。",
        );
        dispatchGeneration({
          type: "failed",
          sessionId,
          clientMessageId,
          statusMessage: "送信できませんでした。",
          eventId: `dispatch:${sessionId}:${clientMessageId}:settings-failed`,
        });
        return "retained" as ChatComposerSendResult;
      }


      // WebSocket未接続の場合は保留して待機
      if (!isConnected) {
        if (files?.length) {
          bumpSession(sessionId);
          return queuePendingMessage({
            sessionId,
            content,
            clientMessageId,
            projectId: isHelpSubmission ? null : messageProjectId,
            files,
            mentions,
            generationProfile,
            includeProjectContext: messageIncludeProjectContext,
            commandCapabilities,
            toolsRequired,
            freeModelsOnly: freeModelsOnly || undefined,
            appContext: messageAppContext,
            jobQuestionReply,
          });
        } else {
          try {
            await dispatchMessageWithoutWebSocket(
              sessionId,
              content,
              messageProjectId,
              generationProfile,
              responseModel,
              clientMessageId,
              commandCapabilities,
              restoredOutboxRecord?.persistedUserMessageId
                ? { skipUserPersistence: true, persistedUserMessageId: restoredOutboxRecord.persistedUserMessageId }
                : undefined,
              toolsRequired,
              messageAppContext,
              mentions,
              messageIncludeProjectContext,
              jobQuestionReply,
            );
            markWaitingResponse(sessionId, clientMessageId);
          } catch (err) {
            if (err instanceof DispatchCancelledError) { settleOutbox(optimisticSessionId, clientMessageId, "failed", "送信できませんでした。"); return "retained" as ChatComposerSendResult; }
            console.error("WebSocket未接続時のREST送信失敗:", err);
            notifyRuntimeRejection(err);
            settleOutbox(
              optimisticSessionId,
              clientMessageId,
              "failed",
              "送信できませんでした。",
            );
            dispatchGeneration({
              type: "failed",
              sessionId,
              clientMessageId,
              statusMessage: "送信できませんでした。",
              eventId: `dispatch:${sessionId}:${clientMessageId}:failed`,
            });
            return "retained" as ChatComposerSendResult;
          }
        }
        return files?.length
          ? ("pending" as ChatComposerSendResult)
          : ("accepted" as ChatComposerSendResult);
      }

      // グループチャットは共有セッション用WebSocketで送信する。
      if (isGroupChat && sessionId) {
        let accepted: boolean;
        try {
          accepted = await sendWithReplay(
            content,
            messageProjectId,
            files,
            mentions,
            generationProfile,
            loadStoredPlanningPolicy(
              typeof window !== "undefined" ? window.localStorage : null,
            ),
            messageIncludeProjectContext,
            undefined,
            responseModel,
            sessionId,
            clientMessageId,
            commandCapabilities,
            toolsRequired,
            messageAppContext
              ? { appId: messageAppContext.appId, targetId: messageAppContext.targetId }
              : null,
            undefined,
            jobQuestionReply,
          );
        } catch (err) {
          console.error("グループチャットのWebSocket送信失敗:", err);
          settleOutbox(
            optimisticSessionId,
            clientMessageId,
            "uncertain",
            files?.length
              ? "添付を送信できませんでした。ファイルを確認して再試行してください。"
              : "送信結果を確認できませんでした。",
            Boolean(files?.length),
          );
          scheduleAckDeadline(sessionId, clientMessageId);
          return "retained" as ChatComposerSendResult;
        }
        if (!accepted) {
          return queuePendingMessage({
            sessionId,
            content,
            clientMessageId,
            projectId: isHelpSubmission ? null : messageProjectId,
            files,
            mentions,
            generationProfile,
            includeProjectContext: messageIncludeProjectContext,
            commandCapabilities,
            toolsRequired,
            freeModelsOnly: freeModelsOnly || undefined,
            appContext: messageAppContext,
            jobQuestionReply,
          });
        } else {
          bumpSession(sessionId);
          scheduleAckDeadline(sessionId, clientMessageId);
          dispatchGeneration({
            type: "dispatch_accepted",
            sessionId,
            clientMessageId,
            statusMessage: "応答をキューに追加しました",
          });
        }
        return "accepted" as ChatComposerSendResult;
      }

      // 通常テキスト送信はRESTで先にDB保存してから生成をキューする。
      // ファイル/メンションはWebSocket側で添付ペイロードを組み立てる。
      if (files?.length || mentions?.length) {
        let accepted: boolean;
        try {
          accepted = await sendWithReplay(
            content,
            messageProjectId,
            files,
            mentions,
            generationProfile,
            loadStoredPlanningPolicy(
              typeof window !== "undefined" ? window.localStorage : null,
            ),
            messageIncludeProjectContext,
            undefined,
            responseModel,
            sessionId,
            clientMessageId,
            commandCapabilities,
            toolsRequired,
            messageAppContext
              ? { appId: messageAppContext.appId, targetId: messageAppContext.targetId }
              : null,
            undefined,
            jobQuestionReply,
          );
        } catch (err) {
          console.error("添付/メンションのWebSocket送信失敗:", err);
          settleOutbox(
            optimisticSessionId,
            clientMessageId,
            "uncertain",
            "添付を送信できませんでした。ファイルを確認して再試行してください。",
            Boolean(files?.length),
          );
          scheduleAckDeadline(sessionId, clientMessageId);
          return "retained" as ChatComposerSendResult;
        }
        if (!accepted) {
          return queuePendingMessage({
            sessionId,
            content,
            clientMessageId,
            projectId: isHelpSubmission ? null : messageProjectId,
            files,
            mentions,
            generationProfile,
            includeProjectContext: messageIncludeProjectContext,
            commandCapabilities,
            toolsRequired,
            freeModelsOnly: freeModelsOnly || undefined,
            appContext: messageAppContext,
            jobQuestionReply,
          });
        } else {
          bumpSession(sessionId);
          scheduleAckDeadline(sessionId, clientMessageId);
          markWaitingResponse(sessionId, clientMessageId);
        }
        return "accepted" as ChatComposerSendResult;
      } else {
        try {
          await dispatchMessageWithoutWebSocket(
            sessionId,
            content,
            messageProjectId,
            generationProfile,
            responseModel,
            clientMessageId,
            commandCapabilities,
            restoredOutboxRecord?.persistedUserMessageId
              ? { skipUserPersistence: true, persistedUserMessageId: restoredOutboxRecord.persistedUserMessageId }
              : undefined,
            toolsRequired,
            messageAppContext,
            mentions,
            messageIncludeProjectContext,
            jobQuestionReply,
          );
          markWaitingResponse(sessionId, clientMessageId);
          return "accepted" as ChatComposerSendResult;
        } catch (err) {
          if (err instanceof DispatchCancelledError) { settleOutbox(optimisticSessionId, clientMessageId, "failed", "送信できませんでした。"); return "retained" as ChatComposerSendResult; }
          console.error("メッセージ送信失敗:", err);
          notifyRuntimeRejection(err);
          settleOutbox(
            optimisticSessionId,
            clientMessageId,
            "failed",
            "送信できませんでした。",
          );
          dispatchGeneration({
            type: "failed",
            sessionId,
            clientMessageId,
            statusMessage: "送信できませんでした。",
            eventId: `dispatch:${sessionId}:${clientMessageId}:failed`,
          });
          return "retained" as ChatComposerSendResult;
        }
      }
      } finally {
        if (sendInFlightRef.current?.token === sendFlightToken) {
          sendInFlightRef.current = null;
        }
      }
    },
    [
      activeSessionId,
      activeSessionIdRef,
      isConnected,
      sendWithReplay,
      router,
      routeOwned,
      effectiveProjectId,
      allProjects,
      includeProjectContext,
      activateSession,
      addSession,
      bumpSession,
      isSending,
      deepResearchEnabled,
      handleDeepResearchMessage,
      isGroupChat,
      dispatchMessageWithoutWebSocket,
      currentSession,
      timelineStore,
      dispatchGeneration,
      markWaitingResponse,
      queuePendingMessage,
      saveOutboxForSubmission,
      scheduleAckDeadline,
      settleOutbox,
      normalizedNewSessionAgentId,
      onSessionAgentConsumed,
      onPendingSessionId,
      onPendingSessionDisconnected,
    ],
  );

  const dispatchBranchMessage = useCallback(
    async (
      sourceMessage: ConversationMessage,
      content: string,
      responseModel?: ChatResponseModelSelection,
      retryPayload?: Parameters<typeof chatApi.dispatchMessage>[1],
    ) => {
      if (
        !activeSessionId ||
        isSending ||
        displayIsWaitingResponse ||
        isStreaming
      ) {
        return;
      }
      const commandCapabilities = commandCapabilitiesFromMessageMetadata(
        sourceMessage.metadata,
      );
      const isHelpBranch = commandCapabilities.includes("aoitalk_help");
      const generationProfile = resolveBranchGenerationProfile(
        sourceMessage,
        currentSession,
      );
      // 添付付きメッセージの再実行では元の添付を引き継ぐ。バイナリは保存されて
      // いないため、バックエンドがプロジェクト内パスから実体を読み直す。
      const attachments = attachmentsFromMessageMetadata(sourceMessage.metadata);
      const branchClientMessageId = retryPayload?.client_message_id ?? `branch:${sourceMessage.id}:${Date.now()}`;
      if (retryPayload) timelineStore.dispatch({ type: "sendRetry", sessionId: activeSessionId, clientMessageId: branchClientMessageId });
      timelineStore.dispatch({ type: "trackDispatch", sessionId: activeSessionId, clientMessageId: branchClientMessageId });
      dispatchGeneration({
        type: "dispatch_started",
        sessionId: activeSessionId,
        clientMessageId: branchClientMessageId,
      });
      const payload: Parameters<typeof chatApi.dispatchMessage>[1] = retryPayload ?? {
          message: content,
          client_message_id: branchClientMessageId,
          project_id: isHelpBranch ? undefined : effectiveProjectId,
          generation_profile: generationProfile,
          include_project_context: isHelpBranch ? false : includeProjectContext,
          edit_message_id: sourceMessage.id,
          response_model: responseModel,
          command_capabilities:
            commandCapabilities.length > 0 ? commandCapabilities : undefined,
          attachments: attachments.length > 0 ? attachments : undefined,
          ...(currentSession?.agent_id
            ? { expected_agent_id: currentSession.agent_id }
            : {}),
        };
      try {
        const result = await retryDispatch(
          () => chatApi.dispatchMessage(activeSessionId, payload),
          () => Boolean(timelineStore.getState().acceptedDispatches[dispatchIdentity(activeSessionId, branchClientMessageId)]),
          () => dispatchGeneration({ type: "status_updated", status: "queued", sessionId: activeSessionId,
            clientMessageId: branchClientMessageId, statusMessage: "送信結果を確認中です。" }),
          true,
          { sessionId: activeSessionId, clientMessageId: branchClientMessageId },
        );
        if (result?.agent_run_id) {
          dispatchGeneration({
            type: "dispatch_accepted",
            sessionId: activeSessionId,
            clientMessageId: branchClientMessageId,
            agentRunId: result.agent_run_id,
            statusMessage: "応答をキューに追加しました",
          });
        }
        if (retryPayload) timelineStore.dispatch({ type: "sendAccepted", sessionId: activeSessionId, clientMessageId: branchClientMessageId });
        markWaitingResponse(activeSessionId, branchClientMessageId);
        bumpSession(activeSessionId);
      } catch (err) {
        if (err instanceof DispatchCancelledError) { timelineStore.dispatch({ type: "sendRejected", sessionId: activeSessionId, clientMessageId: branchClientMessageId }); return; }
        // 失敗を黙って捨てると「再実行を押しても何も起きない」ように見える。
        console.error("分岐メッセージ送信失敗:", err);
        if (!retryPayload) {
          timelineStore.dispatch({ type: "localSend", message: createLocalUserMessage(activeSessionId, content, branchClientMessageId, undefined, undefined, { branch_dispatch_payload: payload }) });
        }
        timelineStore.dispatch({ type: "sendRejected", sessionId: activeSessionId, clientMessageId: branchClientMessageId });
        dispatchGeneration({
          type: "failed",
          sessionId: activeSessionId,
          clientMessageId: branchClientMessageId,
          statusMessage: "送信できませんでした。",
          eventId: `dispatch:${activeSessionId}:${branchClientMessageId}:failed`,
        });
      } finally {
        timelineStore.dispatch({ type: "clearDispatch", sessionId: activeSessionId, clientMessageId: branchClientMessageId });
      }
    },
    [
      activeSessionId,
      bumpSession,
      dispatchGeneration,
      effectiveProjectId,
      includeProjectContext,
      isSending,
      isStreaming,
      displayIsWaitingResponse,
      markWaitingResponse,
      currentSession,
      timelineStore,
    ],
  );

  const handleRetryMessage = useCallback(
    async (message: ConversationMessage) => {
      const clientMessageId = getMessageClientId(message);
      if (!clientMessageId) return;
      const branchPayload = message.metadata?.branch_dispatch_payload;
      if (branchPayload && typeof branchPayload === "object") {
        const payload = branchPayload as Parameters<typeof chatApi.dispatchMessage>[1];
        const source = messages.find((item) => item.id === payload.edit_message_id) ?? { ...message, id: payload.edit_message_id ?? message.id };
        await dispatchBranchMessage(source, message.content, undefined, payload);
        return;
      }
      if (message.metadata?.deep_research === true) {
        timelineStore.dispatch({ type: "sendRetry", sessionId: message.session_id, clientMessageId });
        await handleDeepResearchMessage(
          message.content,
          typeof message.metadata.project_id === "string" ? message.metadata.project_id : undefined,
          clientMessageId,
        );
        return;
      }
      const record =
        outboxRecordsRef.current.get(clientMessageId) ??
        (await getChatSendOutboxRecord(draftUserIdRef.current, clientMessageId));
      if (!record) {
        toast.error("再試行する送信記録が見つかりません。本文を入力し直してください。");
        return;
      }
      outboxRecordsRef.current.set(clientMessageId, record);
      const files = record.files?.filter(
        (file): file is File => typeof File !== "undefined" && file instanceof File,
      );
      const attachmentsMissing =
        record.attachments.length > 0 &&
        (!files || files.length !== record.attachments.length);
      if (attachmentsMissing) {
        requestChatSendRestore({
          userId: record.userId,
          sessionId: record.sessionId,
          clientMessageId: record.clientMessageId,
          content: record.content,
          mentions: record.mentions,
          commandCapabilities: record.commandCapabilities,
          attachments: outboxAttachmentMetadata(record),
        });
        toast.info("元の添付ファイルを再選択してから送信してください");
        return;
      }

      timelineStore.dispatch({ type: "sendRetry", sessionId: record.sessionId, clientMessageId });
      const result = await handleSendMessage(
        record.content,
        files,
        record.mentions,
        record.generationProfile,
        record.commandCapabilities,
        record.toolsRequired,
        record.appContext,
        {
          clientMessageId: record.clientMessageId,
          dispatchMode: "chat",
          freeModelsOnly: record.freeModelsOnly,
        },
      );
      if (result === "failed") {
        // The send path has already retained the row/outbox state. Keep the
        // retry action visible instead of turning an uncertain result into a
        // delivered message.
        settleOutbox(
          record.sessionId,
          record.clientMessageId,
          "failed",
          "送信できませんでした。",
        );
      }
    },
    [dispatchBranchMessage, handleDeepResearchMessage, handleSendMessage, messages, settleOutbox, timelineStore],
  );

  const handleEditMessage = useCallback(
    (messageId: string, newContent: string) => {
      const source = messages.find((message) => message.id === messageId);
      if (!source) return;
      void dispatchBranchMessage(source, newContent);
    },
    [dispatchBranchMessage, messages],
  );

  const handleRerunMessage = useCallback(
    (
      message: ConversationMessage,
      responseModel?: ChatResponseModelSelection,
    ) => {
      if (message.role === "user") {
        void dispatchBranchMessage(message, message.content, responseModel);
        return;
      }

      const index = messages.findIndex((item) => item.id === message.id);
      const source = [...messages]
        .slice(0, index >= 0 ? index : messages.length)
        .reverse()
        .find((item) => item.role === "user");
      if (!source) return;
      void dispatchBranchMessage(source, source.content, responseModel);
    },
    [dispatchBranchMessage, messages],
  );

  /**
   * 既存ブランチの active path をサーバー側で切り替える。
   * ブランチ切替は新しい generation を開始せず、成功後に full refresh で
   * server-authoritative な履歴を取り直す。
   */
  const handleSwitchBranch = useCallback(
    async (message: ConversationMessage, targetBranchIndex: number) => {
      const sessionId = activeSessionId;
      if (!sessionId) return;

      if (isSending || displayIsWaitingResponse || isStreaming) {
        toast.info("応答生成中は分岐を切り替えられません");
        return;
      }

      const branchCount =
        typeof message.branch_count === "number" &&
        Number.isInteger(message.branch_count)
          ? message.branch_count
          : null;
      if (branchCount === null || branchCount <= 1) {
        toast.error("切り替え可能な分岐情報を取得できませんでした");
        return;
      }
      if (
        !Number.isInteger(targetBranchIndex) ||
        targetBranchIndex < 0 ||
        targetBranchIndex >= branchCount
      ) {
        toast.error("無効な分岐が指定されました");
        return;
      }

      const currentBranchIndex =
        typeof message.branch_index === "number" &&
        Number.isInteger(message.branch_index)
          ? message.branch_index
          : 0;
      if (
        currentBranchIndex < 0 ||
        currentBranchIndex >= branchCount
      ) {
        toast.error("現在の分岐情報が不正です");
        return;
      }
      if (currentBranchIndex === targetBranchIndex) return;

      const inFlightKey = `${sessionId}:${message.id}`;
      if (branchSwitchInFlightRef.current === inFlightKey) return;
      if (branchSwitchInFlightRef.current) return;
      branchSwitchInFlightRef.current = inFlightKey;

      try {
        const result = await chatApi.switchBranch(
          sessionId,
          message.id,
          targetBranchIndex,
        );
        if (!result?.success) {
          throw new Error("ブランチ切替APIが失敗を返しました");
        }

        const refreshed = await refreshPersistedMessages(sessionId, {
          forceFull: true,
        });
        if (!refreshed) {
          throw new Error("ブランチ切替後の履歴再取得に失敗しました");
        }
        toast.success("分岐を切り替えました");
      } catch (error) {
        console.error("分岐切替失敗:", error);
        toast.error("分岐を切り替えられませんでした。会話を再読み込みしてください");
      } finally {
        if (branchSwitchInFlightRef.current === inFlightKey) {
          branchSwitchInFlightRef.current = null;
        }
      }
    },
    [
      activeSessionId,
      displayIsWaitingResponse,
      isSending,
      isStreaming,
      refreshPersistedMessages,
    ],
  );

  return {
    maybeGenerateLoadedSessionTitle,
    refreshPersistedMessages,
    loadOlderMessages,
    hasMoreMessages,
    isLoadingOlderMessages,
    messageHistoryGeneration,
    messageHistoryEpoch,
    messageHistoryIndex,
    bumpSessionForAssistant,
    handleCreateGroupChat,
    handleSendMessage,
    handleRetryMessage,
    retryDeepResearchAssistantPersistence,
    handleEditMessage,
    handleRerunMessage,
    handleSwitchBranch,
  };
}
