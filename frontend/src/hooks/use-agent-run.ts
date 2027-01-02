"use client";

import { useCallback, useEffect, useSyncExternalStore } from "react";
import { chatApi, type AgentRun, type AgentRunTimelineItem } from "@/lib/chat-api";
import { isTerminalAgentRunStatus } from "@/lib/agent-run-timeline-state";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

const AGENT_RUN_POLL_INTERVAL_MS = 5000;

export type AgentRunResourceState = {
  run: AgentRun | null;
  error: string | null;
  loading: boolean;
};

type AgentRunSubscriber = {
  listener: () => void;
  poll: boolean;
  pollUntil: number | null;
};

type AgentRunEntry = {
  snapshot: AgentRunResourceState;
  subscribers: Set<AgentRunSubscriber>;
  request: Promise<void> | null;
  cancelRequest: (() => void) | null;
  intervalId: number | null;
  liveRevision: number;
};

const EMPTY_AGENT_RUN_STATE: AgentRunResourceState = {
  run: null,
  error: null,
  loading: false,
};

const entries = new Map<string, AgentRunEntry>();
const transitionReads = new Map<string, { lastAt: number; timer: ReturnType<typeof setTimeout> | null; cleanup: ReturnType<typeof setTimeout> | null }>();

/** Run details are fetched at most once per three seconds for lifecycle events. */
export function refreshAgentRunOnTransition(runId: string) {
  const now = Date.now();
  const entry = transitionReads.get(runId) ?? { lastAt: -Infinity, timer: null, cleanup: null };
  transitionReads.set(runId, entry);
  if (entry.cleanup !== null) clearTimeout(entry.cleanup);
  entry.cleanup = null;
  const remaining = Math.max(0, 3_000 - (now - entry.lastAt));
  if (entry.timer !== null) return;
  const refresh = () => {
    entry.timer = null;
    entry.lastAt = Date.now();
    void refreshAgentRun(runId);
    // Expire unused throttle state without keeping a timer alive indefinitely.
    if (entry.cleanup !== null) clearTimeout(entry.cleanup);
    entry.cleanup = setTimeout(() => {
      if (transitionReads.get(runId) === entry) transitionReads.delete(runId);
    }, 3_000);
  };
  if (!remaining) refresh();
  else entry.timer = setTimeout(refresh, remaining);
}

function getEntry(runId: string): AgentRunEntry {
  const existing = entries.get(runId);
  if (existing) return existing;

  const entry: AgentRunEntry = {
    snapshot: EMPTY_AGENT_RUN_STATE,
    subscribers: new Set(),
    request: null,
    cancelRequest: null,
    intervalId: null,
    liveRevision: 0,
  };
  entries.set(runId, entry);
  return entry;
}

function notify(entry: AgentRunEntry) {
  entry.subscribers.forEach(({ listener }) => listener());
}

function setSnapshot(
  entry: AgentRunEntry,
  next: AgentRunResourceState,
) {
  entry.snapshot = next;
  notify(entry);
}

