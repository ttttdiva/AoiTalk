"use client";

import { parseServerTimestamp } from "@/lib/server-timestamp";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import type { useRouter } from "next/navigation";
import { chatApi } from "@/lib/chat-api";
import type {
  ConversationMessage,
  ConversationMessageHistoryIndexEntry,
  ConversationMessagePageOptions,
  ConversationMessagesResponse,
  ConversationGenerationStatus,
  ConversationSession,
} from "@/lib/chat-api";
import type { ChatGenerationEvent } from "@/lib/chat-generation-state";
import type { createTimelineStore } from "@/lib/chat-timeline";
import { createResyncCoordinator } from "@/lib/chat-resync";
import { refreshAgentRunOnTransition } from "@/hooks/use-agent-run";
import {
  clearCachedMessages,
  deriveServerTime,
  getLastServerTime,
  mergePersistedById,
  readCachedMessages,
  setLastServerTime,
  writeCachedMessages,
} from "@/lib/chat-message-cache";
import type { SubmittedSteeringInstruction } from "@/components/chat/chat-composer";
import {
  safeLocalStorageGetItem,
  safeLocalStorageRemoveItem,
  safeLocalStorageSetItem,
} from "@/lib/safe-storage";

const LAST_SESSION_KEY = "aoitalk_last_session_id";
const GENERATION_STATUS_RETRY_DELAY_MS = 250;
const GENERATION_STATUS_MAX_ATTEMPTS = 3;
const SESSION_LOAD_RECOVERY_DELAY_MS = 2_000;

export const CHAT_MESSAGE_PAGE_SIZE = 10;

type MessagePageState = {
  generation: number;
  /** Invalidate older-page responses when a latest-page reset starts. */
  epoch: number;
  nextCursor: string | null;
  hasMore: boolean;
  loading: Promise<boolean> | null;
};

type GetMessagesPage = (
  sessionId: string,
  since?: string,
  signal?: AbortSignal,
  options?: ConversationMessagePageOptions,
) => Promise<ConversationMessagesResponse>;

const TRANSIENT_HISTORY_ERROR_STATUSES = new Set([
  408,
  425,
  429,
  500,
  502,
  503,
  504,
]);


export type RefreshPersistedMessagesOptions = {
  /**
   * 差分取得ではなく、現在のサーバー側 active path 全体を再取得する。
   * ブランチ切替など、直前の server_time より前の履歴も置き換える必要が
   * ある操作で利用する。
   */
  forceFull?: boolean;
  /** Internal initial-load override. `undefined` means use the cache cursor. */
  since?: string | null;
  /** Cached rows to merge when the initial load already rendered the cache. */
  baseMessages?: ConversationMessage[];
  /** Caller intent used to decide whether an in-flight read needs a follow-up. */
  trigger?: "initial" | "poll" | "terminal" | "reconnect" | "websocket" | "force_full";
  /** Stable row id announced by a websocket event, when available. */
  announcedMessageId?: string | null;
  /** Additional announced row IDs coalesced in the same websocket turn. */
  announcedMessageIds?: string[];
  /** Initial owner fetches the body before resume but applies it afterward. */
  deferApply?: boolean;
};

type RefreshIntent = {
  sessionId: string;
  generation: number;
  forceFull: boolean;
  since: string | null;
  baseMessages?: ConversationMessage[];
  trigger?: RefreshPersistedMessagesOptions["trigger"];
  announcedMessageIds: string[];
  unscopedWebSocket: boolean;
  deferApply?: boolean;
};

type QueuedRefresh = RefreshIntent & {
  waiters: Array<(messages: ConversationMessage[] | null) => void>;
};

type InFlightRefresh = RefreshIntent & {
  promise: Promise<ConversationMessage[] | null>;
};

type RefreshState = {
  inFlight: InFlightRefresh | null;
  queued: QueuedRefresh | null;
};

function refreshStateKey(sessionId: string, generation: number): string {
  return `${sessionId}:${generation}`;
}

function getErrorStatus(error: unknown): number | undefined {
  if (!error || typeof error !== "object") return undefined;
  const candidate = error as {
    status?: unknown;
    statusCode?: unknown;
    response?: { status?: unknown } | null;
  };
  for (const value of [
    candidate.status,
    candidate.statusCode,
    candidate.response?.status,
  ]) {
    if (typeof value === "number" && Number.isInteger(value)) return value;
  }
  return undefined;
}

function isTransientHistoryError(error: unknown): boolean {
  const status = getErrorStatus(error);
  if (status !== undefined) return TRANSIENT_HISTORY_ERROR_STATUSES.has(status);
  if (error instanceof TypeError) return true;
  if (error instanceof DOMException) {
    return error.name === "AbortError" || error.name === "TimeoutError";
  }
  // The BFF's older fetch wrappers exposed network failures as plain Error.
  // Treat an unclassified error as recoverable during the bounded initial load;
  // authorization and resource errors are still fenced by their status.
  return true;
}

function isPermanentHistoryError(error: unknown): boolean {
  const status = getErrorStatus(error);
  return status === 401 || status === 403 || status === 404;
}

function sessionLoadErrorMessage(error: unknown): string {
  switch (getErrorStatus(error)) {
    case 401:
      return "認証の有効期限が切れています。再度サインインしてください。";
    case 403:
      return "この会話を表示する権限がありません。";
    case 404:
      return "この会話は見つかりません。";
    default:
      return "会話セッションを表示できませんでした。履歴データは残っている可能性があるため、再読み込みしてください。";
  }
}

function refreshCovers(
  inFlight: InFlightRefresh,
  next: RefreshIntent,
): boolean {
  if (inFlight.sessionId !== next.sessionId || inFlight.generation !== next.generation) {
    return false;
  }
  // A later explicit full refresh or websocket announcement may represent a
  // commit that happened after this request started. Reserve one follow-up,
  // even when both reads happen to use the same full/cursor query. Repeated
  // force_full calls can share the already-authoritative full read.
  if (
    next.trigger === "websocket" &&
    (next.unscopedWebSocket || next.announcedMessageIds.length > 0)
  ) {
    return false;
  }
  if (next.forceFull) return false;
  if (inFlight.forceFull || inFlight.since === null) return true;
  return !next.forceFull && inFlight.since === next.since;
}

