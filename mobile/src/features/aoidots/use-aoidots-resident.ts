/**
 * AoiDots の常駐会話の画面ロジック。
 *
 * - 会話は GET /api/aoidots/thread、仕事の状態は GET /api/aoidots/status で読む。
 * - 送信は POST /api/aoidots/messages（202 ですぐ返る）。返事は WebSocket の
 *   aoidots.stream / aoidots.message で受ける。WebSocket が切れている間は
 *   thread を読み直して返事を拾い、再接続したときも読み直す。
 * - aoidots.state で裏の仕事の一覧を更新する。
 * - オフラインで書いた発言は端末内の outbox に残し、接続が戻ると同じ
 *   client_message_id で順に送る。会話は端末にキャッシュし、オフラインでも読める。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppState } from "react-native";
import { useAuth } from "../../contexts/AuthContext";
import { isApiConnectionError, isApiHttpError } from "../../lib/api-client";
import {
  aoidotsApi,
  type AoiDotsMessage,
  type AoiDotsStateSnapshot,
} from "../../lib/aoidots-api";
import { ChatWebSocket } from "../../lib/websocket";
import { useNetworkStore } from "../../stores/network";
import { useAoiDotsIndicatorStore } from "../../stores/aoidots";
import {
  aoidotsStorageKey,
  appendStream,
  buildPersistedState,
  carryUnsentDrafts,
  createClientMessageId,
  dropStream,
  interpretAoiDotsEvent,
  loadPersistedState,
  markDelivery,
  mergeServerThread,
  optimisticUserMessage,
  orderMessages,
  pendingAoiDotsRequests,
  restoreMessages,
  savePersistedState,
  snapshotNeedsAttention,
  upsertMessage,
  upsertOptimistic,
  type AoiDotsExternalReview,
  type AoiDotsLocalMessage,
  type AoiDotsOutboxItem,
  type AoiDotsStreamingMessage,
  type AoiDotsWsEffect,
} from "./aoidots-thread-state";

/** WebSocket が無いときに返事を待って thread を読み直す間隔。 */
export const AOIDOTS_POLL_INTERVAL_MS = 3000;
type ToolPermission = Extract<AoiDotsWsEffect, { kind: "permission" }>;

function errorMessage(error: unknown, fallback: string): string {
  if (isApiHttpError(error)) {
    const body = (error as { responseBody?: unknown }).responseBody;
    if (typeof body === "string" && body.trim()) {
      try {
        const parsed = JSON.parse(body) as { detail?: unknown };
        if (typeof parsed.detail === "string" && parsed.detail.trim()) return parsed.detail.trim();
      } catch {
        // JSON でない本文は下の既定文言にする
      }
    }
    return `${fallback}（HTTP ${(error as { status: number }).status}）`;
  }
  if (isApiConnectionError(error)) return `${fallback}（サーバーに接続できません）`;
  return fallback;
}

export type AoiDotsResident = {
  sessionId: string | null;
  messages: AoiDotsLocalMessage[];
  streaming: AoiDotsStreamingMessage[];
  status: AoiDotsStateSnapshot | null;
  online: boolean;
  wsConnected: boolean;
  hydrated: boolean;
  threadLoading: boolean;
  threadError: string | null;
  statusLoading: boolean;
  statusError: string | null;
  resetting: boolean;
  resetError: string | null;
  awaitingReply: boolean;
  busy: boolean;
  queuedCount: number;
  jobTitleById: Map<string, string>;
  permissions: ToolPermission[];
  respondPermission: (requestId: string, approved: boolean, scope?: "once" | "session") => void;
  externalReviews: AoiDotsExternalReview[];
  respondExternalReview: (requestId: string, approved: boolean, finalPayload: string) => void;
  send: (content: string) => boolean;
  retry: (clientMessageId: string) => void;
  takeDraft: (clientMessageId: string) => string | null;
  reset: () => Promise<void>;
  reloadThread: () => Promise<void>;
  reloadStatus: () => Promise<void>;
};