/** Apply progress carried by the socket without fetching the run for each event. */
export function applyAgentRunEvent(runId: string, event: Record<string, unknown>) {
  const entry = entries.get(runId);
  if (!entry) return;
  const type = event.type;
  const run = entry.snapshot.run ?? { id: runId, run_type: "chat", status: "running" };
  let status = run.status;
  const nested = event.data && typeof event.data === "object" ? event.data as Record<string, unknown> : {};
  const value = (key: string) => event[key] ?? nested[key];
  if (type === "ai_state") {
    const state = value("state");
    if (typeof state === "string" && ["queued", "running", "failed", "cancelled", "completed"].includes(state)) status = state;
  } else if (type === "stream_start") status = "running";
  else if (type === "stream_end" || type === "response") status = value("status") === "failed" ? "failed" : "completed";
  else if (type === "stream_cancelled" && value("status") !== "cancellation_pending" && value("status") !== "cancellation_failed") status = "cancelled";
  else if (type === "status_update" && ["failed", "completed", "cancelled", "awaiting_approval"].includes(String(value("status")))) status = String(value("status"));
  else if (["ask_user_question_request", "plan_approval_request", "tool_permission_request"].includes(String(type))) status = "awaiting_approval";

  let timeline = run.timeline ?? [];
  if (type === "tool_start" || type === "tool_end") {
    const name = typeof value("tool") === "string" ? String(value("tool")) : "tool";
    const toolCallId = typeof value("tool_call_id") === "string" ? String(value("tool_call_id")) : null;
    const index = timeline.findLastIndex((item) => item.id.startsWith("live:") && item.source === "tool_call" &&
      (toolCallId ? item.tool_call_id === toolCallId : item.tool_name === name && item.status === "running"));
    const id = index >= 0 ? timeline[index].id : `live:${String(value("session_seq") ?? `${Date.now()}-${timeline.length}`)}`;
    const item: AgentRunTimelineItem = { ...(index >= 0 ? timeline[index] : {}), id, run_id: runId, source: "tool_call", action: name, tool_name: name, tool_call_id: toolCallId, status: type === "tool_end" ? "completed" : "running", message: typeof value("message") === "string" ? String(value("message")) : null };
    timeline = index < 0 ? [...timeline, item] : timeline.map((previous, i) => i === index ? item : previous);
  } else if (type === "status_update") {
    const item: AgentRunTimelineItem = { id: `live:status:${String(value("session_seq") ?? Date.now())}`, run_id: runId, source: "event", event_type: "stream.status_update", action: "status_update", status: typeof value("status") === "string" ? String(value("status")) : null, message: typeof value("message") === "string" ? String(value("message")) : null };
    timeline = [...timeline.filter((previous) => !previous.id.startsWith("live:status:")), item];
  }
  entry.liveRevision++;
  setSnapshot(entry, { ...entry.snapshot, run: { ...run, status, timeline } });
}

function hasActivePoller(entry: AgentRunEntry): boolean {
  const now = Date.now();
  for (const subscriber of entry.subscribers) {
    if (!subscriber.poll) continue;
    if (subscriber.pollUntil !== null && now >= subscriber.pollUntil) {
      subscriber.poll = false;
      continue;
    }
    return true;
  }
  return false;
}

function stopPolling(entry: AgentRunEntry) {
  if (entry.intervalId === null) return;
  window.clearInterval(entry.intervalId);
  entry.intervalId = null;
}

function updatePolling(runId: string, entry: AgentRunEntry) {
  const shouldPoll =
    hasActivePoller(entry) &&
    !isTerminalAgentRunStatus(entry.snapshot.run?.status);

  if (!shouldPoll) {
    stopPolling(entry);
    return;
  }
  if (entry.intervalId !== null) return;

  entry.intervalId = window.setInterval(() => {
    if (
      !hasActivePoller(entry) ||
      isTerminalAgentRunStatus(entry.snapshot.run?.status)
    ) {
      stopPolling(entry);
      return;
    }
    void refreshAgentRun(runId);
  }, AGENT_RUN_POLL_INTERVAL_MS);
}

// One FIFO shared by all run IDs. A slot is held until the GET settles,
// including after abort, so a slow cancellation cannot exceed the limit.
const MAX_CONCURRENT_READS = 4;
let activeReads = 0;
const readQueue: Array<() => void> = [];

function drainReads() {
  while (activeReads < MAX_CONCURRENT_READS && readQueue.length > 0) {
    readQueue.shift()?.();
  }
}

