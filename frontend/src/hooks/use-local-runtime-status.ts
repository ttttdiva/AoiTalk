import { useCallback, useEffect, useRef, useState } from "react";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";
import {
  localRuntimeReadinessView,
  type LocalRuntimeReadinessView,
  type LocalRuntimeStatusSnapshot,
} from "@/lib/local-runtime-status";

const DEFAULT_POLL_INTERVAL_MS = 5000;
const REQUEST_TIMEOUT_MS = 5000;
/**
 * 状態取得の失敗を画面へ出すまでの連続失敗回数。
 *
 * ローカルモデルのロード中はバックエンドが重くなり、5秒のタイムアウトで abort
 * されたりネットワークが瞬断したりしやすい。1回の取得失敗は「状態が変わった」
 * ことを意味しないので、5秒間隔のポーリングが3回続けて失敗した時（約10秒以上
 * 失敗が継続した時）にだけ失敗として表示する。手動の「再取得」はユーザーが
 * 結果を待っているため、失敗を即座に表示する。
 */
export const LOCAL_RUNTIME_FAILURE_THRESHOLD = 3;

const CHECKING_READINESS: LocalRuntimeReadinessView = {
  state: "unknown",
  label: "状態を確認中",
};

type RequestSource = "poll" | "manual";

/**
 * 選択キー（provider / model / runtime）ごとの取得結果。
 * `scopeKey` と一致しない store は常に空として扱い、旧選択の snapshot・失敗回数・
 * error を引き継がない。
 */
type StatusStore = {
  scopeKey: string | null;
  snapshot: LocalRuntimeStatusSnapshot | null;
  /** 成功するまでの連続失敗回数。 */
  failures: number;
  /** 最後に失敗した理由。`errorVisible` が true の間だけ画面へ出す。 */
  lastError: string | null;
  errorVisible: boolean;
  /** 応答（成功・失敗・別モデルの応答）を一度でも受け取ったか。 */
  settled: boolean;
  /** バックグラウンド取得または手動再取得が進行中か。 */
  inflight: boolean;
};

function emptyStore(scopeKey: string | null): StatusStore {
  return {
    scopeKey,
    snapshot: null,
    failures: 0,
    lastError: null,
    errorVisible: false,
    settled: false,
    inflight: false,
  };
}

export type LocalRuntimeStatusState = {
  snapshot: LocalRuntimeStatusSnapshot | null;
  readiness: LocalRuntimeReadinessView | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
};

function errorMessage(error: unknown): string {
  if (error instanceof DOMException && error.name === "AbortError") {
    return "ローカルモデルの状態取得がタイムアウトしました";
  }
  return describeSettingsSaveError(error, "ローカルモデルの状態を取得できませんでした");
}