export function useAoiDotsResident(): AoiDotsResident {
  const { user, authServerFingerprint } = useAuth();
  const online = useNetworkStore((state) => Boolean(state.connected ?? state.online));
  const storageKey = aoidotsStorageKey(user?.user_id, authServerFingerprint ?? null);
  const setAttention = useAoiDotsIndicatorStore((state) => state.setAttention);

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessagesState] = useState<AoiDotsLocalMessage[]>([]);
  const [streamingById, setStreamingById] = useState<Record<string, AoiDotsStreamingMessage>>({});
  const [status, setStatus] = useState<AoiDotsStateSnapshot | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const [hydratedKey, setHydratedKey] = useState<string | null>(null);
  const [threadLoading, setThreadLoading] = useState(true);
  const [threadError, setThreadError] = useState<string | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [permissions, setPermissions] = useState<ToolPermission[]>([]);
  const [externalReviews, setExternalReviews] = useState<AoiDotsExternalReview[]>([]);

  const mountedRef = useRef(true);
  const sessionIdRef = useRef<string | null>(null);
  const messagesRef = useRef<AoiDotsLocalMessage[]>([]);
  const onlineRef = useRef(online);
  const wsConnectedRef = useRef(false);
  const closedApprovals = useRef(new Set<string>());
  const flushingRef = useRef<symbol | null>(null);
  const resettingRef = useRef(false);
  const storageKeyRef = useRef(storageKey);
  const threadGenerationRef = useRef(0);
  const statusGenerationRef = useRef(0);
  const socketRef = useRef<ChatWebSocket | null>(null);
  onlineRef.current = online;
  storageKeyRef.current = storageKey;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const setMessages = useCallback(
    (updater: (prev: AoiDotsLocalMessage[]) => AoiDotsLocalMessage[]) => {
      const next = updater(messagesRef.current);
      messagesRef.current = next;
      setMessagesState(next);
    },
    [],
  );

  const applySession = useCallback((nextSessionId: string | null) => {
    if (sessionIdRef.current === nextSessionId) return;
    sessionIdRef.current = nextSessionId;
    flushingRef.current = null;
    wsConnectedRef.current = false;
    setWsConnected(false);
    setSessionId(nextSessionId);
    setStreamingById({});
    setPermissions([]);
    setExternalReviews([]);
    closedApprovals.current.clear();
  }, []);

  /** 同じ会話だけを重ねる。旧会話の未確認送信は下書きとして引き継ぐ。 */
  const applyServerThread = useCallback(
    (nextSessionId: string, serverMessages: AoiDotsMessage[]) => {
      const sessionChanged =
        sessionIdRef.current !== null && sessionIdRef.current !== nextSessionId;
      applySession(nextSessionId);
      const base = sessionChanged ? carryUnsentDrafts(messagesRef.current) : messagesRef.current;
      setMessages(() => mergeServerThread(serverMessages, base));
      setStreamingById((prev) => {
        let next = prev;
        for (const message of serverMessages) next = dropStream(next, message.id);
        return next;
      });
    },
    [applySession, setMessages],
  );

  const reloadThread = useCallback(async () => {
    if (resettingRef.current) return;
    if (!onlineRef.current) {
      setThreadLoading(false);
      return;
    }
    const generation = ++threadGenerationRef.current;
    const owner = storageKeyRef.current;
    setThreadLoading(true);
    try {
      const data = await aoidotsApi.getThread();
      if (!mountedRef.current || owner !== storageKeyRef.current || generation !== threadGenerationRef.current) return;
      applyServerThread(data.session_id, data.messages);
      setThreadError(null);
    } catch (error) {
      if (!mountedRef.current || owner !== storageKeyRef.current || generation !== threadGenerationRef.current) return;
      setThreadError(errorMessage(error, "会話を読み込めませんでした"));
    } finally {
      if (mountedRef.current && owner === storageKeyRef.current && generation === threadGenerationRef.current) {
        setThreadLoading(false);
      }
    }
  }, [applyServerThread]);

  const reloadStatus = useCallback(async () => {
    if (!onlineRef.current) {
      setStatusLoading(false);
      return;
    }
    const generation = ++statusGenerationRef.current;
    const owner = storageKeyRef.current;
    setStatusLoading(true);
    try {
      const snapshot = await aoidotsApi.getStatus();
      if (!mountedRef.current || owner !== storageKeyRef.current || generation !== statusGenerationRef.current) return;
      setStatus(snapshot);
      setStatusError(null);
    } catch (error) {
      if (!mountedRef.current || owner !== storageKeyRef.current || generation !== statusGenerationRef.current) return;
      setStatusError(errorMessage(error, "仕事の状態を取得できませんでした"));
    } finally {
      if (mountedRef.current && owner === storageKeyRef.current && generation === statusGenerationRef.current) {
        setStatusLoading(false);
      }
    }
  }, []);

  /** 1 件を送る。通信できなかったときは outbox（送信待ち）へ戻す。 */
  const submit = useCallback(
    async (item: AoiDotsOutboxItem): Promise<"accepted" | "queued" | "failed" | "stale"> => {
      const targetSession = sessionIdRef.current;
      if (!targetSession || resettingRef.current) return "queued";
      const owner = storageKeyRef.current;
      const isCurrent = () => mountedRef.current && sessionIdRef.current === targetSession && owner === storageKeyRef.current;
      setMessages((prev) => upsertOptimistic(prev, optimisticUserMessage(item, "pending")));
      try {
        const result = await aoidotsApi.postMessage(item.content, item.client_message_id, targetSession);
        if (!isCurrent()) return "stale";
        if (result.session_id && result.session_id !== targetSession) throw new Error("session mismatch");
        setMessages((prev) => {
          let next = upsertMessage(prev, result.user_message, "accepted");
          if (result.reply_message) next = upsertMessage(next, {
            ...result.reply_message,
            reply_to_client_message_id: result.reply_message.reply_to_client_message_id ?? item.client_message_id,
          });
          return orderMessages(next);
        });
        return "accepted";
      } catch (error) {
        if (!isCurrent()) return "stale";
        if (isApiConnectionError(error)) {
          setMessages((prev) => markDelivery(prev, item.client_message_id, "queued"));
          return "queued";
        }
        setMessages((prev) =>
          markDelivery(prev, item.client_message_id, "failed", errorMessage(error, "送信できませんでした")),
        );
        return "failed";
      }
    },
    [setMessages],
  );

  /** 送信待ちの発言を古い順に送る。途中で通信できなくなったら止める。 */
  const flushOutbox = useCallback(async () => {
    if (flushingRef.current || !onlineRef.current || !sessionIdRef.current || resettingRef.current) return;
    const flushing = Symbol();
    flushingRef.current = flushing;
    try {
      for (;;) {
        if (flushingRef.current !== flushing || !mountedRef.current || !onlineRef.current) return;
        const next = messagesRef.current.find(
          (item) => item.role === "user" && item.deliveryState === "queued" && item.client_message_id,
        );
        if (!next || !next.client_message_id) return;
        const outcome = await submit({
          client_message_id: next.client_message_id,
          content: next.content,
          created_at: next.created_at ?? new Date().toISOString(),
        });
        if (outcome === "queued" || outcome === "stale") return;
      }
    } finally {
      if (flushingRef.current === flushing) flushingRef.current = null;
    }
  }, [submit]);

  const send = useCallback(
    (content: string): boolean => {
      const trimmed = content.trim();
      if (!trimmed || !hydrated || hydratedKey !== storageKey || resettingRef.current) return false;
      const item: AoiDotsOutboxItem = {
        client_message_id: createClientMessageId(),
        content: trimmed,
        created_at: new Date().toISOString(),
      };
      if (!onlineRef.current || flushingRef.current || !sessionIdRef.current) {
        // オフライン中、または先に送る発言があるときは順番を守って outbox へ。
        setMessages((prev) => upsertOptimistic(prev, optimisticUserMessage(item, "queued")));
        void flushOutbox();
        return true;
      }
      void submit(item);
      return true;
    },
    [flushOutbox, hydrated, hydratedKey, setMessages, storageKey, submit],
  );

  const retry = useCallback(
    (clientMessageId: string) => {
      if (resettingRef.current || hydratedKey !== storageKey) return;
      const target = messagesRef.current.find((item) => item.client_message_id === clientMessageId);
      if (!target || (target.deliveryState !== "queued" && target.deliveryState !== "failed")) return;
      if (!onlineRef.current || !sessionIdRef.current) {
        setMessages((prev) => markDelivery(prev, clientMessageId, "queued"));
        return;
      }
      void submit({
        client_message_id: clientMessageId,
        content: target.content,
        created_at: target.created_at ?? new Date().toISOString(),
      });
    },
    [hydratedKey, setMessages, storageKey, submit],
  );

  const takeDraft = useCallback((clientMessageId: string) => {
    if (resettingRef.current || hydratedKey !== storageKeyRef.current) return null;
    const draft = messagesRef.current.find((item) => item.client_message_id === clientMessageId && item.deliveryState === "draft");
    if (!draft) return null;
    setMessages((previous) => previous.filter((item) => item !== draft));
    return draft.content;
  }, [hydratedKey, setMessages]);

  const reset = useCallback(async () => {
    if (!hydrated || resettingRef.current || hydratedKey !== storageKey) return;
    if (!onlineRef.current) {
      setResetError("オフラインのため会話をやり直せません。接続が戻ってから操作してください。");
      return;
    }
    const owner = storageKeyRef.current;
    resettingRef.current = true;
    ++threadGenerationRef.current;
    setThreadLoading(false);
    setResetting(true);
    setResetError(null);
    try {
      const result = await aoidotsApi.resetThread();
      if (!mountedRef.current || owner !== storageKeyRef.current) return;
      applySession(result.session_id);
      setMessages(carryUnsentDrafts);
      setThreadError(null);
      void reloadStatus();
    } catch (error) {
      if (!mountedRef.current || owner !== storageKeyRef.current) return;
      setResetError(errorMessage(error, "会話をやり直せませんでした"));
    } finally {
      if (mountedRef.current && owner === storageKeyRef.current) {
        resettingRef.current = false;
        setResetting(false);
      }
    }
  }, [applySession, hydrated, hydratedKey, reloadStatus, setMessages, storageKey]);

  // 端末に残した会話と outbox を読み、続けてサーバーから読み直す。
  useEffect(() => {
    let cancelled = false;
    ++threadGenerationRef.current;
    ++statusGenerationRef.current;
    resettingRef.current = false;
    setResetting(false);
    setResetError(null);
    setThreadError(null);
    setStatusError(null);
    applySession(null);
    setMessages(() => []);
    setStatus(null);
    setHydrated(false);
    const hydrate = async () => {
      const persisted = storageKey ? await loadPersistedState(storageKey) : null;
      if (cancelled) return;
      if (persisted) {
        if (persisted.sessionId) applySession(persisted.sessionId);
        setMessages(() => restoreMessages(persisted));
        if (persisted.status) setStatus(persisted.status);
      }
      setHydratedKey(storageKey);
      setHydrated(true);
      await Promise.all([reloadThread(), reloadStatus()]);
      if (!cancelled) void flushOutbox();
    };
    void hydrate();
    return () => {
      cancelled = true;
    };
    // storageKey が変わったとき（利用者・接続先の切替）だけ読み直す。
  }, [storageKey]);

  // 会話・outbox・状態を端末に保存する。
  useEffect(() => {
    if (!hydrated || !storageKey || hydratedKey !== storageKey) return;
    void savePersistedState(storageKey, buildPersistedState(sessionId, messages, status));
  }, [hydrated, hydratedKey, messages, sessionId, status, storageKey]);

  // オフラインから戻ったら読み直して、送信待ちを送る。
  const previousOnlineRef = useRef(online);
  useEffect(() => {
    const wasOnline = previousOnlineRef.current;
    previousOnlineRef.current = online;
    if (!hydrated || hydratedKey !== storageKey || !online || wasOnline) return;
    void reloadThread().then(flushOutbox);
    void reloadStatus();
  }, [flushOutbox, hydrated, hydratedKey, online, reloadStatus, reloadThread, storageKey]);

  // アプリが前面に戻ったら、裏で届いた報告を拾うために読み直す。
  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state !== "active" || !onlineRef.current) return;
      void reloadThread().then(flushOutbox);
      void reloadStatus();
    });
    return () => subscription.remove();
  }, [flushOutbox, reloadStatus, reloadThread]);

  const handleSocketEvent = useCallback(
    (raw: Record<string, unknown>) => {
      const effect = interpretAoiDotsEvent(raw, sessionIdRef.current);
      if (effect.kind === "state") {
        ++statusGenerationRef.current;
        setStatus(effect.snapshot);
        setStatusLoading(false);
        setStatusError(null);
        return;
      }
      if (effect.kind === "stream") {
        setStreamingById((prev) => appendStream(prev, effect.messageId, effect.delta));
        return;
      }
      if (effect.kind === "message") {
        const incoming = effect.message;
        setStreamingById((prev) => dropStream(prev, incoming.id));
        setMessages((prev) => orderMessages(upsertMessage(prev, incoming)));
      }
      if (effect.kind === "permission-resolved") {
        closedApprovals.current.add(effect.requestId);
        setPermissions((previous) => previous.filter((item) => item.requestId !== effect.requestId));
        setExternalReviews((previous) => previous.filter((item) => item.requestId !== effect.requestId));
      }
      if (effect.kind === "permission" && !closedApprovals.current.has(effect.requestId) && (effect.expiresAt === null || effect.expiresAt > Date.now())) {
        setPermissions((previous) => previous.some((item) => item.requestId === effect.requestId) ? previous : [...previous, effect]);
      }
      if (effect.kind === "external-review" && !closedApprovals.current.has(effect.requestId) && (effect.expiresAt === null || effect.expiresAt > Date.now())) {
        setExternalReviews((previous) => previous.some((item) => item.requestId === effect.requestId) ? previous : [...previous, effect]);
      }
    },
    [setMessages],
  );
  const handleSocketEventRef = useRef(handleSocketEvent);
  handleSocketEventRef.current = handleSocketEvent;
  const reloadThreadRef = useRef(reloadThread);
  reloadThreadRef.current = reloadThread;
  const reloadStatusRef = useRef(reloadStatus);
  reloadStatusRef.current = reloadStatus;

  // 会話の WebSocket。開くたび（再接続を含む）に読み直して取りこぼしを埋める。
  useEffect(() => {
    wsConnectedRef.current = false;
    setWsConnected(false);
    setPermissions([]);
    setExternalReviews([]);
    if (!sessionId || !online || !hydrated || hydratedKey !== storageKey) return undefined;
    const socket = new ChatWebSocket();
    socketRef.current = socket;
    const isCurrent = () => mountedRef.current && socketRef.current === socket && sessionIdRef.current === sessionId && storageKeyRef.current === storageKey;
    socket.setOnMessage((message) => {
      if (isCurrent()) handleSocketEventRef.current(message as Record<string, unknown>);
    });
    socket.setOnConnectionChange((connected) => {
      if (!isCurrent()) return;
      const wasConnected = wsConnectedRef.current;
      wsConnectedRef.current = connected;
      setWsConnected(connected);
      if (!connected) {
        setPermissions([]);
        setExternalReviews([]);
      }
      if (connected && !wasConnected) {
        void reloadThreadRef.current();
        void reloadStatusRef.current();
      }
    });
    void socket.connect(sessionId);
    return () => {
      if (socketRef.current === socket) socketRef.current = null;
      socket.disconnect();
    };
  }, [hydrated, hydratedKey, online, sessionId, storageKey]);

  useEffect(() => {
    const expiresAt = Math.min(...[...permissions, ...externalReviews].map((item) => item.expiresAt ?? Infinity));
    if (!Number.isFinite(expiresAt)) return;
    const timer = setTimeout(() => {
      const now = Date.now();
      setPermissions((previous) => previous.filter((item) => item.expiresAt === null || item.expiresAt > now));
      setExternalReviews((previous) => previous.filter((item) => item.expiresAt === null || item.expiresAt > now));
    }, Math.max(0, expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [externalReviews, permissions]);

  const respondPermission = useCallback((requestId: string, approved: boolean, scope: "once" | "session" = "once") => {
    const targetSession = sessionIdRef.current;
    const permission = permissions.find((item) => item.requestId === requestId && item.sessionId === targetSession);
    if (!targetSession || !wsConnectedRef.current || resettingRef.current || hydratedKey !== storageKeyRef.current || !permission ||
        closedApprovals.current.has(requestId) || (permission.expiresAt !== null && permission.expiresAt <= Date.now())) return;
    if (socketRef.current?.sendPermissionResponse(requestId, approved, targetSession, permission.allowForSession ? scope : "once")) {
      setPermissions((previous) => previous.filter((item) => item.requestId !== requestId));
    }
  }, [hydratedKey, permissions]);

  const respondExternalReview = useCallback((requestId: string, approved: boolean, finalPayload: string) => {
    const review = externalReviews.find((item) => item.requestId === requestId);
    if (!review || review.sessionId !== sessionIdRef.current || !wsConnectedRef.current || resettingRef.current || hydratedKey !== storageKeyRef.current ||
        closedApprovals.current.has(requestId) || (review.expiresAt !== null && review.expiresAt <= Date.now())) return;
    if (socketRef.current?.sendExternalModelPromptResponse({
      sessionId: review.sessionId,
      requestId,
      reviewNonce: review.reviewNonce,
      bindingDigest: review.bindingDigest,
      approved,
      finalPayload,
    })) {
      setExternalReviews((previous) => previous.filter((item) => item.requestId !== requestId));
    }
  }, [externalReviews, hydratedKey]);

  // WebSocket が切れている間に返事を待つときは thread を読み直して拾う。
  const awaitingReplyCount = useMemo(() => pendingAoiDotsRequests(messages), [messages]);
  useEffect(() => {
    if (awaitingReplyCount === 0 || wsConnected || !online || hydratedKey !== storageKey) return undefined;
    let inFlight = false;
    const timer = setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void reloadThreadRef.current().finally(() => { inFlight = false; });
    }, AOIDOTS_POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [awaitingReplyCount, hydratedKey, online, storageKey, wsConnected]);

  const messageIds = useMemo(() => new Set(messages.map((item) => item.id)), [messages]);
  const streaming = useMemo(
    () => Object.values(streamingById).filter((entry) => !messageIds.has(entry.id)),
    [messageIds, streamingById],
  );
  const queuedCount = useMemo(
    () => messages.filter((item) => item.deliveryState === "queued" || item.deliveryState === "failed" || item.deliveryState === "draft").length,
    [messages],
  );
  const jobTitleById = useMemo(() => {
    const map = new Map<string, string>();
    for (const job of status?.jobs ?? []) map.set(job.id, job.title);
    return map;
  }, [status]);

  const awaitingReply = awaitingReplyCount > 0;
  const busy = awaitingReply || streaming.length > 0;
  const visible = hydrated && hydratedKey === storageKey;

  useEffect(() => {
    setAttention(visible && (busy || queuedCount > 0 || permissions.length > 0 || externalReviews.length > 0 || snapshotNeedsAttention(status)));
  }, [busy, externalReviews.length, permissions.length, queuedCount, setAttention, status, visible]);

  return {
    sessionId: visible ? sessionId : null,
    messages: visible ? messages : [],
    streaming: visible ? streaming : [],
    status: visible ? status : null,
    online,
    wsConnected: visible && wsConnected,
    hydrated: visible,
    threadLoading,
    threadError,
    statusLoading,
    statusError,
    resetting,
    resetError,
    awaitingReply: visible && awaitingReply,
    busy: visible && busy,
    queuedCount: visible ? queuedCount : 0,
    jobTitleById,
    permissions: visible && wsConnected && online ? permissions : [],
    respondPermission,
    externalReviews: visible && wsConnected && online ? externalReviews : [],
    respondExternalReview,
    send,
    retry,
    takeDraft,
    reset,
    reloadThread,
    reloadStatus,
  };
}
