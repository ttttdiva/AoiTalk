import { hasRouteBilling } from "@/lib/model-role-billing";

/**
 * A conversation's model route. `billing: "paid"` marks an OpenAI / OpenRouter route as 従量課金;
 * without it the route is the free one (the key is never written for the free route).
 */
export type SessionMainRoute = {
  provider?: string;
  model?: string;
  effort?: string;
  billing?: "paid";
};

export type SessionLlmSettings = {
  main_route?: SessionMainRoute;
  /** Backend may include a historical projection for read-only display. */
  legacy?: Record<string, unknown> | null;
  /** Preserve unknown historical response keys while new requests stay route-only. */
  [key: string]: unknown;
};

/** One route of the agent's chat route (an llm route, or the free team's shared pool). */
export type AutoRouteCandidate = {
  kind?: "llm" | "pool";
  provider?: string;
  model?: string;
  effort?: string | null;
  billing?: "paid" | "free" | null;
  pool_id?: string;
};

/**
 * おまかせ: the route of the conversation's agent (for a new chat, the default 窓口 agent) that answers while the
 * conversation has no model of its own. The first `primary_count` candidates are 通常; the rest are 予備.
 */
export type AutoRoute = {
  source: string;
  candidates: AutoRouteCandidate[];
  primary_count: number;
};

export type SessionLlmSettingsResponse = {
  settings: SessionLlmSettings;
  effective_main?: {
    provider?: string | null;
    model?: string | null;
    effort?: string | null;
    billing?: "paid" | null;
  };
  /** Present only while the conversation has no model of its own and its agent has a route (おまかせ). */
  auto_route?: AutoRoute | null;
  warnings?: string[];
};

export type NewChatLlmDefaultsResponse = {
  /** The default 窓口 agent's route; null when there is no agent or it cannot be read. */
  auto_route: AutoRoute | null;
  /** The first candidate of `auto_route`, else the global main model. */
  effective_main: SessionMainRoute;
};

export type NewChatLlmDefaultsErrorCode =
  | "http"
  | "network"
  | "timeout"
  | "invalid"
  | "aborted";

/** Canonical new-chat defaults could not be read within the bounded request. */
export class NewChatLlmDefaultsError extends Error {
  readonly code: NewChatLlmDefaultsErrorCode;
  readonly status?: number;

  constructor(
    code: NewChatLlmDefaultsErrorCode,
    message: string,
    options?: { status?: number; cause?: unknown },
  ) {
    super(message, options?.cause === undefined ? undefined : { cause: options.cause });
    this.name = "NewChatLlmDefaultsError";
    this.code = code;
    this.status = options?.status;
  }
}
export type FetchNewChatLlmDefaultsOptions = {
  timeoutMs?: number;
  signal?: AbortSignal;
};

const NEW_CHAT_LLM_DEFAULTS_TIMEOUT_MS = 8_000;

function normalizeDefaultsTimeoutMs(timeoutMs?: number): number {
  return typeof timeoutMs === "number" && Number.isFinite(timeoutMs)
    ? Math.max(1, timeoutMs)
    : NEW_CHAT_LLM_DEFAULTS_TIMEOUT_MS;
}

/** The empty envelope stands for a failed read; callers can tell it apart with `isEmptyNewChatLlmDefaults`. */
const EMPTY_NEW_CHAT_LLM_DEFAULTS: NewChatLlmDefaultsResponse = {
  auto_route: null,
  effective_main: {},
};

export function isEmptyNewChatLlmDefaults(value: NewChatLlmDefaultsResponse): boolean {
  return value === EMPTY_NEW_CHAT_LLM_DEFAULTS;
}

