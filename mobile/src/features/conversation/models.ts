import type {
  ChatResponseModelOption,
  ChatResponseModelSelection,
  ConversationMessage,
  ConversationSession,
} from "../../types/api";
import type { DirectMobileLlmSelection } from "../../lib/mobile-llm";
import type { ChatResponseTarget } from "./chat-llm-preferences";
import type {
  ChatCommandCapability,
  SkillSlashCommand,
} from "./chat-commands";
import type { ChatAttachmentMetadata } from "../../lib/chat-api";
import type { JobQuestionReply } from "./job-question-reply";

export type UserCapability = "anonymous" | "authenticated" | "admin" | "restricted";

export type SessionCapability =
  | "canChat"
  | "canAttach"
  | "canResearch"
  | "canUseTools"
  | "canManageRuntime"
  | "canGroupRespond"
  | "canSync"
  | "canEdit";

export type ConnectionCapability =
  | "online"
  | "degraded"
  | "offline"
  | "local-only";

export type SessionKind = "normal" | "group";

export type TransportState =
  | "websocket-connected"
  | "reconnecting"
  | "rest-dispatch"
  | "offline";

export type MessageState =
  | "local-draft"
  | "queued"
  | "dispatched"
  | "persisted"
  | "failed";

export type RunState =
  | "idle"
  | "waiting"
  | "streaming"
  | "tool-running"
  | "permission-required"
  | "job-running"
  | "background-running";

export type SyncState =
  | "clean"
  | "pending-upload"
  | "pending-refresh"
  | "conflict";

export type LlmSelectionSyncStatus =
  | "idle"
  | "pending"
  | "syncing"
  | "synced"
  | "unsynced"
  | "rejected";

/** 直近の生成で実際に使われた provider/model/effort。 */
export type EffectiveGenerationRoute =
  | {
      kind: "server";
      provider?: string;
      model?: string;
      reasoningEffort?: string;
      fallback?: boolean;
    }
  | {
      kind: "direct";
      provider: string;
      model: string;
      reasoningEffort?: string;
      fallback?: boolean;
    };

export type ConversationCommandId =
  | "send-message"
  | "attach-file"
  | "deep-research"
  | "group-respond"
  | "edit-message"
  | "rerun-message"
  | "switch-model"
  | "project-context"
  | "sync-now"
  | "open-settings";

export type ConversationCommand = {
  id: ConversationCommandId;
  label: string;
  description: string;
  icon: string;
  category: "message" | "job" | "context" | "session" | "settings";
  enabled: boolean;
  reason?: string;
};

export type ConversationDiagnostics = {
  userCapability: UserCapability;
  sessionKind: SessionKind;
  sessionCapabilities: SessionCapability[];
  connectionCapability: ConnectionCapability;
  transportState: TransportState;
  runState: RunState;
  syncState: SyncState;
  activeTool: string | null;
  activityMessage: string | null;
  pendingMessages: number;
  lastRefreshAt?: string | null;
  serverCheckedAt?: number | null;
};

export type PermissionRequest = {
  requestId: string;
  toolName: string;
  description: string;
  riskSummary?: string;
  toolArgs: Record<string, unknown>;
  /** Present only for a validated, request-bound HumanInteractionManager approval. */
  materialApproval?: { sessionId: string; response: Record<string, unknown> };
  receivedAt: string;
  status: "pending" | "approved" | "denied" | "expired" | "completed";
};

export type ConversationJobType =
  | "deep_research"
  | "agent_run"
  | "file_analysis"
  | "sync_repair"
  | "future";

export type ConversationJob = {
  id: string;
  type: ConversationJobType;
  title: string;
  status: "queued" | "running" | "finalizing" | "completed" | "failed" | "cancelled";
  progress: number;
  progressText?: string;
  resultText?: string;
  error?: string | null;
  sourceScope?: string | null;
  createdAt: string;
  updatedAt: string;
};

export type ConversationEvent =
  | {
      id: string;
      kind: "permission";
      title: string;
      description: string;
      severity: "info" | "warning" | "danger";
      request: PermissionRequest;
    }
  | {
      id: string;
      kind: "job";
      title: string;
      description: string;
      severity: "info" | "warning" | "danger";
      job: ConversationJob;
    }
  | {
      id: string;
      kind: "sync";
      title: string;
      description: string;
      severity: "info" | "warning" | "danger";
    }
  | {
      id: string;
      kind: "tool";
      title: string;
      description: string;
      severity: "info" | "warning" | "danger";
      toolName: string;
    }
  | {
      id: string;
      kind: "progress";
      title: string;
      description: string;
      severity: "info" | "warning" | "danger";
    };

export type TimelineItem =
  | { id: string; type: "message"; message: ConversationMessage }
  | { id: string; type: "event"; event: ConversationEvent }
  | { id: string; type: "stream"; content: string };

export type SendConversationCommand = {
  message: string;
  submissionId?: string;
  retryMessageId?: string;
  projectId?: string | null;
  /** Context-only project hint; never binds a projectless root session. */
  contextProjectHintId?: string | null;
  appId?: string | null;
  appTargetId?: string | null;
  includeProjectContext?: boolean;
  agentMode?: string;
  /** Agent binding snapshot to include in the server dispatch CAS guard. */
  expectedAgentId?: string | null;
  editMessageId?: string;
  target?:
    | { kind: "server"; responseModel?: ChatResponseModelSelection }
    | { kind: "direct"; selection: DirectMobileLlmSelection };
  commandCapabilities?: ChatCommandCapability[];
  attachments?: ChatAttachmentMetadata[];
  /**
   * 「この質問に回答」で返信する Job の質問。これを付けた発言だけが回答として
   * 扱われ、付けない発言は質問の直後でも通常の相談になる。再送でも保たれる。
   */
  jobQuestionReply?: JobQuestionReply;
};

export type ConversationControllerSnapshot = {
  session: ConversationSession | null;
  messages: ConversationMessage[];
  visibleMessages: ConversationMessage[];
  timeline: TimelineItem[];
  diagnostics: ConversationDiagnostics;
  commands: ConversationCommand[];
  pendingPermissions: PermissionRequest[];
  jobs: ConversationJob[];
  loading: boolean;
  error: string | null;
  streamContent: string;
  llmMode: string;
  llmModeOptions: string[];
  llmModeLabels: Record<string, string>;
  llmModeKind: string | null;
  llmModeSyncStatus: LlmSelectionSyncStatus;
  llmSelectionMessage: string | null;
  llmPreferencesReady: boolean;
  effectiveGeneration: EffectiveGenerationRoute | null;
  responseModelOptions: ChatResponseModelOption[];
  responseModelOptionsLoading: boolean;
  responseTarget: ChatResponseTarget;
  skillCommands: SkillSlashCommand[];
  retryingMessageIds: string[];
};
