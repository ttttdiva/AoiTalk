"use client";

import {
  Suspense,
  useState,
  useEffect,
  useCallback,
  useMemo,
  useRef,
  useReducer,
  useSyncExternalStore,
} from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { chatApi } from "@/lib/chat-api";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import { getGenerationReadyNewChatMainRoute } from "@/hooks/use-chat-session-route";
import { hasExplicitSessionRoute } from "@/lib/chat-session-route";
import { applyPendingNewChatLlmSettingsToSession } from "@/lib/new-chat-llm-settings-store";
import { PendingLlmHandoffError } from "@/lib/chat-session-route-handoff";
import {
  safeLocalStorageGetItem,
  safeLocalStorageSetItem,
} from "@/lib/safe-storage";
import { useContextRailVisibility } from "@/hooks/use-context-rail-visibility";
import { useChatDisplayMode } from "@/hooks/use-chat-display-mode";
import { usePendingChatAgent } from "@/hooks/use-pending-chat-agent";
import {
  hasPersistedChatComposerDraft,
  NEW_CHAT_COMPOSER_DRAFT_KEY,
} from "@/lib/chat-composer-draft-store";
import type {
  ConversationMessage,
  ConversationSession,
} from "@/lib/chat-api";
import { useWebSocket } from "@/hooks/use-websocket";
import { useAudioPlayer } from "@/contexts/audio-player-context";
import { MessageList } from "@/components/chat/message-list";
import { MemoryVisualization } from "@/components/chat/memory-visualization/memory-visualization";
import { useMemorySelection } from "@/hooks/use-memory-selection";
import {
  ChatComposer,
  type SubmittedSteeringInstruction,
} from "@/components/chat/chat-composer";
import type { ChatAppContextSelection } from "@/components/chat/app-context-picker";
import { ConversationSearchDialog } from "@/components/chat/conversation-search-dialog";
import { ChatMessagesLoadingBoundary } from "@/components/chat/chat-messages-loading-boundary";
import { JobList, WorkSessionPanel } from "@/components/jobs/job-views";
import { hasOriginJobDelivery, jobWorkSessionOf } from "@/lib/job-work-session";
import { jobQuestionReplyPayload, type JobQuestionReplyTarget } from "@/lib/job-question-reply";
import { useClosedJobQuestionKeys } from "@/hooks/use-closed-job-question-keys";
import { useProject } from "@/contexts/project-context";
import {
  useChatSessions,
} from "@/contexts/chat-session-context";
import { useOptionalRuntimeContext } from "@/contexts/runtime-context";
import { GroupChatDialog } from "@/components/chat/group-chat-dialog";
import { GroupInviteDialog } from "@/components/chat/group-invite-dialog";
import { useGroupChatParticipants } from "@/hooks/use-group-chat-participants";
import { groupChatHeaderLabel, isJoinedParticipant } from "@/lib/group-chat-label";
import { ConversationNotificationMuteToggle } from "@/components/chat/conversation-notification-mute-toggle";
import { SteeringPanel } from "@/components/chat/steering-panel";
import { TaskDetailModal } from "@/components/tasks/task-detail-modal";
import { useSidebar } from "@/components/ui/sidebar";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { useChatLlmMode } from "@/hooks/use-chat-llm-mode";
import { useResponseModelOptions } from "@/hooks/use-response-model-options";
import { useChatAttachedFiles } from "@/hooks/use-chat-attached-files";
import { useContextSnapshot } from "@/hooks/use-context-snapshot";
import { useActiveChatSession } from "@/hooks/use-active-chat-session";
import { activeRun, createTimelineStore } from "@/lib/chat-timeline";
import {
  chatGenerationReducer,
  initialChatGenerationState,
  selectGenerationActiveTool,
  selectGenerationActivityMessage,
  selectGenerationAgentRunId,
  selectGenerationEpochKey,
  selectGenerationHistoryStatus,
  selectGenerationIsBusy,
  selectGenerationIsStreaming,
  selectGenerationShowsActivity,
  selectGenerationStartedAt,
  selectGenerationTerminalKey,
} from "@/lib/chat-generation-state";
import { useChatWebSocketEvents } from "@/hooks/use-chat-websocket-events";
import {
  useChatMessaging,
  type PendingMessage,
} from "@/hooks/use-chat-messaging";
import { useChatGenerationControls } from "@/hooks/use-chat-generation-controls";
import { useChatSessionTransientCleanup } from "@/hooks/use-chat-session-transient-cleanup";
import { useConversationSearch } from "@/hooks/use-conversation-search";
import { useRelatedTasksPanel } from "@/hooks/use-related-tasks-panel";
import { ChatSidebar } from "@/components/layout/sidebar/chat-sidebar";
import { ChatContextRail } from "@/components/chat/chat-context-rail";
import { AoiDotsChatModeSwitch } from "@/components/aoidots/aoidots-chat-mode-switch";
import { ChatRelatedPopover } from "@/components/chat/chat-related-popover";
import { useOptionalAoiDots } from "@/components/aoidots/aoidots-context";
import { ChatWaveBackground } from "@/components/chat/chat-wave-background";
import { useChatBackgroundPreference } from "@/lib/chat-background-preference";
import { useTheme } from "@/contexts/theme-context";
import {
  useWorkspaceShellRegistration,
} from "@/components/layout/shell-context";
import {
  AlertCircle,
  CheckSquare,
  FolderOpen,
  MoreHorizontal,
  PanelRightClose,
  PanelRightOpen,
  RefreshCcw,
  Users,
  Sliders,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { appsApi } from "@/lib/apps-api";
import { toast } from "sonner";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  AskUserQuestionDialog,
  ExternalModelPromptDialog,
  PlanApprovalDialog,
  ToolPermissionDialog,
  buildPlanApprovalResponsePayload,
  type AskUserQuestionRequest,
  type ExternalModelPromptRequest,
  type PlanApprovalRequest,
  type ToolPermissionRequest,
} from "@/components/chat/chat-permission-dialogs";

const PROJECT_CONTEXT_KEY = "aoitalk-chat-project-context";
const DEEP_RESEARCH_KEY = "aoitalk-chat-deep-research";
const TEMPORARY_FILE_DRAFT_SESSION_KEY = "__new_chat__";