function normalizeDefaultsRoute(value: unknown): SessionMainRoute {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new NewChatLlmDefaultsError(
      "invalid",
      "new-chat-defaults の route が不正です。",
    );
  }

  const record = value as Record<string, unknown>;
  for (const key of ["provider", "model", "effort"] as const) {
    const field = record[key];
    if (field !== undefined && field !== null && typeof field !== "string") {
      throw new NewChatLlmDefaultsError(
        "invalid",
        `new-chat-defaults の ${key} が不正です。`,
      );
    }
  }

  const route: SessionMainRoute = {};
  for (const key of ["provider", "model", "effort"] as const) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) {
      route[key] = value.trim();
    }
  }
  // Only "paid" is a mark; the free route has no billing key.
  if (record.billing === "paid" && hasRouteBilling(route.provider)) {
    route.billing = "paid";
  }
  return route;
}

/** The agent's route as the server sends it; anything unreadable is dropped (null), never guessed. */
export function parseAutoRoute(value: unknown): AutoRoute | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (!Array.isArray(record.candidates)) return null;
  const candidates: AutoRouteCandidate[] = [];
  for (const raw of record.candidates) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) continue;
    const item = raw as Record<string, unknown>;
    const text = (key: string) => (typeof item[key] === "string" && (item[key] as string).trim() ? (item[key] as string).trim() : undefined);
    if (item.kind === "pool") {
      const poolId = text("pool_id");
      if (poolId) candidates.push({ kind: "pool", pool_id: poolId });
      continue;
    }
    const provider = text("provider");
    const model = text("model");
    if (!provider || !model) continue;
    const effort = text("effort");
    candidates.push({
      ...(item.kind === "llm" ? { kind: "llm" as const } : {}),
      provider,
      model,
      ...(effort ? { effort } : {}),
      ...(item.billing === "paid" ? { billing: "paid" as const } : {}),
    });
  }
  if (candidates.length === 0) return null;
  const count = typeof record.primary_count === "number" && Number.isFinite(record.primary_count) ? Math.floor(record.primary_count) : candidates.length;
  return {
    source: typeof record.source === "string" ? record.source : "",
    candidates,
    primary_count: Math.min(candidates.length, Math.max(1, count)),
  };
}

function parseNewChatLlmDefaults(value: unknown): NewChatLlmDefaultsResponse {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new NewChatLlmDefaultsError(
      "invalid",
      "new-chat-defaults のレスポンスが不正です。",
    );
  }

  const record = value as Record<string, unknown>;
  if (!("effective_main" in record)) {
    throw new NewChatLlmDefaultsError(
      "invalid",
      "new-chat-defaults のレスポンスに必要な route がありません。",
    );
  }
  return {
    auto_route: parseAutoRoute(record.auto_route),
    // The server marks a paid effective_main with billing: "paid"; no mark means the free route.
    effective_main: normalizeDefaultsRoute(record.effective_main),
  };
}

/** A rejected session-settings save: `message` is the server's reason when it gave one. */
export class SessionLlmSettingsSaveError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "SessionLlmSettingsSaveError";
    this.status = status;
  }
}

/** The server's own reason (e.g. 従量課金が許可されていない) when it refused the route with a 400; otherwise null. */
export function sessionSettingsRejectionMessage(error: unknown): string | null {
  if (!(error instanceof SessionLlmSettingsSaveError) || error.status !== 400) return null;
  return error.message.trim() || null;
}

/**
 * Wire form of a route. OpenAI / OpenRouter routes always name their kind: the server keeps the paid mark
 * of an unchanged provider / model on merge, so the free route has to say "free" to clear it.
 */
function toWireMainRoute(route: SessionMainRoute): Record<string, string> {
  const { billing, ...rest } = route;
  if (!hasRouteBilling(route.provider)) return { ...rest };
  return { ...rest, billing: billing === "paid" ? "paid" : "free" };
}

export async function fetchSessionLlmSettings(
  sessionId: string,
): Promise<SessionLlmSettingsResponse> {
  const response = await fetch(
    `/api/python-proxy/llm/session-settings?session_id=${encodeURIComponent(sessionId)}`,
    { credentials: "include" },
  );
  if (!response.ok) {
    throw new Error(`Session LLM settings fetch failed (${response.status})`);
  }
  const data = (await response.json()) as SessionLlmSettingsResponse;
  return { ...data, auto_route: parseAutoRoute(data.auto_route) };
}

