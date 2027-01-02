"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { CircleAlert, Loader2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

/**
 * Whether the Python backend behind `/api/python-proxy` answers at all.
 *
 * - `checking`: the first probe has not answered yet.
 * - `connected`: the backend answered (any status it produced itself).
 * - `connecting`: it has not answered since the page opened (still starting).
 * - `reconnecting`: it answered before and stopped answering.
 *
 * Only "nobody answered" counts as unreachable: a network error, or a 502 /
 * 503 / 504 that the proxy produced because nothing was listening.  A status
 * the backend itself returns (401, 404, 500, a degraded 503 with its boot id)
 * means it is up, and the section that asked shows its own result.
 */
export type SettingsBackendConnectionState =
  | "checking"
  | "connected"
  | "connecting"
  | "reconnecting";

const HEALTH_PATH = "/api/python-proxy/health";
/** Retry quickly while the backend is starting, then settle at a calm pace. */
const RETRY_DELAYS_MS = [1_000, 2_000, 3_000, 5_000] as const;
/** While connected, look again now and then so a later outage is noticed. */
const CONNECTED_INTERVAL_MS = 20_000;
const PROBE_TIMEOUT_MS = 4_000;

export async function probeSettingsBackend(
  fetchImpl: typeof fetch = fetch,
): Promise<boolean> {
  const controller =
    typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer =
    controller && typeof window !== "undefined"
      ? window.setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)
      : null;
  try {
    const response = await fetchImpl(HEALTH_PATH, {
      credentials: "include",
      cache: "no-store",
      signal: controller?.signal,
    });
    if (response.ok) {
      await response.text?.().catch(() => "");
      return true;
    }
    if (response.status !== 502 && response.status !== 503 && response.status !== 504) {
      return true;
    }
    // A 503 that carries the backend's boot id came from the backend itself
    // (for example a degraded Enterprise start) rather than from the proxy.
    const body = (await response.json?.().catch(() => null)) as
      | { boot_id?: unknown }
      | null;
    return typeof body?.boot_id === "string";
  } catch {
    return false;
  } finally {
    if (timer !== null) window.clearTimeout(timer);
  }
}

export function useSettingsBackendConnection(): SettingsBackendConnectionState {
  const [state, setState] = useState<SettingsBackendConnectionState>("checking");
  const everConnectedRef = useRef(false);

  useEffect(() => {
    let disposed = false;
    let timer: number | null = null;
    let failures = 0;
    let inFlight = false;

    const schedule = (delay: number) => {
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => void check(), delay);
    };

    const check = async () => {
      if (disposed || inFlight) return;
      inFlight = true;
      const reachable = await probeSettingsBackend();
      inFlight = false;
      if (disposed) return;
      if (reachable) {
        failures = 0;
        everConnectedRef.current = true;
        setState("connected");
        schedule(CONNECTED_INTERVAL_MS);
        return;
      }
      setState(everConnectedRef.current ? "reconnecting" : "connecting");
      const delay = RETRY_DELAYS_MS[Math.min(failures, RETRY_DELAYS_MS.length - 1)];
      failures += 1;
      schedule(delay);
    };

    const checkNow = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      void check();
    };

    void check();
    window.addEventListener("online", checkNow);
    document.addEventListener("visibilitychange", checkNow);
    return () => {
      disposed = true;
      if (timer !== null) window.clearTimeout(timer);
      window.removeEventListener("online", checkNow);
      document.removeEventListener("visibilitychange", checkNow);
    };
  }, []);

  return state;
}

/** Shown in place of the settings while the backend has not answered yet. */
export function SettingsConnectingPanel() {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-[50vh] flex-col items-center justify-center px-4 py-16 text-center"
      data-settings-connection="connecting"
    >
      <Loader2 className="mb-4 size-6 animate-spin text-primary" aria-hidden="true" />
      <p className="text-base font-semibold">サーバーに接続しています</p>
      <p className="mt-1.5 max-w-md text-sm text-muted-foreground">
        AoiTalk の本体が起動中か、一時的に応答していません。つながると自動で表示します。
      </p>
    </div>
  );
}

/** A quiet placeholder for the first probe, shown only if it takes a moment. */
export function SettingsCheckingPlaceholder() {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(true), 400);
    return () => window.clearTimeout(timer);
  }, []);
  if (!visible) return <div aria-hidden="true" className="min-h-40" />;
  return (
    <div
      aria-busy="true"
      aria-label="設定を読み込んでいます"
      className="rounded-md border border-border bg-card"
      data-settings-connection="checking"
    >
      {Array.from({ length: 5 }).map((_, index) => (
        <div key={index} className="flex h-12 items-center border-t border-border px-3.5 first:border-t-0">
          <Skeleton className="h-3.5 w-1/3 rounded" />
        </div>
      ))}
    </div>
  );
}

/** Keeps the current values on screen while a lost connection comes back. */
export function SettingsReconnectingNotice() {
  return (
    <div
      role="status"
      aria-live="polite"
      className="settings-page-notice flex items-center gap-2 rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground"
      data-settings-connection="reconnecting"
    >
      <Loader2 className="size-3.5 shrink-0 animate-spin" aria-hidden="true" />
      <span>サーバーとの接続が切れました。再接続しています…</span>
    </div>
  );
}

/**
 * The local, low-key result line for one settings item: a failed read with a
 * way to read again, or the outcome of a save next to the control that made it.
 */
export function SettingsInlineNotice({
  tone = "neutral",
  children,
  action,
  className,
}: {
  tone?: "neutral" | "error" | "success";
  children: ReactNode;
  action?: { label: string; onClick: () => void };
  className?: string;
}) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={cn(
        "flex flex-wrap items-center gap-x-2 gap-y-1 text-xs",
        tone === "error"
          ? "text-destructive"
          : tone === "success"
            ? "text-success"
            : "text-muted-foreground",
        className,
      )}
      data-settings-inline-notice={tone}
    >
      {tone !== "success" && (
        <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
      )}
      <span>{children}</span>
      {action && (
        <button
          type="button"
          onClick={action.onClick}
          className="font-medium text-primary underline-offset-2 hover:underline"
        >
          {action.label}
        </button>
      )}
    </div>
  );
}

/**
 * Turn a failed save into one short sentence.  Messages the server wrote for
 * people (for example a wrong current password) are kept; transport details
 * such as "API Error: 502" are not shown.
 */
export function describeSettingsSaveError(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message.trim() : "";
  if (
    !message ||
    /^API Error\b/i.test(message) ||
    /^(Bad Gateway|Service Unavailable|Gateway Timeout|Internal Server Error|Failed to fetch|NetworkError|Load failed)/i.test(message) ||
    /\b(50[0-9])\b/.test(message) ||
    // A reason a person can read is Japanese; English-only text is an upstream / exception message.
    !/[぀-ヿ㐀-鿿]/.test(message) ||
    /(bad gateway|upstream|failed to fetch|timed? ?out|ECONN|ENOTFOUND|HTTP \d{3})/i.test(message)
  ) {
    return fallback;
  }
  return message;
}

/**
 * Turn a failed read into one quiet sentence: 「<what>を読み込めませんでした。」.
 * A Japanese reason the server wrote for people is appended in parentheses;
 * English exception text, upstream errors and status codes are never shown.
 */
export function describeSettingsReadError(error: unknown, what: string): string {
  const reason = describeSettingsSaveError(error, "");
  return reason ? `${what}を読み込めませんでした（${reason}）。` : `${what}を読み込めませんでした。`;
}
