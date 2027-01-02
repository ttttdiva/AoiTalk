"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { withBasePath } from "@/lib/base-path";

export type RelatedTaskSummary = {
  id: string;
  title: string;
  status: string;
  priority: string;
  project_id: string;
  project_name?: string | null;
  updated_at?: string | null;
};

type RelatedTaskRequest = {
  sessionId: string;
  controller: AbortController;
  promise: Promise<void>;
};

type RelatedTasksData = {
  sessionId: string;
  tasks: RelatedTaskSummary[];
};

class RelatedTasksRequestError extends Error {
  constructor(readonly status: number) {
    super(`related tasks: ${status}`);
  }
}

export function relatedTasksErrorMessage(error: unknown): string {
  if (error instanceof RelatedTasksRequestError) {
    if (error.status === 401) {
      return "関連タスクを取得できませんでした。ログイン状態を確認してください。";
    }
    if (error.status === 403) {
      return "関連タスクを表示する権限がありません。";
    }
    if (error.status === 404) {
      return "関連タスクの取得先が見つかりませんでした。";
    }
    return `関連タスクを取得できませんでした（${error.status}）。`;
  }
  return "関連タスクを取得できませんでした。ネットワーク接続を確認して再試行してください。";
}

/**
 * Related tasks for one conversation (split out of RelatedInformationPanel).
 *
 * - `active` (the rail itself is live): fetch once per session change (for
 *   the tab badge), listen to aoitalk-task-updated / aoitalk-task-created
 *   and refetch once per event. `active === false`: never fetch.
 * - `polling` (the tasks tab is shown): also refetch every 5 seconds.
 * A response is only stored for the session it was requested for, so a
 * late response for a previous conversation is discarded.
 */
export function useRelatedTasks(
  sessionId: string | null,
  {
    active = true,
    polling = false,
    onTasksChange,
  }: {
    active?: boolean;
    polling?: boolean;
    onTasksChange?: (tasks: RelatedTaskSummary[]) => void;
  } = {},
) {
  const [tasksData, setTasksData] = useState<RelatedTasksData | null>(null);
  const [tasksLoading, setTasksLoading] = useState(Boolean(sessionId));
  const [tasksError, setTasksError] = useState<string | null>(null);
  const [scope, setScope] = useState({ sessionId, active });
  if (scope.sessionId !== sessionId || scope.active !== active) {
    if (scope.sessionId !== sessionId) {
      setTasksData(null);
      setTasksError(null);
    }
    setScope({ sessionId, active });
    setTasksLoading(Boolean(sessionId) && active);
  }
  const tasksRequestRef = useRef<RelatedTaskRequest | null>(null);
  const announcedSessionIdRef = useRef<string | null>(sessionId);
  const activeSessionIdRef = useRef(sessionId);
  useLayoutEffect(() => {
    activeSessionIdRef.current = sessionId;
  }, [sessionId]);
  const onTasksChangeRef = useRef(onTasksChange);
  useLayoutEffect(() => {
    onTasksChangeRef.current = onTasksChange;
  }, [onTasksChange]);

  const startTasksRequest = useCallback((requestSessionId: string): Promise<void> => {
    tasksRequestRef.current?.controller.abort();
    const controller = new AbortController();
    const requestState: RelatedTaskRequest = {
      sessionId: requestSessionId,
      controller,
      promise: Promise.resolve(),
    };
    const request = (async () => {
      const isCurrentRequest = () =>
        activeSessionIdRef.current === requestState.sessionId &&
        tasksRequestRef.current === requestState;
      try {
        const response = await fetch(
          withBasePath(`/api/conversations/${encodeURIComponent(requestSessionId)}/related-tasks`),
          {
            credentials: "include",
            cache: "no-store",
            signal: controller.signal,
          },
        );
        if (!response.ok) throw new RelatedTasksRequestError(response.status);
        const data = (await response.json()) as { tasks?: RelatedTaskSummary[] };
        if (!isCurrentRequest()) return;
        const next = Array.isArray(data.tasks) ? data.tasks : [];
        setTasksError(null);
        setTasksData({ sessionId: requestSessionId, tasks: next });
        onTasksChangeRef.current?.(next);
      } catch (error) {
        if (!isCurrentRequest()) return;
        console.warn("関連タスク取得に失敗しました", error);
        setTasksError(relatedTasksErrorMessage(error));
      } finally {
        if (tasksRequestRef.current === requestState) {
          setTasksLoading(false);
          tasksRequestRef.current = null;
        }
      }
    })();
    requestState.promise = request;
    tasksRequestRef.current = requestState;
    return request;
  }, []);

  const refreshTasks = useCallback(async () => {
    if (tasksRequestRef.current?.sessionId === sessionId) {
      return tasksRequestRef.current.promise;
    }
    if (!sessionId) {
      tasksRequestRef.current?.controller.abort();
      tasksRequestRef.current = null;
      announcedSessionIdRef.current = null;
      onTasksChangeRef.current?.([]);
      setTasksLoading(false);
      return;
    }
    setTasksLoading(true);
    return startTasksRequest(sessionId);
  }, [sessionId, startTasksRequest]);

  useEffect(() => {
    if (!active) return;
    if (!sessionId) {
      tasksRequestRef.current?.controller.abort();
      tasksRequestRef.current = null;
      announcedSessionIdRef.current = null;
      onTasksChangeRef.current?.([]);
    } else {
      if (announcedSessionIdRef.current !== sessionId) {
        announcedSessionIdRef.current = sessionId;
        onTasksChangeRef.current?.([]);
      }
      void startTasksRequest(sessionId);
    }
    const interval = polling ? window.setInterval(() => void refreshTasks(), 5000) : null;
    const handleTaskEvent = () => void refreshTasks();
    window.addEventListener("aoitalk-task-updated", handleTaskEvent);
    window.addEventListener("aoitalk-task-created", handleTaskEvent);
    return () => {
      if (interval !== null) window.clearInterval(interval);
      window.removeEventListener("aoitalk-task-updated", handleTaskEvent);
      window.removeEventListener("aoitalk-task-created", handleTaskEvent);
      const activeRequest = tasksRequestRef.current;
      tasksRequestRef.current = null;
      activeRequest?.controller.abort();
    };
  }, [active, polling, refreshTasks, sessionId, startTasksRequest]);

  const tasks = tasksData && tasksData.sessionId === sessionId ? tasksData.tasks : [];
  const loaded = Boolean(sessionId) && tasksData?.sessionId === sessionId;
  return {
    tasks,
    loading: Boolean(sessionId) && tasksLoading,
    initialLoading: Boolean(sessionId) && tasksLoading && !loaded,
    loaded,
    error: tasksError,
    refresh: refreshTasks,
  };
}