export async function saveSessionLlmSettings(
  sessionId: string,
  settings: Partial<SessionLlmSettings>,
): Promise<SessionLlmSettingsResponse> {
  const response = await fetch("/api/python-proxy/llm/session-settings", {
    method: "PUT",
    credentials: "include",
    // Selector changes are user intent and this payload is small. Allow the
    // request to finish when the document is reloaded immediately after the
    // selection changes.
    keepalive: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: sessionId,
      settings: {
        ...(settings.main_route ? { main_route: toWireMainRoute(settings.main_route) } : {}),
      },
    }),
  });
  const data = (await response.json().catch(() => ({}))) as SessionLlmSettingsResponse & {
    detail?: string;
    message?: string;
  };
  if (!response.ok) {
    throw new SessionLlmSettingsSaveError(
      typeof data.detail === "string" && data.detail.trim()
        ? data.detail
        : typeof data.message === "string" && data.message.trim()
          ? data.message
          : `Session LLM settings save failed (${response.status})`,
      response.status,
    );
  }
  return { ...data, auto_route: parseAutoRoute(data.auto_route) };
}

async function requestNewChatLlmDefaults(
  options: FetchNewChatLlmDefaultsOptions = {},
): Promise<NewChatLlmDefaultsResponse> {
  const timeoutMs = normalizeDefaultsTimeoutMs(options.timeoutMs);
  const controller = new AbortController();
  let timedOut = false;
  const abortFromCaller = () => controller.abort();

  if (options.signal) {
    if (options.signal.aborted) {
      throw new NewChatLlmDefaultsError(
        "aborted",
        "new-chat-defaults の取得がキャンセルされました。",
      );
    }
    options.signal.addEventListener("abort", abortFromCaller, { once: true });
  }
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const response = await fetch("/api/python-proxy/llm/new-chat-defaults", {
      credentials: "include",
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) {
      throw new NewChatLlmDefaultsError(
        "http",
        `new-chat-defaults の取得に失敗しました (${response.status})。`,
        { status: response.status },
      );
    }
    let payload: unknown;
    try {
      payload = await response.json();
    } catch (error) {
      if (timedOut) {
        throw new NewChatLlmDefaultsError(
          "timeout",
          "new-chat-defaults の取得がタイムアウトしました。",
          { cause: error },
        );
      }
      if (options.signal?.aborted) {
        throw new NewChatLlmDefaultsError(
          "aborted",
          "new-chat-defaults の取得がキャンセルされました。",
          { cause: error },
        );
      }
      throw new NewChatLlmDefaultsError(
        "invalid",
        "new-chat-defaults の JSON を読み取れませんでした。",
        { cause: error },
      );
    }
    return parseNewChatLlmDefaults(payload);
  } catch (error) {
    if (error instanceof NewChatLlmDefaultsError) throw error;
    if (timedOut) {
      throw new NewChatLlmDefaultsError(
        "timeout",
        "new-chat-defaults の取得がタイムアウトしました。",
        { cause: error },
      );
    }
    if (options.signal?.aborted) {
      throw new NewChatLlmDefaultsError(
        "aborted",
        "new-chat-defaults の取得がキャンセルされました。",
        { cause: error },
      );
    }
    throw new NewChatLlmDefaultsError(
      "network",
      "new-chat-defaults に接続できませんでした。",
      { cause: error },
    );
  } finally {
    if (timeoutId !== undefined) clearTimeout(timeoutId);
    options.signal?.removeEventListener("abort", abortFromCaller);
  }
}

/** 新しい会話の既定（おまかせの窓口の経路と、その先頭）。表示用に失敗を空 envelope へ畳み込む。 */
export async function fetchNewChatLlmDefaults(
  options?: FetchNewChatLlmDefaultsOptions,
): Promise<NewChatLlmDefaultsResponse> {
  try {
    return await requestNewChatLlmDefaults(options);
  } catch {
    return EMPTY_NEW_CHAT_LLM_DEFAULTS;
  }
}
