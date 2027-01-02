import { readLocalTaskContext } from "./local-task-context";
import { materialApprovalResponse } from "./material-approval";
import { useProjectStore } from "../../stores/project";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { getToken, getTokenAuthScope, sha256Hex } from "../../lib/auth";
import { getConfiguredApiServerFingerprint } from "../../lib/api-client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppState } from "react-native";
import type {
  AgentRun,
  ChatResponseModelOption,
  ChatResponseModelSelection,
  ConversationAgent,
  ConversationMessage,
  ConversationSession,
  WSMessage,
} from "../../types/api";
import {
  chatApi,
  type ChatAppContext,
  type GenerationSteerResponse,
  type LlmModeResponse,
} from "../../lib/chat-api";
import { isApiHttpError, isApiTimeoutError } from "../../lib/api-client";
import { ChatWebSocket } from "../../lib/websocket";
import {
  generateMobileLlmReply,
  getConfiguredDirectMobileLlmSettings,
  getConfiguredFallbackMobileLlmSettings,
  getMobileLlmSettings,
  getDirectMobileLlmSettings,
  isDirectProvider,
  KIMI_ASSISTANT_PAYLOAD_METADATA_KEY,
  type MobileLlmSettings,
} from "../../lib/mobile-llm";
import {
  AgentBindingConflictError,
  conversationsRepo,
  dispatchPendingConversationMessage,
  flushPendingConversation,
  getPromotedConversationSessionId,
} from "../../repositories";
import { chatRepo } from "../../repositories/chat";
import { applyRemoteConversationMessages } from "../../repositories/conversations";
import { runForegroundSqliteWrite } from "../../db/sqlite-write-coordinator";
import { prepareDirectConversationHandoff } from "./direct-handoff";
import { appsRepo } from "../../repositories/apps";
import { isServerKnownUnreachable, useNetworkStore } from "../../stores/network";
import { deepResearchApi, type DeepResearchJob } from "../../lib/deep-research-api";
import { randomId } from "../../repositories/outbox";
import {
  buildCommandRegistry,
  buildConnectionCapability,
  buildSessionCapabilities,
  buildTransportState,
  buildUserCapability,
  inferSessionKind,
} from "./capabilities";
import {
  groupMessageKey,
  selectVisibleMessages,
  upsertConversationMessage,
} from "./timeline";
import type {
  ConversationControllerSnapshot,
  ConversationDiagnostics,
  ConversationJob,
  EffectiveGenerationRoute,
  LlmSelectionSyncStatus,
  PermissionRequest,
  SendConversationCommand,
} from "./models";
import { appContextCompatibleWithProject } from "./app-context";
import { useInitialAppContextBinding } from "./use-initial-app-context";
import { type SkillSlashCommand } from "./chat-commands";
import {
  getCachedLlmModelCatalog,
  getCachedSkillSlashCommands,
  refreshLlmModelCatalog,
} from "./llm-meta-cache";
import {
  describeFallbackFailure,
  errorTextOf,
  isLikelyConnectivityFailure,
} from "./fallback-error";
import {
  clearResolvedServerPendingError,
  SERVER_RESULT_UNCONFIRMED_ERROR,
  SERVER_RETRY_DEFERRED_ERROR,
  SERVER_SEND_DEFERRED_ERROR,
  shouldHoldServerDispatch,
} from "./server-dispatch-recovery";
import {
  buildConversationTitlePrompt,
  cleanGeneratedConversationTitle,
  shouldGenerateConversationTitle,
} from "./title";
import {
  buildDirectReplyPersistedMetadata,
  buildRetryableServerDispatchMetadata,
  createCharacterProfileSnapshotResolver,
  finishConversationOperation,
  generateCharacterAwareDirectReply,
  getCharacterChangeAvailability,
  resolveCharacterProfileAuthScope,
  runExclusiveConversationOperation,
  tryStartConversationOperation,
  type ConversationExclusiveOperation,
} from "./character-session";
import { buildReplaceableConversationFallbackTitle } from "./local-title-fallback";
import { buildResponseModelOptions } from "./response-model-options";
import { resolveServerModelEffort } from "./server-model-effort";
import { snapshotServerModelTarget } from "./server-model-effort";
import {
  attemptPendingRetry,
  findAcceptedRemoteMessage,
} from "./pending-retry";
import {
  buildPendingDispatchMetadata,
  pendingDispatchPayload,
  replacePendingDispatchMessage,
} from "./pending-dispatch-payload";
import {
  isPendingLocalConversationMessage,
  resolveMessageResendTarget,
} from "./message-actions";
import {
  SERVER_RESPONSE_REFRESH_DELAYS_MS,
  startResponseReconciliation,
} from "./response-reconciliation";
import {
  cancelledAssistantMessages,
  isAssistantPersistenceEvent,
} from "./cancelled-generation";
import {
  createDefaultChatLlmPreferences,
  normalizeLlmMode,
  normalizeResponseTarget,
  normalizeTargetAgainstServerOptions,
  readChatLlmPreferences,
  resolveCurrentChatLlmPreferenceScope,
  writeChatLlmPreferences,
  type ChatLlmPreferences,
  type ChatResponseTarget,
} from "./chat-llm-preferences";
import {
  type LatestSelectionTask,
} from "./latest-selection-sync";
import {
  createStreamBuffer,
  type StreamBuffer,
} from "./stream-buffer";
import { conversationPerformanceDiagnostics } from "./performance-diagnostics";
import { hasExplicitConversationAgent } from "./agent-binding";
import { useConversationGeneration } from "./useConversationGeneration";
import type { GenerationIdentity } from "./generation-reducer";
import {
  useConversationFocusRecovery,
  useConversationRuntimeFocus,
} from "./useConversationRuntime";
import type { ConversationRuntimeFocus } from "./useConversationRuntime";
import { loadConversationLocalData, loadConversationRemoteData } from "./useConversationData";
import { useConversationDurableTimeline } from "./useConversationTimeline";
import { ConversationGenerationEventGate } from "./conversation-generation-events";
import { ConversationSubmissionQueue, RetainedSubmissionError, conversationMessageIdentity, useSubmissionTimeline } from "./conversation-submissions";
import {
  isOwnPersistedMessage,
  isTerminalAiState,
  isUserPersistenceEvent,
  parseAiStateEvent,
  parseConversationPersistedEvent,
  parseMessageAckEvent,
  persistedRowAnnouncementId,
  type RealtimeAiState,
} from "./realtime-chat-events";

function traceMobileChatRetry(
  stage: string,
  details: Record<string, unknown> = {},
): void {
  if (process.env.EXPO_PUBLIC_AOITALK_CHAT_RETRY_TRACE !== "1") return;
  console.info("[mobile-chat-retry]", JSON.stringify({ stage, ...details }));
}

const DEEP_RESEARCH_PENDING_START_STORAGE_PREFIX =
  "aoitalk:deep-research-pending-start:v1";
const MODEL_CATALOG_REFRESH_FAILURE_MESSAGE =
  "モデル一覧を更新できませんでした。現在の選択を保持しています。";

class DeepResearchPendingStartPersistenceError extends Error {
  constructor() {
    super("Deep Researchの開始要求を端末に保存できませんでした");
    this.name = "DeepResearchPendingStartPersistenceError";
  }
}

type DeepResearchPendingStartStorageAddress = {
  storageKey: string;
  queryFingerprint: string;
};

function deepResearchPendingStartStorageAddress({
  authScope,
  serverFingerprint,
  sessionId,
  projectId,
  query,
}: {
  authScope: string;
  serverFingerprint: string;
  sessionId: string | null;
  projectId: string | null;
  query: string;
}): DeepResearchPendingStartStorageAddress {
  const scopeFingerprint = sha256Hex(JSON.stringify([
    authScope,
    serverFingerprint,
    sessionId,
    projectId,
  ]));
  const queryFingerprint = sha256Hex(
    JSON.stringify([scopeFingerprint, query]),
  );
  return {
    storageKey: `${DEEP_RESEARCH_PENDING_START_STORAGE_PREFIX}:${scopeFingerprint}:${queryFingerprint}`,
    queryFingerprint,
  };
}

async function readPendingDeepResearchRequestId(
  address: DeepResearchPendingStartStorageAddress,
): Promise<string | null> {
  try {
    const raw = await AsyncStorage.getItem(address.storageKey);
    if (!raw) return null;
    const value = JSON.parse(raw) as Record<string, unknown>;
    if (
      value.queryFingerprint !== address.queryFingerprint ||
      typeof value.clientRequestId !== "string" ||
      !value.clientRequestId.trim()
    ) {
      throw new DeepResearchPendingStartPersistenceError();
    }
    return value.clientRequestId;
  } catch {
    throw new DeepResearchPendingStartPersistenceError();
  }
}

async function persistPendingDeepResearchRequestId(
  address: DeepResearchPendingStartStorageAddress,
  clientRequestId: string,
): Promise<void> {
  try {
    // Persist only opaque request identity and its scoped, one-way query hash.
    await AsyncStorage.setItem(
      address.storageKey,
      JSON.stringify({
        clientRequestId,
        queryFingerprint: address.queryFingerprint,
      }),
    );
  } catch {
    throw new DeepResearchPendingStartPersistenceError();
  }
}

async function clearPendingDeepResearchRequestId(
  address: DeepResearchPendingStartStorageAddress,
  clientRequestId: string,
): Promise<void> {
  try {
    const raw = await AsyncStorage.getItem(address.storageKey);
    if (!raw) return;
    const value = JSON.parse(raw) as Record<string, unknown>;
    if (value.queryFingerprint !== address.queryFingerprint) {
      throw new DeepResearchPendingStartPersistenceError();
    }
    if (value.clientRequestId !== clientRequestId) {
      return;
    }
  } catch {
    throw new DeepResearchPendingStartPersistenceError();
  }
  try {
    await AsyncStorage.removeItem(address.storageKey);
  } catch {
    throw new DeepResearchPendingStartPersistenceError();
  }
}

function isTerminalDeepResearchStatus(status: DeepResearchJob["status"]): boolean {
  return (
    status === "completed" ||
    status === "failed" ||
    status === "cancelled" ||
    status === "interrupted"
  );
}

type ControllerArgs = {
  sessionId?: string | null;
  isAuthenticated: boolean;
  userId?: string | null;
  userRole?: string | null;
  selectedProjectId?: string | null;
  onSessionPromoted?: (sessionId: string) => void;
  initialAppContext?: ChatAppContext | null;
  /** Explicit focus for a root-mounted embedded surface. */
  runtimeFocus?: ConversationRuntimeFocus | null;
  /** Embedded fixed-Agent surfaces must not write shared Chat model prefs. */
  disableLlmPreferencePersistence?: boolean;
};

/** Direct cloud providers require Internet, unlike a LAN AoiTalk server. */
export function canDispatchDirectCloud(
  networkOnline: boolean | null | undefined,
): boolean {
  return networkOnline !== false;
}

function serverDispatchResultIsUncertain(error: unknown): boolean {
  if (error instanceof AgentBindingConflictError) return false;
  if (isApiTimeoutError(error)) return true;
  if (!isApiHttpError(error)) return false;
  // A bounded 4xx rejection means the dispatch was not accepted. Gateway and
  // server failures may still have started work before the response.
  return error.status === 408 || error.status === 429 || error.status >= 500;
}

type BranchSwitchRuntime = {
  fetchBranches: (
    sessionId: string,
    messageId: string,
  ) => Promise<ConversationMessage[]>;
  switchBranch: (
    sessionId: string,
    messageId: string,
    branchIndex: number,
  ) => Promise<unknown>;
  refresh: () => Promise<void>;
};

function branchAtIndex(
  branches: ConversationMessage[],
  branchIndex: number,
): ConversationMessage | null {
  const projected = branches.find(
    (branch) => branch.branch_index === branchIndex,
  );
  if (projected) return projected;
  // Legacy siblings without projection metadata retain their array-order
  // behavior. A sparse projected list must not mistake its first row for index 0.
  if (branches.some((branch) => typeof branch.branch_index === "number")) {
    return null;
  }
  return branches[branchIndex] ?? null;
}

export async function switchConversationBranchWithFallback(args: {
  sessionId: string;
  message: ConversationMessage;
  nextIndex: number;
  localMessages: ConversationMessage[];
  runtime: BranchSwitchRuntime;
}): Promise<boolean> {
  const { sessionId, message, nextIndex, localMessages, runtime } = args;
  const branchCount = message.branch_count;
  if (
    !Number.isInteger(nextIndex) ||
    nextIndex < 0 ||
    (typeof branchCount === "number" &&
      branchCount > 0 &&
      nextIndex >= branchCount)
  ) {
    return false;
  }

  const groupKey = groupMessageKey(message);
  const localSiblings = localMessages.filter(
    (entry) => groupMessageKey(entry) === groupKey,
  );
  let target = branchAtIndex(localSiblings, nextIndex);
  if (!target) {
    const fetched = await runtime.fetchBranches(sessionId, message.id);
    target = branchAtIndex(fetched, nextIndex);
  }
  if (!target) return false;

  await runtime.switchBranch(sessionId, message.id, nextIndex);
  await runtime.refresh();
  return true;
}

function deepResearchToConversationJob(job: DeepResearchJob): ConversationJob {
  const latestEvent = job.events.at(-1);
  return {
    id: job.id,
    type: "deep_research",
    title: `Deep Research: ${job.query}`,
    status:
      job.status === "running"
        ? "running"
        : job.status === "completed"
          ? "completed"
          : job.status === "interrupted"
            ? "failed"
            : job.status,
    progress: job.progress,
    progressText: latestEvent?.message,
    resultText: job.report_markdown,
    error: job.error,
    sourceScope: String(job.metadata?.project_id ?? "all"),
    createdAt: job.created_at,
    updatedAt: job.updated_at,
  };
}

type ConversationRefreshScope = {
  auth: string;
  server: string;
};

type ResponseRefreshOwner = {
  sourceSessionId: string;
  remoteSessionId: string;
  requestId: number;
  focusEpoch: number;
  scope: ConversationRefreshScope;
  authOwner: string;
};

async function readConversationRefreshScope(): Promise<ConversationRefreshScope> {
  const [token, server] = await Promise.all([getToken(), getConfiguredApiServerFingerprint()]);
  return { auth: getTokenAuthScope(token), server };
}

async function isConversationRefreshScopeCurrent(scope: ConversationRefreshScope): Promise<boolean> {
  const current = await readConversationRefreshScope();
  return current.auth === scope.auth && current.server === scope.server;
}

function conversationMessageSignature(message: ConversationMessage): string {
  return JSON.stringify([
    message.id,
    message.session_id,
    message.role,
    message.content,
    message.metadata,
    message.created_at,
    message.updated_at,
    message.token_count,
    message.branch_count,
    message.parent_message_id,
    message.branch_index,
    message.is_active_branch,
    message.sender_type,
    message.sender_id,
    message.sender_display_name,
  ]);
}

function areConversationMessagesEqual(
  left: readonly ConversationMessage[],
  right: readonly ConversationMessage[],
): boolean {
  if (left === right) return true;
  if (left.length !== right.length) return false;
  return left.every(
    (message, index) =>
      conversationMessageSignature(message) ===
      conversationMessageSignature(right[index]),
  );
}

function conversationSessionSignature(session: ConversationSession): string {
  return JSON.stringify([
    session.id,
    session.user_id,
    session.is_local_only,
    session.character_name,
    session.title,
    session.session_start,
    session.last_activity,
    session.message_count,
    session.is_active,
    session.project_id,
    session.is_group_chat,
    session.agent_id,
    session.agent_display_name,
    session.agent_state,
    session.latest_revision_id,
    session.agent_binding_pending,
    session.agent_binding_error,
    session.app_id,
    session.app_target_id,
    session.development_status,
    session.last_read_at,
    session.is_unread,
  ]);
}

function areConversationSessionsEqual(
  left: ConversationSession | null,
  right: ConversationSession | null,
): boolean {
  if (left === right) return true;
  if (!left || !right) return false;
  return conversationSessionSignature(left) === conversationSessionSignature(right);
}

function extractActivityMessage(message: WSMessage): string | null {
  const data =
    message.data && typeof message.data === "object"
      ? (message.data as Record<string, unknown>)
      : null;
  const value =
    typeof message.message === "string"
      ? message.message
      : typeof data?.message === "string"
        ? data.message
        : typeof message.content === "string"
          ? message.content
          : null;
  return value && value.trim() ? value.trim() : null;
}

type LlmModeSyncResult =
  | { kind: "accepted"; state: LlmModeResponse }
  | {
      kind: "rejected";
      state: LlmModeResponse;
      requestedMode: string;
    };

export async function syncLatestLlmMode(
  task: LatestSelectionTask<string>,
): Promise<LlmModeSyncResult> {
  try {
    const state = normalizeLlmMode(await chatApi.setLlmMode(task.value));
    return state.mode === task.value
      ? { kind: "accepted", state }
      : { kind: "rejected", state, requestedMode: task.value };
  } catch (error) {
    if (!isApiHttpError(error) || error.status !== 400) throw error;
    // 400は接続失敗と区別し、サーバーが採用中の値へ明示的に正規化する。
    const state = normalizeLlmMode(await chatApi.getLlmMode());
    return { kind: "rejected", state, requestedMode: task.value };
  }
}

