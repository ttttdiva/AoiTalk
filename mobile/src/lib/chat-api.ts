/**
 * チャットAPI
 */

import { fetchApi } from "./api-client";
import { captureConversationListScope } from "./conversation-list-scope";
import { CHAT_TIMEOUT } from "../constants/config";
import type {
  ChatResponseModelSelection,
  AgentRun,
  ConversationAgent,
  ConversationSession,
  ConversationHistoryStatus,
  ConversationMessage,
  LlmModelCatalogResponse,
} from "../types/api";
import type { components as GeneratedApiComponents } from "../types/api-types.gen";
import { requireCharacterSlug } from "./character-api";

type CanonicalConversationSearchResponse =
  GeneratedApiComponents["schemas"]["ConversationSearchResponse"];
type CanonicalConversationHistoryResponse =
  GeneratedApiComponents["schemas"]["ConversationHistoryListResponse"];
import type {
  ChatCommandCapability,
  SkillSlashCommand,
} from "../features/conversation/chat-commands";
import { skillSlashCommands } from "../features/conversation/chat-commands";
import { conversationPerformanceDiagnostics } from "../features/conversation/performance-diagnostics";

export type LlmMode = string;

/** セッションへ紐付ける App/Target コンテキスト。 */
export type ChatAppContext = {
  appId: string;
  appTargetId?: string | null;
  projectId?: string | null;
};

export type CreateSessionOptions = ChatAppContext & {
  /** Stable local UUID; the dedicated PUT is safe after a lost response. */
  clientSessionId?: string;
  /** Agent主体を新規会話へ任意にbindingする。 */
  agentId?: string | null;
  mainRoute?: {
    provider?: string;
    model?: string;
    effort?: string;
  } | null;
};

export type ContextSnapshotCategory = {
  id?: string;
  category?: string;
  label?: string;
  input_tokens?: number | null;
  tokens?: number | null;
  chars?: number | null;
  [key: string]: unknown;
};

export type ContextRequestSnapshot = {
  id?: string;
  request_index?: number;
  request_count?: number;
  requests_omitted?: number;
  request_kind?: string;
  captured_at?: string | null;
  created_at?: string | null;
  input_tokens?: number | null;
  context_window_tokens?: number | null;
  remaining_tokens?: number | null;
  percentage?: number | null;
  usage_percent?: number | null;
  provider?: string | null;
  model?: string | null;
  measurement?: string;
  categories?: ContextSnapshotCategory[];
  components?: ContextSnapshotCategory[];
  [key: string]: unknown;
};

export type ContextSnapshot = ContextRequestSnapshot & {
  session_id?: string;
  message_id?: string;
  main?: ContextRequestSnapshot | null;
  requests?: ContextRequestSnapshot[];
  effective?: {
    main?: ContextRequestSnapshot | null;
    [key: string]: unknown;
  } | null;
};

export type ContextSnapshotResponse = {
  success?: boolean;
  status: "available" | "unavailable" | "missing" | string;
  snapshot?: ContextSnapshot | null;
};

/**
 * Resolve the one Main request to show in the compact mobile context rail.
 * Newer servers expose `snapshot.main`; transitional servers may expose it
 * under `snapshot.effective.main`, while legacy servers put Main at top level.
 */
export function resolveMainContextSnapshot(
  snapshot?: ContextSnapshot | null,
): ContextRequestSnapshot | null {
  if (!snapshot) return null;
  return snapshot.main ?? snapshot.effective?.main ?? snapshot;
}

export type ConversationSearchResult = {
  id: string;
  match_type: "message" | "session" | string;
  session_id: string;
  message_id?: string | null;
  title: string;
  character_name: string;
  role?: "user" | "assistant" | "system" | string | null;
  snippet: string;
  created_at?: string | null;
  last_activity?: string | null;
  project_id?: string | null;
  /** Same server-owned projection used by the history list. */
  history_status?: ConversationHistoryStatus | null;
  history_completed_at?: string | null;
  is_pinned?: boolean;
  pinned_at?: string | null;
};

