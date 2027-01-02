"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { useRouter } from "next/navigation";
import { chatApi, type ConversationSession } from "@/lib/chat-api";
import {
  CHAT_SESSION_NAVIGATION_EVENT,
  navigateChatSessionInPlace,
  readChatSessionIdFromLocation,
} from "@/lib/chat-navigation";
import {
  flattenChatSessionGroups,
  getAdjacentChatSessionId,
  groupChatSessionsByProject,
  sortChatSessions,
} from "@/lib/chat-session-view";
import { jobWorkSessionOf } from "@/lib/job-work-session";
import {
  safeLocalStorageGetItem,
  safeLocalStorageRemoveItem,
} from "@/lib/safe-storage";

const LAST_SESSION_KEY = "aoitalk_last_session_id";

type UseActiveChatSessionArgs = {
  searchParamSessionId: string | null;
  /** A route-created session requested by the shared ChatSessionProvider. */
  requestedSessionId?: string | null;
  onRequestedSessionConsumed?: () => void;
  suppressLastSessionRestore?: boolean;
  /** A durable blank-chat draft makes the blank route the user's active work. */
  hasUnsavedNewChatDraft?: boolean;
  router: ReturnType<typeof useRouter>;
  allProjects: Array<{ id: string; name: string }>;
  sessions: ConversationSession[];
};

/**
 * アクティブセッションID の state / ref 同期、URL・キーボードナビゲーション、
 * 最終セッション復元を担うフック。
 * `page.tsx` の該当ロジックを挙動不変で移設したもの。
 */
export function useActiveChatSession({
  searchParamSessionId,
  requestedSessionId = null,
  onRequestedSessionConsumed,
  suppressLastSessionRestore = false,
  hasUnsavedNewChatDraft = false,
  router,
  allProjects,
  sessions,
}: UseActiveChatSessionArgs) {
  const [activeSessionId, setActiveSessionId] = useState(searchParamSessionId);
  const activeSessionIdRef = useRef(activeSessionId);
  // Restore the last session only for the initial blank Chat entry. A route
  // that becomes blank later is an explicit new-chat/back destination and
  // must stay blank instead of being redirected to the session just visited.
  const canRestoreLastSessionRef = useRef(
    !searchParamSessionId &&
      !suppressLastSessionRestore &&
      !requestedSessionId &&
      !hasUnsavedNewChatDraft,
  );

  useEffect(() => {
    const handleSessionShortcut = (event: KeyboardEvent) => {
      if (
        !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        (event.key !== "ArrowUp" && event.key !== "ArrowDown") ||
        event.isComposing || event.keyCode === 229
      ) return;

      const target = event.target as HTMLElement | null;
      const blocked = target?.closest(
        '[role="dialog"], [role="menu"], [role="listbox"], [role="combobox"], [data-radix-popper-content-wrapper]'
      );
      if (blocked) return;

      const savedView = safeLocalStorageGetItem("aoitalk-chat-history-view");
      const view = savedView === "project" ? "project" : "timeline";
      const projectNameById = new Map(allProjects.map((project) => [project.id, project.name]));
      const historySessions = sessions.filter((session) => !jobWorkSessionOf(session));
      const ordered = view === "project"
        ? flattenChatSessionGroups(groupChatSessionsByProject(historySessions, projectNameById))
        : sortChatSessions(historySessions);
      const nextId = getAdjacentChatSessionId(
        ordered,
        activeSessionIdRef.current,
        event.key === "ArrowDown" ? "down" : "up",
      );
      if (!nextId || nextId === activeSessionIdRef.current) return;
      event.preventDefault();
      navigateChatSessionInPlace(`/chat?s=${encodeURIComponent(nextId)}`);
    };
    window.addEventListener("keydown", handleSessionShortcut);
    return () => window.removeEventListener("keydown", handleSessionShortcut);
  }, [allProjects, sessions]);

  // The route's `s` parameter drives the active session whenever it changes.
  // This follows a prop, so it is adjusted during render (comparing with the
  // previous value) instead of an effect.
  const [syncedSearchParamSessionId, setSyncedSearchParamSessionId] = useState(
    searchParamSessionId,
  );
  if (syncedSearchParamSessionId !== searchParamSessionId) {
    setSyncedSearchParamSessionId(searchParamSessionId);
    setActiveSessionId(searchParamSessionId);
  }

  // A route-created session requested by the provider becomes active at once;
  // the provider is told it was consumed after the commit.
  if (requestedSessionId && activeSessionId !== requestedSessionId) {
    setActiveSessionId(requestedSessionId);
  }
  useEffect(() => {
    if (!requestedSessionId) return;
    activeSessionIdRef.current = requestedSessionId;
    onRequestedSessionConsumed?.();
  }, [onRequestedSessionConsumed, requestedSessionId]);

  useEffect(() => {
    const syncActiveSessionId = () => {
      setActiveSessionId(readChatSessionIdFromLocation());
    };

    window.addEventListener(CHAT_SESSION_NAVIGATION_EVENT, syncActiveSessionId);
    window.addEventListener("popstate", syncActiveSessionId);
    return () => {
      window.removeEventListener(
        CHAT_SESSION_NAVIGATION_EVENT,
        syncActiveSessionId,
      );
      window.removeEventListener("popstate", syncActiveSessionId);
    };
  }, []);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  const activateSession = useCallback((sessionId: string) => {
    activeSessionIdRef.current = sessionId;
    setActiveSessionId(sessionId);
  }, []);

  // 最後の通常チャットセッションIDを復元
  useEffect(() => {
    if (activeSessionId || !canRestoreLastSessionRef.current) return;
    if (
      suppressLastSessionRestore ||
      requestedSessionId ||
      hasUnsavedNewChatDraft
    ) {
      canRestoreLastSessionRef.current = false;
      return;
    }
    canRestoreLastSessionRef.current = false;

    const lastId = safeLocalStorageGetItem(LAST_SESSION_KEY);
    if (!lastId) return;

    let cancelled = false;

    (async () => {
      try {
        // ここでは存在確認と再開だけでよく、履歴本文は chat persistence が取得する。
        await chatApi.resumeSession(lastId, false);
        if (cancelled) return;

        router.replace(`/chat?s=${lastId}`);
      } catch {
        if (!cancelled) {
          safeLocalStorageRemoveItem(LAST_SESSION_KEY);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    activeSessionId,
    hasUnsavedNewChatDraft,
    requestedSessionId,
    router,
    suppressLastSessionRestore,
  ]);

  return {
    activeSessionId,
    activeSessionIdRef,
    setActiveSessionId,
    activateSession,
  };
}