function ChatPageInner() {
  const { isMobile } = useSidebar();
  const aoidotsWorkspace = useOptionalAoiDots()?.workspaceActive ?? false;
  const { resolvedTheme } = useTheme();
  const chatBackgroundPreference = useChatBackgroundPreference();
  const chatViewportRef = useRef<HTMLDivElement>(null);
  const searchParams = useSearchParams();
  const router = useRouter();
  const currentUserId = useCurrentUserId();
  const {
    visible: contextRailVisible,
    hydrated: contextRailVisibilityHydrated,
    toggle: toggleContextRailVisibility,
  } = useContextRailVisibility(currentUserId);
  const hasPersistedNewChatDraft = hasPersistedChatComposerDraft(
    NEW_CHAT_COMPOSER_DRAFT_KEY,
    currentUserId,
  );
  const { memoryMode, selectMode: selectChatDisplayMode } = useChatDisplayMode({
    userId: currentUserId,
    searchParams,
  });
  const [memoryRailOpen, setMemoryRailOpen] = useState(false);
  // 通常表示へ戻ったら一時的な記憶レール開閉を閉じた状態へ戻す。
  if (!memoryMode && memoryRailOpen) setMemoryRailOpen(false);
  const contextRailToggleOpen = contextRailVisible;
  const handleContextRailToggle = useCallback(() => {
    toggleContextRailVisibility();
  }, [toggleContextRailVisibility]);
  const memoryRailPresentation = useMemo(() => memoryMode && !isMobile
    ? { open: memoryRailOpen, onOpenChange: setMemoryRailOpen } : undefined,
  [memoryMode, memoryRailOpen, isMobile]);
  const memoryView = searchParams.get("memory_view") === "process" ? "process" : "graph";
  const changeChatDisplay = (mode: "normal" | "memory", view?: "graph" | "process") => {
    selectChatDisplayMode(mode);
    const query = new URLSearchParams(searchParams.toString());
    query.set("view", mode);
    if (view) query.set("memory_view", view);
    router.push(`/chat?${query}`);
  };
  const runtime = useOptionalRuntimeContext();
  const refreshCharacters = runtime?.refreshCharacters;
  const searchParamSessionId = searchParams.get("s") || null;
  const agentQueryId = searchParams.get("agent_id")?.trim() || null;
  const appQueryId = searchParams.get("app_id") || null;
  const appQueryTargetId = searchParams.get("app_target_id") || null;
  const appQueryProjectId = searchParams.get("project_id") || null;
  const { selectedProjectId, selectedSpaceId, allProjects, initialLoadComplete } = useProject();
  const {
    addSession,
    markSessionRead,
    upsertSession,
    updateSessionTitle: updateSidebarTitle,
    bumpSession,
    reflectGenerationHistoryStatus,
    sessions,
    requestedSessionId,
    clearRequestedSession,
    consumeGenerationReadySession,
  } = useChatSessions();
  const { activeSessionId, activeSessionIdRef, activateSession } =
    useActiveChatSession({
      searchParamSessionId,
      requestedSessionId,
      onRequestedSessionConsumed: clearRequestedSession,
      // An Agent deeplink is an explicit new-Chat intent.  A canonical `s`
      // route still wins because activeSessionId is initialized from it and
      // the restore hook exits before consulting last-session storage.
      suppressLastSessionRestore: Boolean(appQueryId || agentQueryId),
      hasUnsavedNewChatDraft: hasPersistedNewChatDraft,
      router,
      allProjects,
      sessions,
    });

  // Character metadata is session-scoped on the backend. Refresh it whenever
  // the active conversation changes so the picker follows the restored
  // session. A blank route must also refresh the global character after Back;
  // otherwise a worker session's character remains visible in the new Chat.
  useEffect(() => {
    void refreshCharacters?.(activeSessionId);
  }, [activeSessionId, refreshCharacters]);

  useEffect(() => {
    if (!activeSessionId) return;
    void markSessionRead(activeSessionId);
  }, [activeSessionId, markSessionRead]);
  const [includeProjectContext, setIncludeProjectContext] = useState(() => {
    if (typeof window === "undefined") return false;
    return safeLocalStorageGetItem(PROJECT_CONTEXT_KEY) === "true";
  });
  const [deepResearchEnabled, setDeepResearchEnabled] = useState(() => {
    if (typeof window === "undefined") return false;
    return safeLocalStorageGetItem(DEEP_RESEARCH_KEY) === "true";
  });
  // Keep the server and first client render identical.  The per-tab pending
  // intent is hydrated after mount; an explicit URL Agent always wins.
  const { pendingAgentId, setPendingAgentId } = usePendingChatAgent({
    activeSessionId,
    agentQueryId,
  });
  const {
    llmMode,
    llmModeOptions,
    llmModeLabels,
    llmModeLoading,
    llmModeError,
    setLlmModeState,
    setLlmModeOptions,
    setLlmModeLabels,
    handleLlmModeChange,
  } = useChatLlmMode();

  useEffect(() => {
    safeLocalStorageSetItem(
      PROJECT_CONTEXT_KEY,
      includeProjectContext ? "true" : "false",
    );
  }, [includeProjectContext]);

  useEffect(() => {
    safeLocalStorageSetItem(
      DEEP_RESEARCH_KEY,
      deepResearchEnabled ? "true" : "false",
    );
  }, [deepResearchEnabled]);

  // ─── 状態 ───
  const [pendingSocketSessionId, setPendingSocketSessionId] = useState<string | null>(null);
  const [pendingTimelineSessionId, setPendingTimelineSessionId] = useState<string | null>(null);
  const setPendingSessionId = useCallback((sessionId: string | null, options?: { connect?: boolean }) => {
    setPendingTimelineSessionId(sessionId);
    // A client-generated id is not a server session until createSession
    // returns; connecting with it is rejected (403) and retried.
    setPendingSocketSessionId(options?.connect === false ? null : sessionId);
  }, []);
  useEffect(() => {
    if (!activeSessionId) return;
    let cancelled = false;
    queueMicrotask(() => {
      if (!cancelled) setPendingSessionId(null);
    });
    return () => { cancelled = true; };
  }, [activeSessionId, setPendingSessionId]);
  const [timelineStore] = useState(createTimelineStore);
  useEffect(() => {
    if (activeSessionId) timelineStore.dispatch({ type: "switchSession", sessionId: activeSessionId });
  }, [activeSessionId, timelineStore]);
  const chatTimeline = useSyncExternalStore(timelineStore.subscribe, timelineStore.getState, timelineStore.getState);
  const messages = useMemo(() => chatTimeline.rows
    .filter((row) => row.message.session_id === (activeSessionId ?? pendingTimelineSessionId))
    .map((row) => ({
      ...row.message,
      timelineKey: row.key,
      metadata: row.sendStatus ? {
        ...row.message.metadata,
        delivery_state: row.sendStatus === "sending" ? "pending" : row.sendStatus === "rejected" ? "failed" : row.sendStatus,
      } : row.message.metadata,
    })), [chatTimeline.rows, activeSessionId, pendingTimelineSessionId]);
  const [generationState, dispatchGeneration] = useReducer(
    chatGenerationReducer,
    initialChatGenerationState,
  );
  const generationStateRef = useRef(generationState);
  const processedEventIdsRef = useRef<Set<string>>(new Set());
  const processedLegacyMessageRef = useRef<unknown>(null);
  const [isLoadingMessages, setIsLoadingMessages] = useState(false);
  const [sessionLoadError, setSessionLoadError] = useState<string | null>(null);
  const [sessionLoadAttempt, setSessionLoadAttempt] = useState(0);
  const { responseModelOptions, responseModelOptionsLoading } =
    useResponseModelOptions({
      catalog: runtime?.llmCatalog ?? null,
      // RuntimeProvider owns the /llm/models request. Skip the independent
      // SWR fetch whenever that shared context is mounted; standalone callers
      // keep the historical fetch behaviour.
      shared: runtime != null,
    });
  useEffect(() => {
    generationStateRef.current = generationState;
  }, [generationState]);

  useEffect(() => {
    dispatchGeneration({ type: "session_changed", sessionId: activeSessionId });
  }, [activeSessionId]);

  // Task Open in Chat creates an intentionally empty session.  Treat that
  // known-local session as idle immediately; status hydration may still run,
  // but a missing optional status endpoint must not strand the composer in an
  // unknown/blocked state.
  useEffect(() => {
    if (!activeSessionId || !consumeGenerationReadySession(activeSessionId)) return;
    dispatchGeneration({ type: "session_initialized", sessionId: activeSessionId });
  }, [activeSessionId, consumeGenerationReadySession, sessions]);

  // グループチャット
  const [groupDialogOpen, setGroupDialogOpen] = useState(false);
  const [inviteSessionId, setInviteSessionId] = useState<string | null>(null);
  const [activeSessionSnapshot, setActiveSessionSnapshot] = useState<{
    ownerKey: string | null | undefined;
    session: ConversationSession;
  } | null>(null);
  const activeSessionHydrationRef = useRef({
    sessionId: null as string | null,
    requestId: 0,
  });
  const currentSession = useMemo(
    () => {
      if (!activeSessionId) return null;
      const snapshot = activeSessionSnapshot;
      return (
        (currentUserId
          ? sessions.find(
              (session) =>
                session.id === activeSessionId &&
                session.user_id === currentUserId,
            )
          : null) ??
        (currentUserId &&
        snapshot &&
        snapshot.ownerKey === currentUserId &&
        snapshot.session.id === activeSessionId
          ? snapshot.session
          : null)
      );
    },
    [activeSessionId, activeSessionSnapshot, currentUserId, sessions],
  );
  // A delegated Job's own conversation: interventions go through its Job panel.
  const workSession = useMemo(() => jobWorkSessionOf(currentSession), [currentSession]);
  // 「この質問に回答」の返信モード。会話ごとに持ち、別の会話では無効にする。
  // 返信指定のない発言は、質問の直後でも通常の相談として扱われる。
  const [jobQuestionReplyState, setJobQuestionReplyState] = useState<
    { sessionId: string; target: JobQuestionReplyTarget } | null
  >(null);
  const jobQuestionReply =
    jobQuestionReplyState && jobQuestionReplyState.sessionId === activeSessionId && !workSession
      ? jobQuestionReplyState.target
      : null;
  const handleReplyToJobQuestion = useCallback(
    (target: JobQuestionReplyTarget) => {
      if (!activeSessionId) return;
      setJobQuestionReplyState({ sessionId: activeSessionId, target });
      if (typeof document !== "undefined") {
        const input = document.querySelector<HTMLElement>('[data-chat-composer="true"] textarea');
        input?.focus();
      }
    },
    [activeSessionId],
  );
  // The snapshot follows the session list while the active session is listed,
  // and is dropped as soon as there is no user/session to own it. Both are
  // derived from props, so they are adjusted during render instead of an effect.
  const listedActiveSession =
    currentUserId && activeSessionId
      ? sessions.find(
          (session) =>
            session.id === activeSessionId &&
            session.user_id === currentUserId,
        )
      : undefined;
  if (!currentUserId || !activeSessionId) {
    if (activeSessionSnapshot !== null) setActiveSessionSnapshot(null);
  } else if (
    listedActiveSession &&
    (activeSessionSnapshot?.ownerKey !== currentUserId ||
      activeSessionSnapshot.session !== listedActiveSession)
  ) {
    setActiveSessionSnapshot({
      ownerKey: currentUserId,
      session: listedActiveSession,
    });
  }
  useEffect(() => {
    if (!currentUserId || !activeSessionId) {
      activeSessionHydrationRef.current = {
        sessionId: null,
        requestId: activeSessionHydrationRef.current.requestId + 1,
      };
      return;
    }

    if (listedActiveSession) {
      activeSessionHydrationRef.current.sessionId = activeSessionId;
      return;
    }
    if (
      activeSessionSnapshot?.ownerKey === currentUserId &&
      activeSessionSnapshot.session.id === activeSessionId
    ) return;
    if (activeSessionHydrationRef.current.sessionId === activeSessionId) return;

    const requestId = activeSessionHydrationRef.current.requestId + 1;
    // Do not mark the session as hydrated before the resume settles: in
    // StrictMode (and when the session list refreshes) the effect cleanup
    // cancels the in-flight request, and marking it early would make the
    // sessionId guard above block the retry forever, leaving the snapshot
    // null for members whose session is not listed under their own user_id.
    activeSessionHydrationRef.current = { sessionId: null, requestId };
    const requestedSessionId = activeSessionId;
    const requestedOwnerKey = currentUserId;
    let cancelled = false;
    void chatApi
      .resumeSession(requestedSessionId, false)
      .then(({ session }) => {
        if (
          cancelled ||
          activeSessionIdRef.current !== requestedSessionId ||
          currentUserId !== requestedOwnerKey ||
          activeSessionHydrationRef.current.requestId !== requestId
        ) {
          return;
        }
        activeSessionHydrationRef.current.sessionId = requestedSessionId;
        setActiveSessionSnapshot({ ownerKey: requestedOwnerKey, session });
        upsertSession(session);
      })
      .catch(() => {
        if (
          !cancelled &&
          activeSessionIdRef.current === requestedSessionId &&
          currentUserId === requestedOwnerKey &&
          activeSessionHydrationRef.current.requestId === requestId
        ) {
          activeSessionHydrationRef.current.sessionId = requestedSessionId;
          setActiveSessionSnapshot(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeSessionId, activeSessionIdRef, activeSessionSnapshot, currentUserId, listedActiveSession, upsertSession]);
  const [appContext, setAppContext] = useState<ChatAppContextSelection | null>(
    null,
  );
  const [appContextSessionId, setAppContextSessionId] = useState<string | null>(
    null,
  );
  const [appQueryContextAttempt, setAppQueryContextAttempt] = useState(0);
  // The URL App context is loaded for a blank Chat only. Every distinct request
  // (URL App/Project/Target, retry) has its own key; the load status is derived
  // from the result recorded for the current key, so a result that belongs to a
  // previous request can never be read as the current one.
  const appQueryRequestKey =
    appQueryId && !activeSessionId
      ? [
          appQueryId,
          appQueryProjectId ?? "",
          appQueryTargetId ?? "",
          appQueryContextAttempt,
        ].join("\u0000")
      : null;
  const [appQuerySyncedKey, setAppQuerySyncedKey] = useState(appQueryRequestKey);
  const [appQueryResult, setAppQueryResult] = useState<{
    key: string;
    status: "ready" | "error";
    error: string | null;
  } | null>(null);
  if (appQuerySyncedKey !== appQueryRequestKey) {
    // A new (or no) request starts: forget the previous result and, when a
    // request starts, drop the App selection that belonged to the old one.
    setAppQuerySyncedKey(appQueryRequestKey);
    setAppQueryResult(null);
    if (appQueryRequestKey) {
      setAppContext(null);
      setAppContextSessionId(null);
    }
  }
  const appQueryContextStatus: "idle" | "loading" | "ready" | "error" =
    !appQueryRequestKey
      ? "idle"
      : appQueryResult?.key === appQueryRequestKey
        ? appQueryResult.status
        : "loading";
  const appQueryContextError =
    appQueryContextStatus === "error" ? appQueryResult?.error ?? null : null;
  // A global App chat must not inherit the currently selected Project by
  // accident.  The Project scope is only the one explicitly present in the
  // session or URL; otherwise this is an App-only conversation.
  const appProjectId = currentSession
    ? currentSession.project_id ?? undefined
    : appQueryId
      ? appQueryProjectId ?? undefined
      : selectedProjectId ?? undefined;

  useEffect(() => {
    if (!appQueryRequestKey || !appQueryId) return;
    let cancelled = false;
    void (async () => {
      try {
        const [context, targets] = await Promise.all([
          appsApi.getContext(appQueryId, appQueryProjectId || undefined),
          appsApi.getTargets(appQueryId, appQueryProjectId || undefined),
        ]);
        if (cancelled) return;
        const target =
          targets.targets.find((item) => item.id === appQueryTargetId) ||
          targets.targets.find((item) => item.target_key === context.target_key) ||
          targets.targets[0];
        if (!target) {
          setAppQueryResult({
            key: appQueryRequestKey,
            status: "error",
            error: "App Targetを取得できませんでした",
          });
          return;
        }
        setAppContext({
          appId: context.app.id,
          appName: context.app.name,
          targetId: target.id,
          targetKey: target.target_key,
          targetDisplayName: target.display_name,
        });
        setAppContextSessionId(null);
        setAppQueryResult({ key: appQueryRequestKey, status: "ready", error: null });
      } catch (error) {
        if (!cancelled) {
          const message = error instanceof Error ? error.message : "App contextを読み込めませんでした";
          setAppQueryResult({ key: appQueryRequestKey, status: "error", error: message });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [appQueryRequestKey, appQueryId, appQueryProjectId, appQueryTargetId]);

  useEffect(() => {
    if (!activeSessionId || currentSession?.id !== activeSessionId) {
      return;
    }
    if (!currentSession.app_id) {
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const [context, targets] = await Promise.all([
          appsApi.getContext(currentSession.app_id!, appProjectId),
          appsApi.getTargets(currentSession.app_id!, appProjectId),
        ]);
        if (cancelled) return;
        const target =
          targets.targets.find(
            (item) => item.id === currentSession.app_target_id,
          ) ||
          targets.targets.find(
            (item) => item.target_key === context.target_key,
          ) ||
          targets.targets[0];
        if (!target) {
          setAppContext(null);
          setAppContextSessionId(activeSessionId);
          return;
        }
        setAppContext({
          appId: context.app.id,
          appName: context.app.name,
          targetId: target.id,
          targetKey: target.target_key,
          targetDisplayName: target.display_name,
        });
        setAppContextSessionId(activeSessionId);
      } catch {
        if (!cancelled) {
          setAppContext(null);
          setAppContextSessionId(activeSessionId);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    activeSessionId,
    appProjectId,
    currentSession?.app_id,
    currentSession?.app_target_id,
    currentSession?.id,
  ]);
  // A picker selection must also be available before a new session exists and
  // when attaching an App to an existing session that currently has no scope.
  const effectiveAppContext =
    appContextSessionId === (activeSessionId || null) ? appContext : null;
  const appQueryContextPending = Boolean(
    (appQueryId && !activeSessionId && appQueryContextStatus !== "ready") ||
      (activeSessionId && currentSession?.id !== activeSessionId) ||
      (activeSessionId &&
        currentSession?.id === activeSessionId &&
        currentSession.app_id &&
        appContextSessionId !== activeSessionId),
  );
  const handleAppContextChange = useCallback(
    (next: ChatAppContextSelection | null) => {
      setAppContext(next);
      setAppContextSessionId(activeSessionId || null);
    },
    [activeSessionId],
  );
  const [characterTypeResolution, setCharacterTypeResolution] = useState<{
    characterName: string;
    characterType: string | null;
  } | null>(null);

  useEffect(() => {
    const characterName = currentSession?.character_name?.trim() || "";
    if (!characterName) return;

    let cancelled = false;
    chatApi
      .getCharacterType(characterName)
      .then((characterType) => {
        if (!cancelled) {
          setCharacterTypeResolution({ characterName, characterType });
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCharacterTypeResolution({ characterName, characterType: null });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [currentSession?.character_name]);

  const currentCharacterType =
    characterTypeResolution != null &&
    currentSession?.character_name != null &&
    characterTypeResolution.characterName === currentSession.character_name
      ? characterTypeResolution.characterType
      : null;

  const isGroupChat = currentSession?.is_group_chat ?? false;
  // 会話一覧・再開APIは参加者を返さないため、グループの参加者は別に読む。
  const {
    participants: fetchedGroupParticipants,
    refresh: refreshGroupParticipants,
  } = useGroupChatParticipants(isGroupChat ? currentSession?.id ?? null : null);
  const groupParticipants = fetchedGroupParticipants.length
    ? fetchedGroupParticipants
    : currentSession?.participants ?? [];

  // ステアリングパネル
  const [steeringVisible, setSteeringVisible] = useState(false);
  // RPセッションかどうか。キャラクター種別を取得できない旧セッションは
  // 従来のaoi判定へフォールバックする。
  const isRpSession =
    currentSession != null &&
    (currentCharacterType
      ? currentCharacterType !== "assistant"
      : currentSession.character_name !== "aoi");
  const isSending =
    generationState.lifecycle.phase === "dispatching" &&
    generationState.lifecycle.sessionId === activeSessionId;
  const isWaitingResponse = selectGenerationIsBusy(
    generationState,
    activeSessionId,
  );
  const effectiveProjectId = appProjectId;
  const displayedProjectId = currentSession
    ? currentSession.project_id ?? null
    : appQueryId
      ? appQueryProjectId ?? null
      : selectedProjectId ?? null;
  const displayedProject = displayedProjectId
    ? allProjects.find((project) => project.id === displayedProjectId)
    : undefined;
  const displayedProjectName = displayedProject?.name;
  const sessionAgentImplicit = Boolean(
    currentSession?.agent_id &&
    currentSession.context?.implicit_default_chat_agent_id === currentSession.agent_id,
  );
  const composerAgentId = activeSessionId
    ? sessionAgentImplicit ? null : currentSession?.agent_id ?? null
    : pendingAgentId;
  const pendingNewSessionAgentId = activeSessionId ? null : pendingAgentId;
  const projectAssociationLabel = currentSession
    ? currentSession.project_id
      ? (displayedProjectName ?? "不明なプロジェクト")
      : "プロジェクトなし"
    : displayedProjectName;
  const temporaryFileSessionKey =
    activeSessionId ?? TEMPORARY_FILE_DRAFT_SESSION_KEY;
  // WebSocket接続後に送信する保留メッセージ
  const pendingMessageRef = useRef<PendingMessage | null>(null);

  // Live Voice は通常の送信より先に開始できるため、まず Chat の永続
  // ConversationSession を一つだけ作成してから音声セッションへ渡す。
  // StrictMode や start の連打で POST が重複しないよう、作成中の Promise
  // を共有する。
  const liveVoiceSessionEnsureRef = useRef<Promise<string> | null>(null);
  const ensureLiveVoiceConversationSession = useCallback(async () => {
    const existingSessionId = activeSessionIdRef.current;
    if (existingSessionId) return existingSessionId;

    const inFlightRequest = liveVoiceSessionEnsureRef.current;
    if (inFlightRequest) return inFlightRequest;

    const request = (async () => {
      // A model picked for the new chat; none is おまかせ (created without a route).
      const pickedMain = getGenerationReadyNewChatMainRoute();
      const generationReadyMain = hasExplicitSessionRoute(pickedMain) ? pickedMain : null;
      const characterName = await chatApi.getCurrentCharacterName();
      const appContext = effectiveAppContext
        ? {
            appId: effectiveAppContext.appId,
            targetId: effectiveAppContext.targetId,
          }
        : null;
      const created = pendingNewSessionAgentId
        ? await chatApi.createSession(
            characterName,
            effectiveProjectId,
            undefined,
            appContext,
            generationReadyMain,
            pendingNewSessionAgentId,
          )
        : await chatApi.createSession(
            characterName,
            effectiveProjectId,
            undefined,
            appContext,
            generationReadyMain,
          );
      if (
        pendingNewSessionAgentId &&
        created.session.agent_id !== pendingNewSessionAgentId
      ) {
        throw new Error(
          "サーバーでAgent bindingを確認できなかったため、音声セッションを開始しませんでした。",
        );
      }
      const sessionId = created.session.id;
      addSession(created.session);
      if (
        pendingNewSessionAgentId &&
        created.session.agent_id === pendingNewSessionAgentId
      ) {
        setPendingAgentId(null);
      }
      const applied = generationReadyMain
        ? await applyPendingNewChatLlmSettingsToSession(
            sessionId,
            currentUserId,
            generationReadyMain,
          )
        : true;
      if (!applied) {
        throw new PendingLlmHandoffError(
          "表示中の Provider / Model をセッションへ確定できませんでした。",
        );
      }
      if (!activeSessionIdRef.current) {
        activateSession(sessionId);
        router.push(`/chat?s=${encodeURIComponent(sessionId)}`);
      }
      return sessionId;
    })();

    liveVoiceSessionEnsureRef.current = request;
    try {
      return await request;
    } finally {
      if (liveVoiceSessionEnsureRef.current === request) {
        liveVoiceSessionEnsureRef.current = null;
      }
    }
  }, [
    activateSession,
    addSession,
    currentUserId,
    effectiveAppContext,
    effectiveProjectId,
    router,
    activeSessionIdRef,
    pendingNewSessionAgentId,
    setPendingAgentId,
  ]);

  // WebSocket
  const activeAgentRunIdForSocket = selectGenerationAgentRunId(
    generationState,
    activeSessionId,
  );
  const {
    isConnected,
    resumeReady,
    lastEventAt,
    resyncRevision,
    completeResync,
    requestResync,
    lastMessage,
    pendingMessages,
    acknowledgeMessages,
    connectionGeneration,
    sendMessage,
    sendPermissionResponse,
    sendExternalModelPromptResponse,
    sendHumanInteractionResponse,
    stopGeneration,
    sendSteering,
  } = useWebSocket(
    activeSessionId ?? pendingSocketSessionId,
    activeAgentRunIdForSocket,
    currentSession?.agent_id ?? null,
    undefined,
    true,
  );
  const isStreaming = selectGenerationIsStreaming(generationState, activeSessionId);
  const activeTool = selectGenerationActiveTool(generationState, activeSessionId);
  const activityMessage = selectGenerationActivityMessage(
    generationState,
    activeSessionId,
  );
  const generationStartedAt = selectGenerationStartedAt(
    generationState,
    activeSessionId,
  );
  const activeGenerationKey = selectGenerationEpochKey(
    generationState,
    activeSessionId,
  );
  const showGenerationActivity = selectGenerationShowsActivity(
    generationState,
    activeSessionId,
  );
  const activeAgentRunId = activeAgentRunIdForSocket;
  const displayIsWaitingResponse = isWaitingResponse;
  const displayActiveTool = activeTool;
  const displayAgentRunId = activeAgentRunId;
  const latestAssistantAgentRunId = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index];
      if (message.role !== "assistant") continue;
      const agentRunId = message.metadata?.agent_run_id;
      if (typeof agentRunId === "string" && agentRunId.trim()) {
        return agentRunId;
      }
    }
    return null;
  }, [messages]);
  const latestVoiceAssistantMessage = (() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index];
      if (message.role !== "assistant" || !message.content.trim()) continue;
      return { id: message.id, text: message.content };
    }
    return null;
  })();
  const relatedAgentRunId = displayAgentRunId ?? latestAssistantAgentRunId;
  const chatBusy = selectGenerationIsBusy(generationState, activeSessionId);
  // F-C is正: AI busy は入力の真のblockではない。composer が
  // busySubmitBehavior（共有=即時送信／個人=queue）で処理するため、
  // disabled から chatBusy を外す。hydrating/unknown も現セッションの
  // AI状態だけを示す一時的phaseで、human投稿の停止条件にしない。
  // 人間投稿はoutboxへ即時耐久化して送信する。真のblockはsession不一致
  // （別会話のAI状態）だけで、認証/参加権限/保存失敗は別経路
  // （appQueryContextPending等）で扱う。
  const generationInputBlocked = Boolean(
    activeSessionId &&
      generationState.lifecycle.sessionId !== activeSessionId,
  );

  // サイドバーの進行中アイコン（サーバー投影の history_status）を、本文の
  // 「生成中」と同じ authoritative lifecycle から即時反映する。会話履歴の定期
  // 取得は15秒間隔なので、それを待つと開始・終了の反応が遅れる。
  // 値が変わったときだけ反映し、終端後にサーバーが返す新しい投影は上書きしない。
  // lifecycle が何も示さない会話（null）へ切り替わったときも伝え、前の会話の
  // 「生成中」扱いを解除する。
  const generationHistoryStatus = selectGenerationHistoryStatus(
    generationState,
    activeSessionId,
  );
  useEffect(() => {
    if (!activeSessionId) return;
    reflectGenerationHistoryStatus(activeSessionId, generationHistoryStatus);
  }, [activeSessionId, generationHistoryStatus, reflectGenerationHistoryStatus]);

  const {
    attachedFiles,
    setAttachedFiles,
    promoteAttachedFiles,
    handleChatFileDragOver,
    handleChatFileDrop,
  } = useChatAttachedFiles({ temporaryFileSessionKey, chatBusy });

  // 作業セッション・Job パネルなど別の画面で回答済みの質問は、返信先にしない。
  const originJobSessionId = !workSession && currentSession?.id === activeSessionId &&
    hasOriginJobDelivery(messages, activeSessionId) ? activeSessionId : null;
  const closedJobQuestionKeys = useClosedJobQuestionKeys(originJobSessionId, lastMessage);
  // タスク作成・更新やAgent Run完了はチャット右レールへ即時反映する。
  useEffect(() => {
    const type = lastMessage?.type ?? "";
    if (
      type === "task_created" ||
      type === "task_updated" ||
      type === "tool_end" ||
      type === "stream_end" ||
      type === "run.succeeded" ||
      type === "run.failed" ||
      type === "run.cancelled"
    ) {
      window.dispatchEvent(new Event("aoitalk-task-updated"));
    }
  }, [lastMessage]);
  const [toolPermissionRequest, setToolPermissionRequest] =
    useState<ToolPermissionRequest | null>(null);
  const [externalModelPromptRequest, setExternalModelPromptRequest] =
    useState<ExternalModelPromptRequest | null>(null);
  const [externalModelPromptDraft, setExternalModelPromptDraft] = useState("");
  const [askUserQuestionRequest, setAskUserQuestionRequest] =
    useState<AskUserQuestionRequest | null>(null);
  const [askUserQuestionDraft, setAskUserQuestionDraft] = useState("");
  const [askUserQuestionChoices, setAskUserQuestionChoices] = useState<string[]>(
    [],
  );
  const [planApprovalRequest, setPlanApprovalRequest] =
    useState<PlanApprovalRequest | null>(null);
  const [planApprovalFeedbackDraft, setPlanApprovalFeedbackDraft] = useState("");

  // ストリーミング内容を反映するための状態
  const streamingRun = activeRun(chatTimeline, activeSessionId);
  const streamingContent = streamingRun?.content ?? "";
  const liveToolResults = streamingRun?.toolResults ?? [];
  const [, setSteeringInstructions] = useState<
    SubmittedSteeringInstruction[]
  >([]);
  const responsePollGenerationRef = useRef(0);
  useChatSessionTransientCleanup({
    activeSessionId,
    responsePollGenerationRef,
    processedEventIdsRef,
    processedLegacyMessageRef,
    pendingMessageRef,
    setSteeringInstructions,
    setToolPermissionRequest,
    setExternalModelPromptRequest,
    setExternalModelPromptDraft,
  });

  const { contextSnapshot, contextSnapshotStatus, contextBinding } = useContextSnapshot({
    activeSessionId,
    activeSessionIdRef,
    includeProjectContext,
    llmMode,
    messagesLength: messages.length,
    liveToolResultsLength: liveToolResults.length,
    chatBusy,
  });

  const markWaitingResponse = useCallback((
    sessionId: string | null,
    clientMessageId?: string | null,
  ) => {
    if (!sessionId) return;
    dispatchGeneration({
      type: "dispatch_accepted",
      sessionId,
      clientMessageId,
      statusMessage: "応答をキューに追加しました",
    });
  }, []);

  const generationTerminalKey = selectGenerationTerminalKey(
    generationState,
    activeSessionId,
  );

  // BGM再生
  const { play, stop: stopAudio, setVolume } = useAudioPlayer();

  const {
    conversationSearchOpen,
    setConversationSearchOpen,
    handleSelectSearchResult,
    provideScrollToMessage,
  } = useConversationSearch({
    router,
    searchParams,
    activateSession,
    activeSessionId,
    isLoadingMessages,
    messages,
  });

  const {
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
  } = useChatMessaging({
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
    timelineStore,
    currentSession,
    isSending,
    isConnected,
    resumeReady,
    lastEventAt,
    resyncRevision,
    completeResync,
    requestResync,
    onPendingSessionId: setPendingSessionId,
    onPendingSessionDisconnected: () => setPendingSocketSessionId(null),
    isStreaming,
    displayIsWaitingResponse,
    pendingMessageRef,
    addSession,
    upsertSession,
    bumpSession,
    updateSidebarTitle,
    sendMessage,
    stopGeneration,
    dispatchGeneration,
    markWaitingResponse,
    setSteeringInstructions,
    setIsLoadingMessages,
    setSessionLoadError,
    newSessionAgentId: pendingNewSessionAgentId,
    onSessionAgentConsumed: () => setPendingAgentId(null),
  });


  const handleSendMessageFromComposer = useCallback(
    (...args: Parameters<typeof handleSendMessage>) => {
      if (appQueryContextPending) {
        if (appQueryContextStatus === "error") {
          toast.error(appQueryContextError || "App contextを読み込めませんでした");
        } else {
          toast.message("App contextを読み込み中です。完了してから送信してください");
        }
        return false;
      }
      const reply = jobQuestionReplyPayload(jobQuestionReply);
      if (reply) {
        // The reference is frozen into this send (and its outbox record), so
        // leaving reply mode now cannot change what a retry answers.
        const replyArgs = [...args] as Parameters<typeof handleSendMessage>;
        replyArgs[7] = { ...(replyArgs[7] ?? {}), jobQuestionReply: reply };
        setJobQuestionReplyState(null);
        return handleSendMessage(...replyArgs);
      }
      return handleSendMessage(...args);
    },
    [appQueryContextError, appQueryContextPending, appQueryContextStatus, handleSendMessage, jobQuestionReply],
  );

  const {
    handleToolPermissionDecision,
    handleExternalModelPromptDecision,
    handleExternalModelPromptKeyDown,
    handleStopGeneration,
    handleSteerGeneration,
  } = useChatGenerationControls({
    activeSessionId,
    activeSessionIdRef,
    toolPermissionRequest,
    externalModelPromptRequest,
    externalModelPromptDraft,
    responsePollGenerationRef,
    sendPermissionResponse,
    sendExternalModelPromptResponse,
    stopGeneration,
    sendSteering,
    generationAgentRunId: displayAgentRunId,
    generationStateRef,
    dispatchGeneration,
    refreshPersistedMessages,
    timelineStore,
    setSteeringInstructions,
    setToolPermissionRequest,
    setExternalModelPromptRequest,
    setExternalModelPromptDraft,
  });

  const memorySelection = useMemorySelection({
    sessionId: activeSessionId, lifecycle: generationState.lifecycle, messages,
    enabled: memoryMode, busy: chatBusy, toolRevision: liveToolResults.length,
  });

  useChatWebSocketEvents({
    lastMessage,
    pendingMessages,
    acknowledgeMessages,
    onMemorySelectionEvent: memorySelection.onEvent,
    activeSessionId: activeSessionId ?? pendingSocketSessionId,
    connectionGeneration,
    currentSession,
    processedEventIdsRef,
    processedLegacyMessageRef,
    responsePollGenerationRef,
    timelineStore,
    refreshPersistedMessages,
    bumpSessionForAssistant,
    maybeGenerateLoadedSessionTitle,
    updateSidebarTitle,
    setLlmModeState,
    setLlmModeOptions,
    setLlmModeLabels,
    setToolPermissionRequest,
    setExternalModelPromptRequest,
    setExternalModelPromptDraft,
    sendExternalModelPromptResponse,
    setAskUserQuestionRequest,
    setAskUserQuestionDraft,
    setAskUserQuestionChoices,
    setPlanApprovalRequest,
    setPlanApprovalFeedbackDraft,
    setSteeringInstructions,
    generationState,
    dispatchGeneration,
    play,
    stopAudio,
    setVolume,
  });

  const handleAskUserQuestionSubmit = useCallback(() => {
    if (!askUserQuestionRequest) return;
    if (askUserQuestionRequest.sessionId !== activeSessionId) {
      setAskUserQuestionRequest(null);
      return;
    }
    sendHumanInteractionResponse(
      askUserQuestionRequest.requestId,
      {
        action: "answer",
        answer: askUserQuestionDraft,
        selected_choices: askUserQuestionChoices,
        revision: askUserQuestionRequest.revision,
      },
      askUserQuestionRequest.sessionId,
      "ask_user_question_response",
    );
    setAskUserQuestionRequest(null);
    setAskUserQuestionDraft("");
    setAskUserQuestionChoices([]);
  }, [
    activeSessionId,
    askUserQuestionChoices,
    askUserQuestionDraft,
    askUserQuestionRequest,
    sendHumanInteractionResponse,
  ]);

  const handleAskUserQuestionCancel = useCallback(() => {
    if (!askUserQuestionRequest) return;
    sendHumanInteractionResponse(
      askUserQuestionRequest.requestId,
      {
        action: "cancel",
        cancelled: true,
        revision: askUserQuestionRequest.revision,
      },
      askUserQuestionRequest.sessionId,
      "ask_user_question_response",
    );
    setAskUserQuestionRequest(null);
    setAskUserQuestionDraft("");
    setAskUserQuestionChoices([]);
  }, [askUserQuestionRequest, sendHumanInteractionResponse]);

  const handlePlanApprovalApprove = useCallback(() => {
    if (!planApprovalRequest) return;
    const payload = buildPlanApprovalResponsePayload(planApprovalRequest);
    if (!payload) return;
    sendHumanInteractionResponse(
      planApprovalRequest.requestId,
      payload,
      planApprovalRequest.sessionId,
      "plan_approval_response",
    );
    setPlanApprovalRequest(null);
    setPlanApprovalFeedbackDraft("");
  }, [planApprovalRequest, sendHumanInteractionResponse]);

  const handlePlanApprovalFeedback = useCallback(() => {
    if (!planApprovalRequest) return;
    sendHumanInteractionResponse(
      planApprovalRequest.requestId,
      {
        action: "feedback",
        feedback: planApprovalFeedbackDraft,
        plan_text: planApprovalRequest.planText,
        revision: planApprovalRequest.revision,
      },
      planApprovalRequest.sessionId,
      "plan_approval_response",
    );
    setPlanApprovalRequest(null);
    setPlanApprovalFeedbackDraft("");
  }, [
    planApprovalFeedbackDraft,
    planApprovalRequest,
    sendHumanInteractionResponse,
  ]);

  const handlePlanApprovalCancel = useCallback(() => {
    if (!planApprovalRequest) return;
    sendHumanInteractionResponse(
      planApprovalRequest.requestId,
      {
        action: "cancel",
        cancelled: true,
        revision: planApprovalRequest.revision,
      },
      planApprovalRequest.sessionId,
      "plan_approval_response",
    );
    setPlanApprovalRequest(null);
    setPlanApprovalFeedbackDraft("");
  }, [planApprovalRequest, sendHumanInteractionResponse]);

  // クリーンアップ
  useEffect(() => {
    return () => {
      responsePollGenerationRef.current += 1;
    };
  }, []);

  const handleForkMessage = useCallback(
    async (message: ConversationMessage) => {
      if (!activeSessionId) return;
      try {
        const result = await chatApi.forkSession(activeSessionId, message.id);
        addSession(result.session);
        activateSession(result.session.id);
        router.push(`/chat?s=${encodeURIComponent(result.session.id)}`);
        toast.success("独立した会話へフォークしました");
      } catch (error) {
        console.error("会話フォークエラー:", error);
        toast.error("会話をフォークできませんでした");
      }
    },
    [activeSessionId, activateSession, addSession, router],
  );
  const {
    selectedRelatedTaskId,
    setSelectedRelatedTaskId,
    mobileRailOpen,
    setMobileRailOpen,
    handleRelatedTasksChange,
    notifyTaskUpdated,
  } = useRelatedTasksPanel({ activeSessionId, isMobile });
  // ChatSidebar is the single history data owner.  It already subscribes to
  // ChatSessionProvider and owns the refresh/new-session/title/menu actions;
  // registering the same component here keeps the route-local navigation
  // visible even when the generic AppSidebar is only mounted as Quick Panel.
  const chatWorkspaceNavigation = useMemo(
    () => (
      <div
        className="flex min-h-0 flex-1 flex-col overflow-y-auto border-r border-border-subtle bg-surface-charcoal"
        data-testid="chat-workspace-navigation"
        data-shell-workspace="chat"
      >
        <Suspense fallback={<div className="p-3 text-xs text-muted-foreground">会話履歴を読み込み中…</div>}>
          <ChatSidebar />
        </Suspense>
      </div>
    ),
    [],
  );

  // Chatの履歴はWorkspace Navigation（AppSidebar）が正本として保持し、
  // 会話セッションに紐づく情報レールをShared Shellへ常設登録する。
  // 実行制御（stop/steer/permission/WebSocket）はこのページに残す。
  const chatContextRail = useMemo(
    () => (
      <ChatContextRail
        active={contextRailVisible}
        sessionId={activeSessionId}
        agentRunId={relatedAgentRunId}
        generationKey={activeGenerationKey}
        generationStartedAt={generationStartedAt}
        activityMessage={activityMessage}
        generationLive={isStreaming || chatBusy}
        onTaskClick={setSelectedRelatedTaskId}
        messages={messages}
        currentSession={currentSession}
        projectName={displayedProjectName}
        contextSnapshot={contextSnapshot}
        contextSnapshotStatus={contextSnapshotStatus}
        contextBinding={contextBinding}
        persistent
      />
    ),
    [
      contextRailVisible,
      activeGenerationKey,
      activeSessionId,
      activityMessage,
      chatBusy,
      generationStartedAt,
      isStreaming,
      messages,
      currentSession,
      displayedProjectName,
      setSelectedRelatedTaskId,
      relatedAgentRunId,
      contextSnapshot,
      contextSnapshotStatus,
      contextBinding,
    ],
  );
  useWorkspaceShellRegistration({
    workspaceNavigation: chatWorkspaceNavigation,
    contextRail: chatContextRail,
    priority: 40,
    id: "chat-workspace",
    routeKey: "/chat",
    contextRailPersistent: true,
    contextRailPersistentVisible: contextRailVisible,
    contextRailPresentation: memoryRailPresentation,
  });

  const chatMessageContent = (
    <ChatMessagesLoadingBoundary sessionId={activeSessionId ?? pendingTimelineSessionId} messages={messages} loading={isLoadingMessages}>
        {sessionLoadError ? (
          <div className="flex flex-1 items-center justify-center bg-background px-4">
            <div className="flex max-w-md flex-col items-center gap-3 rounded-md border border-border-subtle bg-surface-container-low px-6 py-5 text-center">
              <AlertCircle className="size-8 text-destructive" />
              <div className="text-sm font-medium">会話を開けませんでした</div>
              <div className="text-sm text-muted-foreground">
                {sessionLoadError}
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setSessionLoadAttempt((value) => value + 1)}
              >
                <RefreshCcw className="mr-1 size-3.5" />
                再読み込み
              </Button>
            </div>
          </div>
        ) : (
          <MessageList
            messages={messages}
            currentUserId={currentUserId}
            emptyMessage={
              activeSessionId
                ? "この会話にはまだメッセージがありません。"
                : "メッセージを送信して会話を開始しましょう。"
            }
            isStreaming={isStreaming}
            isWaitingResponse={displayIsWaitingResponse}
            streamingContent={streamingContent}
            liveToolResults={liveToolResults}
            activeTool={displayActiveTool}
            activityMessage={activityMessage}
            activeAgentRunId={displayAgentRunId}
            generationKey={activeGenerationKey}
            generationStartedAt={generationStartedAt}
            showGenerationActivity={showGenerationActivity}
            onTaskClick={setSelectedRelatedTaskId}
            onEditMessage={handleEditMessage}
            onForkMessage={handleForkMessage}
            onReplyToJobQuestion={workSession ? undefined : handleReplyToJobQuestion}
            activeJobQuestionReplyMessageId={jobQuestionReply?.message_id ?? null}
            closedJobQuestionKeys={closedJobQuestionKeys}
            onRerunMessage={handleRerunMessage}
            onRetryMessage={handleRetryMessage}
            onRetryMessagePersistence={retryDeepResearchAssistantPersistence}
            onSwitchBranch={handleSwitchBranch}
            onLoadOlderMessages={loadOlderMessages}
            hasMoreMessages={hasMoreMessages}
            isLoadingOlderMessages={isLoadingOlderMessages}
            onProvideScrollToMessage={provideScrollToMessage}
            navigationKey={`${activeSessionId ?? "__none__"}:${sessionLoadAttempt}:${messageHistoryGeneration}:${messageHistoryEpoch}`}
            messageHistoryIndex={messageHistoryIndex}
            responseModelOptions={responseModelOptions}
            responseModelOptionsLoading={responseModelOptionsLoading}
          />
        )}
    </ChatMessagesLoadingBoundary>
  );

  return (
    <div
      ref={chatViewportRef}
      className="chat-viewport-root relative flex h-full min-h-0 overflow-hidden bg-background text-on-surface"
      onDragOver={handleChatFileDragOver}
      onDrop={handleChatFileDrop}
    >
      <div className="relative isolate flex min-w-0 flex-1 flex-col overflow-hidden">
        <ChatWaveBackground
          enabled={chatBackgroundPreference.enabled}
          active={!memoryMode}
          dark={resolvedTheme === "dark"}
          viewportRef={chatViewportRef}
        />
        <div className={`relative z-10 flex min-w-0 flex-1 flex-col overflow-hidden ${chatBackgroundPreference.enabled === true && !memoryMode ? "bg-transparent" : "bg-background"} ${memoryMode ? "memory-chat-column" : ""}`} data-memory-chat={memoryMode || undefined}>
        {/* ヘッダーバー：チャット操作・ステアリングトグル */}
        <div
          className="flex min-h-12 shrink-0 items-center gap-2 border-b border-border-subtle bg-background px-4 py-2 min-[768px]:flex-wrap min-[768px]:gap-1 min-[768px]:px-2 min-[900px]:gap-2 min-[900px]:px-4"
          data-chat-toolbar="true"
        >
          <AoiDotsChatModeSwitch />
          <DropdownMenu>
            <DropdownMenuTrigger
              className="inline-flex size-7 items-center justify-center rounded text-text-secondary transition-colors hover:bg-surface-slate hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
              title="チャットメニュー"
              aria-label="チャットメニュー"
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onClick={() => setGroupDialogOpen(true)}>
                <Users className="size-4" />
                グループチャットを作成
              </DropdownMenuItem>
              {isGroupChat && activeSessionId && (
                <DropdownMenuItem onClick={() => setInviteSessionId(activeSessionId)}>
                  <Users className="size-4" />
                  ユーザーを招待
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
          {isGroupChat && activeSessionId ? (
            <ConversationNotificationMuteToggle sessionId={activeSessionId} />
          ) : null}
          <div className="ml-auto flex gap-1" role="group" aria-label="チャットの表示">
            <Button variant={memoryMode ? "ghost" : "secondary"} size="sm" aria-pressed={!memoryMode} onClick={() => changeChatDisplay("normal")}>通常</Button>
            <Button variant={memoryMode ? "secondary" : "ghost"} size="sm" aria-pressed={memoryMode} onClick={() => changeChatDisplay("memory", "graph")}>記憶可視化</Button>
          </div>
          <ChatRelatedPopover sessionId={activeSessionId} session={currentSession} projectName={displayedProjectName} messages={messages} agentRunId={relatedAgentRunId} live={chatBusy || isStreaming} active={!aoidotsWorkspace} onTaskClick={setSelectedRelatedTaskId} onTasksChange={handleRelatedTasksChange} />
          {isMobile ? (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="text-text-secondary hover:bg-surface-slate hover:text-primary"
              title="関連情報を開く"
              aria-label="関連情報を開く"
              onClick={() => setMobileRailOpen(true)}
            >
              <CheckSquare className="size-4" />
            </Button>
          ) : !memoryMode ? (
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              data-testid="chat-context-rail-toggle"
              className="text-text-secondary hover:bg-surface-slate hover:text-primary"
              title={contextRailToggleOpen ? "Context Railを閉じる" : "Context Railを開く"}
              aria-label={contextRailToggleOpen ? "Context Railを閉じる" : "Context Railを開く"}
              aria-expanded={contextRailToggleOpen}
              disabled={!contextRailVisibilityHydrated}
              onClick={handleContextRailToggle}
            >
              {contextRailToggleOpen ? (
                <PanelRightClose className="size-4" aria-hidden="true" />
              ) : (
                <PanelRightOpen className="size-4" aria-hidden="true" />
              )}
            </Button>
          ) : null}
          {projectAssociationLabel && (
            <span className="inline-flex min-w-0 max-w-[52%] items-center gap-1 rounded border border-border-subtle bg-surface-charcoal px-2 py-1 text-[11px] text-text-secondary">
              <FolderOpen className="size-3.5 shrink-0" />
              <span className="truncate">
                プロジェクト: {projectAssociationLabel}
              </span>
            </span>
          )}
          {(chatBusy || isStreaming) && (
            <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-primary" role="status">
              <span className="size-2 animate-pulse rounded-full bg-primary" />
              生成中…
            </span>
          )}
          {isRpSession && activeSessionId && (
            <Button
              variant={steeringVisible ? "secondary" : "ghost"}
              size="sm"
              onClick={() => setSteeringVisible((v) => !v)}
              title="ステアリングパネル"
              className="h-7 rounded border border-transparent px-2 text-text-secondary hover:bg-surface-slate hover:text-primary data-[state=on]:border-primary/50"
            >
              <Sliders className="size-3.5" />
            </Button>
          )}
          {isGroupChat && (
            <span className="ml-auto truncate text-[11px] text-text-secondary">
              {currentSession
                ? groupChatHeaderLabel(currentSession, groupParticipants)
                : "グループチャット"}
            </span>
          )}
        </div>

        {memoryMode && !isLoadingMessages && !sessionLoadError ? (
          <MemoryVisualization
            key={activeGenerationKey ?? activeSessionId ?? "new"}
            items={memorySelection.items} stages={memorySelection.stages}
            history={memorySelection.history} liveObserved={memorySelection.liveObserved}
            toolRecall={memorySelection.toolRecall} recheckToolReference={memorySelection.recheckToolReference}
            liveToolObserved={(chatBusy || isStreaming) && liveToolResults.some(result => result.tool?.endsWith("search_past_chats") || result.tool?.endsWith("semantic_memory_search"))}
            status={memorySelection.status} itemsPending={memorySelection.itemsPending} generationKey={activeGenerationKey}
            agentRunId={displayAgentRunId} busy={chatBusy || isStreaming}
            terminalPhase={generationState.lifecycle.sessionId === activeSessionId ? generationState.lifecycle.phase : "idle"}
            view={memoryView} onViewChange={(view) => changeChatDisplay("memory", view)}
            messages={messages} streamingContent={streamingContent} activityMessage={activityMessage}
            pastSearchStatus={displayActiveTool?.includes("search_past_chats") ? "過去会話検索を実行中" : "過去会話検索は別の実検索として表示します"}
            characterName={currentSession?.character_name || "アシスタント"}
            composer={null} conversationHistory={chatMessageContent}
          />
        ) : chatMessageContent}

        {/* ステアリングパネル */}
        {isRpSession && activeSessionId && (
          <SteeringPanel
            sessionId={activeSessionId}
            isVisible={steeringVisible}
          />
        )}

        {appQueryContextPending && (
          <div className="flex items-center justify-between gap-3 border-t border-border bg-card px-4 py-2 text-xs text-muted-foreground">
            <span>
              {appQueryContextStatus === "error"
                ? appQueryContextError || "App contextを読み込めませんでした"
                : "App contextを読み込み中です。準備が完了するまで送信できません。"}
            </span>
            {appQueryContextStatus === "error" && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setAppQueryContextAttempt((value) => value + 1)}
              >
                再試行
              </Button>
            )}
          </div>
        )}
        {/* Job パネルは会話列の中（履歴の下・composer の上）に置く。横並びの
            chat-viewport-root の兄弟にすると会話列が幅 0 に押しつぶされる。 */}
        {currentSession?.id === activeSessionId && activeSessionId && (workSession
          ? <div className="max-h-[40vh] shrink-0 overflow-y-auto border-t border-border-subtle px-4 py-2" data-testid="chat-job-panel"><WorkSessionPanel jobId={workSession.jobId} event={lastMessage} /></div>
          : originJobSessionId ? <div className="max-h-[min(16rem,30vh)] shrink-0 overflow-y-auto px-4" data-testid="chat-job-panel"><JobList originRef={originJobSessionId} event={lastMessage} source="origin" /></div> : null)}
        {workSession ? (
          <p className="px-4 pb-3 text-xs text-muted-foreground" data-testid="work-session-composer-notice">
            この作業セッションへの回答・修正指示・停止・再開は、下の作業パネルから行います（相談元のチャットにも反映されます）。
          </p>
        ) : (
        <div className={memoryMode ? "memory-host-composer" : undefined}>
        {jobQuestionReply && (
          <div
            className="mx-4 mb-1 flex min-w-0 items-center gap-2 rounded border border-primary/40 bg-primary/5 px-3 py-1.5 text-xs"
            data-testid="job-question-reply-banner"
            role="status"
          >
            <span className="shrink-0 font-medium text-primary">質問に回答</span>
            <span className="min-w-0 flex-1 truncate text-muted-foreground">
              {jobQuestionReply.preview || "委任した作業からの質問"}
            </span>
            <Button type="button" variant="ghost" size="sm" onClick={() => setJobQuestionReplyState(null)}>
              解除
            </Button>
          </div>
        )}
        <ChatComposer
          onSend={handleSendMessageFromComposer}
          onSteer={handleSteerGeneration}
          onStop={handleStopGeneration}
          disabled={generationInputBlocked || appQueryContextPending}
          busy={chatBusy}
          busySubmitBehavior={isGroupChat ? "send" : "queue"}
          generationTerminalKey={generationTerminalKey}
          attachedFiles={attachedFiles}
          onAttachedFilesChange={setAttachedFiles}
          onAttachmentsPromoted={promoteAttachedFiles}
          projectContextEnabled={includeProjectContext}
          onProjectContextToggle={setIncludeProjectContext}
          deepResearchEnabled={deepResearchEnabled}
          onDeepResearchToggle={setDeepResearchEnabled}
          llmMode={llmMode}
          llmModeOptions={llmModeOptions}
          llmModeLabels={llmModeLabels}
          llmModeLoading={llmModeLoading}
          llmModeError={llmModeError}
          onLlmModeChange={handleLlmModeChange}
          projectId={effectiveProjectId}
          projectScopeReady={initialLoadComplete ?? true}
          sessionId={activeSessionId}
          agentId={composerAgentId}
          appContext={effectiveAppContext}
          onAppContextChange={handleAppContextChange}
          ensureLiveVoiceConversationSession={ensureLiveVoiceConversationSession}
          voiceAssistantMessage={latestVoiceAssistantMessage}
        />
        </div>
        )}
        </div>
      </div>


      {isMobile && (
        <Sheet
          open={mobileRailOpen}
          onOpenChange={(open) => {
            setMobileRailOpen(open);
          }}
        >
          <SheetContent
            side="right"
            showCloseButton={false}
            className="w-[min(92vw,24rem)] p-0"
          >
            <SheetHeader className="sr-only">
              <SheetTitle>Context Rail</SheetTitle>
            </SheetHeader>
            <div className="flex min-h-0 flex-1 flex-col">
              {mobileRailOpen && (
                <ChatContextRail
                  key={activeSessionId ?? "no-session"}
                  sessionId={activeSessionId}
                  agentRunId={relatedAgentRunId}
                  generationKey={activeGenerationKey}
                  generationStartedAt={generationStartedAt}
                  activityMessage={activityMessage}
                  generationLive={isStreaming || chatBusy}
                  onTaskClick={setSelectedRelatedTaskId}
                  onClose={() => setMobileRailOpen(false)}
                  messages={messages}
                  currentSession={currentSession}
                  projectName={displayedProjectName}
                  contextSnapshot={contextSnapshot}
                  contextSnapshotStatus={contextSnapshotStatus}
                  contextBinding={contextBinding}
                />
              )}
            </div>
          </SheetContent>
        </Sheet>
      )}

      <TaskDetailModal
        taskId={selectedRelatedTaskId}
        open={selectedRelatedTaskId != null}
        onOpenChange={(open) => {
          if (!open) setSelectedRelatedTaskId(null);
        }}
        onTaskUpdated={notifyTaskUpdated}
      />

      <ExternalModelPromptDialog
        request={
          externalModelPromptRequest?.sessionId === activeSessionId
            ? externalModelPromptRequest
            : null
        }
        draft={externalModelPromptDraft}
        onDraftChange={setExternalModelPromptDraft}
        onKeyDown={handleExternalModelPromptKeyDown}
        onDecision={handleExternalModelPromptDecision}
      />

      <ToolPermissionDialog
        request={
          toolPermissionRequest?.sessionId === activeSessionId
            ? toolPermissionRequest
            : null
        }
        onDecision={handleToolPermissionDecision}
      />

      <AskUserQuestionDialog
        request={
          askUserQuestionRequest?.sessionId === activeSessionId
            ? askUserQuestionRequest
            : null
        }
        draft={askUserQuestionDraft}
        selectedChoices={askUserQuestionChoices}
        onDraftChange={setAskUserQuestionDraft}
        onSelectedChoicesChange={setAskUserQuestionChoices}
        onSubmit={handleAskUserQuestionSubmit}
        onCancel={handleAskUserQuestionCancel}
      />

      <PlanApprovalDialog
        request={
          planApprovalRequest?.sessionId === activeSessionId
            ? planApprovalRequest
            : null
        }
        feedbackDraft={planApprovalFeedbackDraft}
        onFeedbackDraftChange={setPlanApprovalFeedbackDraft}
        onApprove={handlePlanApprovalApprove}
        onFeedback={handlePlanApprovalFeedback}
        onCancel={handlePlanApprovalCancel}
      />

      {/* グループチャット作成ダイアログ */}
      <GroupChatDialog
        open={groupDialogOpen}
        onOpenChange={setGroupDialogOpen}
        onCreateGroup={handleCreateGroupChat}
        projectId={effectiveProjectId}
      />
      {inviteSessionId && currentSession?.id === inviteSessionId && (
        <GroupInviteDialog
          key={inviteSessionId}
          sessionId={inviteSessionId}
          projectId={currentSession.project_id ?? null}
          participantIds={groupParticipants
            .filter((participant) => participant.participant_type === "user" && isJoinedParticipant(participant))
            .map((participant) => participant.participant_id)}
          onClose={() => setInviteSessionId(null)}
          onInvited={() => {
            refreshGroupParticipants();
            void chatApi.resumeSession(inviteSessionId, false).then(({ session }) => {
              upsertSession(session);
              if (activeSessionIdRef.current === inviteSessionId) {
                setActiveSessionSnapshot({ ownerKey: currentUserId, session });
              }
            }).catch(() => {});
          }}
        />
      )}
      <ConversationSearchDialog
        open={conversationSearchOpen}
        onOpenChange={setConversationSearchOpen}
        projectId={selectedProjectId}
        spaceId={selectedSpaceId}
        sessionId={activeSessionId}
        messageId={[...messages].reverse().find((message) => message.role === "user" &&
          message.metadata?.attachments?.length && /^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(message.id))?.id}
        onSelectResult={handleSelectSearchResult}
      />
    </div>
  );
}

export default function ChatPage() {
  return (
    <Suspense
      fallback={
        <div className="flex h-full items-center justify-center">
          <div className="text-sm text-muted-foreground">読み込み中...</div>
        </div>
      }
    >
      <ChatPageInner />
    </Suspense>
  );
}