export type GenerationSteerResponse = {
  success: boolean;
  queued?: boolean;
  interrupted?: boolean;
  blocked?: boolean;
  status?: string;
  agent_run_id?: string | null;
  client_message_id?: string | null;
  user_message_id?: string | null;
  persistence_failed?: boolean;
  duplicate?: boolean;
  session_id: string;
};

export type ConversationForkResponse = {
  success: boolean;
  session: ConversationSession;
};

export type GroupCharacterResponse = {
  character_slug: string;
  character_name: string;
  content: string;
};

export type GroupUserCandidate = {
  id: string;
  username: string;
  display_name?: string | null;
  /** Project付きの場合のみ意味を持つ。Projectなしでは常に true。 */
  eligible: boolean;
  ineligible_reason?: string | null;
};

export type GroupUserCandidatesResponse = {
  users: GroupUserCandidate[];
  total: number;
  has_more: boolean;
  project_readable: boolean;
};

export type ChatAttachmentMetadata = {
  name: string;
  path?: string;
  project_relative_path?: string;
  kind?: "wbs" | "issue" | "risk" | "request" | "attachment" | string;
  registered?: boolean;
  size?: number;
  mime_type?: string;
  upload_failed?: boolean;
  error?: string;
};

/** Keep only server-recognised attachment metadata; never upload local blobs. */
export function sanitizeChatAttachmentMetadata(
  value: unknown,
): ChatAttachmentMetadata[] {
  if (!Array.isArray(value)) return [];
  return value.slice(0, 8).flatMap((raw) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return [];
    const input = raw as Record<string, unknown>;
    const name =
      typeof input.name === "string"
        ? input.name.trim()
        : typeof input.display_name === "string"
          ? input.display_name.trim()
          : typeof input.file_name === "string"
            ? input.file_name.trim()
            : "";
    if (!name) return [];
    const item: ChatAttachmentMetadata = { name };
    const stringKeys = [
      "path",
      "project_relative_path",
      "kind",
      "mime_type",
      "error",
    ] as const;
    for (const key of stringKeys) {
      if (typeof input[key] === "string" && input[key].trim()) {
        item[key] = input[key].trim();
      }
    }
    if (typeof input.registered === "boolean") item.registered = input.registered;
    if (typeof input.upload_failed === "boolean") item.upload_failed = input.upload_failed;
    if (typeof input.size === "number" && Number.isFinite(input.size) && input.size >= 0) {
      item.size = input.size;
    }
    return [item];
  });
}

export type LlmModeResponse = {
  mode: LlmMode;
  available_modes?: LlmMode[];
  labels?: Record<string, string>;
  kind?: string;
  provider?: string;
  model?: string;
  success?: boolean;
  message?: string;
};

type ConversationMessageWire = Omit<
  ConversationMessage,
  "branch_count" | "branch_index" | "is_active_branch"
> & {
  branch_count?: number | null;
  branch_index?: number | null;
  is_active_branch?: boolean | null;
};

type ConversationMessagesWireResponse = {
  success?: boolean;
  messages: ConversationMessageWire[];
  server_time: string;
};

export type ConversationMessagesResponse = {
  success?: boolean;
  messages: ConversationMessage[];
  server_time: string;
};

function normalizeConversationMessage(
  message: ConversationMessageWire,
): ConversationMessage {
  return {
    ...message,
    branch_index: message.branch_index ?? 0,
    is_active_branch: message.is_active_branch ?? true,
  };
}

export type ResumeSessionOptions = {
  includeMessages?: boolean;
};