async function readResponseError(response: Response): Promise<string> {
  const body = (await response.json().catch(() => null)) as
    | { detail?: unknown; message?: unknown; error?: unknown }
    | null;
  for (const value of [body?.detail, body?.message, body?.error]) {
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return `ローカルモデルの状態取得に失敗しました (${response.status})`;
}

/**
 * Poll the selected managed local model's public readiness projection.
 *
 * This hook intentionally does not call prepare/start. It only observes the
 * backend-owned state so the ordinary Chat selector can explain cold starts
 * without mutating runtime/GPU state.
 *
 * A failed poll is not reported immediately: the last good snapshot stays on
 * screen until {@link LOCAL_RUNTIME_FAILURE_THRESHOLD} polls fail in a row (a
 * manual refresh reports its failure at once). Any successful response resets
 * the failure count.
 */
export function useLocalRuntimeStatus({
  provider,
  model,
  runtime,
  enabled = true,
  pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
}: {
  provider?: string | null;
  model?: string | null;
  runtime?: string | null;
  enabled?: boolean;
  pollIntervalMs?: number;
}): LocalRuntimeStatusState {
  const providerId = provider?.trim().toLowerCase() ?? "";
  const modelId = model?.trim() ?? "";
  const runtimeId = runtime?.trim().toLowerCase() ?? "";
  const active = enabled && providerId === "openai_compatible_local" && Boolean(modelId);
  const requestKey = `${providerId}\u0000${modelId}\u0000${runtimeId}`;
  const scopeKey = active ? requestKey : null;
  const [store, setStore] = useState<StatusStore>(() => emptyStore(scopeKey));
  const requestSeqRef = useRef(0);
  const requestInFlightRef = useRef(false);
  const requestControllerRef = useRef<AbortController | null>(null);

  // A new selection (or leaving/entering the local provider) starts from an
  // empty store. Adjusting during render keeps the very first render of the new
  // selection free of the previous model's snapshot, error and failure count.
  let current = store;
  if (store.scopeKey !== scopeKey) {
    current = emptyStore(scopeKey);
    setStore(current);
  }

  // Responses and failures only ever update the store of the selection that
  // issued the request; a store that moved to another selection is left alone.
  const updateStore = useCallback(
    (key: string, update: (previous: StatusStore) => StatusStore) => {
      setStore((previous) => (previous.scopeKey === key ? update(previous) : previous));
    },
    [],
  );

  // Performs one status request. State is only written from the promise
  // callbacks, never synchronously: the polling effect calls it directly.
  const fetchStatus = useCallback(
    (source: RequestSource): Promise<void> => {
      if (!active || requestInFlightRef.current) return Promise.resolve();
      const sequence = ++requestSeqRef.current;
      const requestKeyAtStart = requestKey;
      requestInFlightRef.current = true;
      const query = new URLSearchParams({ model: modelId });
      const controller = new AbortController();
      requestControllerRef.current = controller;
      const timeout = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      return new Promise<Response>((resolve) =>
        resolve(
          fetch(`/api/python-proxy/llm/local-runtime/status?${query.toString()}`, {
            credentials: "include",
            cache: "no-store",
            signal: controller.signal,
          }),
        ),
      )
        .then(async (response) => {
          if (!response.ok) throw new Error(await readResponseError(response));
          return (await response.json()) as LocalRuntimeStatusSnapshot;
        })
        .then(
          (next) => {
            if (sequence !== requestSeqRef.current) return;
            // A response for a previous selection must never become the current
            // model's readiness claim. The server did answer, so the failure
            // history is cleared, but no snapshot is adopted.
            const snapshot =
              (next.model && next.model.trim() !== modelId) ||
              (runtimeId && next.runtime && next.runtime.trim().toLowerCase() !== runtimeId)
                ? null
                : next;
            updateStore(requestKeyAtStart, (previous) => ({
              ...previous,
              snapshot,
              failures: 0,
              lastError: null,
              errorVisible: false,
              settled: true,
            }));
          },
          (cause: unknown) => {
            if (sequence !== requestSeqRef.current) return;
            const message = errorMessage(cause);
            updateStore(requestKeyAtStart, (previous) => {
              const failures = previous.failures + 1;
              return {
                ...previous,
                failures,
                lastError: message,
                errorVisible:
                  previous.errorVisible ||
                  source === "manual" ||
                  failures >= LOCAL_RUNTIME_FAILURE_THRESHOLD,
                settled: true,
              };
            });
          },
        )
        .finally(() => {
          window.clearTimeout(timeout);
          if (requestControllerRef.current === controller) {
            requestControllerRef.current = null;
          }
          if (sequence === requestSeqRef.current) {
            requestInFlightRef.current = false;
            updateStore(requestKeyAtStart, (previous) =>
              previous.inflight ? { ...previous, inflight: false } : previous,
            );
          }
        });
    },
    [active, modelId, requestKey, runtimeId, updateStore],
  );

  // Event-driven requests (interval tick, tab becoming visible, the manual
  // "再取得" button) additionally mark themselves in flight.
  const requestWithProgress = useCallback(
    (source: RequestSource): Promise<void> => {
      if (!active || requestInFlightRef.current) return Promise.resolve();
      updateStore(requestKey, (previous) => ({ ...previous, inflight: true }));
      return fetchStatus(source);
    },
    [active, fetchStatus, requestKey, updateStore],
  );

  const refresh = useCallback(() => requestWithProgress("manual"), [requestWithProgress]);

  useEffect(() => {
    requestControllerRef.current?.abort();
    requestSeqRef.current += 1;
    requestInFlightRef.current = false;
    if (!active) return;

    void fetchStatus("poll");
    const interval = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void requestWithProgress("poll");
    }, Math.max(1000, pollIntervalMs));
    const onVisibilityChange = () => {
      if (document.hidden) return;
      void requestWithProgress("poll");
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      requestControllerRef.current?.abort();
      requestControllerRef.current = null;
      requestSeqRef.current += 1;
      requestInFlightRef.current = false;
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [active, fetchStatus, pollIntervalMs, requestWithProgress]);

  const currentSnapshot = active ? current.snapshot : null;
  const currentError =
    active && current.errorVisible ? current.lastError : null;
  const loading = active && (current.inflight || !current.settled);
  const readiness: LocalRuntimeReadinessView | null = !active
    ? null
    : currentError
      ? localRuntimeReadinessView(currentSnapshot, currentError)
      : currentSnapshot
        ? localRuntimeReadinessView(currentSnapshot, null)
        : loading || current.failures > 0
          ? CHECKING_READINESS
          : null;
  return {
    snapshot: currentSnapshot,
    readiness,
    loading,
    error: currentError,
    refresh,
  };
}
