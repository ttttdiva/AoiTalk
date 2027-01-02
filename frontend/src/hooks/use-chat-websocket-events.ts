"use client";

import {
  useEffect,
  useRef,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";
import { toast } from "sonner";
import { usePetChatActivity } from "@/components/pets/use-pet-chat-activity";
import { applyAgentRunEvent, refreshAgentRunOnTransition } from "@/hooks/use-agent-run";
import type {
  ConversationMessage,
  ConversationSession,
  LlmMode,
} from "@/lib/chat-api";
import type { SubmittedSteeringInstruction } from "@/components/chat/chat-composer";
import type { useWebSocket } from "@/hooks/use-websocket";
import type { RefreshPersistedMessagesOptions } from "@/hooks/use-chat-persistence";
import { activeRun, clientMessageId, type createTimelineStore } from "@/lib/chat-timeline";
import {
  createLocalMessage,
  isChatToolResultMetadata,
} from "@/lib/chat-local-messages";
import {
  getCancelledAssistantPayloads,
  getWebSocketMessageClientMessageId,
  getWebSocketMessageEventKey,
  getWebSocketMessageId,
  getWebSocketMessageAgentRunId,
  getWebSocketMessageSessionId,
  isWebSocketMessageForSession,
} from "@/lib/chat-websocket-events";
import {
  aiStateStatusMessage,
  mapAiStateToGenerationEventType,
  parseAiStateEvent,
  parseConversationPersistedEvent,
  parseMessageAckEvent,
  persistedRowAnnouncementId,
} from "@/lib/chat-realtime-events";
import type {
  ChatGenerationEvent,
  ChatGenerationState,
} from "@/lib/chat-generation-state";
import { selectGenerationAgentRunId, selectGenerationIsBusy } from "@/lib/chat-generation-state";
import { explorerBookmarks, explorerSearch } from "@/lib/explorer-api";
import {
  parsePlanApprovalRequestData,
  parseExternalModelPromptRequestData,
  type AskUserQuestionRequest,
  type ExternalModelPromptRequest,
  type ExternalModelPromptResponseInput,
  type PlanApprovalRequest,
  type ToolPermissionRequest,
  type ToolPermissionScope,
} from "@/components/chat/chat-permission-dialogs";

type WSMessage = NonNullable<ReturnType<typeof useWebSocket>["lastMessage"]>;

type UseChatWebSocketEventsArgs = {
  lastMessage: WSMessage | null;
  pendingMessages?: WSMessage[];
  acknowledgeMessages?: (messages: WSMessage[]) => void;
  activeSessionId: string | null;
  connectionGeneration?: number;
  currentSession: ConversationSession | null;

  processedEventIdsRef: RefObject<Set<string>>;
  processedLegacyMessageRef: RefObject<unknown>;
  responsePollGenerationRef: RefObject<number>;

  timelineStore: ReturnType<typeof createTimelineStore>;
  refreshPersistedMessages: (
    sessionId: string,
    options?: RefreshPersistedMessagesOptions,
  ) => Promise<ConversationMessage[] | null>;
  /** Bump only after refresh confirms the assistant row is persisted. */
  bumpSessionForAssistant: (sessionId: string, messageId: string) => void;
  maybeGenerateLoadedSessionTitle: (
    session: ConversationSession,
    messages: ConversationMessage[],
  ) => Promise<void>;
  updateSidebarTitle: (sessionId: string, title: string) => void;

  setLlmModeState: (mode: LlmMode) => void;
  setLlmModeOptions: (modes: LlmMode[]) => void;
  setLlmModeLabels: (labels: Record<string, string>) => void;
  setToolPermissionRequest: (request: ToolPermissionRequest | null) => void;
  setExternalModelPromptRequest: (
    request: ExternalModelPromptRequest | null,
  ) => void;
  setExternalModelPromptDraft: (draft: string) => void;
  /** Optional so legacy hook test harnesses can omit the transport. */
  sendExternalModelPromptResponse?: (
    input: ExternalModelPromptResponseInput,
  ) => boolean | void;
  setAskUserQuestionRequest?: Dispatch<SetStateAction<AskUserQuestionRequest | null>>;
  setAskUserQuestionDraft?: (draft: string) => void;
  setAskUserQuestionChoices?: (choices: string[]) => void;
  setPlanApprovalRequest?: (request: PlanApprovalRequest | null) => void;
  setPlanApprovalFeedbackDraft?: (draft: string) => void;
  setSteeringInstructions: Dispatch<
    SetStateAction<SubmittedSteeringInstruction[]>
  >;

  generationState: ChatGenerationState;
  dispatchGeneration: Dispatch<ChatGenerationEvent>;
  onMemorySelectionEvent?: (message: Record<string, unknown>) => void;

  play: (item: { name: string; path: string; type: string }) => void;
  stopAudio: () => void;
  setVolume: (volume: number) => void;
};

/**
 * WebSocket 受信メッセージ（`lastMessage`）を処理する effect を担うフック。
 * `page.tsx` の該当 effect を挙動不変で移設したもの。依存配列は元コードと同一に保つ。
 */
export function useChatWebSocketEvents({
  lastMessage,
  pendingMessages,
  acknowledgeMessages,
  activeSessionId,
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
  onMemorySelectionEvent,
  play,
  stopAudio,
  setVolume,
}: UseChatWebSocketEventsArgs) {
  usePetChatActivity(generationState.lifecycle.phase, generationState.lifecycle.sessionId, activeSessionId);
  const terminalRunsRef = useRef<{ sessionId: string | null; runs: Set<string> }>({ sessionId: null, runs: new Set() });
  const runTransitionsRef = useRef<{ sessionId: string | null; states: Map<string, string> }>({ sessionId: null, states: new Map() });
  useEffect(() => {
    if (terminalRunsRef.current.sessionId !== activeSessionId) {
      terminalRunsRef.current = { sessionId: activeSessionId, runs: new Set() };
    }
    if (runTransitionsRef.current.sessionId !== activeSessionId) {
      runTransitionsRef.current = { sessionId: activeSessionId, states: new Map() };
    }
    if (["completed", "failed", "cancelled"].includes(generationState.lifecycle.phase) && generationState.lifecycle.agentRunId) {
      terminalRunsRef.current.runs.add(generationState.lifecycle.agentRunId);
    }
    let provisionalRunId: string | null = null;
    const messages = pendingMessages ?? (lastMessage ? [lastMessage] : []);
    const processed: WSMessage[] = [];
    for (const lastMessage of messages) {
      let retain = false;
      (() => {

    if (!isWebSocketMessageForSession(lastMessage, activeSessionId)) return;
    if (
      typeof lastMessage.type === "string" &&
      lastMessage.type.startsWith("aoidots.")
    ) {
      return;
    }
    if (
      typeof lastMessage.__connection_generation === "number" &&
      (lastMessage.__connection_generation !== connectionGeneration ||
        lastMessage.__connection_session_id !== activeSessionId)
    ) {
      return;
    }

    // Stable event_id/sequence is the primary idempotency key.  Legacy
    // servers have no such field, so only the same object instance is ignored
    // on an effect re-run; identical payloads from newer events are never
    // collapsed by content.
    const eventSessionId = getWebSocketMessageSessionId(lastMessage);
    const eventAgentRunId = getWebSocketMessageAgentRunId(lastMessage);
    const eventClientMessageId =
      getWebSocketMessageClientMessageId(lastMessage);
    const eventId = getWebSocketMessageEventKey(lastMessage);
    let currentAgentRunId: string | null = provisionalRunId ?? (activeSessionId
      ? selectGenerationAgentRunId(generationState, activeSessionId)
      : null);
    const generationBusy = selectGenerationIsBusy(generationState, activeSessionId);
    const remoteQueuedRun = lastMessage.type === "ai_state" &&
      parseAiStateEvent(lastMessage)?.state === "queued" && eventAgentRunId;
    if (remoteQueuedRun && !generationBusy && currentAgentRunId !== eventAgentRunId &&
        !terminalRunsRef.current.runs.has(eventAgentRunId) && activeSessionId) {
      // A participant started a new turn after this viewer's previous turn ended.
      dispatchGeneration({ type: "session_initialized", sessionId: activeSessionId });
      provisionalRunId = eventAgentRunId;
      currentAgentRunId = eventAgentRunId;
    }
    if (remoteQueuedRun && generationBusy && !currentAgentRunId &&
        generationState.lifecycle.clientMessageId &&
        eventClientMessageId !== generationState.lifecycle.clientMessageId) {
      // The local dispatch response must bind the run before run-only events.
      retain = true;
      return;
    }
    const aiStateTerminal = lastMessage.type === "ai_state" &&
      ["completed", "failed", "cancelled"].includes(String(parseAiStateEvent(lastMessage)?.state ?? ""));
    if (aiStateTerminal && eventAgentRunId && generationBusy && !currentAgentRunId &&
        generationState.lifecycle.clientMessageId &&
        eventClientMessageId !== generationState.lifecycle.clientMessageId) {
      // A run-only terminal can overtake the REST dispatch response.  Keep it
      // until the run is bound instead of dropping the only end-of-run signal.
      retain = true;
      return;
    }
    const isAssistantPersisted =
      lastMessage.type === "conversation_persisted" && lastMessage.role === "assistant";
    if (
      eventAgentRunId &&
      currentAgentRunId &&
      eventAgentRunId !== currentAgentRunId &&
      !isAssistantPersisted &&
      lastMessage.type !== "steering_update" &&
      lastMessage.type !== "ask_user_question_closed" &&
      lastMessage.type !== "live_voice.event"
    ) {
      return;
    }
    const isForeignSessionEvent = (sessionId: unknown) =>
      typeof sessionId === "string" &&
      sessionId.length > 0 &&
      Boolean(activeSessionId) &&
      sessionId !== activeSessionId;

    if (isForeignSessionEvent(eventSessionId)) return;

    const generationIsCorrelated = (() => {
      if (!activeSessionId || eventSessionId !== activeSessionId) return false;
      if (currentAgentRunId) {
        if (eventAgentRunId) return eventAgentRunId === currentAgentRunId;
        return Boolean(
          eventClientMessageId &&
            eventClientMessageId === generationState.lifecycle.clientMessageId,
        );
      }
      if (generationState.lifecycle.generationEpoch == null) return true;
      return Boolean(
        eventClientMessageId &&
          eventClientMessageId === generationState.lifecycle.clientMessageId,
      );
    })();

    const requiresGenerationCorrelation =
      lastMessage.type === "memory_selection_progress" ||
      lastMessage.type === "tool_start" ||
      lastMessage.type === "tool_end" ||
      lastMessage.type === "status_update" ||
      lastMessage.type === "reasoning_progress" ||
      lastMessage.type === "stream_start" ||
      lastMessage.type === "stream_token" ||
      lastMessage.type === "stream_cancelled" ||
      lastMessage.type === "stream_end" ||
      lastMessage.type === "response";
    // REST dispatch acceptance can bind agent_run_id after the first WS event
    // arrives.  Do not consume that event's id until it can be correlated; the
    // generation-state update will rerun this effect with the same message.
    if (requiresGenerationCorrelation && !generationIsCorrelated) {
      retain = Boolean(!currentAgentRunId && eventAgentRunId && generationState.lifecycle.generationEpoch != null);
      return;
    }

    if (eventId) {
      if (processedEventIdsRef.current.has(eventId)) return;
      processedEventIdsRef.current.add(eventId);
      if (processedEventIdsRef.current.size > 512) {
        const oldest = processedEventIdsRef.current.values().next().value;
        if (oldest) processedEventIdsRef.current.delete(oldest);
      }
    } else {
      if (processedLegacyMessageRef.current === lastMessage) return;
      processedLegacyMessageRef.current = lastMessage;
    }

    const streamRunId = eventAgentRunId ?? currentAgentRunId ?? eventClientMessageId ?? generationState.lifecycle.clientMessageId ?? "pending";
    if (eventAgentRunId && ["tool_start", "tool_end", "status_update", "ai_state", "stream_start", "stream_end", "response", "stream_cancelled", "ask_user_question_request", "plan_approval_request", "tool_permission_request"].includes(lastMessage.type)) {
      applyAgentRunEvent(eventAgentRunId, lastMessage);
      const state = lastMessage.type === "ai_state" ? parseAiStateEvent(lastMessage)?.state
        : lastMessage.type === "stream_start" ? "running"
        : lastMessage.type === "stream_end" || lastMessage.type === "response" ? (lastMessage.status === "failed" ? "failed" : "completed")
        : lastMessage.type === "stream_cancelled" ? (lastMessage.status === "cancellation_pending" || lastMessage.status === "cancellation_failed" ? null : "cancelled")
        : ["ask_user_question_request", "plan_approval_request", "tool_permission_request"].includes(lastMessage.type) ? "awaiting_approval"
        : lastMessage.type === "status_update" && ["failed", "completed", "cancelled", "awaiting_approval"].includes(String(lastMessage.status)) ? String(lastMessage.status) : null;
      if (state && runTransitionsRef.current.states.get(eventAgentRunId) !== state) {
        runTransitionsRef.current.states.set(eventAgentRunId, state);
        refreshAgentRunOnTransition(eventAgentRunId);
      }
    }
    const stream = activeRun(timelineStore.getState(), activeSessionId);
    if (lastMessage.type === "stream_token") {
      if (activeSessionId && typeof lastMessage.content === "string") timelineStore.dispatch({ type: "streamToken", sessionId: activeSessionId, runId: streamRunId, content: lastMessage.content, epoch: typeof lastMessage.stream_epoch === "string" ? lastMessage.stream_epoch : undefined, seq: typeof lastMessage.session_seq === "number" ? lastMessage.session_seq : undefined });
      return;
    }

    if (lastMessage.type === "memory_selection_progress") {
      onMemorySelectionEvent?.(lastMessage);
      return;
    }

    if (lastMessage.type === "llm_mode_change") {
      const data = lastMessage.data as
        | {
            mode?: unknown;
            available_modes?: unknown;
            labels?: unknown;
          }
        | undefined;
      if (typeof data?.mode === "string" && data.mode.length > 0) {
        setLlmModeState(data.mode);
        if (
          Array.isArray(data.available_modes) &&
          data.available_modes.every((item) => typeof item === "string")
        ) {
          setLlmModeOptions(data.available_modes);
        }
        if (data.labels && typeof data.labels === "object") {
          setLlmModeLabels(data.labels as Record<string, string>);
        }
      }
      return;
    }

    if (lastMessage.type === "bgm_change") {
      const data = lastMessage.data as
        | { bgm_id: string; volume: number }
        | undefined;
      const bgm_id = data?.bgm_id;
      const volume = data?.volume;

      if (bgm_id === "stop") {
        stopAudio();
      } else if (bgm_id) {
        // BGMの解決（ブックマークから検索）
        (async () => {
          try {
            const bookmarkData = await explorerBookmarks();
            const bgmBookmark = bookmarkData.success
              ? bookmarkData.bookmarks.find(
                  (b) =>
                    b.name === "BGM" || b.path.toLowerCase().includes("bgm"),
                )
              : undefined;
            const searchRoot = bgmBookmark ? bgmBookmark.path : "";

            const searchRes = await explorerSearch(bgm_id, searchRoot, 1);
            if (searchRes.success && searchRes.results.length > 0) {
              const file = searchRes.results[0];
              play({
                name: file.name,
                path: file.path,
                type: "audio",
              });
              if (volume !== undefined) setVolume(volume);
            } else {
              // 1つも見つからない場合はファイル名完全一致を試みる
              // 検索でヒットしない場合もあるため
              console.warn(`BGM not found in search: ${bgm_id}`);
            }
          } catch (e) {
            console.error("BGM resolution failed:", e);
          }
        })();
      }
      return;
    }

    if (lastMessage.type === "external_llm_permission_request") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (data && eventSessionId === activeSessionId && eventSessionId) {
        // scope_options は「1回だけ許可 / このセッション中は許可」の選択肢。
        // 未指定の古いバックエンドでは once のみとして扱う。
        const scopeOptions = Array.isArray(data.scope_options)
          ? (data.scope_options
              .map((item) => String(item))
              .filter(
                (item): item is ToolPermissionScope =>
                  item === "once" || item === "session",
              ) as ToolPermissionScope[])
          : (["once"] as ToolPermissionScope[]);

        setToolPermissionRequest({
          sessionId: eventSessionId,
          requestId: String(data.request_id || ""),
          toolName: String(data.tool_name || "tool"),
          description: String(data.description || "ツール実行を許可しますか？"),
          toolArgs:
            data.tool_args && typeof data.tool_args === "object"
              ? (data.tool_args as Record<string, unknown>)
              : {},
          scopeOptions: scopeOptions.length > 0 ? scopeOptions : ["once"],
        });
      }
      return;
    }

    if (lastMessage.type === "external_model_prompt_request") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (eventSessionId === activeSessionId && eventSessionId) {
        const parsed = parseExternalModelPromptRequestData(data);
        if (!parsed) {
          // Never open an approval UI for an unsupported or malformed review
          // contract.  If all binding fields are present, send an explicit
          // v2 deny; otherwise the transport helper fails closed.
          const requestId =
            typeof data?.request_id === "string" ? data.request_id : "";
          const reviewNonce =
            typeof data?.review_nonce === "string" ? data.review_nonce : "";
          const bindingDigest =
            typeof data?.binding_digest === "string" ? data.binding_digest : "";
          setExternalModelPromptRequest(null);
          setExternalModelPromptDraft("");
          if (
            requestId.trim() &&
            reviewNonce.trim() &&
            bindingDigest.trim()
          ) {
            sendExternalModelPromptResponse?.({
              requestId,
              approved: false,
              finalPayload: "",
              reviewNonce,
              bindingDigest,
              targetSessionId: eventSessionId,
            });
          }
          toast.error("外部モデル送信の確認データが不正なため、送信を拒否しました");
          return;
        }

        const request: ExternalModelPromptRequest = {
          sessionId: eventSessionId,
          requestId:
            typeof data?.request_id === "string" ? data.request_id : "",
          ...parsed,
        };
        setExternalModelPromptRequest(request);
        // Preserve the server candidate byte-for-byte.  The original payload
        // is never used as a compatibility fallback.
        setExternalModelPromptDraft(request.candidatePayload);
        if (request.notify) {
          toast.info("外部モデル送信の確認が必要です");
        }
      }
      return;
    }

    if (lastMessage.type === "ask_user_question_closed") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (data && eventSessionId === activeSessionId && eventSessionId) {
        setAskUserQuestionRequest?.((current) =>
          current?.sessionId === eventSessionId && current.requestId === data.request_id &&
          current.revision === Number(data.revision || 0) ? null : current);
      }
      return;
    }

    if (lastMessage.type === "ask_user_question_request") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (data && eventSessionId === activeSessionId && eventSessionId) {
        setAskUserQuestionRequest?.({
          sessionId: eventSessionId,
          requestId: String(data.request_id || ""),
          question: String(data.question || "確認してください"),
          inputType: String(data.input_type || "free_text"),
          choices: Array.isArray(data.choices)
            ? data.choices.map((item) => String(item))
            : [],
          allowMultiple: Boolean(data.allow_multiple),
          allowFreeText: data.allow_free_text !== false,
          revision: Number(data.revision || 0),
        });
        setAskUserQuestionDraft?.("");
        setAskUserQuestionChoices?.([]);
      }
      return;
    }

    if (lastMessage.type === "plan_approval_request") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (data && eventSessionId === activeSessionId && eventSessionId) {
        const parsed = parsePlanApprovalRequestData(data);
        setPlanApprovalRequest?.({
          sessionId: eventSessionId,
          requestId: String(data.request_id || ""),
          ...parsed,
        });
        setPlanApprovalFeedbackDraft?.("");
      }
      return;
    }

    // Live Voice transcripts are persisted by the provider-owned sideband
    // into the same ConversationSession as Chat.  Only the active durable
    // session may hydrate a message identified by the server message_id;
    // browser telemetry without an id is deliberately ignored to avoid a
    // second/local transcript store or cross-session leakage.
    if (lastMessage.type === "live_voice.event") {
      const eventSessionId = getWebSocketMessageSessionId(lastMessage);
      const messageId = getWebSocketMessageId(lastMessage);
      if (
        activeSessionId &&
        currentSession?.id === activeSessionId &&
        eventSessionId === activeSessionId &&
        messageId
      ) {
        void refreshPersistedMessages(activeSessionId, {
          trigger: "websocket",
          announcedMessageId: messageId,
        });
      }
      return;
    }

    // Job の配送（質問・本人の介入・最終成果）は、サーバーが Job の所有者名義でこの
    // 会話へ保存する。保存直後に job.updated（進捗の通知は attempt_id を持つ）を送る
    // ので、new_message を取りこぼしても、この通知でこの会話の差分を取り直す。
    if (lastMessage.type === "job.updated") {
      if (activeSessionId && !lastMessage.attempt_id) {
        void refreshPersistedMessages(activeSessionId, { trigger: "websocket" });
      }
      return;
    }

    if (lastMessage.type === "new_message") {
      const data = lastMessage.data as Record<string, unknown> | undefined;
      if (isForeignSessionEvent(data?.session_id)) return;
      // 他の書き手（Job の配送）が保存した行は、本文を持つ { type: "assistant" } ではなく
      // 保存済みの行（id と role）で届く。生成中の応答ではないので仮の吹き出しは作らず、
      // 行の id を目印に差分を再取得する（保存済みの行は id で一意になり二重に出ない）。
      const announcedRowId = persistedRowAnnouncementId(lastMessage);
      if (announcedRowId) {
        if (activeSessionId) {
          void refreshPersistedMessages(activeSessionId, {
            trigger: "websocket",
            announcedMessageId: announcedRowId,
          });
        }
        return;
      }
      if (data && data.type === "assistant") {
        setSteeringInstructions([]);
        const content = (data.message as string) || "";
        if (content && activeSessionId) {
          const agentRunId =
            getWebSocketMessageAgentRunId(lastMessage) ??
            selectGenerationAgentRunId(generationState, activeSessionId);
          const messageId = getWebSocketMessageId(lastMessage);
          if (!agentRunId && !messageId) {
            void refreshPersistedMessages(activeSessionId, {
              trigger: "websocket",
              announcedMessageId: messageId,
            });
            return;
          }
          const metadata: ConversationMessage["metadata"] = {
            character: data.character,
            ...(typeof data.session_id === "string" && data.session_id
              ? {}
              : { transient_source: "unscoped_ws_new_message" }),
          };
          if (agentRunId) {
            metadata.agent_run_id = agentRunId;
          }
          const liveAssistant = createLocalMessage(
            activeSessionId,
            "assistant",
            content,
            metadata,
          );
          timelineStore.dispatch({
            type: "localMessage",
            message: messageId ? { ...liveAssistant, id: messageId } : liveAssistant,
          });
          void refreshPersistedMessages(activeSessionId, {
            trigger: "websocket",
            announcedMessageId: messageId,
          });
        }
      }
      // user型のnew_messageは保存済みIDを含まないため、応答側で履歴を再取得してtemp表示を置き換える
      return;
    }

    // 自分の送信行を保存済みとして確定する。promote は transient 行だけを
    // 対象にし、update は該当する client_message_id の行だけを対象にする
    // ため、他参加者の行や既に保存済みの行が二重表示されることはない。
    // outbox の整理は履歴の hydrate（既存の reconcile）が行う。
    const confirmOwnMessage = (clientId: string, serverMessageId: string, createdAt?: string) => {
      if (!activeSessionId) return;
      timelineStore.dispatch({ type: "sendAccepted", sessionId: activeSessionId, clientMessageId: clientId });
      const row = timelineStore.getState().rows.find((item) => item.message.session_id === activeSessionId && clientMessageId(item.message) === clientId);
      if (row) {
        const message = { ...row.message, id: serverMessageId, ...(createdAt ? { created_at: createdAt } : {}) };
        if (createdAt) timelineStore.dispatch({ type: "applyEvent", message });
        else timelineStore.dispatch({ type: "edit", key: row.key, message });
      }
    };

    if (lastMessage.type === "conversation_persisted") {
      const persistedEvent = parseConversationPersistedEvent(lastMessage);
      const sessionId =
        persistedEvent?.sessionId ?? ((lastMessage.session_id as string) || "");
      if (activeSessionId && sessionId === activeSessionId) {
        if (lastMessage.role === "assistant" && typeof lastMessage.created_at === "string") {
          const messageId = getWebSocketMessageId(lastMessage);
          const eventRunId = getWebSocketMessageAgentRunId(lastMessage);
          const row = timelineStore.getState().rows.find((item) => item.message.session_id === sessionId && item.message.role === "assistant" && ((messageId && item.message.id === messageId) || (eventRunId && item.message.metadata.agent_run_id === eventRunId)));
          if (row && messageId) timelineStore.dispatch({ type: "applyEvent", message: { ...row.message, id: messageId, created_at: lastMessage.created_at } });
        }
        if (lastMessage.role === "assistant" && generationIsCorrelated) {
          setSteeringInstructions([]);
        }
        // 保存済みの assistant 行は、その run の応答が確定した通知でもある。
        // ストリームを伴わない経路（stream_start/stream_end が無い）では
        // これが最初の終端シグナルになるため、ここで生成状態を終了させる。
        // ストリーム中（本文表示中）は stream_end が本文と一緒に終端させるので
        // 触らない。キャラクターの分配応答は 1 run に複数行あり、run の終端は
        // ai_state / stream_end が伝えるため対象外にする。
        if (
          lastMessage.role === "assistant" &&
          generationIsCorrelated &&
          eventAgentRunId &&
          persistedEvent?.senderType !== "character" &&
          !(stream && stream.content)
        ) {
          dispatchGeneration({
            type: "completed",
            sessionId,
            agentRunId: eventAgentRunId,
            clientMessageId: eventClientMessageId,
            assistantMessageId: getWebSocketMessageId(lastMessage),
            // 保存済みなので保存待ちにはしない（行は直後の new_message と
            // 下の再取得で入る）。run 側の終端が failed / cancelled なら、
            // reducer がこの暫定の完了を上書きする。
            awaitingPersistence: false,
            provisional: true,
            // 同じ event_id は後続の assistant_persisted が使うため派生させる。
            eventId: eventId ? `${eventId}:run-terminal` : null,
          });
        }
        // 人間メッセージの保存通知は、自分の送信行の ACK 相当としても扱う。
        // REST 経路では HTTP 202 が同じ役割を果たす。sender が人間で
        // client_message_id が付いている場合だけ確定し、AI 行や他参加者の
        // 行には触れない。
        if (
          persistedEvent?.clientMessageId &&
          persistedEvent.messageId &&
          (persistedEvent.role === "user" ||
            persistedEvent.senderType === "user")
        ) {
          confirmOwnMessage(
            persistedEvent.clientMessageId,
            persistedEvent.messageId,
            typeof lastMessage.created_at === "string" ? lastMessage.created_at : undefined,
          );
        }
        void (async () => {
          const announcedMessageId = getWebSocketMessageId(lastMessage);
          const persistedMessages =
            await refreshPersistedMessages(activeSessionId, {
              trigger: "websocket",
              announcedMessageId: announcedMessageId,
            });
          if (lastMessage.role === "assistant" && persistedMessages) {
            const announcedRunId = getWebSocketMessageAgentRunId(lastMessage);
            const persistedAssistant = persistedMessages.find(
              (message) =>
                message.role === "assistant" &&
                ((announcedMessageId && message.id === announcedMessageId) ||
                  (announcedRunId &&
                    message.metadata?.agent_run_id === announcedRunId)),
            );
            if (persistedAssistant) {
              bumpSessionForAssistant(sessionId, persistedAssistant.id);
              if (generationIsCorrelated) dispatchGeneration({
                type: "assistant_persisted",
                sessionId,
                agentRunId: announcedRunId,
                clientMessageId: eventClientMessageId,
                assistantMessageId: persistedAssistant.id,
                eventId,
              });
            }
          }
        })();
      }
      return;
    }

    if (lastMessage.type === "message_ack") {
      const ack = parseMessageAckEvent(lastMessage);
      if (ack && activeSessionId && ack.sessionId === activeSessionId) {
        confirmOwnMessage(ack.clientMessageId, ack.messageId);
        timelineStore.dispatch({ type: "dispatchAccepted", sessionId: activeSessionId, clientMessageId: ack.clientMessageId });
        void refreshPersistedMessages(activeSessionId, {
          trigger: "websocket",
          announcedMessageId: ack.messageId,
        });
      }
      return;
    }

    if (lastMessage.type === "ai_state") {
      const aiState = parseAiStateEvent(lastMessage);
      if (aiState && activeSessionId && aiState.sessionId === activeSessionId) {
        const acceptedClientId = eventClientMessageId ?? (eventAgentRunId && eventAgentRunId === generationState.lifecycle.agentRunId ? generationState.lifecycle.clientMessageId : null);
        if (eventAgentRunId && acceptedClientId) timelineStore.dispatch({ type: "dispatchAccepted", sessionId: activeSessionId, clientMessageId: acceptedClientId });
        // AI 状態は人間投稿の ACK とは別に表示する。failed / cancelled の
        // 場合も dispatchGeneration の終端イベントだけで、タイムラインの
        // 人間メッセージには触れないため人間メッセージは残る。
        const statusMessage = aiStateStatusMessage(
          aiState.state,
          aiState.reason,
        );
        switch (mapAiStateToGenerationEventType(aiState.state)) {
          case "dispatch_accepted":
            dispatchGeneration({
              type: "dispatch_accepted",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
          case "stream_started":
            dispatchGeneration({
              type: "stream_started",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
          case "cancellation_pending":
            dispatchGeneration({
              type: "cancellation_pending",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
          case "completed":
            dispatchGeneration({
              type: "completed",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
          case "cancelled":
            dispatchGeneration({
              type: "cancelled",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
          case "failed":
            dispatchGeneration({
              type: "failed",
              sessionId: activeSessionId,
              agentRunId: aiState.agentRunId,
              clientMessageId: eventClientMessageId,
              statusMessage,
              eventId,
            });
            break;
        }
      }
      return;
    }

    if (lastMessage.type === "conversation_title_updated") {
      const sessionId = (lastMessage.session_id as string) || "";
      const title = (lastMessage.title as string) || "";
      if (sessionId && title) {
        updateSidebarTitle(sessionId, title);
      }
      return;
    }

    if (lastMessage.type === "generated_image") {
      const content =
        (typeof lastMessage.content === "string" && lastMessage.content) ||
        (typeof lastMessage.media_id === "string" &&
          `[GENERATED_IMAGE:${lastMessage.media_id}]`) ||
        "";
      if (content && activeSessionId) {
        const messageId = getWebSocketMessageId(lastMessage);
        const imageAgentRunId = getWebSocketMessageAgentRunId(lastMessage);
        if (!messageId && !imageAgentRunId) {
          void refreshPersistedMessages(activeSessionId, {
            trigger: "websocket",
            announcedMessageId: getWebSocketMessageId(lastMessage),
          });
          return;
        }
        const row = [...timelineStore.getState().rows].reverse().find((item) => item.message.session_id === activeSessionId && item.message.role === "assistant" && (messageId ? item.message.id === messageId : item.message.metadata.agent_run_id === imageAgentRunId));
        if (row) timelineStore.dispatch({ type: "edit", key: row.key, message: { ...row.message, content: `${row.message.content}\n\n${content}`.trim() } });
      }
      return;
    }

    if (
      lastMessage.type === "tool_start" ||
      lastMessage.type === "tool_end" ||
      lastMessage.type === "status_update" ||
      lastMessage.type === "reasoning_progress" ||
      lastMessage.type === "steering_update"
    ) {
      if (!activeSessionId) return;
      if (
        lastMessage.type !== "steering_update" &&
        !generationIsCorrelated
      ) {
        return;
      }
      const eventAgentRunId = getWebSocketMessageAgentRunId(lastMessage);
      if (lastMessage.type === "tool_start") {
        dispatchGeneration({
          type: "tool_started",
          sessionId: activeSessionId,
          agentRunId: eventAgentRunId,
          clientMessageId: eventClientMessageId,
          tool:
            typeof lastMessage.tool === "string" && lastMessage.tool
              ? lastMessage.tool
              : "tool",
          statusMessage:
            typeof lastMessage.message === "string"
              ? lastMessage.message
              : null,
          eventId,
        });
      } else if (lastMessage.type === "tool_end") {
        dispatchGeneration({
          type: "tool_finished",
          sessionId: activeSessionId,
          agentRunId: eventAgentRunId,
          clientMessageId: eventClientMessageId,
          statusMessage:
            typeof lastMessage.message === "string"
              ? lastMessage.message
              : null,
          eventId,
        });
      } else if (lastMessage.type !== "steering_update") {
        const status =
          typeof lastMessage.status === "string"
            ? lastMessage.status
            : lastMessage.type;
        const statusMessage =
          typeof lastMessage.message === "string"
            ? lastMessage.message
            : null;
        const terminalType =
          status === "completed"
            ? "completed"
            : status === "cancelled"
              ? "cancelled"
              : status === "failed"
                ? "failed"
                : status === "cancellation_pending"
                  ? "cancellation_pending"
                  : status === "cancellation_failed"
                    ? "cancellation_failed"
                    : null;
        if (terminalType) {
          dispatchGeneration({
            type: terminalType,
            sessionId: activeSessionId,
            agentRunId: eventAgentRunId,
            clientMessageId: eventClientMessageId,
            statusMessage,
            eventId,
          });
        } else {
          dispatchGeneration({
            type: "status_updated",
            sessionId: activeSessionId,
            agentRunId: eventAgentRunId,
            clientMessageId: eventClientMessageId,
            status,
            statusMessage,
            eventId,
          });
        }
      }
      if (lastMessage.type === "steering_update") {
        const clientMessageId = String(
          lastMessage.client_message_id || "",
        ).trim();
        if (clientMessageId) {
          const status =
            lastMessage.status === "rejected" ? "failed" : "interrupting";
          setSteeringInstructions((current) =>
            current.map((item) =>
              item.id === clientMessageId ? { ...item, status } : item,
            ),
          );
          const row = timelineStore.getState().rows.find((item) => item.message.session_id === activeSessionId && (item.message.client_message_id === clientMessageId || item.message.metadata.client_message_id === clientMessageId));
          if (row) timelineStore.dispatch({
            type: "edit",
            key: row.key,
            message: {
              ...row.message,
              metadata: {
                ...row.message.metadata,
                delivery_mode: "immediate_interrupt",
                delivery_status: status,
              },
            },
          });
          if (lastMessage.status === "rejected") {
            toast.error(
              String(lastMessage.message || "現在の応答へ割り込めませんでした"),
            );
          } else {
            toast.success("追加指示を送信しました");
          }
        }
      }
      if (
        lastMessage.type === "tool_end" &&
        isChatToolResultMetadata(lastMessage.tool_result)
      ) {
        if (activeSessionId) timelineStore.dispatch({ type: "streamToolResult", sessionId: activeSessionId, runId: streamRunId, result: lastMessage.tool_result });
      }
    }

    if (lastMessage.type === "stream_start") {
      if (!generationIsCorrelated) return;
      responsePollGenerationRef.current += 1;
      if (activeSessionId) {
        dispatchGeneration({
          type: "stream_started",
          sessionId: activeSessionId,
          agentRunId: getWebSocketMessageAgentRunId(lastMessage),
          clientMessageId: eventClientMessageId,
          statusMessage:
            typeof lastMessage.message === "string"
              ? lastMessage.message
              : "応答を生成しています",
          eventId,
        });
      }
      if (activeSessionId) timelineStore.dispatch({ type: "startRun", sessionId: activeSessionId, runId: streamRunId, epoch: typeof lastMessage.stream_epoch === "string" ? lastMessage.stream_epoch : undefined, seq: typeof lastMessage.session_seq === "number" ? lastMessage.session_seq : undefined });
    }

    if (lastMessage.type === "stream_cancelled") {
      if (!generationIsCorrelated) return;
      responsePollGenerationRef.current += 1;
      if (lastMessage.status === "cancellation_pending") {
        if (activeSessionId) {
          dispatchGeneration({
            type: "cancellation_pending",
            sessionId: activeSessionId,
            agentRunId: getWebSocketMessageAgentRunId(lastMessage),
            clientMessageId: eventClientMessageId,
            statusMessage:
              typeof lastMessage.message === "string"
                ? lastMessage.message
                : "停止処理を継続しています",
            eventId,
          });
        }
        toast.info("停止処理を継続しています");
        return;
      }
      if (lastMessage.status === "cancellation_failed") {
        const failedRunId =
          getWebSocketMessageAgentRunId(lastMessage) ??
          selectGenerationAgentRunId(generationState, activeSessionId);
        const partialContent = (stream?.content ?? "");
        const partialToolResults = (stream?.toolResults ?? []);
        if (activeSessionId && partialContent.trim()) {
          timelineStore.dispatch({
            type: "localMessage",
            message: {
              id: `temp-assistant-cancellation-failed-${failedRunId ?? activeSessionId}`,
              session_id: activeSessionId,
              role: "assistant",
              content: partialContent,
              metadata: {
                agent_run_id: failedRunId ?? undefined,
                generation_status: "cancellation_failed",
                partial: true,
                persistence_failed: true,
                tool_results: partialToolResults,
              },
              created_at: new Date().toISOString(),
              parent_message_id: null,
              branch_index: 0,
              is_active_branch: true,
            },
          });
        }
        if (activeSessionId) {
          dispatchGeneration({
            type: "cancellation_failed",
            sessionId: activeSessionId,
            agentRunId: failedRunId,
            clientMessageId: eventClientMessageId,
            statusMessage:
              typeof lastMessage.message === "string"
                ? lastMessage.message
                : "応答生成を完全に停止できませんでした",
            eventId,
          });
        }
        if (activeSessionId) timelineStore.dispatch({ type: "clearRun", sessionId: activeSessionId });
        setSteeringInstructions([]);
        toast.error(
          typeof lastMessage.message === "string"
            ? lastMessage.message
            : "応答生成を停止できませんでした",
        );
        if (activeSessionId) {
          void refreshPersistedMessages(activeSessionId, {
            trigger: "websocket",
            announcedMessageId: getWebSocketMessageId(lastMessage),
          });
        }
        return;
      }
      if (activeSessionId) {
        dispatchGeneration({
          type: "cancelled",
          sessionId: activeSessionId,
          agentRunId:
            getWebSocketMessageAgentRunId(lastMessage) ??
            generationState.lifecycle.agentRunId,
          clientMessageId: eventClientMessageId,
          statusMessage:
            typeof lastMessage.message === "string"
              ? lastMessage.message
              : "応答生成を停止しました",
          eventId,
        });
      }
      const cancelledAssistants =
        getCancelledAssistantPayloads(lastMessage);
      const failedRunIds = Array.isArray(
        lastMessage.persistence_failed_run_ids,
      )
        ? lastMessage.persistence_failed_run_ids.filter(
            (item): item is string => typeof item === "string",
          )
        : [];
      const liveRunId =
        getWebSocketMessageAgentRunId(lastMessage) ??
        selectGenerationAgentRunId(generationState, activeSessionId);
      const failedBufferRunId =
        failedRunIds.length === 1
          ? failedRunIds[0]
          : failedRunIds.length > 1
            ? null
            : liveRunId;
      const failedBufferKey =
        failedRunIds.length > 0
          ? [...failedRunIds].sort().join("-")
          : (failedBufferRunId ?? activeSessionId ?? "unknown");
      if (activeSessionId) {
        for (const cancelledAssistant of cancelledAssistants) {
          timelineStore.dispatch({
            type: "localMessage",
            message: {
              id: cancelledAssistant.messageId,
              session_id: activeSessionId,
              role: "assistant",
              content: cancelledAssistant.content,
              metadata: cancelledAssistant.metadata,
              created_at: new Date().toISOString(),
              parent_message_id: null,
              branch_index: 0,
              is_active_branch: true,
            },
          });
        }
        if (
          lastMessage.persistence_failed === true &&
          (stream?.content ?? "").trim()
        ) {
          timelineStore.dispatch({
            type: "localMessage",
            message: {
              id: `temp-assistant-cancelled-${failedBufferKey}`,
              session_id: activeSessionId,
              role: "assistant",
              content: (stream?.content ?? ""),
              metadata: {
                agent_run_id: failedBufferRunId ?? undefined,
                generation_status: "cancelled",
                partial: true,
                persistence_failed: true,
                tool_results: (stream?.toolResults ?? []),
              },
              created_at: new Date().toISOString(),
              parent_message_id: null,
              branch_index: 0,
              is_active_branch: true,
            },
          });
        }
      }
      if (activeSessionId) timelineStore.dispatch({ type: "clearRun", sessionId: activeSessionId });
      setSteeringInstructions([]);
      if (lastMessage.persistence_failed === true) {
        toast.error("停止しましたが、一部の途中応答を保存できませんでした");
      } else {
        toast.info(
          typeof lastMessage.message === "string"
            ? lastMessage.message
            : "応答生成を停止しました",
        );
      }
      if (activeSessionId) {
        void refreshPersistedMessages(activeSessionId, {
          trigger: "websocket",
          announcedMessageId: getWebSocketMessageId(lastMessage),
        });
      }
      return;
    }

    if (lastMessage.type === "stream_end" || lastMessage.type === "response") {
      if (!generationIsCorrelated) return;
      const terminalMessageId = getWebSocketMessageId(lastMessage);
      if (activeSessionId) {
        const terminal = {
          sessionId: activeSessionId,
          agentRunId: eventAgentRunId,
          clientMessageId: eventClientMessageId,
          assistantMessageId: terminalMessageId,
          eventId,
        };
        if (lastMessage.status === "failed") {
          dispatchGeneration({ ...terminal, type: "failed" });
        } else {
          // status の無い stream_end は本文の確定であって Run の決着ではない。
          // Run がある場合は後続の ai_state（completed/failed/cancelled）や
          // status 付き stream_end が決着を伝えるので、それまでは暫定の完了に
          // して失敗・停止で上書きできるようにする。Run が無い経路では後続の
          // 終端が来ないため、従来どおりここで確定する。
          const provisional =
            lastMessage.status !== "completed" &&
            Boolean(eventAgentRunId ?? currentAgentRunId);
          dispatchGeneration({
            ...terminal,
            type: "completed",
            awaitingPersistence: !terminalMessageId,
            ...(provisional ? { provisional: true } : {}),
          });
        }
      }
      setSteeringInstructions([]);

      const finalContent =
        (lastMessage.content as string) || (stream?.content ?? "");
      if (finalContent && activeSessionId) {
        const toolResults = (stream?.toolResults ?? []);
        const streamEndAgentRunId =
          getWebSocketMessageAgentRunId(lastMessage) ??
          selectGenerationAgentRunId(generationState, activeSessionId);
        const streamEndMessageId = terminalMessageId;
        if (
          !streamEndAgentRunId &&
          !streamEndMessageId &&
          !eventClientMessageId
        ) {
          void refreshPersistedMessages(activeSessionId, {
            trigger: "websocket",
            announcedMessageId: terminalMessageId,
          });
          timelineStore.dispatch({ type: "clearRun", sessionId: activeSessionId });
          return;
        }
        const assistantMetadata: ConversationMessage["metadata"] = {};
        if (toolResults.length > 0) {
          assistantMetadata.tool_results = toolResults;
        }
        if (streamEndAgentRunId) {
          assistantMetadata.agent_run_id = streamEndAgentRunId;
        }
        const liveAssistant = createLocalMessage(
          activeSessionId,
          "assistant",
          finalContent,
          assistantMetadata,
        );
        timelineStore.dispatch({
          type: "localMessage",
          message: streamEndMessageId
            ? { ...liveAssistant, id: streamEndMessageId }
            : liveAssistant,
        });
      }

      if (activeSessionId) timelineStore.dispatch({ type: "clearRun", sessionId: activeSessionId });
      if (activeSessionId) {
        void refreshPersistedMessages(activeSessionId, {
          trigger: "websocket",
          announcedMessageId: terminalMessageId,
        });
      }
    }
      })();
      if (!retain) processed.push(lastMessage);
    }
    acknowledgeMessages?.(processed);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    lastMessage,
    pendingMessages,
    acknowledgeMessages,
    activeSessionId,
    connectionGeneration,
    refreshPersistedMessages,
      play,
    stopAudio,
    setVolume,
    updateSidebarTitle,
    currentSession,
    maybeGenerateLoadedSessionTitle,
    bumpSessionForAssistant,
    processedEventIdsRef,
    processedLegacyMessageRef,
    generationState,
    dispatchGeneration,
    onMemorySelectionEvent,
  ]);
}