function compactTitleText(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function fallbackTitleFromFirstUserMessage(content: string): string {
  const title = compactTitleText(content);
  return title.length > 40 ? `${title.slice(0, 37)}...` : title;
}

function latestPersistedMessages(
  messages: ConversationMessage[],
): ConversationMessage[] {
  const persisted = messages.filter(
    (message) =>
      message.is_active_branch !== false,
  );
  return persisted.slice(Math.max(0, persisted.length - CHAT_MESSAGE_PAGE_SIZE));
}

function historyIndexEntryFromMessage(
  message: ConversationMessage,
  position: number,
): ConversationMessageHistoryIndexEntry {
  const normalized = (message.content || "").replace(/\s+/gu, " ").trim();
  const attachments = Array.isArray(message.metadata?.attachments)
    ? message.metadata.attachments
        .map((attachment) => attachment?.name)
        .filter((name): name is string => typeof name === "string" && name.length > 0)
    : [];
  return {
    id: message.id,
    role: message.role,
    position,
    preview: normalized.slice(0, 120) ||
      (attachments.length > 0 ? `添付: ${attachments.join("、")}` : "（内容のないメッセージ）"),
    created_at: message.created_at ?? null,
  };
}

function shouldRequestSessionTitleGeneration(
  session: ConversationSession,
  messages: ConversationMessage[],
): boolean {
  const title = compactTitleText(session.title || "");
  const firstUserMessage = messages.find(
    (message) =>
      message.role === "user" && compactTitleText(message.content).length > 0,
  );
  if (!firstUserMessage) return false;

  if (!title) return true;
  return title === fallbackTitleFromFirstUserMessage(firstUserMessage.content);
}

type UseChatPersistenceArgs = {
  router: ReturnType<typeof useRouter>;
  activeSessionId: string | null;
  activeSessionIdRef: RefObject<string | null>;
  sessionLoadAttempt: number;
  timelineStore: ReturnType<typeof createTimelineStore>;
  currentSession: ConversationSession | null;
  isConnected: boolean;
  resumeReady: boolean;
  lastEventAt: number | null;
  resyncRevision: number;
  completeResync: (revision: number) => void;
  requestResync: () => void;
  generationRunning: boolean;
  updateSidebarTitle: (sessionId: string, title: string) => void;
  dispatchGeneration: Dispatch<ChatGenerationEvent>;
  upsertSession: (session: ConversationSession) => void;
  /** Bump the sidebar only after an assistant message is durably persisted. */
  bumpSession: (sessionId: string) => void;
  setSteeringInstructions: Dispatch<
    SetStateAction<SubmittedSteeringInstruction[]>
  >;
  setIsLoadingMessages: Dispatch<SetStateAction<boolean>>;
  setSessionLoadError: Dispatch<SetStateAction<string | null>>;
  /**
   * 会話タブの「最後に開いた会話」として覚えるか。会話タブ以外に埋め込んだ
   * 会話（AoiDots のパネル）は false にし、会話タブの復元先を変えない。
   */
  rememberLastSession?: boolean;
};

/**
 * 会話の永続化取得・生成状態復元・セッションロード・タイトル生成を担うフック。
 * セッション世代とrefresh coordinatorで再接続・WebSocket・回復取得を統合する。
 */
export function useChatPersistence({
  router,
  activeSessionId,
  activeSessionIdRef,
  sessionLoadAttempt,
  timelineStore,
  currentSession,
  isConnected,
  resumeReady,
  lastEventAt,
  resyncRevision,
  completeResync,
  requestResync,
  generationRunning,
  updateSidebarTitle,
  dispatchGeneration,
  upsertSession,
  bumpSession,
  setSteeringInstructions,
  setIsLoadingMessages,
  setSessionLoadError,
  rememberLastSession = true,
}: UseChatPersistenceArgs) {
  // 埋め込み先ごとに固定の値。読み込み中の非同期処理からも同じ値を読む。
  const rememberLastSessionRef = useRef(rememberLastSession);
  const statusRequestGenerationRef = useRef(0);
  const pendingRecoveryTimersRef = useRef(
    new Map<number, (active: boolean) => void>(),
  );
  const mountedRef = useRef(true);
  const currentSessionRef = useRef<ConversationSession | null>(currentSession);
  useEffect(() => { currentSessionRef.current = currentSession; }, [currentSession]);
  const clearDisplayedHistory = useCallback(() => {
    const sessionId = activeSessionIdRef.current;
    if (!sessionId) return;
    timelineStore.dispatch({
      type: "delete",
      keys: timelineStore.getState().rows
        .filter((row) => row.message.session_id === sessionId && row.confirmed)
        .map((row) => row.key),
    });
  }, [activeSessionIdRef, timelineStore]);
  const loadKeyRef = useRef<string | null>(null);
  const loadGenerationRef = useRef(0);
  const refreshStatesRef = useRef(new Map<string, RefreshState>());
  const refreshErrorsRef = useRef(new Map<string, unknown>());
  const refreshServerTimesRef = useRef(new Map<string, string | null>());
  const messagePageStatesRef = useRef(new Map<string, MessagePageState>());
  const cacheWriteQueuesRef = useRef(new Map<string, Promise<void>>());
  const [messagePageState, setMessagePageState] = useState<
    MessagePageState | undefined
  >(undefined);
  const [messageHistoryIndexState, setMessageHistoryIndexState] = useState<{
    sessionId: string;
    generation: number;
    epoch: number;
    entries: ConversationMessageHistoryIndexEntry[];
  } | null>(null);
  const initialLoadStateRef = useRef<{
    sessionId: string | null;
    generation: number;
    inFlight: boolean;
  }>({ sessionId: null, generation: 0, inFlight: false });
  const initialBodyRecoveryRef = useRef<{
    sessionId: string;
    generation: number;
    promise: Promise<void>;
  } | null>(null);
  const initialSessionRecoveryRef = useRef<{
    sessionId: string;
    generation: number;
    promise: Promise<void>;
  } | null>(null);
  const refreshGenerationStatusRef = useRef<
    (
      sessionId: string,
      knownMessages: ConversationMessage[],
      titleSession?: ConversationSession | null,
      options?: {
        skipBodyRecovery?: boolean;
        expectedLoadGeneration?: number;
      },
    ) => Promise<ConversationGenerationStatus | null>
  >(async () => null);
  const resumeApplyGateRef = useRef<{
    sessionId: string | null;
    generation: number;
    ready: boolean;
  }>({ sessionId: null, generation: 0, ready: true });
  const deferredRefreshResultsRef = useRef(
    new Map<
      string,
      {
        messages: ConversationMessage[];
        serverTime: string | null;
        cacheMessages: ConversationMessage[];
        forceFull: boolean;
        startedAtRevision: number;
      }
    >(),
  );
  const resyncCoordinator = useRef(createResyncCoordinator());
  const fallbackBlockedRef = useRef(false);
  const fallbackIntervalRef = useRef(15_000);
  const [lastResyncAt, setLastResyncAt] = useState<number | null>(null);
  const lastStatusErrorRef = useRef<unknown>(null);
  const touchMessagePageState = useCallback(() => {
    const sessionId = activeSessionIdRef.current;
    setMessagePageState(
      sessionId ? messagePageStatesRef.current.get(sessionId) : undefined,
    );
  }, [activeSessionIdRef]);

  const writeMessagesToCachePreservingHistory = useCallback(
    async (
      sessionId: string,
      messages: ConversationMessage[],
      serverTime: string | null,
      replace = false,
    ) => {
      const previous =
        cacheWriteQueuesRef.current.get(sessionId) ?? Promise.resolve();
      const next = previous
        .catch(() => undefined)
        .then(async () => {
          try {
            const cached = replace ? undefined : await readCachedMessages(sessionId);
            const cachedMessages = cached?.messages ?? [];
            const mergedMessages = mergePersistedById(cachedMessages, messages);
            await writeCachedMessages(
              sessionId,
              mergedMessages,
              serverTime ?? cached?.serverTime ?? null,
            );
          } catch (error) {
            // Cache persistence is an optimization. A quota/private-mode
            // failure must never make a fetched page look like a failed chat.
            console.warn("メッセージキャッシュの保存に失敗:", error);
          }
        });
      cacheWriteQueuesRef.current.set(sessionId, next);
      await next;
      if (cacheWriteQueuesRef.current.get(sessionId) === next) {
        cacheWriteQueuesRef.current.delete(sessionId);
      }
    },
    [],
  );
  const cancelRecoveryTimers = useCallback(() => {
    const pendingRecoveryTimers = pendingRecoveryTimersRef.current;
    for (const [timerId, cancel] of pendingRecoveryTimers) {
      window.clearTimeout(timerId);
      cancel(false);
    }
    pendingRecoveryTimers.clear();
  }, []);
  useEffect(() => {
    mountedRef.current = true;
    const refreshStates = refreshStatesRef.current;
    return () => {
      mountedRef.current = false;
      cancelRecoveryTimers();
      for (const state of refreshStates.values()) {
        const queued = state.queued;
        state.queued = null;
        if (queued) {
          for (const resolve of queued.waiters) resolve(null);
        }
      }
    };
  }, [cancelRecoveryTimers]);

  const waitForRecoveryDelay = useCallback((delayMs: number) => {
    return new Promise<boolean>((resolve) => {
      const timerId = window.setTimeout(() => {
        pendingRecoveryTimersRef.current.delete(timerId);
        resolve(true);
      }, delayMs);
      const cancel = (active: boolean) => {
        pendingRecoveryTimersRef.current.delete(timerId);
        resolve(active);
      };
      pendingRecoveryTimersRef.current.set(timerId, cancel);
    });
  }, []);
  // The first passive effect can run after a user submits from a freshly
  // mounted /chat route.  Do not clear the optimistic provisional row that
  // was appended before that effect; later null-session transitions still
  // clear the previous session normally.
  // A response can be observed through both the websocket event and the
  // fallback REST poll. Keep one activity bump per durable assistant message
  // so duplicate notifications do not continually rewrite last_activity.
  const assistantActivityKeysRef = useRef<Set<string>>(new Set());
  const bumpSessionForAssistant = useCallback(
    (sessionId: string, messageId: string) => {
      const key = `${sessionId}:${messageId}`;
      const keys = assistantActivityKeysRef.current;
      if (keys.has(key)) return;
      keys.add(key);
      if (keys.size > 512) {
        const oldest = keys.values().next().value;
        if (oldest) keys.delete(oldest);
      }
      bumpSession(sessionId);
    },
    [bumpSession],
  );
  const maybeGenerateLoadedSessionTitle = useCallback(
    async (session: ConversationSession, messages: ConversationMessage[]) => {
      if (!shouldRequestSessionTitleGeneration(session, messages)) {
        return;
      }

      try {
        const titleResult = await chatApi.generateSessionTitle(session.id);
        if (!titleResult.title || activeSessionIdRef.current !== session.id) {
          return;
        }
        updateSidebarTitle(session.id, titleResult.title);
      } catch (err) {
        console.warn("セッションタイトル生成に失敗:", err);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [updateSidebarTitle],
  );

  const clearPermanentHistoryState = useCallback(
    async (sessionId: string, generation: number, error: unknown) => {
      if (!isPermanentHistoryError(error)) return false;
      try {
        await clearCachedMessages(sessionId);
      } catch (cacheError) {
        console.warn("メッセージキャッシュの無効化に失敗:", cacheError);
      }
      if (
        !mountedRef.current ||
        activeSessionIdRef.current !== sessionId ||
        loadGenerationRef.current !== generation
      ) {
        return true;
      }
      clearDisplayedHistory();
      setSessionLoadError(sessionLoadErrorMessage(error));
      return true;
    },
    [activeSessionIdRef, clearDisplayedHistory, setSessionLoadError],
  );

  const isCurrentRefresh = useCallback(
    (intent: RefreshIntent) =>
      mountedRef.current &&
      activeSessionIdRef.current === intent.sessionId &&
      loadGenerationRef.current === intent.generation,
    [activeSessionIdRef],
  );

  const loadPersistedMessages = useCallback(
    async (intent: RefreshIntent): Promise<ConversationMessage[] | null> => {
      const key = refreshStateKey(intent.sessionId, intent.generation);
      try {
        // 通常は前回の server_time を since に渡し、差分のみ取得する。
        // ブランチ切替後は inactive になった旧 active path を確実に除去し、
        // 新しい active path 全体を表示するため、full GET を行う。
        const getMessagesPage = chatApi.getMessages as unknown as GetMessagesPage;
        const startedAtRevision = timelineStore.getState().revision;
        const data = await getMessagesPage(
          intent.sessionId,
          intent.since ?? undefined,
          undefined,
          intent.forceFull
            ? {
                limit: CHAT_MESSAGE_PAGE_SIZE,
                includeHistoryIndex: true,
              }
            : undefined,
        );
        if (!isCurrentRefresh(intent)) return null;


        const pageState = messagePageStatesRef.current.get(intent.sessionId);
        if (intent.forceFull || intent.since === null) {
          setMessageHistoryIndexState(
            data.history_index
              ? {
                  sessionId: intent.sessionId,
                  generation: intent.generation,
                  epoch: pageState?.epoch ?? 0,
                  entries: data.history_index,
                }
              : null,
          );
        } else if (data.messages.length > 0) {
          setMessageHistoryIndexState((current) => {
            if (
              !current ||
              current.sessionId !== intent.sessionId ||
              current.generation !== intent.generation ||
              current.epoch !== (pageState?.epoch ?? 0)
            ) {
              return current;
            }
            const entriesById = new Map(current.entries.map((entry) => [entry.id, entry]));
            for (const message of data.messages) {
              if (message.is_active_branch === false) {
                entriesById.delete(message.id);
                continue;
              }
              const existing = entriesById.get(message.id);
              entriesById.set(
                message.id,
                historyIndexEntryFromMessage(message, existing?.position ?? 0),
              );
            }
            return {
              ...current,
              entries: [...entriesById.values()]
                .sort((left, right) => {
                  const leftTime = parseServerTimestamp(left.created_at) ?? Number.POSITIVE_INFINITY;
                  const rightTime = parseServerTimestamp(right.created_at) ?? Number.POSITIVE_INFINITY;
                  return leftTime - rightTime || left.id.localeCompare(right.id);
                })
                .map((entry, index) => ({ ...entry, position: index + 1 })),
            };
          });
        }
        if (intent.forceFull || intent.since === null) {
          messagePageStatesRef.current.set(intent.sessionId, {
            generation: intent.generation,
            epoch: pageState?.epoch ?? 0,
            nextCursor: data.next_cursor ?? null,
            hasMore: data.has_more === true && Boolean(data.next_cursor),
            loading: pageState?.loading ?? null,
          });
          touchMessagePageState();
        }

        // since 指定時は既存の永続メッセージへ差分をマージ（id で重複排除）。
        // since なし（初回）は取得結果をそのまま採用する。
        const prevPersisted = intent.since
          ? (intent.baseMessages ?? timelineStore.getState().rows.filter((row) => row.confirmed).map((row) => row.message)).filter(
              (message) => message.session_id === intent.sessionId,
            )
          : [];
        const mergedPersisted = intent.since
          ? mergePersistedById(prevPersisted, data.messages)
          : data.messages;

        const nextServerTime =
          data.server_time ?? deriveServerTime(mergedPersisted);
        refreshErrorsRef.current.delete(key);
        refreshServerTimesRef.current.set(key, nextServerTime);
        const resumeGate = resumeApplyGateRef.current;
        const resumePending =
          resumeGate.sessionId === intent.sessionId &&
          resumeGate.generation === intent.generation &&
          !resumeGate.ready;
        if (intent.deferApply || resumePending) {
          deferredRefreshResultsRef.current.set(key, {
            messages: mergedPersisted,
            serverTime: nextServerTime,
            cacheMessages: data.messages,
            forceFull: intent.forceFull,
            startedAtRevision,
          });
        } else {
          if (intent.forceFull) {
            timelineStore.dispatch({
              type: "branchSwitch", sessionId: intent.sessionId,
              messages: data.messages, startedAtRevision,
            });
          } else {
            timelineStore.dispatch({
              type: "applyDelta", sessionId: intent.sessionId,
              messages: data.messages,
            });
          }
          setLastServerTime(intent.sessionId, nextServerTime);
          void writeMessagesToCachePreservingHistory(intent.sessionId, data.messages, data.server_time ?? null, intent.forceFull);
        }
        return mergedPersisted;
      } catch (err) {
        refreshErrorsRef.current.set(key, err);
        if (isCurrentRefresh(intent) && isPermanentHistoryError(err)) {
          await clearPermanentHistoryState(intent.sessionId, intent.generation, err);
        }
        console.warn("保存済みメッセージの再取得に失敗:", err);
        return null;
      }
    },
    [
      clearPermanentHistoryState,
      isCurrentRefresh,
      timelineStore,
      touchMessagePageState,
      writeMessagesToCachePreservingHistory,
    ],
  );

  const startRefresh = useCallback(
    (
      stateKey: string,
      state: RefreshState,
      intent: RefreshIntent,
    ): Promise<ConversationMessage[] | null> => {
      let resolvePromise!: (messages: ConversationMessage[] | null) => void;
      const promise = new Promise<ConversationMessage[] | null>((resolve) => {
        resolvePromise = resolve;
      });
      const request: InFlightRefresh = { ...intent, promise };
      state.inFlight = request;

      void (async () => {
        const messages = await loadPersistedMessages(intent);
        resolvePromise(messages);
        if (state.inFlight !== request) return;
        state.inFlight = null;

        const queued = state.queued;
        state.queued = null;
        const queuedAnnouncementCovered = Boolean(
          queued &&
            !queued.forceFull &&
            queued.trigger === "websocket" &&
            !queued.unscopedWebSocket &&
            queued.announcedMessageIds.length > 0 &&
            queued.announcedMessageIds.every((id) =>
              messages?.some((message) => message.id === id),
            ),
        );
        if (queuedAnnouncementCovered) {
          for (const resolve of queued!.waiters) resolve(messages);
        } else if (
          queued &&
          mountedRef.current &&
          activeSessionIdRef.current === queued.sessionId &&
          loadGenerationRef.current === queued.generation
        ) {
          // eslint-disable-next-line react-hooks/immutability
          const nextPromise = startRefresh(stateKey, state, queued);
          nextPromise.then((nextMessages) => {
            for (const resolve of queued.waiters) resolve(nextMessages);
          });
        } else if (queued) {
          for (const resolve of queued.waiters) resolve(null);
        }
        if (!state.inFlight && !state.queued) {
          refreshStatesRef.current.delete(stateKey);
        }
      })();
      return promise;
    },
    [activeSessionIdRef, loadPersistedMessages],
  );

  const refreshPersistedMessages = useCallback(
    (
      sessionId: string,
      options?: RefreshPersistedMessagesOptions,
    ): Promise<ConversationMessage[] | null> => {
      const generation = loadGenerationRef.current;
      const forceFull = options?.forceFull === true;
      const since = forceFull
        ? null
        : options && Object.prototype.hasOwnProperty.call(options, "since")
          ? options.since ?? null
          : getLastServerTime(sessionId);
      const intent: RefreshIntent = {
        sessionId,
        generation,
        forceFull,
        since,
        baseMessages: options?.baseMessages,
        trigger: options?.trigger,
        announcedMessageIds: [
          ...(options?.announcedMessageIds ?? []),
          ...(options?.announcedMessageId ? [options.announcedMessageId] : []),
        ].filter((id, index, ids) => ids.indexOf(id) === index),
        unscopedWebSocket:
          options?.trigger === "websocket" &&
          !options?.announcedMessageId &&
          !(options?.announcedMessageIds?.length),
        deferApply: options?.deferApply,
      };
      if (forceFull) {
        const previousPageState = messagePageStatesRef.current.get(sessionId);
        messagePageStatesRef.current.set(sessionId, {
          generation,
          epoch: (previousPageState?.epoch ?? 0) + 1,
          nextCursor: null,
          hasMore: false,
          loading: previousPageState?.loading ?? null,
        });
        touchMessagePageState();
      }
      const stateKey = refreshStateKey(sessionId, generation);
      let state = refreshStatesRef.current.get(stateKey);
      if (!state) {
        state = { inFlight: null, queued: null };
        refreshStatesRef.current.set(stateKey, state);
      }

      if (state.inFlight && refreshCovers(state.inFlight, intent)) {
        return state.inFlight.promise;
      }

      if (state.inFlight) {
        if (state.queued) {
          state.queued.forceFull ||= intent.forceFull;
          if (intent.forceFull) state.queued.since = null;
          else if (!state.queued.forceFull) state.queued.since = intent.since;
          if (intent.baseMessages) state.queued.baseMessages = intent.baseMessages;
          if (intent.trigger === "websocket") {
            state.queued.trigger = "websocket";
            state.queued.unscopedWebSocket ||= intent.unscopedWebSocket;
            state.queued.announcedMessageIds = [
              ...new Set([
                ...state.queued.announcedMessageIds,
                ...intent.announcedMessageIds,
              ]),
            ];
          }
          return new Promise((resolve) => state!.queued!.waiters.push(resolve));
        }
        return new Promise((resolve) => {
          state!.queued = {
            ...intent,
            waiters: [resolve],
          };
        });
      }

      return startRefresh(stateKey, state, intent);
    },
    [startRefresh, touchMessagePageState],
  );

  const loadOlderMessages = useCallback(
    async (requestedSessionId?: string | null): Promise<boolean> => {
      const sessionId = requestedSessionId ?? activeSessionIdRef.current;
      if (!sessionId || activeSessionIdRef.current !== sessionId) return false;

      const generation = loadGenerationRef.current;
      const pageState = messagePageStatesRef.current.get(sessionId);
      if (!pageState || pageState.generation !== generation) return false;
      if (pageState.loading) return pageState.loading;

      const cursor = pageState.nextCursor;
      const pageEpoch = pageState.epoch;
      if (!pageState.hasMore || !cursor) return false;

      const request = (async () => {
        try {
          const getMessagesPage =
            chatApi.getMessages as unknown as GetMessagesPage;
          const data = await getMessagesPage(
            sessionId,
            undefined,
            undefined,
            { limit: CHAT_MESSAGE_PAGE_SIZE, before: cursor },
          );
          const currentState = messagePageStatesRef.current.get(sessionId);
          if (
            !mountedRef.current ||
            activeSessionIdRef.current !== sessionId ||
            loadGenerationRef.current !== generation ||
            !currentState ||
            currentState.generation !== generation ||
            currentState.epoch !== pageEpoch ||
            currentState.nextCursor !== cursor
          ) {
            return false;
          }

          messagePageStatesRef.current.set(sessionId, {
            ...currentState,
            nextCursor: data.next_cursor ?? null,
            hasMore: data.has_more === true && Boolean(data.next_cursor),
            loading: null,
          });
          timelineStore.dispatch({
            type: "applyOlderPage",
            sessionId,
            messages: data.messages,
          });
          void writeMessagesToCachePreservingHistory(
            sessionId,
            data.messages,
            null,
          );
          touchMessagePageState();
          return data.messages.length > 0;
        } catch (error) {
          if (
            mountedRef.current &&
            activeSessionIdRef.current === sessionId &&
            loadGenerationRef.current === generation &&
            getErrorStatus(error) === 409
          ) {
            // A branch switch invalidates the cursor. Reset to a fresh latest
            // page, and let the generation fence reject any old page result.
            const refreshed = await refreshPersistedMessages(sessionId, {
              forceFull: true,
              trigger: "force_full",
            });
            return refreshed !== null;
          }
          console.warn("過去メッセージの追加取得に失敗:", error);
          return false;
        } finally {
          const latest = messagePageStatesRef.current.get(sessionId);
          if (latest?.loading) {
            messagePageStatesRef.current.set(sessionId, {
              ...latest,
              loading: null,
            });
            touchMessagePageState();
          }
        }
      })();

      messagePageStatesRef.current.set(sessionId, {
        ...pageState,
        loading: request,
      });
      touchMessagePageState();
      return request;
    },
    [
      activeSessionIdRef,
      timelineStore,
      refreshPersistedMessages,
      touchMessagePageState,
      writeMessagesToCachePreservingHistory,
    ],
  );

  const getRefreshError = useCallback(
    (sessionId: string, generation = loadGenerationRef.current) =>
      refreshErrorsRef.current.get(refreshStateKey(sessionId, generation)),
    [],
  );

  const getRefreshServerTime = useCallback(
    (sessionId: string, generation = loadGenerationRef.current) =>
      refreshServerTimesRef.current.get(refreshStateKey(sessionId, generation)),
    [],
  );

  const refreshInitialMessagesWithRecovery = useCallback(
    async (
      sessionId: string,
      generation: number,
      cachedMessages: Awaited<ReturnType<typeof readCachedMessages>>,
    ) => {
      if (
        !mountedRef.current ||
        loadGenerationRef.current !== generation ||
        activeSessionIdRef.current !== sessionId
      ) {
        return null;
      }
      return refreshPersistedMessages(sessionId, {
        // The first visible page is always the latest bounded page.  The
        // cache remains available as a complete persistence snapshot below.
        forceFull: true,
        baseMessages: cachedMessages?.messages,
        trigger: "initial",
        deferApply: true,
      });
    },
    [
      activeSessionIdRef,
      refreshPersistedMessages,
    ],
  );

  const requestGenerationStatusWithRetry = useCallback(
    async (
      sessionId: string,
      statusGeneration: number,
      maxAttempts = GENERATION_STATUS_MAX_ATTEMPTS,
    ): Promise<ConversationGenerationStatus | null> => {
      const isCurrentStatusRequest = (
        status?: { session_id?: string | null } | null,
      ) =>
        mountedRef.current &&
        statusRequestGenerationRef.current === statusGeneration &&
        activeSessionIdRef.current === sessionId &&
        (status?.session_id == null || status.session_id === sessionId);

      let lastError: unknown = null;
      for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
        if (!isCurrentStatusRequest()) return null;
        if (attempt > 0) {
          const waited = await waitForRecoveryDelay(
            GENERATION_STATUS_RETRY_DELAY_MS,
          );
          if (!waited || !isCurrentStatusRequest()) return null;
        }

        try {
          const status = await chatApi.getGenerationStatus(sessionId);
          if (!isCurrentStatusRequest(status)) return null;
          if (
            typeof status?.running !== "boolean" ||
            typeof status?.status !== "string"
          ) {
            throw new Error("生成状態レスポンスが不正です");
          }
          return status;
        } catch (err) {
          lastError = err;
          if (!isTransientHistoryError(err)) throw err;
        }
      }

      if (lastError) throw lastError;
      return null;
    },
    [activeSessionIdRef, waitForRecoveryDelay],
  );

  const recoverInitialPersistedMessages = useCallback(
    (
      sessionId: string,
      generation: number,
      knownMessages: ConversationMessage[],
      cachedMessages: Awaited<ReturnType<typeof readCachedMessages>>,
    ): Promise<void> => {
      const existing = initialBodyRecoveryRef.current;
      if (
        existing?.sessionId === sessionId &&
        existing.generation === generation
      ) {
        return existing.promise;
      }

      const ownsRecovery = () =>
        mountedRef.current &&
        loadGenerationRef.current === generation &&
        activeSessionIdRef.current === sessionId;
      const promise = (async () => {
        const applyRecoveredMessages = async (
          messages: ConversationMessage[],
        ) => {
          const knownAssistantIds = new Set(
            knownMessages
              .filter((message) => message.role === "assistant")
              .map((message) => message.id),
          );
          const assistant = messages.find(
            (message) =>
              message.role === "assistant" &&
              !knownAssistantIds.has(message.id),
          );
          if (assistant) {
            bumpSessionForAssistant(sessionId, assistant.id);
            dispatchGeneration({
              type: "assistant_persisted",
              sessionId,
              agentRunId:
                typeof assistant.metadata?.agent_run_id === "string"
                  ? assistant.metadata.agent_run_id
                  : null,
              assistantMessageId: assistant.id,
              eventId: `poll:initial-message:${sessionId}:${assistant.id}`,
            });
          }
          setSessionLoadError(null);
          await refreshGenerationStatusRef.current(
            sessionId,
            messages,
            currentSessionRef.current,
            { expectedLoadGeneration: generation },
          );
        };
        const timeoutAt = Date.now() + 300_000;
        while (Date.now() < timeoutAt) {
          const waited = await waitForRecoveryDelay(
            SESSION_LOAD_RECOVERY_DELAY_MS,
          );
          if (!waited || !ownsRecovery()) return;
          const messages = await refreshPersistedMessages(sessionId, {
            forceFull: true,
            trigger: "poll",
            baseMessages: cachedMessages?.messages,
          });
          if (!ownsRecovery()) return;
          if (messages !== null) {
            await applyRecoveredMessages(messages);
            return;
          }
          const error = getRefreshError(sessionId, generation);
          if (error && !isTransientHistoryError(error)) {
            return;
          }
        }

        // Keep one final body fetch after the bounded recovery window.
        const messages = await refreshPersistedMessages(sessionId, {
          forceFull: true,
          trigger: "poll",
          baseMessages: cachedMessages?.messages,
        });
        if (ownsRecovery() && messages !== null) {
          await applyRecoveredMessages(messages);
        } else if (ownsRecovery()) {
          const error = getRefreshError(sessionId, generation);
          if (error && !isTransientHistoryError(error)) {
            return;
          }
        }
      })();
      initialBodyRecoveryRef.current = { sessionId, generation, promise };
      promise.finally(() => {
        if (initialBodyRecoveryRef.current?.promise === promise) {
          initialBodyRecoveryRef.current = null;
        }
      });
      return promise;
    },
    [
      activeSessionIdRef,
      bumpSessionForAssistant,
      dispatchGeneration,
      getRefreshError,
      refreshPersistedMessages,
      setSessionLoadError,
      waitForRecoveryDelay,
    ],
  );

  const recoverInitialSessionAndMessages = useCallback(
    (
      sessionId: string,
      generation: number,
      cachedMessages: Awaited<ReturnType<typeof readCachedMessages>>,
    ): Promise<void> => {
      const existing = initialSessionRecoveryRef.current;
      if (
        existing?.sessionId === sessionId &&
        existing.generation === generation
      ) {
        return existing.promise;
      }
      const ownsRecovery = () =>
        mountedRef.current &&
        loadGenerationRef.current === generation &&
        activeSessionIdRef.current === sessionId;
      const promise = (async () => {
        const timeoutAt = Date.now() + 300_000;
        let lastError: unknown = null;
        let resumedSession: Awaited<ReturnType<typeof chatApi.resumeSession>> | null =
          null;
        while (Date.now() < timeoutAt) {
          const waited = await waitForRecoveryDelay(
            SESSION_LOAD_RECOVERY_DELAY_MS,
          );
          if (!waited || !ownsRecovery()) return;
          try {
            if (!resumedSession) {
              resumedSession = await chatApi.resumeSession(sessionId, false);
            }
            if (!ownsRecovery()) return;
            resumeApplyGateRef.current = {
              sessionId,
              generation,
              ready: true,
            };
            const messages = await refreshPersistedMessages(sessionId, {
              forceFull: true,
              trigger: "poll",
              baseMessages: cachedMessages?.messages,
            });
            if (!ownsRecovery()) return;
            if (messages === null) {
              lastError = getRefreshError(sessionId, generation);
              if (lastError && !isTransientHistoryError(lastError)) {
                return;
              }
              continue;
            }
            upsertSession(resumedSession.session);
            if (rememberLastSessionRef.current) safeLocalStorageSetItem(LAST_SESSION_KEY, sessionId);
            setSessionLoadError(null);
            await refreshGenerationStatusRef.current(
              sessionId,
              messages,
              resumedSession.session,
              { expectedLoadGeneration: generation },
            );
            return;
          } catch (error) {
            lastError = error;
            if (!isTransientHistoryError(error)) {
              if (ownsRecovery()) {
                if (isPermanentHistoryError(error)) {
                  await clearPermanentHistoryState(sessionId, generation, error);
                } else {
                  clearDisplayedHistory();
                  setSessionLoadError(sessionLoadErrorMessage(error));
                }
              }
              return;
            }
          }
        }

        // Keep one final resume/body attempt after the bounded recovery window.
        try {
          if (!resumedSession) {
            resumedSession = await chatApi.resumeSession(sessionId, false);
          }
          if (!ownsRecovery()) return;
          resumeApplyGateRef.current = {
            sessionId,
            generation,
            ready: true,
          };
          const messages = await refreshPersistedMessages(sessionId, {
            forceFull: true,
            trigger: "poll",
            baseMessages: cachedMessages?.messages,
          });
          if (ownsRecovery() && messages !== null) {
            upsertSession(resumedSession.session);
            setSessionLoadError(null);
            await refreshGenerationStatusRef.current(
              sessionId,
              messages,
              resumedSession.session,
              { expectedLoadGeneration: generation },
            );
          } else if (ownsRecovery() && lastError) {
            if (isPermanentHistoryError(lastError)) {
              await clearPermanentHistoryState(sessionId, generation, lastError);
            } else {
              clearDisplayedHistory();
              setSessionLoadError(sessionLoadErrorMessage(lastError));
            }
          }
        } catch (error) {
          if (ownsRecovery()) {
            if (isPermanentHistoryError(error)) {
              await clearPermanentHistoryState(sessionId, generation, error);
            } else {
              clearDisplayedHistory();
              setSessionLoadError(sessionLoadErrorMessage(error));
            }
          }
        }
      })();
      initialSessionRecoveryRef.current = { sessionId, generation, promise };
      promise.finally(() => {
        if (initialSessionRecoveryRef.current?.promise === promise) {
          initialSessionRecoveryRef.current = null;
        }
      });
      return promise;
    },
    [
      activeSessionIdRef,
      clearDisplayedHistory,
      clearPermanentHistoryState,
      getRefreshError,
      refreshPersistedMessages,
      setSessionLoadError,
      upsertSession,
      waitForRecoveryDelay,
    ],
  );

  const refreshGenerationStatus = useCallback(
    async (
      sessionId: string,
      knownMessages: ConversationMessage[],
      titleSession?: ConversationSession | null,
      options?: {
        skipBodyRecovery?: boolean;
        expectedLoadGeneration?: number;
      },
    ) => {
      const expectedLoadGeneration = options?.expectedLoadGeneration;
      if (
        !mountedRef.current ||
        activeSessionIdRef.current !== sessionId ||
        (expectedLoadGeneration !== undefined &&
          loadGenerationRef.current !== expectedLoadGeneration)
      ) {
        return null;
      }
      const loadGeneration = expectedLoadGeneration ?? loadGenerationRef.current;
      const statusGeneration = ++statusRequestGenerationRef.current;
      lastStatusErrorRef.current = null;
      try {
        const status = await requestGenerationStatusWithRetry(
          sessionId,
          statusGeneration,
        );
        // A session switch or unmount can invalidate a retry while it is
        // sleeping. Do not interpret the result after that ownership fence.
        if (
          !status ||
          !mountedRef.current ||
          loadGenerationRef.current !== loadGeneration ||
          activeSessionIdRef.current !== sessionId
        ) {
          return null;
        }
        for (const [runId, snapshot] of Object.entries(status.stream_snapshot ?? {})) {
          timelineStore.dispatch({ type: "applyStreamSnapshot", sessionId, runId, snapshot, running: Boolean(status.running && status.agent_run_id === runId) });
        }
        if (status.running && status.agent_run_id && timelineStore.getState().finishedRuns?.[sessionId]?.includes(status.agent_run_id)) return status;
        if (!status.running && status.agent_run_id && ["completed", "cancelled", "failed"].includes(status.status.toLowerCase())) {
          timelineStore.dispatch({ type: "clearRun", sessionId, runId: status.agent_run_id });
        }
        dispatchGeneration({
          type: "status_restored",
          sessionId,
          status,
          eventId: `poll:status:${sessionId}:${status.updated_at ?? statusGeneration}`,
        });
        // The body read may have completed before the terminal response was
        // committed. One immediate follow-up closes that race without a poll.
        if (!status.running && ["completed", "cancelled", "failed"].includes(status.status.toLowerCase())) {
          const terminalMessages = await refreshPersistedMessages(sessionId, { trigger: "terminal" });
          if (terminalMessages === null) {
            void (async () => {
              const deadline = Date.now() + 300_000;
              while (Date.now() < deadline && mountedRef.current &&
                     activeSessionIdRef.current === sessionId && loadGenerationRef.current === loadGeneration) {
                const error = getRefreshError(sessionId, loadGeneration);
                if (error && !isTransientHistoryError(error)) return;
                if (!await waitForRecoveryDelay(SESSION_LOAD_RECOVERY_DELAY_MS)) return;
                const recovered = await refreshPersistedMessages(sessionId, { trigger: "terminal" });
                if (recovered !== null) {
                  const assistant = [...recovered].reverse().find((message) => message.role === "assistant");
                  if (assistant) {
                    bumpSessionForAssistant(sessionId, assistant.id);
                    dispatchGeneration({ type: "assistant_persisted", sessionId, agentRunId: typeof assistant.metadata?.agent_run_id === "string" ? assistant.metadata.agent_run_id : null, assistantMessageId: assistant.id, eventId: `poll:terminal-message:${sessionId}:${assistant.id}` });
                  }
                  return;
                }
              }
            })();
            return null;
          }
        }
        return status;
      } catch (err) {
        lastStatusErrorRef.current = err;
        console.warn("生成状態の復元に失敗しました", err);
        if (
          mountedRef.current &&
          loadGenerationRef.current === loadGeneration &&
          statusRequestGenerationRef.current === statusGeneration &&
          activeSessionIdRef.current === sessionId
        ) {
          dispatchGeneration({ type: "hydration_failed", sessionId });

        }
        return null;
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      dispatchGeneration,
      refreshPersistedMessages,
      requestGenerationStatusWithRetry,
    ],
  );
  useEffect(() => { refreshGenerationStatusRef.current = refreshGenerationStatus; }, [refreshGenerationStatus]);

  // ─── セッション選択時にメッセージを取得 ───
  useEffect(() => {
    const loadKey = activeSessionId
      ? `${activeSessionId}:${sessionLoadAttempt}`
      : `__none__:${sessionLoadAttempt}`;
    // React StrictMode replays passive effects. The first setup owns the
    // request; replaying the same key must not start another load (or cancel
    // the first request before its promise continuation runs).
    if (loadKeyRef.current === loadKey) return;
    loadKeyRef.current = loadKey;
    const loadGeneration = ++loadGenerationRef.current;
    // A new load generation owns all recovery delays. StrictMode replay uses
    // the same key and returns above, while A→B→A invalidates old timers here.
    cancelRecoveryTimers();
    resumeApplyGateRef.current = {
      sessionId: activeSessionId,
      generation: loadGeneration,
      ready: !activeSessionId,
    };
    if (activeSessionId) {
      deferredRefreshResultsRef.current.delete(
        refreshStateKey(activeSessionId, loadGeneration),
      );
      messagePageStatesRef.current.set(activeSessionId, {
        generation: loadGeneration,
        epoch: 0,
        nextCursor: null,
        hasMore: false,
        loading: null,
      });
      touchMessagePageState();
    }

    // A→B→Aのような再選択でも、最初のA向け遅延responseを失効させる。
    statusRequestGenerationRef.current += 1;
    if (!activeSessionId) {
      messagePageStatesRef.current.clear();
      touchMessagePageState();
      initialLoadStateRef.current = {
        sessionId: null,
        generation: loadGeneration,
        inFlight: false,
      };
      dispatchGeneration({ type: "reset", sessionId: null });
      setIsLoadingMessages(false);
      setSessionLoadError(null);
      setSteeringInstructions([]);
      return;
    }

    const ownsLoad = () =>
      mountedRef.current &&
      loadGenerationRef.current === loadGeneration &&
      activeSessionIdRef.current === activeSessionId;
    initialLoadStateRef.current = {
      sessionId: activeSessionId,
      generation: loadGeneration,
      inFlight: true,
    };
    dispatchGeneration({ type: "reset", sessionId: activeSessionId });
    setIsLoadingMessages(true);
    setSessionLoadError(null);
    setSteeringInstructions([]);

    (async () => {
      // キャッシュ済みメッセージがあれば即描画（低帯域配慮）。
      // resume は履歴本文を含めず、続く messages GET で差分だけを取得する。
      let cachedMessages:
        | Awaited<ReturnType<typeof readCachedMessages>>
        | undefined;
      try {
        cachedMessages = await readCachedMessages(activeSessionId);
        if (
          ownsLoad() &&
          cachedMessages &&
          cachedMessages.messages.length > 0
        ) {
          timelineStore.dispatch({
            type: "applyDelta",
            sessionId: activeSessionId,
            messages: latestPersistedMessages(cachedMessages.messages),
          });
          setLastServerTime(activeSessionId, cachedMessages.serverTime);
          setIsLoadingMessages(false);
        }
      } catch {
        // キャッシュ読み出し失敗は無視して通常ロードへ。
      }

      try {
        if (!ownsLoad()) return;
        // Start the shared body request before resume. This registers the
        // initial owner in the refresh coordinator so a reconnect or a
        // websocket event can join it instead of issuing a second GET.
        const messagesPromise = refreshInitialMessagesWithRecovery(
          activeSessionId,
          loadGeneration,
          cachedMessages,
        );
        const data = await chatApi.resumeSession(activeSessionId, false);
        if (!data || !ownsLoad()) return;

        let messagesForDisplay = await messagesPromise;
        if (!ownsLoad()) return;
        const latestBodyError = getRefreshError(activeSessionId, loadGeneration);
        if (latestBodyError && isPermanentHistoryError(latestBodyError)) {
          throw latestBodyError;
        }
        const deferredResultKey = refreshStateKey(activeSessionId, loadGeneration);
        const deferredResult = deferredRefreshResultsRef.current.get(
          deferredResultKey,
        );
        if (deferredResult) {
          messagesForDisplay = deferredResult.messages;
          deferredRefreshResultsRef.current.delete(deferredResultKey);
        }
        resumeApplyGateRef.current = {
          sessionId: activeSessionId,
          generation: loadGeneration,
          ready: true,
        };
        let bodyRecoveryNeeded = false;
        if (messagesForDisplay === null) {
          const bodyError = getRefreshError(activeSessionId, loadGeneration);
          // Authorization/resource failures must never silently fall back to
          // a cached conversation from an earlier access grant.
          if (bodyError && !isTransientHistoryError(bodyError)) {
            throw bodyError;
          }
          bodyRecoveryNeeded = true;
          messagesForDisplay = cachedMessages
            ? latestPersistedMessages(cachedMessages.messages)
            : [];
          if (cachedMessages) {
            console.warn(
              "メッセージ差分の取得に失敗したためキャッシュを表示します:",
              bodyError,
            );
          } else {
            timelineStore.dispatch({
              type: "applySnapshot",
              sessionId: activeSessionId,
              messages: [],
            });
            setSessionLoadError(
              sessionLoadErrorMessage(
                bodyError ?? new Error("保存済みメッセージの再取得に失敗しました"),
              ),
            );
          }
        }
        if (!ownsLoad()) return;

        upsertSession(data.session);
        if (rememberLastSessionRef.current) safeLocalStorageSetItem(LAST_SESSION_KEY, activeSessionId);
        const serverTime =
          deferredResult?.serverTime ??
          getRefreshServerTime(activeSessionId, loadGeneration);
        const nextServerTime =
          serverTime !== undefined
            ? serverTime
            : cachedMessages?.serverTime ?? deriveServerTime(messagesForDisplay);
        // The initial owner defers application until resume succeeds. This
        // gate prevents a body response from revealing a session whose resume
        // request is still unauthorized or unavailable.
        if (deferredResult) {
          timelineStore.dispatch({
            type: deferredResult.forceFull ? "branchSwitch" : "applySnapshot",
            sessionId: activeSessionId,
            messages: deferredResult.cacheMessages,
            startedAtRevision: deferredResult.startedAtRevision,
          });
        }
        setLastServerTime(activeSessionId, nextServerTime);
        if (deferredResult) {
          void writeMessagesToCachePreservingHistory(activeSessionId, deferredResult.cacheMessages, deferredResult.serverTime, deferredResult.forceFull);
        }
        await refreshGenerationStatus(
          activeSessionId,
          messagesForDisplay,
          data.session,
          {
            ...(bodyRecoveryNeeded ? { skipBodyRecovery: true } : {}),
            expectedLoadGeneration: loadGeneration,
          },
        );
        if (bodyRecoveryNeeded) {
          void recoverInitialPersistedMessages(
            activeSessionId,
            loadGeneration,
            messagesForDisplay,
            cachedMessages,
          );
        }
      } catch (err) {
        console.error("セッション再開失敗:", err);
        if (ownsLoad()) {
          if (rememberLastSessionRef.current && safeLocalStorageGetItem(LAST_SESSION_KEY) === activeSessionId) {
            safeLocalStorageRemoveItem(LAST_SESSION_KEY);
          }
          setSessionLoadError(sessionLoadErrorMessage(err));
          if (isTransientHistoryError(err)) {
            if (!cachedMessages) {
              clearDisplayedHistory();
            }
            void recoverInitialSessionAndMessages(
              activeSessionId,
              loadGeneration,
              cachedMessages,
            );
          } else if (isPermanentHistoryError(err)) {
            await clearPermanentHistoryState(
              activeSessionId,
              loadGeneration,
              err,
            );
          } else {
            clearDisplayedHistory();
          }
        }
      } finally {
        if (ownsLoad()) {
          initialLoadStateRef.current = {
            sessionId: activeSessionId,
            generation: loadGeneration,
            inFlight: false,
          };
          setIsLoadingMessages(false);
        }
      }
    })();

    return () => {
      statusRequestGenerationRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
      activeSessionId,
      getRefreshError,
      getRefreshServerTime,
      refreshInitialMessagesWithRecovery,
      refreshGenerationStatus,
      recoverInitialPersistedMessages,
      recoverInitialSessionAndMessages,
      dispatchGeneration,
      router,
      sessionLoadAttempt,
      upsertSession,
  ]);

  // All recovery paths share one per-session request, including reset and
  // the low-frequency fallback while the live stream is unavailable.
  const resync = useCallback((sessionId: string): Promise<boolean> => {
    const generation = loadGenerationRef.current;
    return resyncCoordinator.current.run(sessionId, async () => {
      try {
        const [messages, status] = await Promise.all([
          refreshPersistedMessages(sessionId, { trigger: "reconnect" }),
          refreshGenerationStatus(sessionId, [], currentSessionRef.current, { expectedLoadGeneration: generation, skipBodyRecovery: true }),
        ]);
        if (!mountedRef.current || activeSessionIdRef.current !== sessionId || loadGenerationRef.current !== generation) return false;
        if (status) {
          const activeKey = timelineStore.getState().activeRuns[sessionId];
          const activeId = activeKey ? (JSON.parse(activeKey) as string[])[1] : null;
          if (!status.running && status.agent_run_id === activeId && messages?.some((message) => message.role === "assistant" && message.metadata?.agent_run_id === activeId)) {
            timelineStore.dispatch({ type: "clearRun", sessionId });
          }
          if (status.agent_run_id) refreshAgentRunOnTransition(status.agent_run_id);
        }
        return status !== null && messages !== null;
      } catch {
        return false;
      }
    });
  }, [activeSessionIdRef, refreshGenerationStatus, refreshPersistedMessages, timelineStore]);

  useEffect(() => {
    fallbackBlockedRef.current = false;
    fallbackIntervalRef.current = 15_000;
  }, [activeSessionId, sessionLoadAttempt]);

  useEffect(() => {
    if (isConnected) { fallbackBlockedRef.current = false; fallbackIntervalRef.current = 15_000; }
  }, [isConnected]);

  useEffect(() => {
    fallbackIntervalRef.current = 15_000;
  }, [lastEventAt]);

  useEffect(() => {
    if (!activeSessionId || !resyncRevision) return;
    const revision = resyncRevision;
    let cancelled = false;
    void resync(activeSessionId).then((ok) => {
      if (cancelled) return;
      const error = getRefreshError(activeSessionId, loadGenerationRef.current) ?? lastStatusErrorRef.current;
      const status = error && typeof error === "object" && "status" in error ? (error as { status?: number }).status : undefined;
      if (!ok && (status === 401 || status === 403 || status === 404)) fallbackBlockedRef.current = true;
      setLastResyncAt(Date.now());
      completeResync(revision);
    });
    return () => { cancelled = true; };
  }, [activeSessionId, completeResync, getRefreshError, resync, resyncRevision]);

  useEffect(() => {
    if (!activeSessionId || !generationRunning || fallbackBlockedRef.current) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = () => {
      if (cancelled) return;
      if (!resyncCoordinator.current.isRunning(activeSessionId) && !fallbackBlockedRef.current) {
        requestResync();
        fallbackIntervalRef.current = isConnected && resumeReady ? Math.min(fallbackIntervalRef.current * 2, 60_000) : Math.min((fallbackIntervalRef.current === 15_000 ? 5_000 : fallbackIntervalRef.current) * 2, 30_000);
      }
      timer = setTimeout(tick, fallbackIntervalRef.current);
    };
    const delay = isConnected && resumeReady
      ? Math.max(0, fallbackIntervalRef.current - (Date.now() - Math.max(lastEventAt ?? 0, lastResyncAt ?? 0, lastEventAt === null && lastResyncAt === null ? Date.now() : 0)))
      : 5_000;
    timer = setTimeout(tick, delay);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [activeSessionId, generationRunning, isConnected, lastEventAt, lastResyncAt, resumeReady, requestResync]);

  // 非表示のタブや切れたネットワークの間に届いた行（Job が差し込む質問・本人の介入・
  // 最終成果など、生成を伴わないもの）を、表示に戻ったとき・オンラインに戻ったときに
  // 取りこぼさない。生成中は run の状態も含めた再同期、それ以外は差分の再取得だけ行う。
  useEffect(() => {
    if (!activeSessionId) return;
    const recover = () => {
      if (document.visibilityState === "hidden") return;
      if (generationRunning) requestResync();
      else void refreshPersistedMessages(activeSessionId, { trigger: "reconnect" });
    };
    window.addEventListener("online", recover);
    document.addEventListener("visibilitychange", recover);
    return () => {
      window.removeEventListener("online", recover);
      document.removeEventListener("visibilitychange", recover);
    };
  }, [activeSessionId, generationRunning, refreshPersistedMessages, requestResync]);

  return {
    maybeGenerateLoadedSessionTitle,
    refreshPersistedMessages,
    loadOlderMessages,
    hasMoreMessages: messagePageState?.hasMore === true,
    isLoadingOlderMessages: Boolean(messagePageState?.loading),
    messageHistoryGeneration: messagePageState?.generation ?? 0,
    messageHistoryEpoch: messagePageState?.epoch ?? 0,
    messageHistoryIndex:
      messageHistoryIndexState?.sessionId === activeSessionId &&
      messageHistoryIndexState.generation === messagePageState?.generation &&
      messageHistoryIndexState.epoch === messagePageState?.epoch
        ? messageHistoryIndexState.entries
        : [],
    bumpSessionForAssistant,
  };
}