export function useConversationController(
  args: ControllerArgs,
): ConversationControllerSnapshot & {
  branchSelections: Record<string, number>;
  load: () => Promise<void>;
  refreshFromServer: () => Promise<void>;
  stopGeneration: () => Promise<void>;
  sendConversationCommand: (command: SendConversationCommand) => Promise<void>;
  retryPendingMessage: (message: ConversationMessage, route?: "server" | "direct") => Promise<void>;
  cancelPendingMessage: (message: ConversationMessage, mode?: "cancel" | "draft") => Promise<void>;
  respondPermission: (requestId: string, approved: boolean) => void;
  startDeepResearch: (query: string) => Promise<void>;
  editMessage: (message: ConversationMessage, content: string) => Promise<void>;
  rerunMessage: (
    message: ConversationMessage,
    responseModel?: ChatResponseModelSelection,
  ) => Promise<void>;
  switchBranch: (message: ConversationMessage, nextIndex: number) => Promise<void>;
  changeLlmMode: (mode: string) => void;
  changeResponseTarget: (target: ChatResponseTarget) => void;
  refreshLlmMode: () => Promise<void>;
  refreshResponseModelOptions: () => Promise<void>;
  refreshSkillCommands: () => Promise<void>;
  changeCharacter: (slug: string) => Promise<void>;
  changeAgent: (agentId: string | null) => Promise<void>;
  adoptServerAgent: () => Promise<void>;
  agentCatalog: ConversationAgent[];
  agentCatalogLoading: boolean;
  refreshAgentCatalog: () => Promise<void>;
  serverGenerationActive: boolean;
  aiState: RealtimeAiState | null;
  agentRuns: Record<string, AgentRun | null>;
  agentRunErrors: Record<string, boolean>;
  retryAgentRun: (runId: string) => void;
  updateSessionTitle: (title: string) => Promise<void>;
  changeProject: (projectId: string | null) => Promise<void>;
  bindAppContext: (context: ChatAppContext | null) => Promise<void>;
  steerGeneration: (message: string) => Promise<GenerationSteerResponse>;
  groupRespond: (message: string, strategy?: string) => Promise<void>;
  forkConversation: (fromMessageId: string, title?: string | null) => Promise<string>;
  getContextSnapshot: ReturnType<typeof chatRepo.getContextSnapshot> extends Promise<infer T>
    ? () => Promise<T>
    : never;
} {
  const {
    sessionId,
    isAuthenticated,
    userId,
    selectedProjectId,
    userRole,
    onSessionPromoted,
    initialAppContext,
    runtimeFocus,
    disableLlmPreferencePersistence = false,
  } = args;
  // `online` is Internet-only.  Conversation REST/WebSocket transport uses
  // the physical route so a LAN AoiTalk server remains usable without WAN.
  const networkConnected = useNetworkStore(
    (state) => state.connected ?? state.online,
  );
  const networkOnline = useNetworkStore((state) => state.online);
  const networkServerReachable = useNetworkStore(
    (state) => state.serverReachable,
  );
  const networkServerCheckedAt = useNetworkStore(
    (state) => state.serverCheckedAt,
  );
  const authOwner = JSON.stringify([isAuthenticated, userId ?? null]);
  const authOwnerRef = useRef(authOwner);
  authOwnerRef.current = authOwner;
  const { isFocused, focusEpoch } = useConversationRuntimeFocus(runtimeFocus);
  const focusedRef = useRef(isFocused);
  const focusEpochRef = useRef(focusEpoch);
  focusedRef.current = isFocused;
  focusEpochRef.current = focusEpoch;
  const [session, setSession] = useState<ConversationSession | null>(null);
  const { messages, setMessages, submitMessage, promoteMessages, acknowledgeMessage } = useSubmissionTimeline(sessionId ?? "");
  const submissionQueueRef = useRef(new ConversationSubmissionQueue());
  // Durable local saves, deduped by submission id with the same lifecycle as
  // the submission queue: an in-flight save is shared, a successful save is
  // retained so a duplicate send never writes twice, and a failed save is
  // forgotten so a retry re-attempts the write.
  const localSaveFlightsRef = useRef(new Map<string, Promise<ConversationMessage>>());
  const backgroundFlushRef = useRef<Promise<unknown> | null>(null);
  const latestSubmissionIdRef = useRef<string | null>(null);
  const promotedSubmissionSessionsRef = useRef(new Map<string, string>());
  const sessionStateRef = useRef<ConversationSession | null>(null);
  const messagesStateRef = useRef<ConversationMessage[]>([]);
  const pendingMessagesRef = useRef(0);
  sessionStateRef.current = session;
  messagesStateRef.current = messages;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isConnected, setIsConnected] = useState(false);
  const [runtimeScopeSignal, setRuntimeScopeSignal] = useState(0);
  const [isStreaming, setIsStreaming] = useState(false);
  const [isWaiting, setIsWaiting] = useState(false);
  const [aiState, setAiState] = useState<RealtimeAiState | null>(null);
  const {
    active: serverGenerationActive,
    identity: getGenerationIdentity,
    activateSession: activateGenerationSession,
    begin: beginServerGeneration,
    startStreaming: markServerGenerationStreaming,
    requestCancel: markServerGenerationCancelling,
    complete: completeServerGeneration,
  } = useConversationGeneration(sessionId ?? "");
  const [streamContent, setStreamContent] = useState("");
  const [activeTool, setActiveTool] = useState<string | null>(null);
  const [activityMessage, setActivityMessage] = useState<string | null>(null);
  const [llmModeSyncStatus, setLlmModeSyncStatus] =
    useState<LlmSelectionSyncStatus>("idle");
  const [llmSelectionMessage, setLlmSelectionMessageState] =
    useState<string | null>(null);
  const llmSelectionMessageRef = useRef<string | null>(null);
  const setLlmSelectionMessage = useCallback((message: string | null) => {
    llmSelectionMessageRef.current = message;
    setLlmSelectionMessageState(message);
  }, []);
  const [llmPreferencesReady, setLlmPreferencesReady] = useState(false);
  const [effectiveGeneration, setEffectiveGeneration] =
    useState<EffectiveGenerationRoute | null>(null);
  const [responseModelOptions, setResponseModelOptions] = useState<
    ChatResponseModelOption[]
  >([]);
  const [responseModelOptionsLoading, setResponseModelOptionsLoading] =
    useState(false);
  const [responseTarget, setResponseTarget] = useState<ChatResponseTarget>({
    kind: "server",
  });
  const [skillCommands, setSkillCommands] = useState<SkillSlashCommand[]>([]);
  const [retryingMessageIds, setRetryingMessageIds] = useState<string[]>([]);
  const [branchSelections, setBranchSelections] = useState<Record<string, number>>({});
  const [pendingPermissions, setPendingPermissions] = useState<PermissionRequest[]>([]);
  const [jobs, setJobs] = useState<ConversationJob[]>([]);
  const [lastRefreshAt, setLastRefreshAt] = useState<string | null>(null);
  const [agentRuns, setAgentRuns] = useState<Record<string, AgentRun | null>>({});
  const [agentRunErrors, setAgentRunErrors] = useState<Record<string, boolean>>({});
  const [agentCatalog, setAgentCatalog] = useState<ConversationAgent[]>([]);
  const [agentCatalogLoading, setAgentCatalogLoading] = useState(false);
  const agentCatalogRequestRef = useRef(0);
  const wsRef = useRef<ChatWebSocket>(new ChatWebSocket());
  const connectionGenerationRef = useRef(0);
  const generationEventGateRef = useRef(new ConversationGenerationEventGate());
  const streamBufferRef = useRef<StreamBuffer | null>(null);
  const jobPollersRef = useRef<Record<string, ReturnType<typeof setInterval>>>({});
  const jobPollerStopsRef = useRef<Record<string, () => void>>({});
  const jobPollFlightsRef = useRef(new Set<string>());
  const jobPollingLifecycleRef = useRef(0);
  const pendingDeepResearchStartsRef = useRef(
    new Map<
      string,
      {
        clientRequestId: string | null;
        storageAddress: DeepResearchPendingStartStorageAddress | null;
        promise: Promise<void> | null;
        jobId?: string;
      }
    >(),
  );
  const mountedRef = useRef(true);
  const activeGenerationSessionRef = useRef(sessionId);
  const generationLifecycleRef = useRef(0);
  const generationRestoreEpochRef = useRef(0);
  activeGenerationSessionRef.current = sessionId;
  const onSessionPromotedRef = useRef(onSessionPromoted);
  onSessionPromotedRef.current = onSessionPromoted;
  const appBindingRouteKeyRef = useRef("");
  appBindingRouteKeyRef.current = JSON.stringify([
    sessionId, userId ?? null, initialAppContext?.appId ?? null,
    initialAppContext?.appTargetId ?? null, initialAppContext?.projectId ?? null,
  ]);
  const loadRequestRef = useRef(0);
  const failedCancelledMessageFlightsRef = useRef(
    new Map<string, Promise<ConversationMessage>>(),
  );
  const scheduledRefreshCancelRef = useRef<(() => void) | null>(null);
  const responseRefreshOwnerRef = useRef<ResponseRefreshOwner | null>(null);
  const responseRefreshStartRef = useRef(0);
  const terminalRefreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
    null,
  );
  const terminalRefreshTimerStopRef = useRef<(() => void) | null>(null);
  const terminalRefreshCancelFallbackRef = useRef(false);
  const terminalRefreshSequenceRef = useRef(0);
  const refreshFlightRef = useRef<{
    sessionId: string | null | undefined;
    requestId: number;
    focusEpoch: number;
    authOwner: string;
    owner?: ResponseRefreshOwner;
    promise: Promise<void>;
  } | null>(null);
  const titleGenerationInFlightRef = useRef(new Set<string>());
  const manuallyRenamedSessionIdsRef = useRef(new Set<string>());
  const exclusiveOperationRef =
    useRef<ConversationExclusiveOperation | null>(null);
  const llmPreferenceScopeRef = useRef<string | null>(null);
  const llmPreferenceHydrationRef = useRef(0);
  const llmPreferencesRef = useRef<ChatLlmPreferences>(
    createDefaultChatLlmPreferences(),
  );
  const responseModelOptionsRef = useRef<ChatResponseModelOption[]>([]);
  const responseTargetRef = useRef<ChatResponseTarget>({ kind: "server" });
  responseModelOptionsRef.current = responseModelOptions;
  responseTargetRef.current = responseTarget;

  const sessionAgentRequiresServer = hasExplicitConversationAgent;

  useEffect(() => {
    if (!sessionAgentRequiresServer(session)) return;
    if (responseTargetRef.current.kind !== "direct") return;
    // Agent-owned sessions always execute through the canonical Server path.
    // Clear only this session's UI selection; global Direct preferences remain
    // untouched for Character-only chats.
    const serverTarget: ChatResponseTarget = { kind: "server" };
    responseTargetRef.current = serverTarget;
    setResponseTarget(serverTarget);
    setEffectiveGeneration(null);
    setLlmSelectionMessage("Agent付きChatではServerモデルを使用します。");
  }, [session?.agent_binding_pending, session?.agent_id, session?.context?.implicit_default_chat_agent_id]);

  if (!streamBufferRef.current) {
    streamBufferRef.current = createStreamBuffer({
      identity: {
        sessionId: sessionId ?? "",
        lifecycleId: 0,
      },
      onPublish: (publication) => {
        if (
          !mountedRef.current ||
          activeGenerationSessionRef.current !== publication.sessionId ||
          getGenerationIdentity()?.lifecycleId !== publication.lifecycleId
        ) {
          return;
        }
        conversationPerformanceDiagnostics.increment(
          "stream",
          "react-publication",
        );
        setStreamContent(publication.text);
      },
    });
  }

  useEffect(() => {
    const stopTrackingController = conversationPerformanceDiagnostics.trackActive(
      "controller",
      "conversation",
    );
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadRequestRef.current += 1;
      llmPreferenceHydrationRef.current += 1;
      streamBufferRef.current?.flush("unmount");
      scheduledRefreshCancelRef.current?.();
      responseRefreshOwnerRef.current = null;
      responseRefreshStartRef.current += 1;
      if (terminalRefreshTimerRef.current) {
        clearTimeout(terminalRefreshTimerRef.current);
        terminalRefreshTimerRef.current = null;
      }
      terminalRefreshTimerStopRef.current?.();
      terminalRefreshTimerStopRef.current = null;
      terminalRefreshCancelFallbackRef.current = false;
      terminalRefreshSequenceRef.current += 1;
      stopTrackingController();
    };
  }, []);

  useEffect(() => {
    return () => {
      scheduledRefreshCancelRef.current?.();
      scheduledRefreshCancelRef.current = null;
      responseRefreshOwnerRef.current = null;
      responseRefreshStartRef.current += 1;
      if (terminalRefreshTimerRef.current) {
        clearTimeout(terminalRefreshTimerRef.current);
        terminalRefreshTimerRef.current = null;
      }
      terminalRefreshTimerStopRef.current?.();
      terminalRefreshTimerStopRef.current = null;
      terminalRefreshCancelFallbackRef.current = false;
      terminalRefreshSequenceRef.current += 1;
    };
  }, [sessionId, authOwner]);

  const sessionKind = useMemo(() => inferSessionKind(session), [session]);
  const effectiveProjectId = session ? session.project_id : selectedProjectId;
  const transportState = buildTransportState({
    isAuthenticated,
    isConnected,
    target: responseTarget.kind,
    connected: networkConnected,
    online: networkOnline,
  });
  const pendingMessages = useMemo(
    () =>
      messages.filter(
        (message) =>
          message.role === "user" &&
          Boolean(message.metadata?.local_only) &&
          (Boolean(message.metadata?.pending) ||
            Boolean(message.metadata?.persistence_error) ||
            message.metadata?.message_state === "direct-failed"),
      ).length,
    [messages],
  );
  pendingMessagesRef.current = pendingMessages;
  const runState = useMemo<ConversationDiagnostics["runState"]>(() => {
    if (pendingPermissions.some((request) => request.status === "pending")) {
      return "permission-required";
    }
    if (jobs.some((job) => job.status === "queued" || job.status === "running")) {
      return "job-running";
    }
    if (activeTool) return "tool-running";
    if (isStreaming) return "streaming";
    if (isWaiting) return "waiting";
    return "idle";
  }, [activeTool, isStreaming, isWaiting, jobs, pendingPermissions]);
  const syncState = pendingMessages > 0 ? "pending-upload" : isWaiting ? "pending-refresh" : "clean";
  const sessionCapabilities = buildSessionCapabilities({
    sessionKind,
    isAuthenticated,
    selectedProjectId: effectiveProjectId,
  });
  const diagnostics: ConversationDiagnostics = {
    userCapability: buildUserCapability(isAuthenticated, userRole),
    sessionKind,
    sessionCapabilities,
    connectionCapability: buildConnectionCapability({
      isAuthenticated,
      isConnected,
      target: responseTarget.kind,
      connected: networkConnected,
      online: networkOnline,
      serverReachable: networkServerReachable,
    }),
    transportState,
    runState,
    syncState,
    activeTool,
    activityMessage,
    pendingMessages,
    lastRefreshAt,
    serverCheckedAt: networkServerCheckedAt,
  };
  const commands = buildCommandRegistry({
    isAuthenticated,
    sessionKind,
    capabilities: sessionCapabilities,
    transportState,
    runState,
    selectedProjectId: effectiveProjectId,
  });
  const visibleMessages = useMemo(
    () => selectVisibleMessages(messages, branchSelections),
    [branchSelections, messages],
  );
  const agentCatalogScope = useMemo(
    () => ({
      // A local/offline session is not yet an ACL-visible server session;
      // use the project catalog so new offline chats retain first choices.
      sessionId: session && !session.is_local_only ? session.id : null,
      projectId: effectiveProjectId ?? null,
    }),
    [effectiveProjectId, session?.id, session?.is_local_only],
  );

  const refreshAgentCatalog = useCallback(async () => {
    if (!isAuthenticated) {
      setAgentCatalog([]);
      return;
    }
    // Keep older test/adaptor repository shims compatible while the Agent
    // catalog capability rolls out independently from core Chat transport.
    if (typeof conversationsRepo.listAgents !== "function") return;
    const requestId = ++agentCatalogRequestRef.current;
    setAgentCatalogLoading(true);
    try {
      const acceptedScope = await readConversationRefreshScope();
      const acceptedKey = JSON.stringify([
        acceptedScope.auth,
        acceptedScope.server,
        agentCatalogScope,
      ]);
      const agents = await conversationsRepo.listAgents({
        forceRefresh: true,
        ...agentCatalogScope,
      });
      const currentScope = await readConversationRefreshScope();
      const currentKey = JSON.stringify([
        currentScope.auth,
        currentScope.server,
        agentCatalogScope,
      ]);
      if (
        mountedRef.current &&
        requestId === agentCatalogRequestRef.current &&
        currentKey === acceptedKey
      ) {
        setAgentCatalog(agents);
      }
    } finally {
      if (mountedRef.current) setAgentCatalogLoading(false);
    }
  }, [agentCatalogScope, isAuthenticated]);

  useEffect(() => {
    const requestId = ++agentCatalogRequestRef.current;
    let active = true;
    // Clear UI candidates at every auth/server/scope transition. The bound
    // session display is carried separately by session.agent_display_name.
    setAgentCatalog([]);
    if (!isAuthenticated) {
      setAgentCatalog([]);
      setAgentCatalogLoading(false);
      return () => {
        active = false;
      };
    }
    if (typeof conversationsRepo.listAgents !== "function") {
      setAgentCatalog([]);
      setAgentCatalogLoading(false);
      return () => {
        active = false;
      };
    }
    setAgentCatalogLoading(true);
    void (async () => {
      const acceptedScope = await readConversationRefreshScope();
      const acceptedKey = JSON.stringify([
        acceptedScope.auth,
        acceptedScope.server,
        agentCatalogScope,
      ]);
      const agents = await conversationsRepo.listAgents({
        ...agentCatalogScope,
      });
      const currentScope = await readConversationRefreshScope();
      const currentKey = JSON.stringify([
        currentScope.auth,
        currentScope.server,
        agentCatalogScope,
      ]);
      if (
        active &&
        mountedRef.current &&
        requestId === agentCatalogRequestRef.current &&
        currentKey === acceptedKey
      ) {
        setAgentCatalog(agents);
      }
    })()
      .catch(() => undefined)
      .finally(() => {
        if (active && mountedRef.current) setAgentCatalogLoading(false);
      });
    return () => {
      active = false;
    };
  }, [agentCatalogScope, authOwner, isAuthenticated, networkServerCheckedAt]);

  const loadAgentRun = useCallback(
    (runId: string) => {
      const requestedSessionId = sessionId;
      const isCurrentSession = () =>
        mountedRef.current &&
        activeGenerationSessionRef.current === requestedSessionId;
      setAgentRuns((current) => ({ ...current, [runId]: null }));
      setAgentRunErrors((current) => ({ ...current, [runId]: false }));
      void chatApi
        .getAgentRun(runId)
        .then((run) => {
          if (isCurrentSession()) {
            setAgentRuns((current) => ({ ...current, [runId]: run }));
          }
        })
        .catch(() => {
          if (isCurrentSession()) {
            setAgentRunErrors((current) => ({ ...current, [runId]: true }));
          }
        });
    },
    [sessionId],
  );

  const retryAgentRun = useCallback(
    (runId: string) => loadAgentRun(runId),
    [loadAgentRun],
  );

  useEffect(() => {
    // Completed replies persist only the AgentRun identity. Hydrate a bounded
    // recent set so the row can derive its Work link from the ACL-scoped run
    // projection; older/missing runs stay invisible rather than guessed.
    const runIds = [
      ...new Set(
        visibleMessages
          .filter(
            (message) =>
              message.role === "assistant" &&
              typeof message.metadata?.agent_run_id === "string",
          )
          .map((message) => String(message.metadata?.agent_run_id ?? "").trim())
          .filter(Boolean),
      ),
    ].slice(-64);
    for (const runId of runIds) {
      if (agentRuns[runId] !== undefined) continue;
      loadAgentRun(runId);
    }
  }, [agentRuns, loadAgentRun, visibleMessages]);
  const pendingPermissionEvents = useMemo(
    () => pendingPermissions.filter((request) => request.status === "pending"),
    [pendingPermissions],
  );
  const timeline = useConversationDurableTimeline({
    messages: visibleMessages,
    permissions: pendingPermissionEvents,
    jobs,
    activeTool,
    activityMessage,
  });

  useEffect(() => {
    if (!sessionId || pendingMessages === 0 || !networkServerCheckedAt) return;
    let cancelled = false;
    void conversationsRepo.listMessagesLocal(sessionId).then((localMessages) => {
      if (!cancelled && mountedRef.current) {
        setMessages((current) =>
          areConversationMessagesEqual(current, localMessages)
            ? current
            : localMessages,
        );
      }
    });
    return () => {
      cancelled = true;
    };
  }, [networkServerCheckedAt, pendingMessages, sessionId]);

  const applyGeneratedTitle = useCallback(
    async (
      targetSessionId: string,
      title: string,
      source: "llm" | "fallback",
      syncServer = false,
    ) => {
      if (manuallyRenamedSessionIdsRef.current.has(targetSessionId)) return;
      await conversationsRepo.updateTitle(targetSessionId, title, {
        syncServer,
        source,
      });
      if (!mountedRef.current || targetSessionId !== sessionId) return;
      setSession((current) =>
        current?.id === targetSessionId ? { ...current, title } : current,
      );
    },
    [sessionId],
  );

  const maybeGenerateLocalTitle = useCallback(
    async (
      targetSession: ConversationSession,
      titleMessages: ConversationMessage[],
      settings: MobileLlmSettings,
    ) => {
      if (
        !shouldGenerateConversationTitle(targetSession, titleMessages) ||
        titleGenerationInFlightRef.current.has(targetSession.id)
      ) {
        return;
      }
      const prompt = buildConversationTitlePrompt(titleMessages);
      if (!prompt) return;
      titleGenerationInFlightRef.current.add(targetSession.id);
      try {
        let titleApplied = false;
        try {
          const reply = await generateMobileLlmReply(settings, [], prompt);
          const generatedTitle = cleanGeneratedConversationTitle(reply.content);
          if (generatedTitle) {
            await applyGeneratedTitle(
              targetSession.id,
              generatedTitle,
              "llm",
              Boolean(targetSession.user_id && !targetSession.is_local_only),
            );
            titleApplied = true;
          }
        } catch {
          // タイトル生成・保存失敗は会話本文の成功を壊さない。
        }
        if (!titleApplied) {
          const fallbackTitle =
            buildReplaceableConversationFallbackTitle(titleMessages);
          if (fallbackTitle) {
            try {
              await applyGeneratedTitle(
                targetSession.id,
                fallbackTitle,
                "fallback",
                Boolean(targetSession.user_id && !targetSession.is_local_only),
              );
            } catch {
              // fallback titleの保存失敗も会話本文の成功を壊さない。
            }
          }
        }
        // 後続送信ではfallback titleを置換対象として再試行できる。
      } finally {
        titleGenerationInFlightRef.current.delete(targetSession.id);
      }
    },
    [applyGeneratedTitle],
  );

  const maybeGenerateServerTitle = useCallback(
    async (
      targetSession: ConversationSession,
      titleMessages: ConversationMessage[],
    ) => {
      if (
        !targetSession.user_id || targetSession.is_local_only ||
        !shouldGenerateConversationTitle(targetSession, titleMessages) ||
        titleGenerationInFlightRef.current.has(targetSession.id)
      ) {
        return;
      }
      titleGenerationInFlightRef.current.add(targetSession.id);
      try {
        const result = await chatApi.generateSessionTitle(targetSession.id);
        if (result.title) {
          await applyGeneratedTitle(
            targetSession.id,
            result.title,
            result.source === "fallback" ? "fallback" : "llm",
          );
        }
      } catch {
        // WebSocketイベントでも回収できるため、明示生成失敗は非致命。
      } finally {
        titleGenerationInFlightRef.current.delete(targetSession.id);
      }
    },
    [applyGeneratedTitle],
  );

  const load = useCallback(async () => {
    if (!sessionId) return;
    const requestId = ++loadRequestRef.current;
    const isCurrentRequest = () =>
      mountedRef.current && requestId === loadRequestRef.current &&
      activeGenerationSessionRef.current === sessionId && authOwnerRef.current === authOwner;
    setLoading(true);
    setError(null);
    try {
      const scope = await readConversationRefreshScope();
      if (!isCurrentRequest()) return;
      const isCurrentScope = async () => {
        if (!(await isConversationRefreshScopeCurrent(scope))) {
          if (isCurrentRequest()) {
            setError("接続先またはアカウントが変わりました。会話を再読込してください。");
            setLoading(false);
          }
          return false;
        }
        return isCurrentRequest();
      };
      const {
        sessionId: effectiveSessionId, session: localSession, messages: localMessages,
      } = await loadConversationLocalData(sessionId);
      if (!(await isCurrentScope())) return;
      setSession(localSession);
      setMessages(localMessages);
      if (effectiveSessionId !== sessionId) {
        onSessionPromotedRef.current?.(effectiveSessionId);
      }

      const hasLocalData = Boolean(localSession) || localMessages.length > 0;
      if (hasLocalData || !isAuthenticated) {
        setLoading(false);
      }
      if (!isAuthenticated) return;

      // Opening a session acknowledges any completed App-agent response.
      void conversationsRepo.markSessionRead(effectiveSessionId);

      // 新規チャットは端末内で先に作る。local-only IDへresumeSessionを投げると、
      // 画面表示直後に不要なサーバー待ちと404を発生させるため、送信時の昇格へ委ねる。
      if (localSession && (!localSession.user_id || localSession.is_local_only)) return;

      const refreshRemote = async () => {
        try {
          // resumeはsession metadataだけを回収する。message payloadはSQLiteの
          // cursorを正本にしたfull/delta endpointへ一本化する。
          if (!(await isCurrentScope())) return;
          const remote = await loadConversationRemoteData(effectiveSessionId);
          if (!(await isCurrentScope())) return;
          setSession(remote.session);
          setMessages((current) =>
            areConversationMessagesEqual(current, remote.messages)
              ? current
              : remote.messages,
          );
          setLastRefreshAt(new Date().toISOString());
          setLoading(false);
          void maybeGenerateServerTitle(remote.session, remote.messages);
        } catch (refreshError) {
          if (!isCurrentRequest()) return;
          if (isLikelyConnectivityFailure(refreshError)) {
            useNetworkStore.getState().setServerReachable(false);
          }
          if (!hasLocalData) {
            setError("会話セッションを表示できませんでした。");
          }
          setLoading(false);
        }
      };

      if (hasLocalData) {
        void refreshRemote();
      } else {
        await refreshRemote();
      }
    } catch (loadError) {
      if (!isCurrentRequest()) return;
      setError(loadError instanceof Error ? loadError.message : "会話を読み込めませんでした。");
      setLoading(false);
    } finally {
      // A scope mismatch may not trigger another route render (server settings
      // can change independently). Never leave that current view loading.
      if (isCurrentRequest()) setLoading(false);
    }
  }, [authOwner, isAuthenticated, maybeGenerateServerTitle, sessionId]);

  const isCurrentResponseOwner = useCallback((owner: ResponseRefreshOwner) =>
    mountedRef.current && focusedRef.current &&
    responseRefreshOwnerRef.current === owner &&
    focusEpochRef.current === owner.focusEpoch &&
    loadRequestRef.current === owner.requestId &&
    activeGenerationSessionRef.current === owner.sourceSessionId &&
    authOwnerRef.current === owner.authOwner,
  []);

  const refreshFromServer = useCallback((
    targetSessionId?: string,
    owner?: ResponseRefreshOwner,
  ) => {
    const requestedSessionId = targetSessionId ?? sessionId;
    const sourceSessionId = owner?.sourceSessionId ?? sessionId;
    const requestId = owner?.requestId ?? loadRequestRef.current;
    const runtimeEpoch = owner?.focusEpoch ?? focusEpochRef.current;
    const requestedAuthOwner = owner?.authOwner ?? authOwner;
    const isCurrentRequest = () =>
      mountedRef.current && focusedRef.current &&
      requestId === loadRequestRef.current &&
      focusEpochRef.current === runtimeEpoch &&
      authOwnerRef.current === requestedAuthOwner &&
      activeGenerationSessionRef.current === sourceSessionId &&
      (!owner || isCurrentResponseOwner(owner));
    if (!isCurrentRequest()) return Promise.resolve();
    const existing = refreshFlightRef.current;
    if (
      existing && existing.sessionId === requestedSessionId &&
      existing.requestId === requestId && existing.focusEpoch === runtimeEpoch &&
      existing.authOwner === requestedAuthOwner && existing.owner === owner
    ) return existing.promise;

    const flight = (async () => {
      const scope = owner?.scope ?? await readConversationRefreshScope();
      if (!isCurrentRequest() || !(await isConversationRefreshScopeCurrent(scope)) || !isCurrentRequest()) return;
      if (!requestedSessionId || !isAuthenticated) {
        if (requestedSessionId) {
          const localMessages = await conversationsRepo.listMessagesLocal(requestedSessionId);
          if (await isConversationRefreshScopeCurrent(scope) && isCurrentRequest()) {
            setMessages((current) => areConversationMessagesEqual(current, localMessages) ? current : localMessages);
          }
        }
        return;
      }
      try {
        const [refreshResult, localSession] = await Promise.all([
          conversationsRepo.refreshMessagesDetailed(requestedSessionId),
          conversationsRepo.getSessionLocal(requestedSessionId),
        ]);
        if (!(await isConversationRefreshScopeCurrent(scope)) || !isCurrentRequest()) return;
        const localMessages = refreshResult.messages;
        const messagesChanged = !areConversationMessagesEqual(messagesStateRef.current, localMessages);
        const sessionChanged = !areConversationSessionsEqual(sessionStateRef.current, localSession);
        if (messagesChanged) setMessages(localMessages);
        if (sessionChanged) setSession(localSession);
        if (messagesChanged || sessionChanged) setLastRefreshAt(new Date().toISOString());
        if (localMessages.some((message) => message.role === "user" && !message.metadata?.local_only) &&
            !localMessages.some((message) => message.role === "user" && message.metadata?.pending)) {
          setError((current) => clearResolvedServerPendingError(current));
        }
        if (localSession) void maybeGenerateServerTitle(localSession, localMessages);
      } catch (refreshError) {
        if (isCurrentRequest() && await isConversationRefreshScopeCurrent(scope) && isCurrentRequest() && isLikelyConnectivityFailure(refreshError)) {
          useNetworkStore.getState().setServerReachable(false);
        }
        throw refreshError;
      }
    })();
    let trackedFlight: Promise<void>;
    trackedFlight = flight.finally(() => {
      if (refreshFlightRef.current?.promise === trackedFlight) refreshFlightRef.current = null;
    });
    refreshFlightRef.current = {
      sessionId: requestedSessionId, requestId, focusEpoch: runtimeEpoch,
      authOwner: requestedAuthOwner, owner, promise: trackedFlight,
    };
    return trackedFlight;
  }, [authOwner, isAuthenticated, isCurrentResponseOwner, maybeGenerateServerTitle, sessionId]);

  const upsertServerMessage = useCallback((message: ConversationMessage) => {
    setMessages((current) => {
      const index = current.findIndex((candidate) => candidate.id === message.id);
      if (index < 0) return [...current, message];
      return current.map((candidate) =>
        candidate.id === message.id ? message : candidate,
      );
    });
  }, []);

  const preserveFailedCancelledMessage = useCallback(
    async (
      targetSessionId: string,
      content: string,
      agentRunId?: string,
      stopOperationKey?: string,
    ) => {
      const stopKey = `${targetSessionId}:${
        stopOperationKey || agentRunId || "unknown-run"
      }`;
      let flight = failedCancelledMessageFlightsRef.current.get(stopKey);
      if (!flight) {
        flight = (async () => {
          const existing = (
            await conversationsRepo.listMessagesLocal(targetSessionId)
          ).find(
            (message) =>
              message.metadata?.cancelled_stop_key === stopKey,
          );
          if (existing) return existing;
          return conversationsRepo.appendLocalMessage(
            targetSessionId,
            "assistant",
            content,
            {
              agent_run_id: agentRunId || undefined,
              generation_status: "cancelled",
              partial: true,
              persistence_failed: true,
              local_only: true,
              cancelled_stop_key: stopKey,
            },
          );
        })();
        failedCancelledMessageFlightsRef.current.set(stopKey, flight);
      }
      try {
        upsertServerMessage(await flight);
      } finally {
        if (failedCancelledMessageFlightsRef.current.get(stopKey) === flight) {
          failedCancelledMessageFlightsRef.current.delete(stopKey);
        }
      }
    },
    [upsertServerMessage],
  );

  const finalizeStream = useCallback(
    (
      reason: "terminal" | "cancel" | "error",
      expectedIdentity?: GenerationIdentity,
    ) => {
      const identity = expectedIdentity ?? getGenerationIdentity();
      if (!identity) return streamBufferRef.current?.snapshot().text ?? "";
      return (
        streamBufferRef.current?.finalize(
          {
            sessionId: identity.sessionId,
            lifecycleId: identity.lifecycleId,
          },
          reason,
        ) ?? streamBufferRef.current?.snapshot().text ?? ""
      );
    },
    [getGenerationIdentity],
  );

  const clearServerGenerationState = useCallback((
    reason: "terminal" | "cancel" | "error" = "terminal",
    expectedIdentity?: GenerationIdentity,
  ) => {
    if (expectedIdentity) {
      const current = getGenerationIdentity();
      if (
        !current ||
        current.sessionId !== expectedIdentity.sessionId ||
        current.lifecycleId !== expectedIdentity.lifecycleId ||
        current.requestId !== expectedIdentity.requestId
      ) {
        return;
      }
    }
    finalizeStream(reason, expectedIdentity);
    completeServerGeneration(expectedIdentity);
    setIsStreaming(false);
    setIsWaiting(false);
    setActiveTool(null);
    setActivityMessage(null);
    setStreamContent("");
  }, [completeServerGeneration, finalizeStream, getGenerationIdentity]);

  const restoreServerGenerationState = useCallback(async (targetSessionId?: string, owner?: ResponseRefreshOwner) => {
    const requestedSessionId = targetSessionId ?? sessionId;
    if (!requestedSessionId || !isAuthenticated) return;
    const runtimeEpoch = focusEpochRef.current;
    const requestGeneration = ++generationLifecycleRef.current;
    const isCurrentRequest = () => mountedRef.current && focusedRef.current &&
      focusEpochRef.current === runtimeEpoch && authOwnerRef.current === authOwner &&
      activeGenerationSessionRef.current === requestedSessionId &&
      generationLifecycleRef.current === requestGeneration &&
      (!owner || isCurrentResponseOwner(owner));
    if (!isCurrentRequest()) return;
    const scope = owner?.scope ?? await readConversationRefreshScope();
    if (!(await isConversationRefreshScopeCurrent(scope)) || !isCurrentRequest()) return;
    const requestedSession =
      requestedSessionId === sessionId
        ? session
        : await conversationsRepo.getSessionLocal(requestedSessionId).catch(
            () => null,
          );
    if (!requestedSession?.user_id || requestedSession.is_local_only) return;
    if (!isCurrentRequest()) return;
    try {
      const status = await chatApi.getGenerationStatus(requestedSessionId);
      if (!(await isConversationRefreshScopeCurrent(scope)) || !isCurrentRequest()) {
        return;
      }
      if (!status.running) {
        clearServerGenerationState();
        return;
      }
      const waiting = status.status === "queued" || status.status === "waiting";
      const identity = beginServerGeneration(
        requestedSessionId,
        status.agent_run_id ?? `status-${requestGeneration}`,
      );
      if (!identity) return;
      generationEventGateRef.current.bindTransportId(
        status.agent_run_id,
        identity,
      );
      streamBufferRef.current?.switchIdentity({
        sessionId: identity.sessionId,
        lifecycleId: identity.lifecycleId,
      });
      if (!waiting && !markServerGenerationStreaming()) return;
      setIsWaiting(waiting);
      setIsStreaming(!waiting);
      setActiveTool(status.active_tool ?? null);
      setActivityMessage(status.message ?? "応答を生成しています...");
    } catch {
      // WebSocketの後続イベントで復元できるため、状態取得失敗は非致命。
    }
  }, [
    authOwner,
    isCurrentResponseOwner,
    clearServerGenerationState,
    beginServerGeneration,
    isAuthenticated,
    markServerGenerationStreaming,
    session,
    sessionId,
  ]);

  const stopGeneration = useCallback(async () => {
    if (!sessionId || !serverGenerationActive) return;
    generationRestoreEpochRef.current += 1;
    generationLifecycleRef.current += 1;
    const stoppingIdentity = markServerGenerationCancelling();
    if (!stoppingIdentity) return;
    const isCurrentStop = () => {
      const current = getGenerationIdentity();
      return Boolean(
        current &&
        current.sessionId === stoppingIdentity.sessionId &&
        current.lifecycleId === stoppingIdentity.lifecycleId &&
        current.requestId === stoppingIdentity.requestId,
      );
    };
    setError(null);
    const sentOverWebSocket = wsRef.current.stopGeneration();
    try {
      if (sentOverWebSocket) {
        await new Promise<void>((resolve) => setTimeout(resolve, 1_000));
        try {
          const status = await chatApi.getGenerationStatus(sessionId);
          if (!status.running) {
            await refreshFromServer().catch(() => undefined);
            clearServerGenerationState("terminal", stoppingIdentity);
            return;
          }
        } catch {
          // WebSocket停止の確認に失敗した場合はREST停止へフォールバックする。
        }
      }
      const result = await chatApi.stopGeneration(sessionId);
      const savedMessages =
        result.messages ?? (result.message ? [result.message] : []);
      for (const message of savedMessages) {
        upsertServerMessage(message);
      }
      await refreshFromServer().catch(() => undefined);
      if (result.status === "cancellation_pending") {
        if (!isCurrentStop()) return;
        setIsWaiting(true);
        setIsStreaming(false);
        setActiveTool(null);
        setActivityMessage("停止処理を継続しています…");
        return;
      }
      const failedRunIds = result.persistence_failed_run_ids ?? [];
      const failedBufferRunId =
        failedRunIds.length === 1
          ? failedRunIds[0]
          : failedRunIds.length > 1
            ? undefined
            : (result.agent_run_id ?? undefined);
      const failedBufferKey =
        failedRunIds.length > 0
          ? [...failedRunIds].sort().join("-")
          : (failedBufferRunId ?? "unknown-run");
      const shouldPreserveLiveBuffer =
        isCurrentStop() &&
        result.persistence_failed &&
        Boolean(streamBufferRef.current?.snapshot().text.trim());
      if (shouldPreserveLiveBuffer) {
        await preserveFailedCancelledMessage(
          sessionId,
          streamBufferRef.current?.snapshot().text ?? "",
          failedBufferRunId,
          failedBufferKey,
        );
      }
      if (result.persistence_failed && isCurrentStop()) {
        setError("停止しましたが、一部の途中応答を保存できませんでした。");
      }
    } catch (stopError) {
      try {
        const status = await chatApi.getGenerationStatus(sessionId);
        await refreshFromServer().catch(() => undefined);
        if (!status.running) {
          clearServerGenerationState("terminal", stoppingIdentity);
          return;
        }
      } catch {
        // 元の停止エラーを表示する。
      }
      if (isCurrentStop()) {
        setError(errorTextOf(stopError, "応答生成を停止できませんでした。"));
      }
      return;
    }
    clearServerGenerationState("cancel", stoppingIdentity);
  }, [
    clearServerGenerationState,
    getGenerationIdentity,
    markServerGenerationCancelling,
    preserveFailedCancelledMessage,
    refreshFromServer,
    serverGenerationActive,
    sessionId,
    upsertServerMessage,
  ]);

  useEffect(() => {
    generationLifecycleRef.current += 1;
    const lifecycleId = generationLifecycleRef.current;
    streamBufferRef.current?.switchIdentity({
      sessionId: sessionId ?? "",
      lifecycleId,
    });
    generationEventGateRef.current.reset();
    activateGenerationSession(sessionId ?? "");
    jobPollingLifecycleRef.current += 1;
    for (const poller of Object.values(jobPollersRef.current)) {
      clearInterval(poller);
    }
    for (const stopTracking of Object.values(jobPollerStopsRef.current)) {
      stopTracking();
    }
    jobPollersRef.current = {};
    jobPollerStopsRef.current = {};
    jobPollFlightsRef.current.clear();
    clearServerGenerationState();
    setAiState(null);
    setJobs([]);
    setAgentRuns({});
    setAgentRunErrors({});
  }, [activateGenerationSession, clearServerGenerationState, sessionId]);

  const cancelScheduledRefresh = useCallback(() => {
    scheduledRefreshCancelRef.current?.();
    scheduledRefreshCancelRef.current = null;
    responseRefreshOwnerRef.current = null;
    responseRefreshStartRef.current += 1;
    terminalRefreshCancelFallbackRef.current = false;
    terminalRefreshSequenceRef.current += 1;
  }, []);

  const scheduleTerminalRefresh = useCallback(
    (delay = 350, cancelFallbackOnSuccess = false) => {
      if (!focusedRef.current) return;
      if (cancelFallbackOnSuccess) {
        terminalRefreshCancelFallbackRef.current = true;
      }
      const scheduleSequence = ++terminalRefreshSequenceRef.current;
      if (terminalRefreshTimerRef.current) {
        clearTimeout(terminalRefreshTimerRef.current);
      }
      terminalRefreshTimerStopRef.current?.();
      terminalRefreshTimerStopRef.current =
        conversationPerformanceDiagnostics.trackActive(
          "timer",
          "conversation-terminal-refresh",
        );
      terminalRefreshTimerRef.current = setTimeout(() => {
        terminalRefreshTimerRef.current = null;
        terminalRefreshTimerStopRef.current?.();
        terminalRefreshTimerStopRef.current = null;
        if (!focusedRef.current) return;
        const shouldCancelFallback = terminalRefreshCancelFallbackRef.current;
        terminalRefreshCancelFallbackRef.current = false;
        void refreshFromServer()
          .then(() => {
            if (
              shouldCancelFallback &&
              terminalRefreshSequenceRef.current === scheduleSequence
            ) {
              cancelScheduledRefresh();
            }
          })
          .catch(() => undefined);
      }, delay);
    },
    [cancelScheduledRefresh, refreshFromServer],
  );

  const scheduleRefresh = useCallback((
    targetSessionId = sessionId,
    acceptedScope?: ConversationRefreshScope,
  ) => {
    if (!targetSessionId || !sessionId || !focusedRef.current ||
        activeGenerationSessionRef.current !== sessionId || authOwnerRef.current !== authOwner) return;
    cancelScheduledRefresh();
    const start = responseRefreshStartRef.current;
    const requestId = loadRequestRef.current;
    const runtimeEpoch = focusEpochRef.current;
    void (async () => {
      const scope = acceptedScope ?? await readConversationRefreshScope();
      if (responseRefreshStartRef.current !== start) return;
      const owner: ResponseRefreshOwner = {
        sourceSessionId: sessionId, remoteSessionId: targetSessionId,
        requestId, focusEpoch: runtimeEpoch, scope, authOwner,
      };
      responseRefreshOwnerRef.current = owner;
      if (!(await isConversationRefreshScopeCurrent(scope)) || !isCurrentResponseOwner(owner)) return;
      const restoreEpoch = generationRestoreEpochRef.current;
      let reconciliationFlight: Promise<void> | null = null;
      scheduledRefreshCancelRef.current = startResponseReconciliation({
        isCurrent: () => isCurrentResponseOwner(owner),
        delays: [0, ...SERVER_RESPONSE_REFRESH_DELAYS_MS],
        trackTimer: () => conversationPerformanceDiagnostics.trackActive("timer", "conversation-refresh"),
        refresh: () => {
          if (reconciliationFlight) return reconciliationFlight;
          reconciliationFlight = (async () => {
            await refreshFromServer(owner.remoteSessionId, owner);
            // Stop cancels generation recovery, not durable-history reads.
            if (isCurrentResponseOwner(owner) && generationRestoreEpochRef.current === restoreEpoch) {
              await restoreServerGenerationState(owner.remoteSessionId, owner);
            }
          })().finally(() => { reconciliationFlight = null; });
          return reconciliationFlight;
        },
      });
    })().catch(() => undefined);
  }, [authOwner, cancelScheduledRefresh, isCurrentResponseOwner, refreshFromServer, restoreServerGenerationState, sessionId]);

  const recoverFocusedRuntime = useCallback(() => {
    // A promoted route may keep the same navigation focus epoch. Every new
    // owner needs its own read-only cadence even when no socket reconnects.
    scheduleRefresh();
  }, [scheduleRefresh]);

  const stopBlurredRuntime = useCallback(() => {
    cancelScheduledRefresh();
    if (terminalRefreshTimerRef.current) {
      clearTimeout(terminalRefreshTimerRef.current);
      terminalRefreshTimerRef.current = null;
    }
    terminalRefreshTimerStopRef.current?.();
    terminalRefreshTimerStopRef.current = null;
    jobPollingLifecycleRef.current += 1;
    for (const poller of Object.values(jobPollersRef.current)) {
      clearInterval(poller);
    }
    for (const stopTracking of Object.values(jobPollerStopsRef.current)) {
      stopTracking();
    }
    jobPollersRef.current = {};
    jobPollerStopsRef.current = {};
    jobPollFlightsRef.current.clear();
  }, [cancelScheduledRefresh]);

  useConversationFocusRecovery({
    enabled: Boolean(!loading && isAuthenticated && sessionId && session?.id === sessionId && session.user_id && !session.is_local_only),
    recoveryKey: JSON.stringify([sessionId, authOwner]),
    focusEpoch,
    isFocused,
    onRecover: recoverFocusedRuntime,
    onBlur: stopBlurredRuntime,
  });

  const persistLlmPreferences = useCallback(
    (patch: Partial<ChatLlmPreferences>) => {
      if (
        disableLlmPreferencePersistence
      ) return;
      const scope = llmPreferenceScopeRef.current;
      if (!scope) return;
      const next: ChatLlmPreferences = {
        ...llmPreferencesRef.current,
        ...patch,
        version: 1,
        updatedAt: Date.now(),
      };
      llmPreferencesRef.current = next;
      void writeChatLlmPreferences(scope, next).catch(() => {
        if (llmPreferenceScopeRef.current !== scope || !mountedRef.current) return;
        setLlmModeSyncStatus("unsynced");
        setLlmSelectionMessage(
          "選択を端末へ保存できませんでした。アプリを閉じる前に再試行してください。",
        );
      });
    },
    [disableLlmPreferencePersistence],
  );

  const refreshResponseModelOptionsForScope = useCallback(
    async (scope: string, force = false) => {
      const canApplyResult = () =>
        mountedRef.current &&
        llmPreferenceScopeRef.current === scope &&
        !disableLlmPreferencePersistence;
      if (
        !mountedRef.current ||
        !isAuthenticated ||
        disableLlmPreferencePersistence
      ) return;
      if (force || responseModelOptionsRef.current.length === 0) {
        setResponseModelOptionsLoading(true);
      }
      try {
        const catalog = await (force
          ? refreshLlmModelCatalog(scope)
          : getCachedLlmModelCatalog(scope));
        if (!canApplyResult()) return;

        const savedTarget = responseTargetRef.current.kind === "server"
          ? responseTargetRef.current.responseModel
          : undefined;
        const options = buildResponseModelOptions(catalog, savedTarget);
        responseModelOptionsRef.current = options;
        setResponseModelOptions(options);

        const normalized = normalizeTargetAgainstServerOptions(
          responseTargetRef.current,
          options,
        );
        if (normalized.target !== responseTargetRef.current) {
          responseTargetRef.current = normalized.target;
          setResponseTarget(normalized.target);
        }
        if (normalized.message) {
          setLlmSelectionMessage(normalized.message);
        } else if (
          llmSelectionMessageRef.current === MODEL_CATALOG_REFRESH_FAILURE_MESSAGE
        ) {
          setLlmSelectionMessage(null);
        }
        persistLlmPreferences({
          responseModelOptions: options,
          responseTarget: normalized.target,
        });
      } catch {
        // offline/timeoutでもcache候補と現在の選択を消さない。次回の
        // 明示更新で同じIDを再評価できるよう、状態だけ通知する。
        if (canApplyResult()) {
          setLlmSelectionMessage(MODEL_CATALOG_REFRESH_FAILURE_MESSAGE);
        }
      } finally {
        if (
          mountedRef.current &&
          llmPreferenceScopeRef.current === scope
        ) {
          setResponseModelOptionsLoading(false);
        }
      }
    },
    [
      disableLlmPreferencePersistence,
      isAuthenticated,
      persistLlmPreferences,
    ],
  );

  const refreshResponseModelOptions = useCallback(async () => {
    if (!isAuthenticated) return;
    const scope =
      llmPreferenceScopeRef.current ??
      (await resolveCurrentChatLlmPreferenceScope(
        userId ? `auth:${userId}` : undefined,
      ));
    await refreshResponseModelOptionsForScope(scope, true);
  }, [isAuthenticated, refreshResponseModelOptionsForScope, userId]);

  const changeResponseTarget = useCallback(
    (value: ChatResponseTarget) => {
      const normalized = normalizeResponseTarget(value);
      const blockedDirect = sessionAgentRequiresServer(session) && normalized.kind === "direct";
      const target = blockedDirect
        ? { kind: "server" } as const
        : normalized;
      if (blockedDirect) {
        setLlmSelectionMessage("Agent付きChatではServerモデルを使用します。");
      }
      responseTargetRef.current = target;
      setResponseTarget(target);
      // 次の応答モデルを変更したら、前回生成の実効route表示を一旦外し、
      // 新しい選択をheaderへ戻す。
      setEffectiveGeneration(null);
      setLlmSelectionMessage(null);
      if (!blockedDirect) persistLlmPreferences({ responseTarget: target });
    },
    [persistLlmPreferences, session],
  );

  const selectedServerEffort = useMemo(
    () => resolveServerModelEffort(responseTarget, responseModelOptions),
    [responseTarget, responseModelOptions],
  );
  const changeLlmMode = useCallback((mode: string) => {
    const selected = resolveServerModelEffort(responseTargetRef.current, responseModelOptionsRef.current);
    if (!selected.model || !selected.options.includes(mode)) return;
    changeResponseTarget({ kind: "server", responseModel: {
      provider: selected.model.provider,
      model: selected.model.model,
      reasoning_effort: mode,
    } });
    setLlmModeSyncStatus("idle");
  }, [changeResponseTarget]);
  const refreshLlmMode = refreshResponseModelOptions;

  const refreshSkillCommands = useCallback(async () => {
    if (!isAuthenticated) {
      setSkillCommands([]);
      return;
    }
    try {
      setSkillCommands(
        await getCachedSkillSlashCommands(
          effectiveProjectId,
          llmPreferenceScopeRef.current ?? undefined,
        ),
      );
    } catch {
      setSkillCommands([]);
    }
  }, [effectiveProjectId, isAuthenticated]);

  const changeCharacter = useCallback(
    async (slug: string) => {
      if (!sessionId || !session) {
        throw new Error("会話セッションの読み込み完了後に変更できます。");
      }
      const availability = getCharacterChangeAvailability(
        session,
        runState,
        pendingMessages,
      );
      if (!availability.allowed) throw new Error(availability.reason);
      if (
        !tryStartConversationOperation(
          exclusiveOperationRef,
          "character-update",
        )
      ) {
        throw new Error(
          "送信・同期または別のキャラクター変更が完了してから再試行してください。",
        );
      }
      try {
        const updated = await conversationsRepo.updateCharacter(sessionId, slug);
        if (mountedRef.current) setSession(updated);
      } finally {
        finishConversationOperation(
          exclusiveOperationRef,
          "character-update",
        );
      }
    },
    [pendingMessages, runState, session, sessionId],
  );

  const changeAgent = useCallback(
    async (agentId: string | null) => {
      if (!sessionId || !session) {
        throw new Error("会話セッションの読み込み完了後にAgentを変更できます。");
      }
      if (session.is_group_chat) {
        throw new Error("グループチャットにはprimary Agentを紐付けできません。既存の参加Agentを使用します。");
      }
      if (runState !== "idle" || pendingMessages > 0) {
        throw new Error("未送信メッセージの処理と応答の生成・送信が完了してからAgentを変更してください。");
      }
      if (!tryStartConversationOperation(exclusiveOperationRef, "agent-update")) {
        throw new Error("別の会話操作が完了してからAgentを変更してください。");
      }
      try {
        const updated = await conversationsRepo.bindAgent(sessionId, agentId);
        if (mountedRef.current) setSession(updated);
      } catch (error) {
        // The repository refreshes canonical session metadata on a stale CAS
        // response. Re-read that local projection before surfacing the
        // conflict so the header shows the server Agent without retargeting
        // the queued message snapshot.
        if (error instanceof AgentBindingConflictError) {
          const canonical = await conversationsRepo.getSessionLocal(sessionId).catch(() => null);
          if (
            canonical &&
            mountedRef.current &&
            activeGenerationSessionRef.current === sessionId &&
            authOwnerRef.current === authOwner
          ) {
            setSession(canonical);
          }
        }
        throw error;
      } finally {
        finishConversationOperation(exclusiveOperationRef, "agent-update");
      }
    },
    [authOwner, pendingMessages, runState, session, sessionId],
  );

  const adoptServerAgent = useCallback(async () => {
    if (!sessionId || !session) {
      throw new Error("会話セッションの読み込み完了後にServerのAgentを確認できます。");
    }
    const updated = await conversationsRepo.adoptServerAgentBinding(sessionId);
    if (mountedRef.current) setSession(updated);
  }, [session, sessionId]);

  const updateSessionTitle = useCallback(
    async (nextTitle: string) => {
      if (!sessionId) throw new Error("会話セッションが見つかりません。");
      const normalized = nextTitle.trim();
      if (!normalized) throw new Error("タイトルを入力してください。");
      manuallyRenamedSessionIdsRef.current.add(sessionId);
      try {
        await conversationsRepo.updateTitle(sessionId, normalized, {
          requireServerSuccess: true,
        });
        loadRequestRef.current += 1;
      } catch (error) {
        manuallyRenamedSessionIdsRef.current.delete(sessionId);
        throw error;
      }
      if (mountedRef.current) {
        setSession((current) =>
          current?.id === sessionId
            ? { ...current, title: normalized }
            : current,
        );
      }
    },
    [sessionId],
  );

  const changeProject = useCallback(
    async (projectId: string | null) => {
      if (!sessionId || !session) {
        throw new Error("会話セッションの読み込み完了後に変更できます。");
      }
      if (runState !== "idle" || pendingMessages > 0) {
        throw new Error("送信・同期の完了後にプロジェクトを変更してください。");
      }
      if (session.app_id && projectId && projectId !== session.project_id) {
        const bindings = await appsRepo.listProjectApps(projectId);
        if (!appContextCompatibleWithProject(session.app_id, projectId, bindings)) {
          throw new Error("選択中のAppが有効化されていないProjectには移動できません。");
        }
      }
      if (
        !tryStartConversationOperation(
          exclusiveOperationRef,
          "project-update",
        )
      ) {
        throw new Error("別の会話操作が完了してから再試行してください。");
      }
      try {
        const updated = await conversationsRepo.updateProject(
          sessionId,
          projectId,
        );
        loadRequestRef.current += 1;
        if (mountedRef.current) setSession(updated);
      } finally {
        finishConversationOperation(exclusiveOperationRef, "project-update");
      }
    },
    [pendingMessages, runState, session, sessionId],
  );

  const bindAppContext = useCallback(
    async (context: ChatAppContext | null) => {
      if (!sessionId || !session) {
        throw new Error("会話セッションの読み込み完了後にAppを選択してください。");
      }
      if (runState !== "idle" || pendingMessages > 0) {
        throw new Error("送信・同期の完了後にAppを選択してください。");
      }
      if (!context && (!session.user_id || session.is_local_only)) return;
      const routeKey = appBindingRouteKeyRef.current;
      const updated = await chatRepo.bindAppContext(sessionId, context);
      if (!mountedRef.current || appBindingRouteKeyRef.current !== routeKey) return;
      if (updated.id !== sessionId) onSessionPromoted?.(updated.id);
      setSession(updated);
    },
    [onSessionPromoted, pendingMessages, runState, session, sessionId],
  );

  const steerGeneration = useCallback(
    async (message: string): Promise<GenerationSteerResponse> => {
      if (!sessionId || !serverGenerationActive) {
        throw new Error("生成中のみ指示を追加できます。");
      }
      return chatApi.steerGeneration(sessionId, message, {
        agentRunId: getGenerationIdentity()?.requestId ?? null,
      });
    },
    [getGenerationIdentity, serverGenerationActive, sessionId],
  );

  const groupRespond = useCallback(
    async (message: string, strategy?: string) => {
      if (!sessionId || !session?.is_group_chat) {
        throw new Error("グループチャットのセッションではありません。");
      }
      await chatApi.groupRespond(sessionId, message, strategy);
      await refreshFromServer();
    },
    [refreshFromServer, session?.is_group_chat, sessionId],
  );

  const forkConversation = useCallback(
    async (fromMessageId: string, title?: string | null): Promise<string> => {
      if (!sessionId) {
        throw new Error("フォーク元の会話が見つかりません。");
      }

      const localMessages = await conversationsRepo.listMessagesLocal(sessionId);
      const fromIndex = localMessages.findIndex(
        (message) => message.id === fromMessageId,
      );
      if (fromIndex < 0) {
        throw new Error("フォーク元のメッセージが見つかりません。");
      }

      const sourceMessage = localMessages[fromIndex];
      const canUseServerFork =
        isAuthenticated &&
        !String(sourceMessage.id).startsWith("temp-") &&
        !sourceMessage.metadata?.local_only &&
        !sourceMessage.metadata?.pending;
      if (canUseServerFork) {
        const forked = await chatRepo.forkSession(sessionId, fromMessageId, title);
        return forked.id;
      }

      const sourceSession =
        session ?? (await conversationsRepo.getSessionLocal(sessionId));
      if (!sourceSession) {
        throw new Error("フォーク元の会話が見つかりません。");
      }

      const forked = await conversationsRepo.createLocalSession(
        sourceSession.character_name,
        sourceSession.project_id ?? null,
      );
      const forkTitle =
        title?.trim() ||
        (sourceSession.title
          ? `${sourceSession.title} の分岐`
          : "分岐したチャット");
      await conversationsRepo.updateTitle(forked.id, forkTitle, {
        syncServer: false,
      });

      for (const source of localMessages.slice(0, fromIndex + 1)) {
        const metadata: Record<string, unknown> = {
          ...(source.metadata ?? {}),
          local_only: true,
          pending: false,
          message_state: "persisted",
        };
        delete metadata.persistence_error;
        delete metadata.upload_target_session_id;
        await conversationsRepo.appendLocalMessage(
          forked.id,
          source.role,
          source.content,
          metadata,
        );
      }
      return forked.id;
    },
    [isAuthenticated, session, sessionId],
  );

  const getContextSnapshot = useCallback(
    () => chatRepo.getContextSnapshot(sessionId ?? ""),
    [sessionId],
  );

  const deliverConversationCommand = useCallback(
    async (command: SendConversationCommand, optimistic: ConversationMessage, signal: AbortSignal, acceptedScope: Promise<{ auth: string; server: string }>) => {
      await backgroundFlushRef.current;
      const scope = await acceptedScope;
      const assertDirectScope = async () => {
        if (getTokenAuthScope(await getToken()) !== scope.auth || await getConfiguredApiServerFingerprint() !== scope.server) {
          throw new Error("送信中に接続先またはアカウントが変わりました。元の接続先で再試行してください。");
        }
      };
      await assertDirectScope();
      const sourceSessionId = optimistic.session_id;
      const sessionId = promotedSubmissionSessionsRef.current.get(sourceSessionId)
        ?? await getPromotedConversationSessionId(sourceSessionId).catch(() => null)
        ?? sourceSessionId;
      let session = sessionStateRef.current?.id === sessionId
        ? sessionStateRef.current : await conversationsRepo.getSessionLocal(sessionId);
      if (session && !session.user_id) {
        session =
          (await conversationsRepo.backfillLocalSessionUserId(
            session.id,
            userId,
          )) ?? session;
      }
      const history = messagesStateRef.current;
      const cutoff = history.findIndex((message) => conversationMessageIdentity(message) === optimistic.id);
      const messages = cutoff >= 0 ? history.slice(0, cutoff) : history.filter((message) => (message.created_at ?? "") <= (optimistic.created_at ?? ""));
      const promote = async (remoteId: string) => {
        await assertDirectScope();
        promotedSubmissionSessionsRef.current.set(sourceSessionId, remoteId);
        promoteMessages(sourceSessionId, remoteId);
        if (activeGenerationSessionRef.current === sourceSessionId &&
            mountedRef.current && focusedRef.current && authOwnerRef.current === authOwner) {
          scheduleRefresh(remoteId, scope);
          onSessionPromotedRef.current?.(remoteId);
        }
      };
      // The durable row was saved at send-acceptance time
      // (sendConversationCommand), so this deliver never waits on a prior
      // transport for the local save. `optimistic` is that saved row.
      let localMessage = optimistic;
      let sendFailure: string | null = null;
      const reportSendError = (message: string | null) => { sendFailure = message; if (latestSubmissionIdRef.current === optimistic.id) setError(message); };
      const text = command.message.trim();
      if (!text) return;
      if (!tryStartConversationOperation(exclusiveOperationRef, "send")) {
        reportSendError(
          "キャラクター変更または別の送信が完了してから再試行してください。",
        );
        throw new Error("キャラクター変更または別の送信が完了してから再試行してください。");
      }
      const resolveCharacterSnapshot = createCharacterProfileSnapshotResolver(
        session?.character_name,
        undefined,
        {
          sessionId,
          authScope: resolveCharacterProfileAuthScope(
            scope.auth,
            session?.user_id,
          ),
          serverIdentity: scope.server,
          strict: true,
        },
      );
      try {
        const taskScope = {
          projectId: (command.projectId === undefined ? effectiveProjectId : command.projectId) ?? null,
          spaceId: useProjectStore.getState().selectedSpaceId,
        };
      const selectedTarget = snapshotServerModelTarget(
        command.target ?? { kind: "server" },
        responseModelOptionsRef.current,
      );
        const agentRequiresServer = sessionAgentRequiresServer(session);
        if (agentRequiresServer && command.retryMessageId && selectedTarget.kind === "direct") {
          reportSendError("Agent付きChatの未送信入力はDirectで再試行できません。Serverへ接続して同じ入力を再送してください。");
          return;
        }
        const requestedTarget = agentRequiresServer && selectedTarget.kind === "direct"
          ? { kind: "server" as const }
          : selectedTarget;
      const selectedAppId = command.appId ?? session?.app_id ?? null;
      const selectedAppTargetId =
        command.appTargetId ?? session?.app_target_id ?? null;
      const appContextSelected = Boolean(selectedAppId);
      const forceServer = command.target?.kind === "server";
      const requiresServerRuntime =
        (requestedTarget.kind === "server" && Boolean(requestedTarget.responseModel)) ||
        Boolean(command.commandCapabilities?.length) ||
        text.startsWith("/");
      const requiresServerFeature =
        Boolean(command.commandCapabilities?.length) || text.startsWith("/");
      if (requestedTarget.kind === "direct" && requiresServerFeature) {
        reportSendError("組み込みコマンドとSkillsはServerモデルで実行してください。");
        return;
      }
      if (appContextSelected && requestedTarget.kind === "direct") {
        reportSendError("App context付きChatではDirect/端末モデルを利用できません。");
        return;
      }
      if (appContextSelected && (!session?.user_id || session.is_local_only)) {
        reportSendError("Appを紐付ける前にServerへ接続してください。");
        return;
      }
      if (requiresServerRuntime && !isAuthenticated) {
        reportSendError("組み込みコマンド、Skills、モデル指定はログイン中のみ利用できます。");
        return;
      }
      if (requestedTarget.kind === "direct" && !canDispatchDirectCloud(networkOnline)) {
        reportSendError("Directモデルにはインターネット接続が必要です。");
        return;
      }

      let directSettings: MobileLlmSettings | null = null;
      let fallbackFromServer = false;
      const serverTransportUnavailable =
        requestedTarget.kind === "server" &&
        shouldHoldServerDispatch({
          networkConnected,
          serverKnownUnreachable: isServerKnownUnreachable(),
          userInitiated: true,
        });
      const serverKnownUnreachable =
        requestedTarget.kind === "server" &&
        !appContextSelected &&
        !agentRequiresServer &&
        !requiresServerFeature &&
        !command.jobQuestionReply &&
        serverTransportUnavailable;
      if (requestedTarget.kind === "direct") {
        directSettings = await getDirectMobileLlmSettings(requestedTarget.selection);
      } else if (serverKnownUnreachable) {
        directSettings = await getConfiguredFallbackMobileLlmSettings("server");
        fallbackFromServer = Boolean(directSettings);
      }

      reportSendError(null);
      setIsWaiting(true);
      const usesDirect = Boolean(directSettings);
      const dispatchMetadata = buildPendingDispatchMetadata({
        message: text,
        projectId: command.projectId ?? effectiveProjectId,
        contextProjectHintId: command.contextProjectHintId,
        appId: selectedAppId,
        appTargetId: selectedAppTargetId,
        includeProjectContext:
          command.includeProjectContext ??
          Boolean(command.projectId ?? effectiveProjectId),
        agentMode: command.agentMode ?? "confirm",
        // `null` is an intentional unbound snapshot. Only an omitted field
        // inherits the current session binding.
        expectedAgentId:
          command.expectedAgentId === undefined
            ? session?.agent_id ?? null
            : command.expectedAgentId,
        editMessageId: command.editMessageId,
        responseModel:
          requestedTarget.kind === "server"
            ? requestedTarget.responseModel
            : undefined,
        commandCapabilities: command.commandCapabilities,
        attachments: command.attachments,
        jobQuestionReply: command.jobQuestionReply,
      });
      const deliveryMetadata = {
        submission_id: command.submissionId,
        persistence_error: false,
        local_only: true,
        pending: isAuthenticated && !usesDirect,
        anonymous_only: !isAuthenticated,
        message_state: usesDirect
          ? "direct-running"
          : isAuthenticated
            ? "queued"
            : "local-draft",
        delivery_route: usesDirect ? "direct" : "server",
        ...dispatchMetadata,
      };
      await conversationsRepo.mergeMessageMetadata(localMessage.id, deliveryMetadata);
      localMessage = { ...localMessage, metadata: { ...localMessage.metadata, ...deliveryMetadata } };
      setMessages((prev) => upsertConversationMessage(prev, localMessage));

      let directHandoffPrepared = false;
      const appendDirectReply = async (
        directSettings: MobileLlmSettings,
        metadata: Record<string, unknown> = {},
      ) => {
        const effectiveMetadata: Record<string, unknown> = {
          ...metadata,
          effective_provider: directSettings.provider,
          effective_model: directSettings.model,
          ...(directSettings.reasoningEffort
            ? { effective_reasoning_effort: directSettings.reasoningEffort }
            : {}),
        };
        const effectiveRoute: EffectiveGenerationRoute = {
          kind: "direct",
          provider: directSettings.provider,
          model: directSettings.model,
          ...(directSettings.reasoningEffort
            ? { reasoningEffort: directSettings.reasoningEffort }
            : {}),
          fallback: Boolean(
            effectiveMetadata.fallback_from_server ||
              effectiveMetadata.fallback_from_direct,
          ),
        };
        if (mountedRef.current) setEffectiveGeneration(effectiveRoute);
        await assertDirectScope();
        await conversationsRepo.beginDirectReply(localMessage);
        const assertNotInterrupted = () => {
          if (signal.aborted) throw Object.assign(new Error("次の入力で応答を中断しました。"), { name: "AbortError" });
        };
        let assistantMessage: ConversationMessage;
        let persistedMetadata: Record<string, unknown>;
        try {
          assertNotInterrupted();
          if (!directHandoffPrepared) {
            await prepareDirectConversationHandoff({
              sessionId,
              canStopServer: Boolean(isAuthenticated && session?.user_id && !session.is_local_only &&
                networkConnected && !isServerKnownUnreachable()),
              signal,
              assertScope: assertDirectScope,
              retireServerGeneration: () => {
                const previous = getGenerationIdentity();
                if (previous?.sessionId !== sessionId) return;
                clearServerGenerationState("cancel", previous);
                generationEventGateRef.current.complete(previous);
              },
              persistInterruptedMessages: async (interrupted) => {
                await runForegroundSqliteWrite(() => applyRemoteConversationMessages(interrupted));
                setMessages((current) => interrupted.reduce(upsertConversationMessage, current));
              },
            });
            directHandoffPrepared = true;
            // Retiring the Server lifecycle clears its indicators. This turn
            // now owns them, including when a provider fallback reuses it.
            if (mountedRef.current) { setIsStreaming(true); setIsWaiting(true); }
          }
          const taskContext = await readLocalTaskContext(taskScope);
          await assertDirectScope();
          const reply = await generateCharacterAwareDirectReply(
            directSettings,
            messages.filter((message) => message.id !== localMessage.id),
            text,
            resolveCharacterSnapshot,
            async (settings, history, input, profile) => {
              assertNotInterrupted();
              await assertDirectScope();
              effectiveMetadata.character_slug = profile?.slug;
              effectiveMetadata.character_profile_source = (profile as { id?: string } | null)?.id === "offline-project-manager" ? "bundled" : "device-cache";
              effectiveMetadata.task_scope = taskScope;
              return generateMobileLlmReply(settings, history, input, profile, { signal }, taskContext);
            },
          );
          await assertDirectScope();
          assertNotInterrupted();
          assistantMessage = await conversationsRepo.completeDirectReply(localMessage, reply.content, {
            provider: directSettings.provider, model: directSettings.model,
            ...(directSettings.reasoningEffort ? { reasoning_effort: directSettings.reasoningEffort } : {}),
            ...(reply.assistantPayload ? { [KIMI_ASSISTANT_PAYLOAD_METADATA_KEY]: reply.assistantPayload } : {}),
            ...effectiveMetadata,
          });
          persistedMetadata = buildDirectReplyPersistedMetadata({ ...effectiveMetadata, direct_error: null });
        } catch (failure) {
          await assertDirectScope();
          if (signal.aborted) {
            const interrupted = { pending: false, delivery_route: "direct", message_state: "interrupted", direct_error: null };
            await conversationsRepo.mergeMessageMetadata(localMessage.id, interrupted);
            setMessages((prev) => prev.map((message) => message.id === localMessage.id
              ? { ...message, metadata: { ...message.metadata, ...interrupted } } : message));
            return;
          }
          const directError = errorTextOf(failure, "Direct応答に失敗しました。");
          const failedMetadata = { pending: false, delivery_route: "direct", message_state: "direct-failed", direct_error: directError };
          await conversationsRepo.mergeMessageMetadata(localMessage.id, failedMetadata);
          setMessages((prev) => prev.map((message) => message.id === localMessage.id
            ? { ...message, metadata: { ...message.metadata, ...failedMetadata } } : message));
          throw failure;
        }
        setMessages((prev) => [
          ...prev.map((message) =>
            message.id === localMessage.id
              ? {
                  ...message,
                  metadata: {
                    ...message.metadata,
                    ...persistedMetadata,
                  },
                }
              : message,
          ),
          assistantMessage,
        ]);
        if (assistantMessage.session_id !== sessionId) await promote(assistantMessage.session_id);
        if (session) {
          void maybeGenerateLocalTitle(
            session,
            [...messages, localMessage, assistantMessage],
            directSettings,
          );
        }
      };

      const markDirectUnavailable = async () => {
        const directUnavailableMessage =
          "Directモデルにはインターネット接続が必要です。";
        const failedMetadata = {
          pending: false,
          message_state: "direct-failed",
          delivery_route: "direct",
          direct_error: directUnavailableMessage,
        };
        await conversationsRepo.mergeMessageMetadata(
          localMessage.id,
          failedMetadata,
        );
        setMessages((prev) =>
          prev.map((message) =>
            message.id === localMessage.id
              ? { ...message, metadata: { ...message.metadata, ...failedMetadata } }
              : message,
          ),
        );
        reportSendError(directUnavailableMessage);
        setIsWaiting(false);
      };

      const keepServerFallbackPending = async () => {
        const directUnavailableMessage =
          "Directフォールバックにはインターネット接続が必要です。";
        const pendingMetadata = {
          pending: true,
          message_state: "queued",
          delivery_route: "server",
          direct_error: directUnavailableMessage,
        };
        await conversationsRepo.mergeMessageMetadata(
          localMessage.id,
          pendingMetadata,
        );
        setMessages((prev) =>
          prev.map((message) =>
            message.id === localMessage.id
              ? { ...message, metadata: { ...message.metadata, ...pendingMetadata } }
              : message,
          ),
        );
        reportSendError(directUnavailableMessage);
        setIsWaiting(false);
      };

      const errorText = errorTextOf;
      const combinedFallbackError = describeFallbackFailure;

      if (directSettings && !canDispatchDirectCloud(networkOnline)) {
        if (fallbackFromServer) {
          await keepServerFallbackPending();
        } else {
          await markDirectUnavailable();
        }
        return;
      }

      if (directSettings) {
        setIsStreaming(true);
        try {
          await appendDirectReply(directSettings, {
            ...(requestedTarget.kind === "direct" ? { direct_selected: true } : {}),
            ...(fallbackFromServer ? { fallback_from_server: true } : {}),
          });
        } catch (directError) {
          reportSendError(errorText(directError, "Direct応答に失敗しました。"));
        } finally {
          setIsStreaming(false);
          setIsWaiting(false);
        }
        return;
      }

      // Keep the local pending message when the physical network path is absent.
      // A user-initiated tap intentionally probes past a stale reachability
      // failure; an actual transport failure is retained by the dispatch catch
      // path and the outbox can resume it after reconnect.
      if (serverTransportUnavailable) {
        reportSendError(SERVER_SEND_DEFERRED_ERROR);
        setIsWaiting(false);
        return;
      }

      // 事前ゲートで送信をブロックしない: フォールバックが解決できる場合は
      // 既に上の directSettings 分岐で処理済み。解決できない場合はここで
      // エラー return せず、通常の Server 送信を試みる（失敗すれば dispatch の
      // catch 内で即時フォールバック経路に乗る）。

      if (
        isAuthenticated &&
        requestedTarget.kind === "server" &&
        (!session?.user_id || session.is_local_only)
      ) {
        try {
          const remoteSessionId = await flushPendingConversation(sessionId);
          if (remoteSessionId === sessionId) {
            throw new Error("ローカルチャットをServerへ接続できませんでした。");
          }
          await promote(remoteSessionId);
        } catch (promotionError) {
          if (isLikelyConnectivityFailure(promotionError)) {
            useNetworkStore.getState().setServerReachable(false);
          }
          const promotedSessionId =
            await getPromotedConversationSessionId(sessionId).catch(() => null);
          if (promotedSessionId) {
            // 別経路で既に昇格済み。その Server セッションへ切り替える。
            await promote(promotedSessionId);
            setIsWaiting(false);
            return;
          }
          // 昇格に失敗しても、フォールバックが解決できればローカル応答へ流す。
          const fallback = appContextSelected
            ? null
            : await getConfiguredFallbackMobileLlmSettings("server").catch(
                () => null,
              );
          if (agentRequiresServer) {
            reportSendError("Agent付きChatはServerへ接続するまで送信を保留します。Directフォールバックは使用しません。");
            setIsWaiting(false);
            return;
          }
          if (fallback && !canDispatchDirectCloud(networkOnline)) {
            await keepServerFallbackPending();
            return;
          }
          if (fallback) {
            setIsStreaming(true);
            try {
              await appendDirectReply(fallback, {
                fallback_from_server: true,
                promotion_error: errorText(
                  promotionError,
                  "ローカルチャットをServerへ接続できませんでした。",
                ),
              });
            } catch (fallbackError) {
              reportSendError(combinedFallbackError(promotionError, fallbackError));
            } finally {
              setIsStreaming(false);
              setIsWaiting(false);
            }
            return;
          }
          reportSendError(
            errorText(
              promotionError,
              "ローカルチャットをServerへ接続できませんでした。",
            ),
          );
          setIsWaiting(false);
        }
        return;
      }

      if (!isAuthenticated) {
        if (agentRequiresServer) {
          reportSendError("Agent付きChatはログインしてServerへ接続してから送信してください。");
          setIsWaiting(false);
          return;
        }
        const settings = await getMobileLlmSettings();
        const directMain = isDirectProvider(settings.provider)
          ? settings
          : await getConfiguredDirectMobileLlmSettings(settings.provider);
        if (directMain) {
          if (!canDispatchDirectCloud(networkOnline)) {
            await markDirectUnavailable();
            return;
          }
          setIsStreaming(true);
          try {
            await appendDirectReply(directMain);
          } catch (directError) {
            const fallback = isDirectProvider(settings.provider)
              ? await getConfiguredFallbackMobileLlmSettings(settings.provider)
              : null;
            if (!fallback) {
              reportSendError(errorText(directError, "メッセージ送信に失敗しました。"));
              return;
            }
            try {
              await appendDirectReply(fallback, {
                fallback_from_direct: true,
                main_error: errorText(directError, "direct failed"),
              });
            } catch (fallbackError) {
              reportSendError(combinedFallbackError(directError, fallbackError));
            }
          } finally {
            setIsStreaming(false);
            setIsWaiting(false);
          }
        } else {
          reportSendError(
            "Directモデルまたはフォールバックモデルを設定してください。",
          );
          setIsWaiting(false);
        }
        return;
      }

      const settings = await getMobileLlmSettings();
      if (
        isDirectProvider(settings.provider) &&
        canDispatchDirectCloud(networkOnline) &&
        !appContextSelected &&
        !agentRequiresServer &&
        !requiresServerRuntime &&
        !forceServer
      ) {
        setIsStreaming(true);
        try {
          await appendDirectReply(settings);
        } catch (directError) {
          const fallback = await getConfiguredFallbackMobileLlmSettings(
            settings.provider,
          );
          if (fallback) {
            try {
              await appendDirectReply(fallback, {
                fallback_from_direct: true,
                main_error: errorText(directError, "direct failed"),
              });
            } catch (fallbackError) {
              reportSendError(combinedFallbackError(directError, fallbackError));
            }
            return;
          }
          reportSendError(errorText(directError, "メッセージ送信に失敗しました。"));
        } finally {
          setIsStreaming(false);
          setIsWaiting(false);
        }
        return;
      }
      if (
        isDirectProvider(settings.provider) &&
        !canDispatchDirectCloud(networkOnline) &&
        !appContextSelected &&
        !agentRequiresServer &&
        !requiresServerRuntime &&
        !forceServer
      ) {
        await markDirectUnavailable();
        return;
      }

      generationLifecycleRef.current += 1;
      const selectedServerOption =
        requestedTarget.kind === "server" && requestedTarget.responseModel
          ? responseModelOptionsRef.current.find(
              (option) =>
                option.provider === requestedTarget.responseModel?.provider &&
                option.model === requestedTarget.responseModel?.model,
            )
          : responseModelOptionsRef.current.find((option) => option.isCurrent);
      if (mountedRef.current) {
        setEffectiveGeneration({
          kind: "server",
          provider: selectedServerOption?.provider,
          model: selectedServerOption?.model,
          reasoningEffort: requestedTarget.kind === "server" ? requestedTarget.responseModel?.reasoning_effort ?? undefined : undefined,
          fallback: false,
        });
      }
      let dispatchedGeneration: ReturnType<typeof beginServerGeneration> = null;
      const onHandoff = () => {
        const previous = getGenerationIdentity();
        if (previous && session?.is_group_chat) {
          // 共有の通常送信では既存AIのlifecycleをcancel扱いにしない
          // (contract §1)。世代を置き換えるとGateが旧runのtokenを
          // 拒否し、継続中のAI streamがUIから消える。新しいturnの
          // stream_startが既存の世代を再利用してbindするため、ここでは
          // 世代を触らない。明示Stop/steerと個人既存挙動は別経路のため
          // 不変。dispatch失敗時のcompleteも不要 (dispatchedGeneration
          // はnullのまま)。
          return;
        }
        if (previous) {
          clearServerGenerationState("cancel", previous);
          generationEventGateRef.current.complete(previous);
        }
        dispatchedGeneration = beginServerGeneration(sessionId, localMessage.id);
        if (!dispatchedGeneration) throw new Error("新しい応答を開始できませんでした。");
        generationEventGateRef.current.bindTransportId(localMessage.id, dispatchedGeneration);
      };
      try {
        await assertDirectScope();
        const dispatchResult = await dispatchPendingConversationMessage(
          sessionId,
          localMessage,
          pendingDispatchPayload(localMessage),
          { checkRemoteDuplicate: false, onHandoff },
        );
        // checkRemoteDuplicate: false なので null は「既に受理済み」ではなく
        // 「解決済みセッションに行が無く未送信」を意味する。null を ACK 扱い
        // して dispatched へ変えると未送信の成功表示になる。行は pending
        // のまま残し、失敗経路で再試行可能にする。
        // dispatchPendingConversationMessage は受理時に結果オブジェクト、
        // no-op 時に null を返す。null だけが未送信を意味する。
        if (dispatchResult === null) {
          throw new Error("送信結果を確認できませんでした。未送信のまま保持します。");
        }
        if (dispatchedGeneration) {
          generationEventGateRef.current.bindAcceptedRun(dispatchResult.agent_run_id, dispatchedGeneration);
        }
        setMessages((prev) =>
          prev.map((message) =>
            message.id === localMessage.id
              ? {
                  ...message,
                  metadata: {
                    ...message.metadata,
                    pending: false,
                    message_state: "dispatched",
                  },
                }
              : message,
          ),
        );
        scheduleRefresh(sessionId, scope);
      } catch (dispatchError) {
        if (dispatchedGeneration) completeServerGeneration(dispatchedGeneration);
        const connectivityFailure = isLikelyConnectivityFailure(dispatchError);
        if (connectivityFailure) {
          useNetworkStore.getState().setServerReachable(false);
        }
        const dispatchErrorText = errorText(
          dispatchError,
          "メッセージ送信に失敗しました。",
        );

        // POSTの応答だけ失われた場合、Serverでは既に受理・生成開始済みのことがある。
        // POST開始後の通信失敗ではDirectへ切り替えず、二重応答を防ぐ。
        if (connectivityFailure) {
          let accepted = false;
          try {
            const remoteMessages = await chatApi.getMessages(sessionId);
            accepted = Boolean(
              findAcceptedRemoteMessage(remoteMessages, localMessage.id),
            );
            if (accepted) {
              try {
                await conversationsRepo.pruneSentLocalMessages(
                  sessionId,
                  remoteMessages,
                );
                await conversationsRepo.saveLocalMessages(
                  sessionId,
                  remoteMessages,
                );
                const reconciledMessages =
                  await conversationsRepo.listMessagesLocal(sessionId);
                if (mountedRef.current) {
                  setMessages(reconciledMessages);
                  setLastRefreshAt(new Date().toISOString());
                }
              } catch {
                // 受理済みなら表示更新失敗だけでDirectへ切り替えない。
              }
            }
          } catch {
            // 受理状況を確認できない間はpendingを維持し、二重応答を生成しない。
          }

          if (accepted) {
            reportSendError(null);
            setIsWaiting(false);
            scheduleRefresh(sessionId, scope);
            return;
          }

          const failedMetadata =
            buildRetryableServerDispatchMetadata(dispatchErrorText);
          await conversationsRepo.mergeMessageMetadata(
            localMessage.id,
            failedMetadata,
          );
          setMessages((prev) =>
            prev.map((message) =>
              message.id === localMessage.id
                ? {
                    ...message,
                    metadata: { ...message.metadata, ...failedMetadata },
                  }
                : message,
            ),
          );
          reportSendError(SERVER_RESULT_UNCONFIRMED_ERROR);
          scheduleRefresh(sessionId, scope);
          setIsWaiting(false);
          return;
        }

        const failedMetadata =
          buildRetryableServerDispatchMetadata(dispatchErrorText, undefined, {
            serverResultUncertain: serverDispatchResultIsUncertain(dispatchError),
          });
        await conversationsRepo.mergeMessageMetadata(
          localMessage.id,
          failedMetadata,
        );
        setMessages((prev) =>
          prev.map((message) =>
            message.id === localMessage.id
              ? { ...message, metadata: { ...message.metadata, ...failedMetadata } }
              : message,
          ),
        );
        reportSendError(dispatchErrorText);
        setIsWaiting(false);
      }
      } finally {
        finishConversationOperation(exclusiveOperationRef, "send");
        setIsWaiting(false);
        if (sendFailure) throw new RetainedSubmissionError(sendFailure);
      }
    },
    [
      authOwner,
      isAuthenticated,
      networkOnline,
      networkConnected,
      beginServerGeneration,
      completeServerGeneration,
      maybeGenerateLocalTitle,
      onSessionPromoted,
      scheduleRefresh,
      effectiveProjectId,
      promoteMessages,
      getGenerationIdentity,
      clearServerGenerationState,
      setMessages,
      userId,
    ],
  );

  const sendConversationCommand = useCallback(async (command: SendConversationCommand): Promise<void> => {
    const text = command.message.trim();
    if (!text) return Promise.resolve();
    if (!sessionId || !sessionStateRef.current) return Promise.reject(new Error("会話を読み込んでから再試行してください。"));
    if (exclusiveOperationRef.current && exclusiveOperationRef.current !== "send" && exclusiveOperationRef.current !== "background-flush") {
      return Promise.reject(new Error("キャラクターまたはプロジェクトの変更が完了してから送信してください。"));
    }
    const requestedTarget = snapshotServerModelTarget(
      command.target ?? { kind: "server" },
      responseModelOptionsRef.current,
    );
    const agentRequiresServer = sessionAgentRequiresServer(sessionStateRef.current);
    if (agentRequiresServer && command.retryMessageId && requestedTarget.kind === "direct") {
      return Promise.reject(new Error("Agent付きChatの未送信入力はDirectで再試行できません。Serverへ接続して同じ入力を再送してください。"));
    }
    // A reply to a Job question only means something to the server: never
    // answer it through a device/direct model.
    const target = (agentRequiresServer || command.jobQuestionReply) && requestedTarget.kind === "direct"
      ? { kind: "server" as const }
      : requestedTarget;
    const id = command.retryMessageId ?? command.submissionId ?? `mobile-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const retry = command.retryMessageId ? messagesStateRef.current.find((message) => message.id === id) : undefined;
    if (command.retryMessageId && (!retry || retry.role !== "user" || retry.content.trim() !== text ||
      (!retry.metadata?.pending &&
        retry.metadata?.message_state !== "direct-failed" &&
        retry.metadata?.message_state !== "local-draft"))) {
      return Promise.reject(new Error("この入力は再試行できません。履歴を確認してください。"));
    }
    const now = new Date().toISOString();
    const snapshot: SendConversationCommand = { ...command, message: text, target,
      projectId: command.projectId === undefined ? effectiveProjectId : command.projectId,
      appId: command.appId ?? sessionStateRef.current.app_id,
      appTargetId: command.appTargetId ?? sessionStateRef.current.app_target_id,
      // Preserve explicit null when retrying an unbound session. Nullish
      // coalescing here would silently retarget the input to a later Agent.
      expectedAgentId:
        command.expectedAgentId === undefined
          ? sessionStateRef.current.agent_id ?? null
          : command.expectedAgentId,
      submissionId: command.submissionId ?? id,
    };
    const optimistic: ConversationMessage = { ...(retry ?? {}),
      id, session_id: sessionId, role: "user", content: text,
      created_at: retry?.created_at ?? now, updated_at: now,
      parent_message_id: null, branch_index: 0, is_active_branch: true,
      metadata: { ...retry?.metadata, local_only: true, submission_id: snapshot.submissionId,
        pending: isAuthenticated && target.kind === "server", message_state: "queued",
        delivery_route: target.kind, anonymous_only: !isAuthenticated,
        ...buildPendingDispatchMetadata({ message: text, projectId: snapshot.projectId,
          contextProjectHintId: snapshot.contextProjectHintId,
          appId: snapshot.appId, appTargetId: snapshot.appTargetId,
          includeProjectContext: snapshot.includeProjectContext ?? Boolean(snapshot.projectId),
          agentMode: snapshot.agentMode ?? "confirm", editMessageId: snapshot.editMessageId,
          expectedAgentId: snapshot.expectedAgentId ?? null,
          responseModel: target.kind === "server" ? target.responseModel : undefined,
          commandCapabilities: snapshot.commandCapabilities, attachments: snapshot.attachments,
          jobQuestionReply: snapshot.jobQuestionReply }),
      },
    };
    const acceptedScope = Promise.all([getToken(), getConfiguredApiServerFingerprint()])
      .then(([token, server]) => ({ auth: getTokenAuthScope(token), server }));
    void acceptedScope.catch(() => undefined);
    // Durable local save at acceptance: the row must exist before any prior
    // transport settles, so a second input sent while the first dispatch is
    // still pending is never lost on reload. The save is deduped by
    // submission id (same lifecycle as the queue: shared while in flight,
    // retained after success, forgotten after failure so a retry re-writes).
    // It uses the same session resolution and scope-augmented metadata as
    // the deliver used to, so the dispatch and flush paths see the row
    // exactly as before.
    const saveLocalMessage = (): Promise<ConversationMessage> => {
      const existing = localSaveFlightsRef.current.get(id);
      if (existing) return existing;
      const flight = (async () => {
        const scope = await acceptedScope;
        const targetSessionId = promotedSubmissionSessionsRef.current.get(sessionId)
          ?? await getPromotedConversationSessionId(sessionId).catch(() => null)
          ?? sessionId;
        return conversationsRepo.appendLocalMessage(
          targetSessionId,
          "user",
          text,
          { ...optimistic.metadata, dispatch_auth_scope: scope.auth, dispatch_server_fingerprint: scope.server },
          { id, created_at: optimistic.created_at ?? new Date().toISOString() },
        ).catch((failure: unknown) => {
          throw Object.assign(new Error(errorTextOf(failure, "メッセージを保存できませんでした。")), { persistenceFailed: true });
        });
      })();
      localSaveFlightsRef.current.set(id, flight);
      void flight.catch(() => {
        if (localSaveFlightsRef.current.get(id) === flight) localSaveFlightsRef.current.delete(id);
      });
      return flight;
    };
    // Reserve the delivery order at acceptance: enqueue now, and wait for
    // the durable save inside the queued deliver. The save still starts
    // immediately and runs in parallel with other saves; only the delivery
    // stays in acceptance order. A save failure rejects through the same
    // mapping below, so the optimistic bubble stays retryable.
    const localSave = saveLocalMessage();
    return submissionQueueRef.current.enqueue(id, async (signal) => {
      const localMessage = await localSave;
      return deliverConversationCommand(snapshot, localMessage, signal, acceptedScope);
    }, () => {
      latestSubmissionIdRef.current = id;
      submitMessage(optimistic);
      setError(null);
      setIsWaiting(true);
    })
      .catch((failure: unknown) => {
        const message = errorTextOf(failure, "送信できませんでした。履歴から再試行してください。");
        setMessages((current) => current.map((item) => item.id === id ? { ...item,
          metadata: { ...item.metadata, direct_error: message,
            ...(failure && typeof failure === "object" && "persistenceFailed" in failure ? { persistence_error: true } : {}),
            message_state: item.metadata?.delivery_route === "direct" ? "direct-failed" : "queued" },
        } : item));
        if (latestSubmissionIdRef.current === id) { setError(message); setIsWaiting(false); }
        throw RetainedSubmissionError.forFailure(message, failure);
      });
  }, [deliverConversationCommand, effectiveProjectId, isAuthenticated, sessionId, setMessages, submitMessage]);

  useEffect(() => {
    const queue = submissionQueueRef.current;
    return () => queue.cancelDirect();
  }, []);

  const retryPendingMessage = useCallback(
    async (message: ConversationMessage, route: "server" | "direct" = "server") => {
      traceMobileChatRetry("entry", {
        route,
        session_id_present: Boolean(sessionId),
        authenticated: isAuthenticated,
        session_user_id_present: Boolean(session?.user_id),
        session_local_only: Boolean(session?.is_local_only),
        message_pending: Boolean(message.metadata?.pending),
        persistence_error: Boolean(message.metadata?.persistence_error),
        already_retrying: retryingMessageIds.includes(message.id),
      });
      if (!sessionId) return;
      if (route === "direct" && sessionAgentRequiresServer(sessionStateRef.current)) {
        setError("Agent付きChatの未送信入力はDirectで再試行できません。Serverへ接続して同じ入力を再送してください。");
        return;
      }
      if (route === "server" && (
        message.metadata?.persistence_error || !session?.user_id || session.is_local_only
      )) {
        traceMobileChatRetry("local_server_flush_branch");
        if (retryingMessageIds.includes(message.id)) {
          traceMobileChatRetry("already_retrying_guard");
          return;
        }
        const activeOperation = exclusiveOperationRef.current;
        const ownsOperation = activeOperation === null &&
          tryStartConversationOperation(exclusiveOperationRef, "send");
        const operationBlocked =
          (activeOperation !== null && activeOperation !== "background-flush") ||
          (activeOperation === null && !ownsOperation);
        if (operationBlocked) {
          traceMobileChatRetry("operation_blocked", {
            active_operation: activeOperation ?? "none",
          });
          setError("別の送信が完了してから再試行してください。");
          return;
        }
        const expectsPromotion = !session?.user_id || session.is_local_only;
        setError(null);
        setIsWaiting(true);
        setRetryingMessageIds((current) => [...current, message.id]);
        try {
          // This message is already durable. Re-entering the composer submission
          // pipeline can be held by native preference/storage initialization
          // before its local-session promotion starts. Flush the existing row
          // directly so a retry never depends on appending a second submission.
          traceMobileChatRetry("repository_flush_start", {
            user_initiated: true,
            expects_promotion: Boolean(expectsPromotion),
          });
          const flushedSessionId = await flushPendingConversation(sessionId, {
            userInitiated: true,
          });
          traceMobileChatRetry("repository_flush_settled", {
            promoted: flushedSessionId !== sessionId,
          });
          if (expectsPromotion && flushedSessionId === sessionId) {
            throw new Error("ローカルチャットをServerへ接続できませんでした。入力は未送信キューに保持されています。");
          }
          if (flushedSessionId !== sessionId) {
            promotedSubmissionSessionsRef.current.set(sessionId, flushedSessionId);
            promoteMessages(sessionId, flushedSessionId);
            if (activeGenerationSessionRef.current === sessionId &&
                mountedRef.current && focusedRef.current && authOwnerRef.current === authOwner) {
              scheduleRefresh(flushedSessionId);
              onSessionPromotedRef.current?.(flushedSessionId);
            }
          }
          const refreshedMessages = await conversationsRepo.listMessagesLocal(flushedSessionId);
          if (mountedRef.current) setMessages(refreshedMessages);
          void refreshFromServer(flushedSessionId).catch(() => undefined);
        } catch (retryError) {
          traceMobileChatRetry("retry_error", {
            error_name: retryError instanceof Error ? retryError.name : "unknown",
            http_status: retryError && typeof retryError === "object" && "status" in retryError
              ? (retryError as { status?: unknown }).status
              : null,
          });
          setError(errorTextOf(retryError, "未送信メッセージをServerへ再送できませんでした。入力は保持されています。"));
        } finally {
          setRetryingMessageIds((current) => current.filter((id) => id !== message.id));
          setIsWaiting(false);
          if (ownsOperation) finishConversationOperation(exclusiveOperationRef, "send");
        }
        return;
      }
      traceMobileChatRetry("server_backed_retry_path", {
        network_connected: networkConnected,
        server_reachable: networkServerReachable,
        server_known_unreachable: isServerKnownUnreachable(),
        active_operation: exclusiveOperationRef.current ?? "none",
        already_retrying: retryingMessageIds.includes(message.id),
      });
      if (route === "direct") {
        if (retryingMessageIds.includes(message.id)) return;
        setRetryingMessageIds((current) => [...current, message.id]);
        try {
          const settings = responseTarget.kind === "direct"
            ? await getDirectMobileLlmSettings(responseTarget.selection)
            : await getConfiguredFallbackMobileLlmSettings("server") ?? await getMobileLlmSettings();
          if (!settings || !isDirectProvider(settings.provider)) {
            throw new Error("Directモデルまたはフォールバックモデルを設定してから再試行してください。");
          }
          const payload = pendingDispatchPayload(message, {
            projectId: effectiveProjectId, appId: session?.app_id, appTargetId: session?.app_target_id,
            contextProjectHintId: message.metadata?.context_project_hint_id as string | null | undefined,
            includeProjectContext: Boolean(effectiveProjectId), agentMode: "confirm",
          });
          await sendConversationCommand({
            message: payload.message, retryMessageId: message.id,
            projectId: payload.project_id ?? null,
             contextProjectHintId: payload.context_project_hint_id,
            appId: payload.app_id, appTargetId: payload.app_target_id,
            includeProjectContext: payload.include_project_context,
            agentMode: payload.agent_mode, commandCapabilities: payload.command_capabilities,
            expectedAgentId: payload.expected_agent_id,
            attachments: payload.attachments,
            jobQuestionReply: payload.job_question_reply,
            target: { kind: "direct", selection: { provider: settings.provider, model: settings.model, reasoningEffort: settings.reasoningEffort } },
          });
        } catch (error) {
          setError(errorTextOf(error, "Directでの再試行に失敗しました。元の入力は履歴に残っています。"));
        } finally {
          setRetryingMessageIds((current) => current.filter((id) => id !== message.id));
        }
        return;
      }
      if (!isAuthenticated) {
        traceMobileChatRetry("server_retry_login_blocked");
        setError("サーバーへの再送にはログインが必要です。Directで再試行できます。");
        return;
      }
      const serverRetryHeld = shouldHoldServerDispatch({
        networkConnected,
        serverKnownUnreachable:
          !networkServerReachable && isServerKnownUnreachable(),
        userInitiated: true,
      });
      if (serverRetryHeld) {
        traceMobileChatRetry("server_retry_network_blocked", {
          network_connected: networkConnected,
          server_reachable: networkServerReachable,
          server_known_unreachable: isServerKnownUnreachable(),
        });
        setError(SERVER_RETRY_DEFERRED_ERROR);
        return;
      }
      const operationBeforeRetry = exclusiveOperationRef.current;
      const alreadyRetrying = retryingMessageIds.includes(message.id);
      const sendOperationStarted = !alreadyRetrying &&
        tryStartConversationOperation(exclusiveOperationRef, "send");
      if (alreadyRetrying || !sendOperationStarted) {
        traceMobileChatRetry("server_retry_operation_blocked", {
          already_retrying: alreadyRetrying,
          active_operation: operationBeforeRetry ?? "none",
        });
        setError("別の送信が完了してから再試行してください。");
        return;
      }
      setError(null);
      setIsWaiting(true);
      generationLifecycleRef.current += 1;
      const retryGeneration = beginServerGeneration(
        sessionId,
        `retry-${message.id}`,
      );
      if (!retryGeneration) {
        traceMobileChatRetry("server_retry_generation_blocked");
        setIsWaiting(false);
        finishConversationOperation(exclusiveOperationRef, "send");
        setError("進行中の応答が完了してから再試行してください。");
        return;
      }
      generationEventGateRef.current.bindTransportId(
        message.id,
        retryGeneration,
      );
      setRetryingMessageIds((current) => [...current, message.id]);
      try {
        const retryScope = await readConversationRefreshScope();
        traceMobileChatRetry("server_retry_dispatch_start", {
          duplicate_check: true,
          session_is_local_only: Boolean(session?.is_local_only),
        });
        const result = await attemptPendingRetry(async () => {
          const dispatched = await dispatchPendingConversationMessage(
            sessionId,
            message,
            pendingDispatchPayload(message, {
              projectId: effectiveProjectId,
              contextProjectHintId: message.metadata?.context_project_hint_id as string | null | undefined,
              appId: session?.app_id,
              appTargetId: session?.app_target_id,
              includeProjectContext: Boolean(effectiveProjectId),
              agentMode: "confirm",
            }),
            { checkRemoteDuplicate: true },
          );
          // null 以外は受理結果そのもので ACK。null のときだけ下で
          // pending を確認する。
          if (dispatched !== null) {
            generationEventGateRef.current.bindAcceptedRun(dispatched.agent_run_id, retryGeneration);
            return;
          }
          // null は二義的：remote duplicate なら markPendingMessageQueued が
          // pending を落としている（受理済み）。行が残って pending のまま
          // なら未送信なので、ACK 扱いにせず失敗として扱う。昇格で移った
          // 行も見るため、昇格先セッションも確認する。
          const sessionsToCheck = [sessionId];
          const promotedTo = await getPromotedConversationSessionId(sessionId).catch(() => null);
          if (promotedTo && promotedTo !== sessionId) sessionsToCheck.push(promotedTo);
          for (const candidateSessionId of sessionsToCheck) {
            const current = (await conversationsRepo.listMessagesLocal(candidateSessionId))
              .find((candidate) => candidate.id === message.id);
            if (current?.metadata?.pending) {
              throw new Error("送信結果を確認できませんでした。未送信のまま保持します。");
            }
          }
        });
        traceMobileChatRetry("server_retry_dispatch_settled", {
          ok: result.ok,
          connectivity_failure: !result.ok && result.connectivityFailure,
          http_status: !result.ok && result.error && typeof result.error === "object" && "status" in result.error
            ? (result.error as { status?: unknown }).status
            : null,
          error_name: !result.ok && result.error instanceof Error ? result.error.name : null,
        });
        if (!result.ok) {
          completeServerGeneration(retryGeneration);
          if (result.connectivityFailure) {
            useNetworkStore.getState().setServerReachable(false);
            scheduleRefresh(sessionId, retryScope);
          }
          setError(
            errorTextOf(result.error, "未送信メッセージの再送に失敗しました。"),
          );
          return;
        }
        setMessages((prev) =>
          prev.map((candidate) =>
            candidate.id === message.id
              ? {
                  ...candidate,
                  metadata: {
                    ...candidate.metadata,
                    pending: false,
                    message_state: "dispatched",
                  },
                }
              : candidate,
          ),
        );
        scheduleRefresh(sessionId, retryScope);
        try {
          await refreshFromServer();
        } catch (refreshError) {
          setError(
            errorTextOf(
              refreshError,
              "再送には成功しましたが、会話の更新に失敗しました。",
            ),
          );
        }
      } finally {
        setRetryingMessageIds((current) =>
          current.filter((id) => id !== message.id),
        );
        setIsWaiting(false);
        finishConversationOperation(exclusiveOperationRef, "send");
      }
    },
    [
      isAuthenticated,
      networkConnected,
      networkServerReachable,
      beginServerGeneration,
      completeServerGeneration,
      refreshFromServer,
      scheduleRefresh,
      promoteMessages,
      setMessages,
      authOwner,
      retryingMessageIds,
      responseTarget,
      sendConversationCommand,
      effectiveProjectId,
      session?.user_id,
      session?.is_local_only,
      session?.app_id,
      session?.app_target_id,
      sessionId,
    ],
  );

  const cancelPendingMessage = useCallback(
    async (message: ConversationMessage, mode: "cancel" | "draft" = "cancel") => {
      if (!sessionId) return;
      const updated = await conversationsRepo.cancelPendingMessage(sessionId, message.id, mode);
      setMessages((current) => current.map((candidate) =>
        candidate.id === message.id ? updated : candidate,
      ));
      if (latestSubmissionIdRef.current === message.id) setIsWaiting(false);
    },
    [sessionId, setMessages],
  );

  const respondPermission = useCallback((requestId: string, approved: boolean) => {
    const request = pendingPermissions.find((entry) => entry.requestId === requestId);
    if (request?.materialApproval) {
      const sent = wsRef.current.sendHumanInteractionResponse(requestId, request.materialApproval.sessionId,
        approved ? request.materialApproval.response : { action: "cancel", revision: request.materialApproval.response.revision });
      if (!sent) {
        setActivityMessage("接続を確認してから、もう一度応答してください。");
        return;
      }
    } else {
      wsRef.current.sendPermissionResponse(requestId, approved);
    }
    setPendingPermissions((prev) =>
      prev.map((request) =>
        request.requestId === requestId
          ? { ...request, status: approved ? "approved" : "denied" }
          : request,
      ),
    );
  }, [pendingPermissions]);

  const pollDeepResearchJob = useCallback(
    (jobId: string) => {
      if (!focusedRef.current || jobPollersRef.current[jobId]) return;
      const requestedSessionId = sessionId;
      const pollingLifecycle = jobPollingLifecycleRef.current;
      const isCurrentSession = () =>
        mountedRef.current &&
        activeGenerationSessionRef.current === requestedSessionId &&
        jobPollingLifecycleRef.current === pollingLifecycle;
      const flightKey = `${pollingLifecycle}:${jobId}`;
      jobPollerStopsRef.current[jobId] =
        conversationPerformanceDiagnostics.trackActive(
          "timer",
          "conversation-job-poller",
        );
      jobPollersRef.current[jobId] = setInterval(() => {
        if (!focusedRef.current) return;
        if (jobPollFlightsRef.current.has(flightKey)) return;
        jobPollFlightsRef.current.add(flightKey);
        void (async () => {
          const job = await deepResearchApi.getJob(jobId);
          if (isTerminalDeepResearchStatus(job.status)) {
            for (const [signature, pending] of
              pendingDeepResearchStartsRef.current) {
              if (pending.jobId === job.id) {
                if (pending.storageAddress && pending.clientRequestId) {
                  await clearPendingDeepResearchRequestId(
                    pending.storageAddress,
                    pending.clientRequestId,
                  );
                }
                pendingDeepResearchStartsRef.current.delete(signature);
              }
            }
          }
          if (!isCurrentSession()) return;
          const next = deepResearchToConversationJob(job);
          setJobs((prev) => prev.map((item) => (item.id === jobId ? next : item)));
          if (
            job.status === "completed" ||
            job.status === "failed" ||
            job.status === "cancelled" ||
            job.status === "interrupted"
          ) {
            const poller = jobPollersRef.current[jobId];
            if (poller) clearInterval(poller);
            delete jobPollersRef.current[jobId];
            jobPollerStopsRef.current[jobId]?.();
            delete jobPollerStopsRef.current[jobId];
            if (
              requestedSessionId &&
              job.status === "completed" &&
              job.report_markdown
            ) {
              const content = `Deep Research 完了\n\n${job.report_markdown}`;
              await conversationsRepo.appendLocalMessage(
                requestedSessionId,
                "assistant",
                content,
                {
                  local_only: true,
                  job_id: job.id,
                  job_type: "deep_research",
                  message_state: "persisted",
                },
                {
                  id: `deep-research:${job.id}`,
                  created_at: job.completed_at ?? job.updated_at,
                },
              );
              if (!isCurrentSession()) return;
              await refreshFromServer().catch(() => undefined);
            }
          }
        })()
          .catch((pollError) => {
            if (isCurrentSession()) {
              setError(
                pollError instanceof Error
                  ? pollError.message
                  : "ジョブ更新に失敗しました。",
              );
            }
          })
          .finally(() => {
            jobPollFlightsRef.current.delete(flightKey);
          });
      }, 4000);
    },
    [refreshFromServer, sessionId],
  );

  const startDeepResearch = useCallback(
    (query: string): Promise<void> => {
      const normalizedQuery = query.trim();
      if (!normalizedQuery || !isAuthenticated || !focusedRef.current) {
        return Promise.resolve();
      }
      const requestedSessionId = sessionId;
      const pollingLifecycle = jobPollingLifecycleRef.current;
      const signature = JSON.stringify({
        query: normalizedQuery,
        session_id: requestedSessionId,
        project_id: effectiveProjectId ?? null,
        user_id: userId ?? null,
      });
      const currentPending = pendingDeepResearchStartsRef.current.get(
        signature,
      );
      if (currentPending?.promise) {
        return currentPending.promise;
      }
      if (currentPending?.jobId) {
        return Promise.resolve();
      }
      const pending = {
        clientRequestId: currentPending?.clientRequestId ?? null,
        storageAddress: currentPending?.storageAddress ?? null,
        promise: null as Promise<void> | null,
      };
      pendingDeepResearchStartsRef.current.set(signature, pending);
      while (pendingDeepResearchStartsRef.current.size > 16) {
        const stale = [...pendingDeepResearchStartsRef.current].find(
          ([key, value]) =>
            key !== signature && value.promise === null && !value.jobId,
        );
        if (!stale) break;
        pendingDeepResearchStartsRef.current.delete(stale[0]);
      }
      const flight = (async () => {
        let clientRequestId = pending.clientRequestId;
        try {
          try {
            const [token, serverFingerprint] = await Promise.all([
              getToken(),
              getConfiguredApiServerFingerprint(),
            ]);
            const authScope = getTokenAuthScope(token);
            if (!token || authScope === "anonymous") {
              throw new DeepResearchPendingStartPersistenceError();
            }
            const storageAddress = deepResearchPendingStartStorageAddress({
              authScope,
              serverFingerprint,
              sessionId: requestedSessionId ?? null,
              projectId: effectiveProjectId ?? null,
              query: normalizedQuery,
            });
            if (
              pending.storageAddress &&
              pending.storageAddress.storageKey !== storageAddress.storageKey
            ) {
              pending.clientRequestId = null;
            }
            pending.storageAddress = storageAddress;
          } catch {
            throw new DeepResearchPendingStartPersistenceError();
          }
          const storageAddress = pending.storageAddress;
          clientRequestId = pending.clientRequestId;
          if (!clientRequestId && storageAddress) {
            clientRequestId = await readPendingDeepResearchRequestId(
              storageAddress,
            );
          }
          clientRequestId ??= randomId();
          pending.clientRequestId = clientRequestId;
          if (storageAddress) {
            await persistPendingDeepResearchRequestId(
              storageAddress,
              clientRequestId,
            );
          }
          const job = await deepResearchApi.startJob({
            query: normalizedQuery,
            client_request_id: clientRequestId,
            strategy: "imozuru",
            mode: "report",
            max_iterations: 2,
            questions_per_iteration: 3,
            max_results_per_query: 5,
            // SearXNG is the local authority; Personal deployments retain the
            // deep client fallback while Enterprise never inherits public egress.
            engines: ["searxng"],
            include_local_knowledge: Boolean(effectiveProjectId),
            ...(requestedSessionId ? { session_id: requestedSessionId } : {}),
            project_id: effectiveProjectId ?? null,
          });
          const current = pendingDeepResearchStartsRef.current.get(signature);
          if (current?.clientRequestId === clientRequestId) {
            if (isTerminalDeepResearchStatus(job.status)) {
              if (storageAddress) {
                await clearPendingDeepResearchRequestId(
                  storageAddress,
                  clientRequestId,
                );
              }
              pendingDeepResearchStartsRef.current.delete(signature);
            } else {
              // Keep the request key until the acknowledged job becomes
              // terminal so a remounted controller replays the same job.
              current.promise = null;
              current.jobId = job.id;
            }
          }
          if (
            !mountedRef.current ||
            activeGenerationSessionRef.current !== requestedSessionId ||
            jobPollingLifecycleRef.current !== pollingLifecycle
          ) {
            return;
          }
          const mapped = deepResearchToConversationJob(job);
          setJobs((prev) => [mapped, ...prev.filter((item) => item.id !== mapped.id)]);
          pollDeepResearchJob(job.id);
        } catch (error) {
          const latest = pendingDeepResearchStartsRef.current.get(signature);
          if (latest?.clientRequestId === clientRequestId) {
            latest.promise = null;
            if (error instanceof DeepResearchPendingStartPersistenceError) {
              if (
                mountedRef.current &&
                activeGenerationSessionRef.current === requestedSessionId
              ) {
                setError(error.message);
              }
              return;
            }
            const errorCode =
              error && typeof error === "object" && "code" in error
                ? (error as { code?: unknown }).code
                : null;
            if (errorCode === "idempotency_conflict" && !latest.jobId) {
              if (latest.storageAddress && latest.clientRequestId) {
                await clearPendingDeepResearchRequestId(
                  latest.storageAddress,
                  latest.clientRequestId,
                );
              }
              pendingDeepResearchStartsRef.current.delete(signature);
            }
          }
          throw error;
        }
      })();
      pending.promise = flight;
      return flight;
    },
    [effectiveProjectId, isAuthenticated, pollDeepResearchJob, sessionId, userId],
  );

  useEffect(() => {
    if (!isFocused) return;
    for (const job of jobs) {
      if (job.status === "queued" || job.status === "running") {
        pollDeepResearchJob(job.id);
      }
    }
  }, [isFocused, jobs, pollDeepResearchJob]);

  const editMessage = useCallback(
    async (message: ConversationMessage, content: string) => {
      const normalized = content.trim();
      if (!normalized) throw new Error("メッセージ本文を入力してください。");
      if (isPendingLocalConversationMessage(message)) {
        const now = new Date().toISOString();
        const updated = message.metadata?.persistence_error
          ? {
              ...message,
              content: normalized,
              metadata: replacePendingDispatchMessage(message, normalized),
              updated_at: now,
            }
          : await conversationsRepo.updatePendingLocalMessage(
              message.session_id,
              message.id,
              normalized,
            );
        setMessages((current) =>
          current.map((candidate) =>
            candidate.id === message.id ? updated : candidate,
          ),
        );
        setError(null);
        return;
      }
      const payload = pendingDispatchPayload(message, {
        projectId: effectiveProjectId,
        contextProjectHintId: message.metadata?.context_project_hint_id as string | null | undefined,
        appId: sessionStateRef.current?.app_id,
        appTargetId: sessionStateRef.current?.app_target_id,
        includeProjectContext: Boolean(effectiveProjectId),
        agentMode: "confirm",
      });
      await sendConversationCommand({
        message: normalized,
        projectId: payload.project_id ?? null,
        contextProjectHintId: payload.context_project_hint_id,
        appId: payload.app_id,
        appTargetId: payload.app_target_id,
        includeProjectContext: payload.include_project_context,
        agentMode: payload.agent_mode,
        expectedAgentId: payload.expected_agent_id,
        commandCapabilities: payload.command_capabilities,
        attachments: payload.attachments,
        editMessageId: message.id,
        target: resolveMessageResendTarget(responseTargetRef.current),
      });
    },
    [effectiveProjectId, sendConversationCommand, setMessages],
  );

  const rerunMessage = useCallback(
    async (
      message: ConversationMessage,
      responseModel?: ChatResponseModelSelection,
    ) => {
      const currentMessages = messagesStateRef.current;
      const index = currentMessages.findIndex((entry) => entry.id === message.id);
      const source =
        message.role === "user"
          ? currentMessages.find((entry) => entry.id === message.id) ?? message
          : [...currentMessages]
              .slice(0, index >= 0 ? index : currentMessages.length)
              .reverse()
              .find((entry) => entry.role === "user");
      if (!source) {
        setError("再生成元のユーザーメッセージが見つかりませんでした。");
        return;
      }

      const payload = pendingDispatchPayload(source, {
        projectId: effectiveProjectId,
        contextProjectHintId: source.metadata?.context_project_hint_id as string | null | undefined,
        appId: sessionStateRef.current?.app_id,
        appTargetId: sessionStateRef.current?.app_target_id,
        includeProjectContext: Boolean(effectiveProjectId),
        agentMode: "confirm",
      });
      try {
        await sendConversationCommand({
          message: source.content,
          projectId: payload.project_id ?? null,
          contextProjectHintId: payload.context_project_hint_id,
          appId: payload.app_id,
          appTargetId: payload.app_target_id,
          includeProjectContext: payload.include_project_context,
          agentMode: payload.agent_mode,
          expectedAgentId: payload.expected_agent_id,
          commandCapabilities: payload.command_capabilities,
          attachments: payload.attachments,
          editMessageId: source.id,
          target: resolveMessageResendTarget(
            responseTargetRef.current,
            responseModel,
          ),
        });
      } catch (error) {
        setError(
          errorTextOf(
            error,
            message.role === "user"
              ? "再送信に失敗しました。履歴から再試行できます。"
              : "再生成に失敗しました。履歴から再試行できます。",
          ),
        );
      }
    },
    [effectiveProjectId, sendConversationCommand],
  );


  const switchBranch = useCallback(
    async (message: ConversationMessage, nextIndex: number) => {
      if (!sessionId) return;
      setError(null);
      try {
        const switched = await switchConversationBranchWithFallback({
          sessionId,
          message,
          nextIndex,
          localMessages: messages,
          runtime: {
            fetchBranches: (targetSessionId, messageId) =>
              conversationsRepo.fetchBranches(targetSessionId, messageId),
            switchBranch: (targetSessionId, messageId, branchIndex) =>
              conversationsRepo.switchBranch(
                targetSessionId,
                messageId,
                branchIndex,
              ),
            refresh: refreshFromServer,
          },
        });
        if (!switched) return;
        setBranchSelections((prev) => ({
          ...prev,
          [groupMessageKey(message)]: nextIndex,
        }));
      } catch (branchError) {
        setError(errorTextOf(branchError, "分岐を切り替えられませんでした。"));
      }
    },
    [messages, refreshFromServer, sessionId],
  );

  const flushPendingInBackground = useCallback(
    async (targetSessionId: string): Promise<string | null> => {
      const scope = await readConversationRefreshScope();
      const requestId = loadRequestRef.current;
      const runtimeEpoch = focusEpochRef.current;
      const isCurrent = () => mountedRef.current && focusedRef.current &&
        activeGenerationSessionRef.current === targetSessionId &&
        loadRequestRef.current === requestId && focusEpochRef.current === runtimeEpoch &&
        authOwnerRef.current === authOwner;
      if (!isCurrent()) return null;
      const flight = runExclusiveConversationOperation(
        exclusiveOperationRef,
        "background-flush",
        async () => {
          if (isCurrent()) setIsWaiting(true);
          try {
            return await flushPendingConversation(targetSessionId);
          } finally {
            if (isCurrent()) setIsWaiting(false);
          }
        },
      );
      backgroundFlushRef.current = flight;
      try {
        const result = await flight;
        if (!result.started) return null;
        const remainingPendingServerMessages = (
          await conversationsRepo.listMessagesLocal(result.value)
        ).some(
          (message) =>
            message.role === "user" &&
            Boolean(message.metadata?.pending) &&
            message.metadata?.delivery_route !== "direct" &&
            !message.metadata?.direct_cloud,
        );
        if (!(await isConversationRefreshScopeCurrent(scope)) || !isCurrent()) return null;
        if (!remainingPendingServerMessages) {
          setError((current) => clearResolvedServerPendingError(current));
        }
        if (result.value !== targetSessionId) {
          promotedSubmissionSessionsRef.current.set(targetSessionId, result.value);
          promoteMessages(targetSessionId, result.value);
        }
        scheduleRefresh(result.value, scope);
        return result.value;
      } finally {
        if (backgroundFlushRef.current === flight) backgroundFlushRef.current = null;
      }
    },
    [authOwner, promoteMessages, scheduleRefresh],
  );

  const recoverConnectedRuntime = useCallback(async (
    targetSessionId: string,
    runtimeEpoch: number,
    connectionGeneration: number,
  ) => {
    const isCurrent = () =>
      mountedRef.current &&
      focusedRef.current &&
      focusEpochRef.current === runtimeEpoch &&
      connectionGenerationRef.current === connectionGeneration &&
      activeGenerationSessionRef.current === targetSessionId;
    const restoreEpoch = generationRestoreEpochRef.current;
    let recoveryScope: ConversationRefreshScope | null = null;
    const reportRecoveryError = async (error: unknown) => {
      if (!isCurrent()) return;
      // A failed flush may be the result of the request's owner/server scope
      // changing while it was in flight.  Do not surface that old failure on
      // the newly selected profile; its canonical refresh still runs below.
      if (recoveryScope) {
        const sameScope = await isConversationRefreshScopeCurrent(recoveryScope).catch(
          () => false,
        );
        if (!sameScope || !isCurrent()) return;
      }
      setError(
        errorTextOf(
          error,
          "未送信メッセージを送信できませんでした。入力は未送信キューに保持されています。",
        ),
      );
    };
    try {
      if (!isCurrent()) return;
      recoveryScope = await readConversationRefreshScope();
      if (!isCurrent()) return;
      let effectiveSessionId = targetSessionId;
      if (pendingMessagesRef.current > 0) {
        try {
          effectiveSessionId = (await flushPendingInBackground(targetSessionId)) ?? targetSessionId;
          if (!isCurrent()) return;
          if (effectiveSessionId !== targetSessionId) {
            onSessionPromotedRef.current?.(effectiveSessionId);
            return;
          }
        } catch (flushError) {
          // The repository deliberately leaves rejected, timed out, or
          // scope-mismatched inputs pending.  Keep recovery moving so the
          // current scope can refresh history and generation state.
          await reportRecoveryError(flushError);
        }
      }
      if (!isCurrent()) return;
      await refreshFromServer(effectiveSessionId).catch(() => undefined);
      if (!isCurrent() || generationRestoreEpochRef.current !== restoreEpoch) return;
      await restoreServerGenerationState(effectiveSessionId);
    } catch (recoveryError) {
      await reportRecoveryError(recoveryError);
    }
  }, [flushPendingInBackground, refreshFromServer, restoreServerGenerationState]);

  useEffect(() => {
    void load();
  }, [load]);

  const retryInitialAppContext = useInitialAppContextBinding({
    session,
    context: initialAppContext,
    enabled: isAuthenticated && runState === "idle" && pendingMessages === 0,
    bind: bindAppContext,
    onError: (bindingError) => {
      if (mountedRef.current) {
        setError(errorTextOf(bindingError, "Appコンテキストの設定に失敗しました。"));
      }
    },
  });
  const reload = useCallback(async () => {
    // Keep the current session available while the failed binding retries.
    // A parallel load of its tombstoned local ID would erase that state.
    if (retryInitialAppContext()) setError(null);
    else await load();
  }, [load, retryInitialAppContext]);

  useEffect(() => {
    const requestId = ++llmPreferenceHydrationRef.current;
    const isCurrent = () =>
      mountedRef.current && requestId === llmPreferenceHydrationRef.current;
    const defaults = createDefaultChatLlmPreferences();

    // account/server切替直後に前scopeの候補を一瞬表示しない。
    llmPreferenceScopeRef.current = null;
    llmPreferencesRef.current = defaults;
    setEffectiveGeneration(null);
    responseTargetRef.current = defaults.responseTarget;
    responseModelOptionsRef.current = defaults.responseModelOptions;
    setResponseTarget(defaults.responseTarget);
    setResponseModelOptions(defaults.responseModelOptions);
    setResponseModelOptionsLoading(false);
    setLlmPreferencesReady(false);
    setLlmModeSyncStatus("idle");
    setLlmSelectionMessage(null);

    void (async () => {
      const accountScope = isAuthenticated
        ? userId
          ? `auth:${userId}`
          : undefined
        : "anonymous";
      const scope = await resolveCurrentChatLlmPreferenceScope(accountScope);
      const cached = disableLlmPreferencePersistence
        ? null
        : await readChatLlmPreferences(scope);
      if (!isCurrent()) return;

      const preferences = cached ?? createDefaultChatLlmPreferences();
      llmPreferenceScopeRef.current = scope;
      llmPreferencesRef.current = preferences;
      responseTargetRef.current = preferences.responseTarget;
      responseModelOptionsRef.current = preferences.responseModelOptions;
      setResponseTarget(preferences.responseTarget);
      setResponseModelOptions(preferences.responseModelOptions);
      setLlmPreferencesReady(true);

      // A former global-mode retry must never mutate another model's config.
      llmPreferencesRef.current = { ...preferences, modeSyncPending: false };

    })().catch(() => {
      if (isCurrent()) setLlmPreferencesReady(true);
    });

    return () => {
      if (llmPreferenceHydrationRef.current === requestId) {
        llmPreferenceHydrationRef.current += 1;
      }
    };
  }, [
    disableLlmPreferencePersistence,
    isAuthenticated,
    userId,
  ]);

  useEffect(() => {
    const scope = llmPreferenceScopeRef.current;
    if (
      !isAuthenticated ||
      disableLlmPreferencePersistence ||
      loading ||
      !llmPreferencesReady ||
      !scope
    ) {
      return;
    }
    void refreshResponseModelOptionsForScope(scope);
  }, [
    disableLlmPreferencePersistence,
    isAuthenticated,
    llmPreferencesReady,
    loading,
    refreshResponseModelOptionsForScope,
  ]);

  useEffect(() => {
    void refreshSkillCommands();
  }, [refreshSkillCommands]);

  useEffect(() => {
    if (
      !sessionId ||
      !session ||
      (session.user_id && !session.is_local_only) ||
      promotedSubmissionSessionsRef.current.has(sessionId) ||
      !isAuthenticated ||
      !networkConnected ||
      (!networkServerReachable && isServerKnownUnreachable()) ||
      pendingMessages === 0 ||
      runState !== "idle"
    ) {
      return;
    }
    void flushPendingInBackground(sessionId)
      .then((remoteSessionId) => {
        if (!remoteSessionId) return;
        if (remoteSessionId === sessionId) {
          scheduleTerminalRefresh(0);
          return;
        }
        onSessionPromoted?.(remoteSessionId);
      })
      .catch(() => undefined);
  }, [
    isAuthenticated,
    networkConnected,
    networkServerReachable,
    flushPendingInBackground,
    onSessionPromoted,
    pendingMessages,
    runState,
    scheduleTerminalRefresh,
    session,
    sessionId,
  ]);

  // 背景にいた間に Job が差し込んだ行（質問・本人の介入・最終成果）は、生成を伴わないので
  // 接続が生きたままでも届かないことがある。前面に戻ったとき、開いている会話の差分を取り直す。
  useEffect(() => {
    if (!isFocused || !sessionId || !isAuthenticated || session?.is_local_only) return;
    let previous = AppState.currentState;
    const subscription = AppState.addEventListener("change", (next) => {
      const returned = next === "active" && previous !== "active";
      previous = next;
      if (returned) scheduleTerminalRefresh(0);
    });
    return () => subscription.remove();
  }, [isAuthenticated, isFocused, scheduleTerminalRefresh, session?.is_local_only, sessionId]);

  useEffect(() => {
    if (!isFocused || !sessionId || !isAuthenticated || !session?.user_id || session.is_local_only) {
      setIsConnected(false);
      return;
    }

    const ws = wsRef.current;
    const runtimeFocusEpoch = focusEpoch;
    const connectionGeneration = ++connectionGenerationRef.current;
    const isCurrentRuntime = () =>
      mountedRef.current &&
      focusedRef.current &&
      focusEpochRef.current === runtimeFocusEpoch &&
      connectionGenerationRef.current === connectionGeneration &&
      activeGenerationSessionRef.current === sessionId;
    let runtimeScope: ConversationRefreshScope | null = null;
    const runtimeScopePromise = readConversationRefreshScope()
      .then((scope) => {
        if (isCurrentRuntime()) runtimeScope = scope;
        return scope;
      })
      .catch(() => null);
    const isRuntimeScopeCurrent = async () => {
      const capturedScope = runtimeScope ?? await runtimeScopePromise;
      if (!capturedScope || !isCurrentRuntime()) return false;
      const currentScope = await readConversationRefreshScope().catch(() => null);
      return Boolean(
        currentScope &&
        currentScope.auth === capturedScope.auth &&
        currentScope.server === capturedScope.server &&
        isCurrentRuntime(),
      );
    };
    const invalidateStaleRuntime = () => {
      if (!isCurrentRuntime()) return;
      connectionGenerationRef.current += 1;
      ws.disconnect();
      setIsConnected(false);
      setRuntimeScopeSignal((value) => value + 1);
    };
    ws.setOnConnectionChange((connected) => {
      void (async () => {
        if (!(await isRuntimeScopeCurrent())) {
          invalidateStaleRuntime();
          return;
        }
        if (!isCurrentRuntime()) return;
        setIsConnected(connected);
        if (connected) {
          void recoverConnectedRuntime(sessionId, runtimeFocusEpoch, connectionGeneration);
        }
      })().catch(() => {
        invalidateStaleRuntime();
      });
    });
    ws.setOnMessage((msg: WSMessage) => {
      void (async () => {
        if (!(await isRuntimeScopeCurrent())) {
          invalidateStaleRuntime();
          return;
        }
        if (!isCurrentRuntime()) return;
        switch (msg.type) {
        case "plan_approval_request": {
          const data = (msg.data ?? {}) as Record<string, unknown>;
          const response = materialApprovalResponse(data);
          const requestId = typeof data.request_id === "string" ? data.request_id : "";
          const targetSessionId = typeof data.session_id === "string" ? data.session_id : "";
          if (!requestId || targetSessionId !== sessionId || !response) {
            setActivityMessage("承認内容を確認できません。手順を再確認してください。");
            break;
          }
          setPendingPermissions((prev) => [{ requestId, toolName: "手順の確認",
            description: typeof data.plan_text === "string" ? data.plan_text : "この内容で確定しますか？",
            toolArgs: data.material_action_preview as Record<string, unknown>,
            materialApproval: { sessionId: targetSessionId, response },
            receivedAt: new Date().toISOString(), status: "pending" as const },
            ...prev.filter((request) => request.requestId !== requestId)]);
          break;
        }
        case "llm_mode_change":
          // This event describes the server default, not this turn's selection.
          break;
        case "external_llm_permission_request": {
          const data = (msg.data ?? {}) as Record<string, unknown>;
          const requestId = String(data.request_id ?? "");
          if (!requestId) return;
          setPendingPermissions((prev) => [
            {
              requestId,
              toolName: String(data.tool_name ?? data.tool ?? "tool"),
              description: String(data.description ?? "このツール実行を許可しますか？"),
              riskSummary:
                typeof data.risk_summary === "string" ? data.risk_summary : undefined,
              toolArgs:
                data.tool_args && typeof data.tool_args === "object"
                  ? (data.tool_args as Record<string, unknown>)
                  : {},
              receivedAt: new Date().toISOString(),
              status: "pending",
            },
            ...prev.filter((request) => request.requestId !== requestId),
          ]);
          break;
        }
        case "tool_start":
          setActiveTool(String(msg.tool ?? "unknown"));
          setActivityMessage(
            extractActivityMessage(msg) ??
              `${String(msg.tool ?? "ツール")} を実行しています...`,
          );
          break;
        case "tool_end":
          setActiveTool(null);
          setActivityMessage(
            extractActivityMessage(msg) ?? "ツール実行が完了しました。",
          );
          break;
        case "reasoning_progress":
        case "status_update":
          setActivityMessage(extractActivityMessage(msg));
          break;
        case "job.updated":
          // Job の配送（質問・本人の介入・最終成果）はサーバーがこの会話へ保存した直後に
          // これを送る（進捗の通知は attempt_id を持つので対象外）。new_message を
          // 取りこぼしても、この通知で差分を取り直す。
          if (!msg.attempt_id) scheduleTerminalRefresh(0);
          break;
        case "new_message":
          // 他の書き手（Job の配送）が保存した行は保存済みの行で届く。この端末の生成や
          // 待機とは無関係なので、待機表示は触らず差分だけ取り直す。
          if (persistedRowAnnouncementId(msg)) {
            scheduleTerminalRefresh(0);
            break;
          }
          setActivityMessage(null);
          setIsWaiting(false);
          {
            const data =
              msg.data && typeof msg.data === "object"
                ? (msg.data as Record<string, unknown>)
                : {};
            const role = String(data.type ?? msg.role ?? "");
            const clientMessageId = String(data.client_message_id ?? "").trim();
            const isLocalUserMessage =
              role === "user" &&
              Boolean(clientMessageId) &&
              messagesStateRef.current.some(
                (message) =>
                  message.id === clientMessageId ||
                  message.metadata?.client_message_id === clientMessageId,
              );
            // 自分が楽観表示済みのuserイベントだけは再取得しない。
            // 外部端末の入力や保存されないassistant/system通知は反映する。
            if (!isLocalUserMessage) scheduleTerminalRefresh(0);
          }
          break;
        case "conversation_persisted": {
          if (isAssistantPersistenceEvent(msg)) {
            const expectedIdentity =
              generationEventGateRef.current.matchingTerminal(
                msg,
                getGenerationIdentity(),
                { allowIdentityless: false },
              );
            if (expectedIdentity) {
              generationLifecycleRef.current += 1;
              // One run's persistence must not retire the other concurrent
              // runs bound to the same generation (see stream_end).
              const otherRunsRemain =
                generationEventGateRef.current.completeTransport(msg, expectedIdentity);
              if (!otherRunsRemain) {
                clearServerGenerationState("terminal", expectedIdentity);
              }
            }
            // グループ応答ではassistant保存イベントが複数回届くため、
            // stream_endとの順序に依存せず、最後のイベントから一度だけ
            // 取得するようdebounceする。
            scheduleTerminalRefresh(350, Boolean(expectedIdentity));
          }
          const persisted = parseConversationPersistedEvent(msg, sessionId);
          if (persisted && isUserPersistenceEvent(persisted)) {
            // Another participant's (or our own, from another device)
            // human message: confirm our own outbox row, then pull the
            // delta so the persisted row replaces the optimistic bubble.
            if (
              persisted.clientMessageId &&
              (isOwnPersistedMessage(persisted, userId) ||
                messagesStateRef.current.some(
                  (message) =>
                    message.id === persisted.clientMessageId ||
                    message.metadata?.client_message_id ===
                      persisted.clientMessageId,
                ))
            ) {
              acknowledgeMessage(
                persisted.clientMessageId,
                persisted.messageId,
              );
            }
            scheduleTerminalRefresh(0);
          }
          break;
        }
        case "message_ack": {
          const ack = parseMessageAckEvent(msg, sessionId);
          if (ack) {
            acknowledgeMessage(ack.clientMessageId, ack.messageId);
            scheduleTerminalRefresh(0);
          }
          break;
        }
        case "ai_state": {
          const aiStateEvent = parseAiStateEvent(msg, sessionId);
          if (aiStateEvent) {
            setAiState({
              sessionId,
              agentRunId: aiStateEvent.agentRunId,
              state: aiStateEvent.state,
              reason: aiStateEvent.reason,
              receivedAt: new Date().toISOString(),
            });
            // A terminal AI state never removes human messages; it only
            // clears the local waiting indicator when no generation is
            // still active for this session (a stale terminal for an old
            // run must not clear a newer run's waiting state).
            if (
              isTerminalAiState(aiStateEvent.state) &&
              !getGenerationIdentity()
            ) {
              setIsWaiting(false);
            }
          }
          break;
        }
        case "stream_start":
          if (!generationEventGateRef.current.acceptsStart(msg)) break;
          generationLifecycleRef.current += 1;
          {
            const data =
              msg.data && typeof msg.data === "object"
                ? (msg.data as Record<string, unknown>)
                : {};
            const requestId = String(
              msg.agent_run_id ?? data.agent_run_id ?? `ws-${Date.now()}`,
            );
            const identity =
              getGenerationIdentity() ??
              beginServerGeneration(sessionId, requestId);
            if (!identity) break;
            generationEventGateRef.current.bind(msg, identity);
            streamBufferRef.current?.switchIdentity({
              sessionId: identity.sessionId,
              lifecycleId: identity.lifecycleId,
            });
            markServerGenerationStreaming();
          }
          setIsWaiting(false);
          setIsStreaming(true);
          setActiveTool(null);
          setActivityMessage(extractActivityMessage(msg) ?? "応答を生成しています...");
          setStreamContent("");
          break;
        case "stream_token":
          if (!generationEventGateRef.current.acceptsToken(msg, getGenerationIdentity())) break;
          if (msg.content) {
            const identity = getGenerationIdentity();
            if (identity) {
              streamBufferRef.current?.append(
                {
                  sessionId: identity.sessionId,
                  lifecycleId: identity.lifecycleId,
                },
                String(msg.content),
              );
            }
          }
          break;
        case "stream_end":
        case "response": {
          const expectedIdentity =
            generationEventGateRef.current.matchingTerminal(
              msg,
              getGenerationIdentity(),
              { allowIdentityless: true },
            );
          if (expectedIdentity) {
            generationLifecycleRef.current += 1;
            // One run's terminal must not retire the other concurrent runs
            // bound to the same generation: retire only this event's
            // transport ids and keep the identity/buffer alive while runs
            // remain, so the survivor keeps accepting tokens.
            const otherRunsRemain =
              generationEventGateRef.current.completeTransport(msg, expectedIdentity);
            if (!otherRunsRemain) {
              clearServerGenerationState("terminal", expectedIdentity);
            }
          }
          scheduleTerminalRefresh();
          break;
        }
        case "stream_cancelled": {
          const expectedIdentity =
            generationEventGateRef.current.matchingTerminal(
              msg,
              getGenerationIdentity(),
              { allowIdentityless: true },
            );
          if (!expectedIdentity) {
            for (const persistedMessage of cancelledAssistantMessages(
              msg,
              sessionId,
              "",
            )) {
              upsertServerMessage(persistedMessage);
            }
            scheduleTerminalRefresh(0);
            break;
          }
          generationLifecycleRef.current += 1;
          if (msg.status === "cancellation_pending") {
            markServerGenerationCancelling();
            setIsWaiting(true);
            setIsStreaming(false);
            setActiveTool(null);
            setActivityMessage("停止処理を継続しています…");
            break;
          }
          cancelScheduledRefresh();
          const partialStreamContent = finalizeStream(
            "cancel",
            expectedIdentity,
          );
          const persistedMessages = cancelledAssistantMessages(
            msg,
            sessionId,
            partialStreamContent,
          );
          for (const persistedMessage of persistedMessages) {
            upsertServerMessage(persistedMessage);
          }
          const failedRunIds = Array.isArray(msg.persistence_failed_run_ids)
            ? msg.persistence_failed_run_ids.filter(
                (item): item is string => typeof item === "string",
              )
            : [];
          const liveRunId = String(msg.agent_run_id ?? "").trim();
          const failedBufferRunId =
            failedRunIds.length === 1
              ? failedRunIds[0]
              : failedRunIds.length > 1
                ? undefined
                : (liveRunId || undefined);
          const failedBufferKey =
            failedRunIds.length > 0
              ? [...failedRunIds].sort().join("-")
              : (failedBufferRunId ?? "unknown-run");
          if (
            msg.persistence_failed === true &&
            partialStreamContent.trim()
          ) {
            void preserveFailedCancelledMessage(
              sessionId,
              partialStreamContent,
              failedBufferRunId,
              failedBufferKey,
            );
          }
          clearServerGenerationState("cancel", expectedIdentity);
          generationEventGateRef.current.complete(expectedIdentity);
          scheduleTerminalRefresh(0);
          if (msg.persistence_failed === true) {
            setError("停止しましたが、一部の途中応答を保存できませんでした。");
          }
          break;
        }
        case "conversation_title_updated":
        case "title_updated": {
          const data =
            msg.data && typeof msg.data === "object"
              ? (msg.data as Record<string, unknown>)
              : {};
          const eventSessionId = String(msg.session_id ?? data.session_id ?? "");
          const title = String(msg.title ?? data.title ?? "").trim();
          const source =
            msg.source === "fallback" || data.source === "fallback"
              ? "fallback"
              : "llm";
          if (title && (!eventSessionId || eventSessionId === sessionId)) {
            void applyGeneratedTitle(sessionId, title, source);
          }
          break;
        }
        }
      })().catch(() => {
        invalidateStaleRuntime();
      });
    });
    void ws.connect(sessionId);
    return () => ws.disconnect();
  }, [
    acknowledgeMessage,
    applyGeneratedTitle,
    beginServerGeneration,
    cancelScheduledRefresh,
    clearServerGenerationState,
    finalizeStream,
    focusEpoch,
    getGenerationIdentity,
    isAuthenticated,
    isFocused,
    markServerGenerationCancelling,
    markServerGenerationStreaming,
    onSessionPromoted,
    recoverConnectedRuntime,
    preserveFailedCancelledMessage,
    runtimeScopeSignal,
    scheduleTerminalRefresh,
    session?.user_id,
    sessionId,
    upsertServerMessage,
    userId,
  ]);

  useEffect(() => {
    return () => {
      for (const poller of Object.values(jobPollersRef.current)) {
        clearInterval(poller);
      }
      for (const stopTracking of Object.values(jobPollerStopsRef.current)) {
        stopTracking();
      }
      jobPollersRef.current = {};
      jobPollerStopsRef.current = {};
      jobPollFlightsRef.current.clear();
    };
  }, []);

  return {
    session,
    messages,
    visibleMessages,
    timeline,
    diagnostics,
    commands,
    pendingPermissions,
    jobs,
    loading,
    error,
    streamContent,
    llmMode: selectedServerEffort.value,
    llmModeOptions: selectedServerEffort.options,
    llmModeLabels: selectedServerEffort.labels,
    llmModeKind: selectedServerEffort.kind,
    llmModeSyncStatus,
    llmSelectionMessage,
    llmPreferencesReady,
    effectiveGeneration,
    responseModelOptions,
    responseModelOptionsLoading,
    responseTarget,
    skillCommands,
    retryingMessageIds,
    branchSelections,
    load: reload,
    refreshFromServer,
    stopGeneration,
    sendConversationCommand,
    retryPendingMessage,
    cancelPendingMessage,
    respondPermission,
    startDeepResearch,
    editMessage,
    rerunMessage,
    switchBranch,
    changeLlmMode,
    changeResponseTarget,
    refreshLlmMode,
    refreshResponseModelOptions,
    refreshSkillCommands,
    changeCharacter,
    changeAgent,
    adoptServerAgent,
    agentCatalog,
    agentCatalogLoading,
    refreshAgentCatalog,
    serverGenerationActive,
    aiState,
    agentRuns,
    agentRunErrors,
    retryAgentRun,
    updateSessionTitle,
    changeProject,
    bindAppContext,
    steerGeneration,
    groupRespond,
    forkConversation,
    getContextSnapshot,
  };
}