export const chatApi = {
  async getLlmMode(): Promise<LlmModeResponse> {
    return fetchApi<LlmModeResponse>("/api/llm/mode");
  },

  async setLlmMode(mode: LlmMode): Promise<LlmModeResponse> {
    return fetchApi<LlmModeResponse>("/api/llm/mode", {
      method: "POST",
      body: JSON.stringify({ mode }),
    });
  },

  async getLlmModelCatalog(options: {
    refresh?: boolean;
    provider?: string | null;
  } = {}): Promise<LlmModelCatalogResponse> {
    const query = new URLSearchParams();
    if (options.refresh) query.set("refresh", "true");
    if (options.provider?.trim()) query.set("provider", options.provider.trim());
    const suffix = query.toString() ? `?${query.toString()}` : "";
    const path = `/api/llm/models${suffix}`;
    return options.refresh
      ? fetchApi<LlmModelCatalogResponse>(path, {}, 60_000)
      : fetchApi<LlmModelCatalogResponse>(path);
  },

  async listSkillSlashCommands(projectId?: string | null): Promise<SkillSlashCommand[]> {
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    const data = await fetchApi<{
      skills?: Array<{ name: string; description?: string; trigger_mode?: string }>;
    }>(`/api/skills${query}`);
    return skillSlashCommands(data.skills ?? []);
  },

  /** セッション一覧取得（App/Target絞り込みにも対応） */
  async listSessions(
    projectId?: string,
    options?: { appId?: string | null; appTargetId?: string | null },
  ): Promise<ConversationSession[]> {
    const query = new URLSearchParams();
    if (projectId) query.set("project_id", projectId);
    if (options?.appId) query.set("app_id", options.appId);
    if (options?.appTargetId) query.set("app_target_id", options.appTargetId);
    const scope = await captureConversationListScope();
    const pageSize = 200;
    const sessions: ConversationSession[] = [];
    const seenIds = new Set<string>();
    const seenOffsets = new Set<number>();
    let offset = 0;
    for (let page = 0; page < 100; page += 1) {
      if (seenOffsets.has(offset)) throw new Error("会話一覧のページ指定が循環しました。");
      seenOffsets.add(offset);
      query.set("limit", String(pageSize));
      query.set("offset", String(offset));
      const data = await fetchApi<CanonicalConversationHistoryResponse & { has_more?: boolean; next_offset?: number | null }>(
        `/api/conversations?${query.toString()}`,
      );
      await scope.assertCurrent();
      const entries = data.conversations as unknown as ConversationSession[];
      for (const item of entries) {
        if (!seenIds.has(item.id)) { seenIds.add(item.id); sessions.push(item); }
      }
      // Older servers lack pagination metadata. Newer servers report the raw
      // page boundary even when access control removes every visible entry.
      const hasMore = data.has_more ?? entries.length === pageSize;
      if (!hasMore) return sessions;
      const next = data.next_offset ?? offset + pageSize;
      if (!Number.isInteger(next) || next <= offset) throw new Error("会話一覧のページ指定が不正です。");
      offset = next;
    }
    throw new Error("会話一覧が上限を超えました。");
  },

  /** 認証済みユーザーが利用できる安全なAgentカタログ。 */
  async listConversationAgents(options: {
    sessionId?: string | null;
    projectId?: string | null;
  } = {}): Promise<{ agents: ConversationAgent[] }> {
    const query = new URLSearchParams();
    if (options.sessionId?.trim()) query.set("session_id", options.sessionId.trim());
    if (options.projectId?.trim()) query.set("project_id", options.projectId.trim());
    const suffix = query.toString() ? `?${query.toString()}` : "";
    return fetchApi<{ agents: ConversationAgent[] }>(
      `/api/conversation-agents${suffix}`,
      {},
      CHAT_TIMEOUT,
    );
  },

  /** Agentに紐付く会話をACL適用済みのprojectionとして取得する。 */
  async listAgentConversations(
    agentId: string,
  ): Promise<{ sessions: ConversationSession[] }> {
    return fetchApi<{ sessions: ConversationSession[] }>(
      `/api/agents/${encodeURIComponent(agentId)}/conversations`,
      {},
      CHAT_TIMEOUT,
    );
  },

  /** Agent主体のrun履歴。サーバーが返す安全なprojectionだけを扱う。 */
  async listAgentRuns(
    agentId: string,
  ): Promise<{ runs: AgentRun[] }> {
    return fetchApi<{ runs: AgentRun[] }>(
      `/api/agents/${encodeURIComponent(agentId)}/agent-runs`,
      {},
      CHAT_TIMEOUT,
    );
  },

  /** 既存セッションのAgent bindingをCASで変更する。 */
  async updateSessionAgent(
    sessionId: string,
    agentId: string | null,
    expectedAgentId: string | null,
  ): Promise<ConversationSession> {
    const data = await fetchApi<{
      success?: boolean;
      session: ConversationSession;
    }>(
      `/api/conversations/${encodeURIComponent(sessionId)}/agent`,
      {
        method: "PATCH",
        body: JSON.stringify({
          agent_id: agentId,
          expected_agent_id: expectedAgentId,
        }),
      },
      CHAT_TIMEOUT,
    );
    return data.session;
  },

  /** Canonical FastAPI online conversation search endpoint. */
  async searchConversations(
    query: string,
    projectId?: string | null,
    limit = 50,
  ): Promise<{ results: ConversationSearchResult[]; total: number }> {
    const normalized = query.trim();
    if (!normalized) return { results: [], total: 0 };
    const params = new URLSearchParams({
      q: normalized,
      limit: String(Math.min(50, Math.max(1, Math.floor(limit)))),
    });
    if (projectId) params.set("project_id", projectId);
    return fetchApi<CanonicalConversationSearchResponse>(
      `/api/conversations/search?${params.toString()}`,
      {},
      CHAT_TIMEOUT,
    );
  },

  async searchSessions(
    query: string,
    projectId?: string | null,
    limit = 50,
  ): Promise<{ results: ConversationSearchResult[]; total: number }> {
    return this.searchConversations(query, projectId, limit);
  },

  /** セッション作成 */
  async createSession(
    characterName: string,
    projectId?: string,
    options?: Partial<CreateSessionOptions> | null,
    legacyAppContext?: { appId: string; targetId?: string | null } | null,
    legacyMainRoute?: CreateSessionOptions["mainRoute"],
  ): Promise<ConversationSession> {
    const normalizedOptions: Partial<CreateSessionOptions> =
      options && ("appId" in options || "appTargetId" in options || "mainRoute" in options || "clientSessionId" in options || "agentId" in options)
        ? options
        : {
            ...(legacyAppContext?.appId ? { appId: legacyAppContext.appId } : {}),
            ...(legacyAppContext?.targetId
              ? { appTargetId: legacyAppContext.targetId }
              : {}),
            ...(legacyMainRoute ? { mainRoute: legacyMainRoute } : {}),
          };
    const body: Record<string, unknown> = {
      character_name: requireCharacterSlug(characterName),
    };
    if (projectId) body.project_id = projectId;
    if (normalizedOptions.appId) body.app_id = normalizedOptions.appId;
    if (normalizedOptions.appTargetId) body.app_target_id = normalizedOptions.appTargetId;
    if (normalizedOptions.agentId !== undefined) {
      body.agent_id = normalizedOptions.agentId;
    }
    const mainRoute = normalizedOptions.mainRoute;

    const data = await fetchApi<{
      session: ConversationSession;
      first_message?: string;
    }>(
      normalizedOptions.clientSessionId
        ? `/api/conversations/client/${encodeURIComponent(normalizedOptions.clientSessionId)}`
        : "/api/conversations",
      {
        // Never fall back to POST on a legacy server's 404/405. That request
        // cannot safely be replayed when its response is lost.
        method: normalizedOptions.clientSessionId ? "PUT" : "POST",
        body: JSON.stringify({
          ...body,
          ...(mainRoute?.provider && mainRoute?.model
            ? { main_route: mainRoute }
            : {}),
        }),
      },
      CHAT_TIMEOUT,
    );
    return data.session;
  },

  /**
   * メッセージを永続化する（AIを発火させず role+content だけ保存）。
   * ローカル専用セッションのサーバー同期で使用する。
   */
  async addMessage(
    sessionId: string,
    data: {
      role: "user";
      content: string;
      client_message_id?: string;
    },
  ): Promise<ConversationMessage> {
    const result = await fetchApi<{
      success?: boolean;
      message: ConversationMessage;
    }>(
      `/api/conversations/${sessionId}/messages`,
      { method: "POST", body: JSON.stringify(data) },
      CHAT_TIMEOUT,
    );
    return result.message;
  },

  /**
   * Promote an assistant row from a native local-session transcript.
   *
   * The normal message endpoint intentionally accepts user rows only.  Keep
   * this explicit method separate so callers cannot accidentally turn a
   * regular client write into an assistant/system injection.
   */
  async importLocalAssistantMessage(
    sessionId: string,
    data: {
      role: "assistant";
      content: string;
      client_message_id: string;
    },
  ): Promise<ConversationMessage> {
    const result = await fetchApi<{
      success?: boolean;
      message: ConversationMessage;
    }>(
      `/api/conversations/${sessionId}/local-import/messages`,
      { method: "POST", body: JSON.stringify(data) },
      CHAT_TIMEOUT,
    );
    return result.message;
  },

  /** メッセージ取得（アクティブブランチのみ） */
  async getMessages(sessionId: string): Promise<ConversationMessage[]> {
    const data = await this.getMessagesDelta(sessionId);
    return data.messages;
  },

  /**
   * メッセージ全量/差分取得。
   *
   * since は直前にサーバーが返した server_time をそのまま渡す。5秒の
   * overlap はサーバー側で行われ、SQLite側のrevision比較で冪等適用する。
   * fetchApi はResponse headerを公開していないため、ETagはここでは送らない。
   */
  async getMessagesDelta(
    sessionId: string,
    since?: string | null,
  ): Promise<ConversationMessagesResponse> {
    const queryParams = new URLSearchParams();
    queryParams.set("include_sync_fingerprint", "1");
    if (since) queryParams.set("since", since);
    const query = `?${queryParams.toString()}`;
    conversationPerformanceDiagnostics.increment(
      "http",
      "conversation-messages.requests",
    );
    const data = await conversationPerformanceDiagnostics.measureAsync(
      "http",
      "conversation-messages",
      () =>
        fetchApi<ConversationMessagesWireResponse>(
          `/api/conversations/${sessionId}/messages${query}`,
        ),
    );
    conversationPerformanceDiagnostics.increment(
      "http",
      "conversation-messages.payload-items",
      data.messages.length,
    );
    return {
      ...data,
      messages: data.messages.map(normalizeConversationMessage),
    };
  },

  /** セッション再開 */
  async resumeSession(
    sessionId: string,
    options: ResumeSessionOptions = {},
  ): Promise<{
    session: ConversationSession;
    messages: ConversationMessage[];
  }> {
    const includeMessages = options.includeMessages ?? true;
    return fetchApi(
      `/api/conversations/${sessionId}/resume?include_messages=${includeMessages ? "true" : "false"}`,
      { method: "POST" },
      CHAT_TIMEOUT,
    );
  },

  /** セッション削除 */
  async dispatchMessage(
    sessionId: string,
    data: {
      message: string;
      project_id?: string;
      /** Optional project context hint. */
      context_project_hint_id?: string | null;
      app_id?: string | null;
      app_target_id?: string | null;
      agent_mode?: string;
      generation_profile?: string;
      include_project_context?: boolean;
      edit_message_id?: string;
      response_model?: ChatResponseModelSelection;
      command_capabilities?: ChatCommandCapability[];
      tools_required?: boolean;
      /** Exact session Agent binding observed when the input was queued. */
      expected_agent_id?: string | null;
      mentions?: Array<{ type: string; id: string; name: string }>;
      attachments?: Array<ChatAttachmentMetadata | Record<string, unknown>>;
      /** 「この質問に回答」で返信した Job の質問。これを持つ発言だけが回答になる。 */
      job_question_reply?: { job_id: string; step_id?: string | null } | null;
      client_message_id?: string;
    },
  ): Promise<{
    success: boolean;
    queued: boolean;
    session_id: string;
    user_message_id?: string;
    agent_run_id?: string;
  }> {
    // An omitted expected_agent_id keeps the server's legacy (no CAS) dispatch
    // semantics; an explicit null means "the session must still be unbound".
    // Never turn an omitted snapshot into null: the server binds the owner's
    // default Agent to a fresh Agent-less session, so a spurious null would be
    // rejected as a changed binding.
    const body = {
      ...data,
      ...(data.expected_agent_id !== undefined
        ? { expected_agent_id: data.expected_agent_id }
        : {}),
      ...(data.attachments
        ? { attachments: sanitizeChatAttachmentMetadata(data.attachments) }
        : {}),
    };
    return fetchApi(
      `/api/conversations/${sessionId}/dispatch`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
      CHAT_TIMEOUT,
    );
  },

  /** セッションの Project/App/Target コンテキストを一括更新。 */
  async updateSessionContext(
    sessionId: string,
    context: {
      projectId?: string | null;
      appId?: string | null;
      appTargetId?: string | null;
      developmentStatus?: "working" | "waiting_for_user" | "completed" | null;
    },
  ): Promise<ConversationSession> {
    const body: Record<string, unknown> = {};
    if (Object.prototype.hasOwnProperty.call(context, "projectId")) {
      body.project_id = context.projectId ?? null;
    }
    if (Object.prototype.hasOwnProperty.call(context, "appId")) {
      body.app_id = context.appId ?? null;
    }
    if (Object.prototype.hasOwnProperty.call(context, "appTargetId")) {
      body.app_target_id = context.appTargetId ?? null;
    }
    if (Object.prototype.hasOwnProperty.call(context, "developmentStatus")) {
      body.development_status = context.developmentStatus ?? null;
    }
    const data = await fetchApi<{
      success: boolean;
      session: ConversationSession;
    }>(`/api/conversations/${sessionId}`, {
      method: "PUT",
      body: JSON.stringify(body),
    });
    return data.session;
  },

  async bindAppContext(
    sessionId: string,
    context: ChatAppContext | null,
  ): Promise<ConversationSession> {
    return this.updateSessionContext(sessionId, {
      appId: context?.appId ?? null,
      appTargetId: context?.appTargetId ?? null,
      ...(context && Object.prototype.hasOwnProperty.call(context, "projectId")
        ? { projectId: context.projectId ?? null }
        : {}),
      developmentStatus: context ? "working" : null,
    });
  },

  async getContextSnapshot(sessionId: string): Promise<ContextSnapshotResponse> {
    return fetchApi<ContextSnapshotResponse>(
      `/api/conversations/${sessionId}/context-snapshot`,
      {},
      CHAT_TIMEOUT,
    );
  },

  async getSessionContextSnapshot(sessionId: string): Promise<ContextSnapshotResponse> {
    return this.getContextSnapshot(sessionId);
  },

  async getMainContextSnapshot(
    sessionId: string,
  ): Promise<ContextRequestSnapshot | null> {
    const result = await this.getContextSnapshot(sessionId);
    return resolveMainContextSnapshot(result.snapshot);
  },

  async stopGeneration(sessionId: string): Promise<{
    success: boolean;
    cancelled: number;
    session_id: string;
    status?: string;
    message?: ConversationMessage | null;
    messages?: ConversationMessage[];
    persistence_failed?: boolean;
    persistence_failed_run_ids?: string[];
    agent_run_id?: string | null;
    agent_run_ids?: string[];
  }> {
    return fetchApi(
      `/api/conversations/${sessionId}/generation/stop`,
      { method: "POST" },
      CHAT_TIMEOUT,
    );
  },

  async getAgentRun(runId: string): Promise<AgentRun> {
    const data = await fetchApi<{ success: boolean; agent_run: AgentRun }>(
      `/api/agent-runs/${runId}?include_events=false&include_tool_calls=false&include_timeline=true`,
    );
    return data.agent_run;
  },

  async getGenerationStatus(sessionId: string): Promise<{
    success: boolean;
    session_id: string;
    running: boolean;
    status: string;
    message?: string | null;
    active_tool?: string | null;
    agent_run_id?: string | null;
  }> {
    return fetchApi(`/api/conversations/${sessionId}/generation/status`);
  },

  /** 生成中だけ有効な即時ステア。失敗時は呼び出し側が入力を保持する。 */
  async steerGeneration(
    sessionId: string,
    message: string,
    options?: { clientMessageId?: string; agentRunId?: string | null },
  ): Promise<GenerationSteerResponse> {
    const text = message.trim();
    if (!text) throw new Error("ステア内容を入力してください。");
    return fetchApi<GenerationSteerResponse>(
      `/api/conversations/${sessionId}/generation/steer`,
      {
        method: "POST",
        body: JSON.stringify({
          message: text,
          ...(options?.clientMessageId
            ? { client_message_id: options.clientMessageId }
            : {}),
          ...(options?.agentRunId ? { agent_run_id: options.agentRunId } : {}),
        }),
      },
      CHAT_TIMEOUT,
    );
  },

  async steer(
    sessionId: string,
    message: string,
    options?: { clientMessageId?: string; agentRunId?: string | null },
  ): Promise<GenerationSteerResponse> {
    return this.steerGeneration(sessionId, message, options);
  },

  async markSessionRead(sessionId: string): Promise<{
    success: boolean;
    session_id: string;
    last_read_at?: string | null;
  }> {
    return fetchApi(`/api/conversations/${sessionId}/read`, {
      method: "POST",
    });
  },

  async deleteSession(sessionId: string): Promise<void> {
    await fetchApi(`/api/conversations/${sessionId}`, { method: "DELETE" });
  },

  /** タイトル更新 */
  async updateTitle(
    sessionId: string,
    title: string,
    source?: "llm" | "fallback",
  ): Promise<void> {
    await fetchApi(`/api/conversations/${sessionId}`, {
      method: "PUT",
      body: JSON.stringify({ title, ...(source ? { title_source: source } : {}) }),
    });
  },

  /** 指定メッセージまでを独立した会話へフォーク。 */
  async forkSession(
    sessionId: string,
    fromMessageId: string,
    title?: string | null,
  ): Promise<ConversationForkResponse> {
    return fetchApi<ConversationForkResponse>(
      `/api/conversations/${sessionId}/fork`,
      {
        method: "POST",
        body: JSON.stringify({
          from_message_id: fromMessageId,
          ...(title?.trim() ? { title: title.trim() } : {}),
        }),
      },
      CHAT_TIMEOUT,
    );
  },

  async forkConversation(
    sessionId: string,
    fromMessageId: string,
    title?: string | null,
  ): Promise<ConversationForkResponse> {
    return this.forkSession(sessionId, fromMessageId, title);
  },

  /** 通常セッションのキャラクター更新（制約判定はrepository側で行う）。 */
  async updateCharacter(
    sessionId: string,
    characterSlug: string,
  ): Promise<ConversationSession> {
    const data = await fetchApi<{
      success: boolean;
      session: ConversationSession;
    }>(`/api/conversations/${sessionId}`, {
      method: "PUT",
      body: JSON.stringify({
        character_name: requireCharacterSlug(characterSlug),
      }),
    });
    return data.session;
  },

  /** セッションに関連付けるプロジェクトを更新する。空文字は関連解除。 */
  async updateProject(
    sessionId: string,
    projectId: string | null,
  ): Promise<ConversationSession> {
    const data = await fetchApi<{
      success: boolean;
      session: ConversationSession;
    }>(`/api/conversations/${sessionId}`, {
      method: "PUT",
      body: JSON.stringify({ project_id: projectId ?? "" }),
    });
    return data.session;
  },

  /** 初回会話文脈からサーバー側LLMでタイトルを生成 */
  async generateSessionTitle(sessionId: string): Promise<{
    success: boolean;
    title: string;
    generated: boolean;
    source?: "llm" | "fallback" | null;
  }> {
    return fetchApi(
      `/api/conversations/${sessionId}/generate-title`,
      { method: "POST" },
      CHAT_TIMEOUT,
    );
  },

  async editMessage(
    sessionId: string,
    messageId: string,
    content: string,
  ): Promise<ConversationMessage> {
    const data = await fetchApi<{ message: ConversationMessage }>(
      `/api/conversations/${sessionId}/messages/${messageId}`,
      {
        method: "PUT",
        body: JSON.stringify({ content }),
      },
      CHAT_TIMEOUT,
    );
    return data.message;
  },

  async getMessageBranches(
    sessionId: string,
    messageId: string,
  ): Promise<ConversationMessage[]> {
    const data = await fetchApi<{ branches: ConversationMessage[] }>(
      `/api/conversations/${sessionId}/messages/${messageId}/branches`,
    );
    return data.branches;
  },

  async switchBranch(
    sessionId: string,
    messageId: string,
    branchIndex: number,
  ): Promise<void> {
    await fetchApi(
      `/api/conversations/${sessionId}/messages/${messageId}/switch-branch`,
      {
        method: "POST",
        body: JSON.stringify({ branch_index: branchIndex }),
      },
    );
  },

  async groupRespond(
    sessionId: string,
    message: string,
    strategy?: string,
  ): Promise<{
    responses: GroupCharacterResponse[];
  }> {
    return fetchApi(
      `/api/conversations/${sessionId}/group-respond`,
      {
        method: "POST",
        body: JSON.stringify({ message, strategy }),
      },
      CHAT_TIMEOUT,
    );
  },

  /** グループ招待のユーザー候補を全ページ取得する。 */
  async listGroupUserCandidates(
    projectId?: string | null,
  ): Promise<GroupUserCandidatesResponse> {
    const users: GroupUserCandidate[] = [];
    let offset = 0;
    let total = 0;
    let hasMore = true;
    let projectReadable = true;
    let pages = 0;
    while (hasMore && pages < 50) {
      const query = projectId
        ? `project_id=${encodeURIComponent(projectId)}&`
        : "";
      const page = await fetchApi<GroupUserCandidatesResponse>(
        `/api/conversations/participants/users?${query}limit=200&offset=${offset}`,
      );
      users.push(...(page.users ?? []));
      total = page.total ?? users.length;
      hasMore = page.has_more;
      projectReadable = page.project_readable ?? true;
      offset = users.length;
      pages += 1;
    }
    return { users, total, has_more: hasMore, project_readable: projectReadable };
  },

  /**
   * 既存グループにユーザーを追加する。サーバーが権限を検証する。
   * detachProject を指定すると、会話のProject紐づけ解除を同じトランザクションで行う。
   */
  async inviteGroupUsers(
    sessionId: string,
    userIds: string[],
    options: { detachProject?: boolean } = {},
  ): Promise<{ success: boolean; added_user_ids: string[]; project_detached?: boolean }> {
    return fetchApi(
      `/api/conversations/${encodeURIComponent(sessionId)}/participants/users`,
      {
        method: "POST",
        body: JSON.stringify({
          user_ids: userIds,
          ...(options.detachProject ? { detach_project: true } : {}),
        }),
      },
      CHAT_TIMEOUT,
    );
  },

  /** グループセッションを作成する。自分が自動参加するため、自分+招待1名で2名になる。 */
  async createGroupSession(
    characterNames: string[],
    projectId?: string | null,
    userIds: string[] = [],
    agentIds: string[] = [],
  ): Promise<{
    session: ConversationSession;
    first_messages?: GroupCharacterResponse[];
  }> {
    const names = Array.from(
      new Set(characterNames.map((name) => name.trim()).filter(Boolean)),
    );
    const invitedUserIds = Array.from(
      new Set(userIds.map((id) => String(id).trim()).filter(Boolean)),
    );
    const invitedAgentIds = Array.from(
      new Set(agentIds.map((id) => String(id).trim()).filter(Boolean)),
    );
    // Backend は自分を自動参加として数える（自分+招待1名=2名）。
    if (names.length + invitedUserIds.length + invitedAgentIds.length + 1 < 2) {
      throw new Error("グループチャットには2人以上の参加者が必要です。");
    }
    return fetchApi(
      "/api/conversations/group",
      {
        method: "POST",
        body: JSON.stringify({
          character_names: names.map((name) => requireCharacterSlug(name)),
          user_ids: invitedUserIds,
          agent_ids: invitedAgentIds,
          project_id: projectId ?? null,
        }),
      },
      CHAT_TIMEOUT,
    );
  },

  async createGroup(
    characterNames: string[],
    projectId?: string | null,
    userIds: string[] = [],
    agentIds: string[] = [],
  ): Promise<{ session: ConversationSession; first_messages?: GroupCharacterResponse[] }> {
    return this.createGroupSession(characterNames, projectId, userIds, agentIds);
  },

  async getRpSettings(sessionId: string): Promise<Record<string, number>> {
    const data = await fetchApi<{ rp_settings: Record<string, number> }>(
      `/api/conversations/${sessionId}/rp-settings`,
    );
    return data.rp_settings;
  },

  async updateRpSettings(
    sessionId: string,
    settings: Record<string, number>,
  ): Promise<void> {
    await fetchApi(`/api/conversations/${sessionId}/rp-settings`, {
      method: "PUT",
      body: JSON.stringify(settings),
    });
  },
};
