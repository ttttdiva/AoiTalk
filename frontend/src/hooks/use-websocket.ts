"use client";

import { withBasePath } from "@/lib/base-path";

import { useEffect, useRef, useCallback, useState } from "react";
import type {
  ChatAttachmentKind,
  ChatAttachmentMetadata,
  ChatCommandCapability,
  ChatResponseModelSelection,
} from "@/lib/chat-api";
import type { MentionItem } from "@/components/chat/mention-menu";
import type { ExternalModelPromptResponseInput } from "@/components/chat/chat-permission-dialogs";
import { isWebSocketMessageForSession } from "@/lib/chat-websocket-events";
import { chatAttachmentError } from "@/lib/chat-attachment-validation";
import { buildWebSocketUrl } from "@/lib/websocket-url";
import { WebSocketResumeTracker } from "@/lib/websocket-resume";
import { toast } from "sonner";

type WSMessage = {
  type: string;
  content?: string;
  session_id?: string;
  agent_run_id?: string;
  tool?: string;
  message?: string;
  status?: string;
  /** frontend-local connection scope; never sent back to the server */
  __connection_generation?: number;
  __connection_session_id?: string;
  [key: string]: unknown;
};

type UploadedProjectAttachment = {
  name: string;
  path: string;
  kind: ChatAttachmentKind;
  registered: boolean;
  size?: number;
};

type UploadedUserAttachment = {
  name: string;
  path: string;
  size?: number;
};

class UploadHttpError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "UploadHttpError";
  }
}

async function readUploadError(response: Response): Promise<string> {
  const body = await response.json().catch(() => null);
  if (
    body &&
    typeof body === "object" &&
    (typeof (body as { detail?: unknown }).detail === "string" ||
      typeof (body as { error?: unknown }).error === "string")
  ) {
    const detail =
      (body as { detail?: string; error?: string }).detail ||
      (body as { detail?: string; error?: string }).error;
    if (detail?.trim()) return detail;
  }
  return `HTTP ${response.status}`;
}

function inferProjectAttachmentKind(
  message: string,
  file: File,
): ChatAttachmentKind {
  const haystack = `${message} ${file.name}`.toLowerCase();
  if (/(^|[^a-z])wbs([^a-z]|$)|ｗｂｓ|工程表|作業分解/.test(haystack)) {
    return "wbs";
  }
  if (/課題|issue/.test(haystack)) return "issue";
  if (/リスク|risk/.test(haystack)) return "risk";
  if (/議事録|確認事項|要確認|依頼事項|qa|q&a/.test(haystack)) {
    return "request";
  }
  return "attachment";
}

async function uploadProjectAttachment(
  projectId: string,
  file: File,
  kind: ChatAttachmentKind,
  signal?: AbortSignal,
): Promise<UploadedProjectAttachment> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("kind", kind);
  formData.append("directory", kind === "attachment" ? "attachments" : "management");

  const res = await fetch(withBasePath(`/api/projects/${projectId}/management/files`), {
    method: "POST",
    credentials: "include",
    body: formData,
    signal,
  });
  if (!res.ok) {
    throw new UploadHttpError(await readUploadError(res), res.status);
  }
  const data = (await res.json()) as UploadedProjectAttachment;
  return {
    name: data.name,
    path: data.path,
    kind: data.kind,
    registered: data.registered,
    size: data.size,
  };
}

async function uploadUserAttachment(file: File, signal?: AbortSignal): Promise<UploadedUserAttachment> {
  const formData = new FormData();
  formData.append("file", file);

  const res = await fetch(withBasePath("/api/user/attachments"), {
    method: "POST",
    credentials: "include",
    body: formData,
    signal,
  });
  if (!res.ok) {
    throw new UploadHttpError(await readUploadError(res), res.status);
  }
  const data = (await res.json()) as UploadedUserAttachment;
  return { name: data.name, path: data.path, size: data.size };
}

async function fileToMediaPayload(file: File) {
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
  return { data: dataUrl, mimeType: file.type, name: file.name };
}