export function refreshAgentRun(runId: string | null | undefined) {
  if (!runId) return Promise.resolve();
  const entry = getEntry(runId);
  if (entry.request) return entry.request;

  let finish!: () => void;
  const request = new Promise<void>((resolve) => { finish = resolve; });
  entry.request = request;
  let cancelled = false;
  let started = false;
  const controller = new AbortController();
  const complete = () => {
    if (entry.request === request) {
      entry.request = null;
      entry.cancelRequest = null;
      updatePolling(runId, entry);
      if (entry.subscribers.size === 0 && entries.get(runId) === entry) {
        stopPolling(entry);
        entries.delete(runId);
      }
    }
    finish();
  };
  const start = () => {
    if (cancelled) return;
    started = true;
    const throttle = transitionReads.get(runId) ?? { lastAt: -Infinity, timer: null, cleanup: null };
    throttle.lastAt = Date.now();
    if (throttle.cleanup !== null) clearTimeout(throttle.cleanup);
    throttle.cleanup = setTimeout(() => {
      throttle.cleanup = null;
      if (throttle.timer === null && transitionReads.get(runId) === throttle) transitionReads.delete(runId);
    }, 3_000);
    transitionReads.set(runId, throttle);
    const liveRevision = entry.liveRevision;
    activeReads++;
    void (async () => {
      try {
        const response = await chatApi.getAgentRun(runId, { signal: controller.signal });
        if (!cancelled) {
          const live = entry.liveRevision !== liveRevision ? entry.snapshot.run : null;
          const persisted = response.agent_run;
          const liveItems = (live?.timeline ?? []).filter((item) => item.id.startsWith("live:") &&
            !persisted.timeline?.some((saved) => item.tool_call_id && saved.tool_call_id === item.tool_call_id));
          setSnapshot(entry, { run: live ? { ...persisted, status: live.status, timeline: [...(persisted.timeline ?? []), ...liveItems] } : persisted, error: null, loading: false });
        }
      } catch (error) {
        if (!cancelled) setSnapshot(entry, {
          ...entry.snapshot,
          error: describeSettingsSaveError(error, "実行ログを取得できませんでした"),
          loading: false,
        });
      } finally {
        activeReads--;
        complete();
        drainReads();
      }
    })();
  };
  entry.cancelRequest = () => {
    cancelled = true;
    if (started) {
      controller.abort();
    } else {
      const index = readQueue.indexOf(start);
      if (index !== -1) readQueue.splice(index, 1);
      complete();
    }
  };
  setSnapshot(entry, { ...entry.snapshot, loading: true });
  readQueue.push(start);
  drainReads();
  return request;
}

function subscribeAgentRun(
  runId: string,
  listener: () => void,
  options: { poll: boolean; pollTimeoutMs: number | null },
) {
  const entry = getEntry(runId);
  const subscriber: AgentRunSubscriber = {
    listener,
    poll: options.poll,
    pollUntil:
      options.poll && options.pollTimeoutMs !== null
        ? Date.now() + options.pollTimeoutMs
        : null,
  };
  entry.subscribers.add(subscriber);
  updatePolling(runId, entry);

  return () => {
    entry.subscribers.delete(subscriber);
    updatePolling(runId, entry);
    if (entry.subscribers.size === 0) {
      entry.cancelRequest?.();
      stopPolling(entry);
      if (entries.get(runId) === entry) entries.delete(runId);
    }
  };
}

function getSnapshot(runId: string | null | undefined) {
  return runId ? getEntry(runId).snapshot : EMPTY_AGENT_RUN_STATE;
}

export function useAgentRun(
  runId: string | null | undefined,
  options: {
    poll?: boolean;
    pollTimeoutMs?: number | null;
  } = {},
) {
  const poll = Boolean(options.poll);
  const pollTimeoutMs = options.pollTimeoutMs ?? null;
  const subscribe = useCallback(
    (listener: () => void) =>
      runId
        ? subscribeAgentRun(runId, listener, { poll, pollTimeoutMs })
        : () => undefined,
    [poll, pollTimeoutMs, runId],
  );
  const readSnapshot = useCallback(() => getSnapshot(runId), [runId]);
  const snapshot = useSyncExternalStore(
    subscribe,
    readSnapshot,
    () => EMPTY_AGENT_RUN_STATE,
  );
  const refresh = useCallback(
    () => refreshAgentRun(runId),
    [runId],
  );

  useEffect(() => {
    if (!runId) return;
    void refresh();
  }, [refresh, runId]);

  return { ...snapshot, refresh };
}