function createBaseAttachment(file: File): ChatAttachmentMetadata {
  return {
    name: file.name,
    size: file.size,
    mime_type: file.type || undefined,
  };
}

function isImageFile(file: File): boolean {
  return file.type.startsWith("image/") || /\.(png|jpe?g|gif|webp|bmp|avif)$/i.test(file.name);
}

function isVideoFile(file: File): boolean {
  return (
    file.type.startsWith("video/") ||
    /\.(mp4|mov|mkv)$/i.test(file.name) ||
    (/\.webm$/i.test(file.name) && !file.type.startsWith("audio/"))
  );
}

function isAudioFile(file: File): boolean {
  return (
    !isVideoFile(file) &&
    (file.type.startsWith("audio/") || /\.(wav|mp3|m4a|flac|ogg|webm)$/i.test(file.name))
  );
}

function isMailFile(file: File): boolean {
  return /\.(msg|eml)$/i.test(file.name);
}

/**
 * 添付は本文を展開せず workspaces ルート基準のパス参照だけを渡す。
 * 実体はバックエンドの read_file が読む。
 */
function attachmentToContext(
  attachment: ChatAttachmentMetadata,
  file: File,
): string {
  if (attachment.upload_failed) {
    return `[添付アップロード失敗: ${attachment.name}] ${attachment.error ?? ""}`.trim();
  }
  const label = isImageFile(file)
    ? "添付画像"
    : isVideoFile(file)
      ? "添付動画"
      : isAudioFile(file)
      ? "添付音声"
      : "添付ファイル";
  const location = attachment.path ?? "";
  return `[${label}: ${attachment.name}]${location ? ` ${location}` : ""}`;
}

export type PreparedChatAttachmentPayload = {
  attachments: ChatAttachmentMetadata[];
  images?: Array<{ data: string; mimeType: string; name: string }>;
  audio?: { data: string; mimeType: string; name: string };
  video?: { path: string; mimeType?: string; name: string; size?: number };
  attachment_context: string;
  upload_failed: boolean;
};

/** Shared attachment preparation for WebSocket and REST dispatch fallback. */
export async function prepareChatAttachmentPayload(
  content: string,
  files: File[],
  projectId?: string,
  signal?: AbortSignal,
): Promise<PreparedChatAttachmentPayload> {
  const attachments: ChatAttachmentMetadata[] = files.map((file) =>
    createBaseAttachment(file),
  );
  const imageFiles = files.filter(isImageFile);
  const images = imageFiles.length > 0
    ? await Promise.all(imageFiles.map((file) => fileToMediaPayload(file)))
    : undefined;
  const audioFile = files.find(isAudioFile);
  const videoFile = files.find(isVideoFile);
  const recognitionNotice =
    files.filter(isAudioFile).length > 1 || files.filter(isVideoFile).length > 1
      ? "[認識範囲: 音声・動画の補助認識はそれぞれ先頭1件。検索には保存済み添付の全件を使用できます。]"
      : "";
  const audio = audioFile ? await fileToMediaPayload(audioFile) : undefined;
  const mailPayloads = await Promise.all(
    files.map(async (file, index) =>
      isMailFile(file) ? { index, payload: await fileToMediaPayload(file) } : null,
    ),
  );
  for (const item of mailPayloads) {
    if (item) attachments[item.index].data_url = item.payload.data;
  }

  let uploadFailed = false;
  for (const [index, file] of files.entries()) {
    const baseAttachment = attachments[index] ?? createBaseAttachment(file);
    const kind: ChatAttachmentKind = projectId
      ? inferProjectAttachmentKind(content, file)
      : "attachment";
    try {
      if (projectId) {
        const uploaded = await uploadProjectAttachment(projectId, file, kind, signal);
        attachments[index] = {
          ...baseAttachment,
          name: uploaded.name,
          path: `_projects/project_${projectId}/${uploaded.path}`,
          project_relative_path: uploaded.path,
          kind: uploaded.kind,
          registered: uploaded.registered,
          size: uploaded.size ?? baseAttachment.size,
        };
      } else {
        const uploaded = await uploadUserAttachment(file, signal);
        attachments[index] = {
          ...baseAttachment,
          name: uploaded.name,
          path: uploaded.path,
          kind,
          registered: false,
          size: uploaded.size ?? baseAttachment.size,
        };
      }
    } catch (error) {
      uploadFailed = true;
      const detail =
        error instanceof UploadHttpError
          ? /\bHTTP \d{3}\b/.test(error.message)
            ? error.message
            : `${error.message} (HTTP ${error.status})`
          : error instanceof Error
            ? error.message
            : "unknown error";
      attachments[index] = {
        ...baseAttachment,
        kind,
        upload_failed: true,
        error: detail,
      };
    }
  }

  const videoIndex = videoFile ? files.indexOf(videoFile) : -1;
  const videoAttachment = videoIndex >= 0 ? attachments[videoIndex] : undefined;
  const video = videoFile && videoAttachment?.path && !videoAttachment.upload_failed
    ? {
        path: videoAttachment.path,
        mimeType: videoAttachment.mime_type || videoFile.type || undefined,
        name: videoAttachment.name || videoFile.name,
        size: videoAttachment.size ?? videoFile.size,
      }
    : undefined;
  const attachmentContext = files
    .map((file, index) => attachmentToContext(attachments[index], file))
    .join("\n");
  return {
    attachments,
    images,
    audio,
    video,
    attachment_context: recognitionNotice
      ? `${attachmentContext}\n${recognitionNotice}`
      : attachmentContext,
    upload_failed: uploadFailed,
  };
}

export function useWebSocket(
  sessionId: string | null,
  generationAgentRunId: string | null = null,
  expectedAgentId: string | null = null,
  contextProjectHintId: string | null | undefined = undefined,
  collectMessages = false,
  onResyncRequested?: (sessionId: string) => void,
) {
  const wsRef = useRef<WebSocket | null>(null);
  const sessionIdRef = useRef<string | null>(sessionId);
  const contextProjectHintIdRef = useRef<string | null | undefined>(
    contextProjectHintId,
  );
  const reconnectTimerRef = useRef<number | null>(null);
  const connectionGenerationRef = useRef(0);
  const [connectionGeneration, setConnectionGeneration] = useState(0);
  const [isConnected, setIsConnected] = useState(false);
  const [lastMessage, setLastMessage] = useState<WSMessage | null>(null);
  const [pendingMessages, setPendingMessages] = useState<WSMessage[]>([]);
  const resumeTrackerRef = useRef(new WebSocketResumeTracker());
  const [resumeReady, setResumeReady] = useState(false);
  const [resyncRevision, setResyncRevision] = useState(0);
  const resyncRevisionRef = useRef(0);
  const [lastEventAt, setLastEventAt] = useState<number | null>(null);
  const requestResync = useCallback(() => {
    if (sessionIdRef.current) onResyncRequested?.(sessionIdRef.current);
    resyncRevisionRef.current += 1;
    setResyncRevision(resyncRevisionRef.current);
  }, [onResyncRequested]);
  const completeResync = useCallback((revision: number) => {
    if (revision !== resyncRevisionRef.current) return;
    resumeTrackerRef.current.completeResync();
    if (wsRef.current?.readyState === WebSocket.OPEN) setResumeReady(true);
  }, []);
  const acknowledgeMessages = useCallback((processed: WSMessage[]) => {
    if (!processed.length) return;
    for (const message of processed) {
      if (message.__connection_session_id === sessionIdRef.current &&
          message.__connection_generation === connectionGenerationRef.current &&
          typeof message.stream_epoch === "string" && typeof message.session_seq === "number") {
        resumeTrackerRef.current.acknowledge(message.stream_epoch, message.session_seq);
      }
    }
    const done = new Set(processed);
    setPendingMessages((pending) => pending.filter((message) => !done.has(message)));
  }, []);
  // Retries must send the identical attachment paths as the first frame.
  const sentPayloadsRef = useRef(new Map<string, string>());

  useEffect(() => {
    contextProjectHintIdRef.current = contextProjectHintId;
  }, [contextProjectHintId]);

  useEffect(() => {
    const currentSessionId = sessionId;
    let currentConnectionGeneration = connectionGenerationRef.current + 1;
    connectionGenerationRef.current = currentConnectionGeneration;
    setConnectionGeneration(currentConnectionGeneration);
    let resetCancelled = false;

    sessionIdRef.current = currentSessionId;
    resyncRevisionRef.current += 1;
    resumeTrackerRef.current = new WebSocketResumeTracker();

    // セッション切替直後に旧接続の onclose が新接続の状態を上書きしないよう、
    // 現在の session ref を確認してから表示状態をリセットする。
    queueMicrotask(() => {
      if (resetCancelled || sessionIdRef.current !== currentSessionId) return;
      setLastMessage(null);
      setPendingMessages([]);
      setIsConnected(false);
      setResumeReady(false);
      setLastEventAt(null);
      setResyncRevision(0);
    });

    if (!sessionId) {
      return () => {
        resetCancelled = true;
      };
    }

    let cancelled = false;
    let reconnectAttempt = 0;

    const clearReconnectTimer = () => {
      if (reconnectTimerRef.current) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    };

    const connect = () => {
      if (cancelled) return;

      const ws = new WebSocket(buildWebSocketUrl(sessionId, resumeTrackerRef.current.getResume()));
      wsRef.current = ws;

      ws.onopen = () => {
        if (cancelled || wsRef.current !== ws) return;
        reconnectAttempt = 0;
        setIsConnected(true);
      };
      ws.onclose = () => {
        if (cancelled || wsRef.current !== ws) return;
        setIsConnected(false);
        setResumeReady(false);
        // A queued but not applied delivery must be replayed. Fence the old
        // queue before resetting the delivery position to the applied cursor.
        currentConnectionGeneration = ++connectionGenerationRef.current;
        setConnectionGeneration(currentConnectionGeneration);
        resumeTrackerRef.current.disconnect();
        setPendingMessages([]);
        setLastMessage(null);
        if (!cancelled) {
          const delay = Math.min(1000 * 2 ** reconnectAttempt, 5000);
          reconnectAttempt += 1;
          clearReconnectTimer();
          reconnectTimerRef.current = window.setTimeout(connect, delay);
        }
      };
      ws.onmessage = (event) => {
        try {
          if (cancelled || wsRef.current !== ws) return;
          const data = JSON.parse(event.data) as WSMessage;
          if (!isWebSocketMessageForSession(data, sessionIdRef.current)) {
            return;
          }

          if (
            connectionGenerationRef.current !== currentConnectionGeneration ||
            sessionIdRef.current !== currentSessionId
          ) {
            return;
          }
          if (data.type === "stream_resume") {
            if (typeof data.stream_epoch !== "string" || typeof data.session_seq !== "number" ||
                typeof data.status !== "string" || typeof data.replayed !== "number") return;
            const result = resumeTrackerRef.current.resume(data.stream_epoch, data.session_seq, data.status);
            if (result === "reset") {
              requestResync();
            }
            setResumeReady(result === "ready");
            setLastEventAt(Date.now());
            return;
          }
          if (typeof data.stream_epoch === "string" && typeof data.session_seq === "number") {
            const result = resumeTrackerRef.current.receive(data.stream_epoch, data.session_seq);
            if (result === "gap" || result === "epoch") {
              requestResync();
            }
            if (!resumeTrackerRef.current.isReplaying() && !resumeTrackerRef.current.isResyncPending()) setResumeReady(true);
            if (result === "duplicate") return;
            if (!collectMessages) resumeTrackerRef.current.acknowledge(data.stream_epoch, data.session_seq);
          }
          setLastEventAt(Date.now());
          const received = {
            ...data,
            __connection_generation: currentConnectionGeneration,
            __connection_session_id: currentSessionId ?? undefined,
          };
          setLastMessage(received);
          if (collectMessages) setPendingMessages((pending) => [...pending, received]);
        } catch {
          /* JSON以外のメッセージは無視 */
        }
      };
      ws.onerror = () => {
        if (!cancelled && wsRef.current === ws) {
          setIsConnected(false);
        }
      };
    };

    connect();

    const reconnectNow = () => {
      if (document.visibilityState === "hidden" || cancelled ||
          wsRef.current?.readyState === WebSocket.OPEN || wsRef.current?.readyState === WebSocket.CONNECTING) return;
      clearReconnectTimer();
      connect();
    };
    document.addEventListener("visibilitychange", reconnectNow);
    window.addEventListener("online", reconnectNow);

    return () => {
      resetCancelled = true;
      cancelled = true;
      document.removeEventListener("visibilitychange", reconnectNow);
      window.removeEventListener("online", reconnectNow);
      clearReconnectTimer();
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [sessionId, collectMessages, requestResync]);

  const sendMessage = useCallback(
    (
      content: string,
      projectId?: string,
      files?: File[],
      mentions?: MentionItem[],
      generationProfile?: string,
      planningPolicy?: string,
      includeProjectContext?: boolean,
      editMessageId?: string,
      responseModel?: ChatResponseModelSelection,
      targetSessionId?: string | null,
      clientMessageId?: string,
      commandCapabilities?: ChatCommandCapability[],
      toolsRequired?: boolean,
      appContext?: { appId: string; targetId: string } | null,
      signal?: AbortSignal,
      jobQuestionReply?: { job_id: string; step_id?: string | null } | null,
    ) => {
      const ws = wsRef.current;
      if (signal?.aborted || ws?.readyState !== WebSocket.OPEN) return Promise.resolve(false);
      const payloadKey = clientMessageId ? `${targetSessionId ?? sessionIdRef.current ?? ""}\u0000${clientMessageId}` : null;
      const cachedPayload = payloadKey ? sentPayloadsRef.current.get(payloadKey) : undefined;
      if (cachedPayload) {
        try {
          ws.send(cachedPayload);
          return Promise.resolve(true);
        } catch (error) {
          return Promise.reject(error);
        }
      }
      const attachmentError = chatAttachmentError(files ?? []);
      if (attachmentError) {
        toast.error(attachmentError);
        return Promise.reject(new Error("添付ファイルが送信上限を超えています。"));
      }
      const controller = new AbortController();
      let timeout: ReturnType<typeof setTimeout>;
      let abort = () => {};
      const interrupted = new Promise<boolean>((resolve, reject) => {
        abort = () => { controller.abort(); resolve(false); };
        signal?.addEventListener("abort", abort, { once: true });
        timeout = setTimeout(() => {
          controller.abort();
          reject(new Error("添付付きメッセージの送信受付がタイムアウトしました。"));
        }, 120_000);
      });
      const buildPayload = async () => {
        const data: Record<string, unknown> = { message: content };
        if (clientMessageId) data.client_message_id = clientMessageId;
        if (commandCapabilities && commandCapabilities.length > 0) {
          data.command_capabilities = commandCapabilities;
        }
        if (typeof toolsRequired === "boolean") {
          data.tools_required = toolsRequired;
        }
        if (projectId) data.project_id = projectId;
        if (contextProjectHintIdRef.current !== undefined) {
          data.context_project_hint_id = contextProjectHintIdRef.current;
        }
        data.include_project_context = includeProjectContext === true;
        // Include explicit nulls so removing/changing the chip can update the
        // durable ConversationSession scope on the server.
        if (appContext !== undefined) {
          data.app_id = appContext?.appId ?? null;
          data.app_target_id = appContext?.targetId ?? null;
        }
        const payloadSessionId = targetSessionId ?? sessionIdRef.current;
        if (payloadSessionId) data.session_id = payloadSessionId;
        if (expectedAgentId) data.expected_agent_id = expectedAgentId;

        if (files && files.length > 0) {
          const prepared = await prepareChatAttachmentPayload(
            content,
            files,
            projectId,
            controller.signal,
          );
          if (prepared.upload_failed) {
            throw new Error("添付ファイルを保存できなかったため送信を中止しました。");
          }
          data.attachments = prepared.attachments;
          data.attachment_context = prepared.attachment_context;
          if (prepared.images) data.images = prepared.images;
          if (prepared.audio) data.audio = prepared.audio;
          if (prepared.video) data.video = prepared.video;
        }

        if (mentions && mentions.length > 0) {
          data.mentions = mentions;
        }

        if (generationProfile) {
          data.generation_profile = generationProfile;
        }
        if (planningPolicy) {
          data.planning_policy = planningPolicy;
        }
        if (editMessageId) {
          data.edit_message_id = editMessageId;
        }
        if (responseModel) {
          data.response_model = responseModel;
        }
        // Only an explicit "この質問に回答" send answers a Job question.
        if (jobQuestionReply?.job_id) {
          data.job_question_reply = jobQuestionReply;
        }

        const serialized = JSON.stringify({ type: "user_message", data });
        if (payloadKey) {
          sentPayloadsRef.current.set(payloadKey, serialized);
          if (sentPayloadsRef.current.size > 100) {
            const oldest = sentPayloadsRef.current.keys().next().value;
            if (oldest) sentPayloadsRef.current.delete(oldest);
          }
        }
        if (controller.signal.aborted || wsRef.current !== ws || ws.readyState !== WebSocket.OPEN) {
          return false;
        }
        ws.send(serialized);
        return true;
      };

      // A thrown send/preparation error is a rejected submission, not a
      // disconnected socket. Let callers restore the draft instead of waiting
      // indefinitely for a reconnect that may never happen.
      return Promise.race([buildPayload(), interrupted]).finally(() => {
        clearTimeout(timeout);
        signal?.removeEventListener("abort", abort);
      });
    },
    [expectedAgentId]
  );

  const sendPermissionResponse = useCallback(
    (
      requestId: string,
      approved: boolean,
      scope: "once" | "session" = "once",
      targetSessionId?: string | null,
    ) => {
      if (wsRef.current?.readyState !== WebSocket.OPEN) return;
      const responseSessionId = targetSessionId ?? sessionIdRef.current;
      if (!responseSessionId || responseSessionId !== sessionIdRef.current) return;
      wsRef.current.send(
        JSON.stringify({
          type: "external_llm_permission_response",
          data: {
            request_id: requestId,
            approved,
            scope,
            session_id: responseSessionId,
          },
        }),
      );
    },
    [],
  );

  /**
   * Send the v2 external-send review response.  The optional positional
   * arguments keep the call site source-compatible while the review hook is
   * being migrated; missing nonce/binding values deliberately fail closed and
   * never emit the legacy response shape.
   */
  const sendExternalModelPromptResponse = useCallback(
    (
      requestOrInput: string | ExternalModelPromptResponseInput,
      approved?: boolean,
      finalPayload?: string,
      targetSessionId?: string | null,
      reviewNonce?: string,
      bindingDigest?: string,
    ): boolean => {
      if (
        requestOrInput === null ||
        requestOrInput === undefined ||
        (typeof requestOrInput !== "string" &&
          (typeof requestOrInput !== "object" ||
            Array.isArray(requestOrInput)))
      ) {
        return false;
      }
      const input: ExternalModelPromptResponseInput =
        typeof requestOrInput === "string"
          ? {
              requestId: requestOrInput,
              approved: approved === true,
              finalPayload: typeof finalPayload === "string" ? finalPayload : "",
              targetSessionId,
              reviewNonce: typeof reviewNonce === "string" ? reviewNonce : "",
              bindingDigest:
                typeof bindingDigest === "string" ? bindingDigest : "",
            }
          : requestOrInput;

      const ws = wsRef.current;
      if (
        !ws ||
        typeof WebSocket === "undefined" ||
        ws.readyState !== WebSocket.OPEN
      ) {
        return false;
      }
      const responseSessionId =
        input.targetSessionId ?? sessionIdRef.current;
      if (
        !responseSessionId ||
        responseSessionId !== sessionIdRef.current ||
        typeof input.requestId !== "string" ||
        !input.requestId.trim() ||
        typeof input.reviewNonce !== "string" ||
        !input.reviewNonce.trim() ||
        typeof input.bindingDigest !== "string" ||
        !input.bindingDigest.trim() ||
        typeof input.approved !== "boolean" ||
        typeof input.finalPayload !== "string" ||
        (input.approved && !input.finalPayload.trim())
      ) {
        return false;
      }

      try {
        ws.send(
          JSON.stringify({
            type: "external_model_prompt_response",
            data: {
              contract_version: 2,
              request_id: input.requestId,
              review_nonce: input.reviewNonce,
              binding_digest: input.bindingDigest,
              approved: input.approved,
              final_payload: input.approved ? input.finalPayload : "",
              session_id: responseSessionId,
            },
          }),
        );
        return true;
      } catch {
        // A close racing the click must not surface an unhandled exception or
        // leave the caller believing that content was sent.
        return false;
      }
    },
    [],
  );

  const stopGeneration = useCallback(
    (
      targetSessionId?: string | null,
      targetAgentRunId?: string | null,
      targetClientMessageId?: string | null,
    ) => {
    if (wsRef.current?.readyState !== WebSocket.OPEN) return false;
    const effectiveSessionId = targetSessionId ?? sessionIdRef.current;
    wsRef.current.send(
      JSON.stringify({
        type: "stop_generation",
        data: {
          session_id: effectiveSessionId,
          agent_run_id:
            effectiveSessionId === sessionIdRef.current
              ? targetAgentRunId ?? generationAgentRunId
              : null,
          ...(targetClientMessageId
            ? { client_message_id: targetClientMessageId }
            : {}),
        },
      }),
    );
    return true;
    },
    [generationAgentRunId],
  );

  const sendSteering = useCallback(
    (
      content: string,
      targetSessionId?: string | null,
      clientMessageId?: string,
    ) => {
      if (wsRef.current?.readyState !== WebSocket.OPEN) return false;
      wsRef.current.send(
        JSON.stringify({
          type: "steer_generation",
          data: {
            session_id: targetSessionId ?? sessionIdRef.current,
            agent_run_id:
              (targetSessionId ?? sessionIdRef.current) === sessionIdRef.current
                ? generationAgentRunId
                : null,
            message: content,
            client_message_id: clientMessageId,
          },
        }),
      );
      return true;
    },
    [generationAgentRunId],
  );

  const sendHumanInteractionResponse = useCallback(
    (
      requestId: string,
      payload: Record<string, unknown>,
      targetSessionId?: string | null,
      messageType:
        | "human_interaction_response"
        | "ask_user_question_response"
        | "plan_approval_response" = "human_interaction_response",
    ) => {
      if (wsRef.current?.readyState !== WebSocket.OPEN) return;
      const responseSessionId = targetSessionId ?? sessionIdRef.current;
      if (!responseSessionId || responseSessionId !== sessionIdRef.current) return;
      wsRef.current.send(
        JSON.stringify({
          type: messageType,
          data: {
            request_id: requestId,
            session_id: responseSessionId,
            ...payload,
          },
        }),
      );
    },
    [],
  );

  return {
    isConnected,
    lastMessage,
    pendingMessages,
    acknowledgeMessages,
    sendMessage,
    sendPermissionResponse,
    sendExternalModelPromptResponse,
    sendHumanInteractionResponse,
    stopGeneration,
    sendSteering,
    connectionGeneration,
    resumeReady,
    resyncRevision,
    completeResync,
    requestResync,
    lastEventAt,
  };
}
