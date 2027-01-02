/**
 * 外部回線（公開ポータル）からの起動・停止・状態確認。
 *
 * 状態確認と起動は 85_CaddyGateway の固定 runtime（``/at/.gateway/mobile/runtime``）を
 * 使う。AoiTalk が停止中でも応答し、GET は何も起動しない。停止は稼働中の AoiTalk の
 * 正常終了 API（``/api/admin/shutdown``）へ管理者の認証で依頼する。処理中は 409。
 */

import {
  ServerPowerError,
  type ServerPowerRouteClient,
  type ServerPowerState,
  type ServerPowerStatus,
} from "./types";

export const GATEWAY_RUNTIME_PATH = "/.gateway/mobile/runtime";
const SERVICE_ID = "at";

/** Worker の上流待ちは 10 秒。停止依頼は処理中の確認を待つ。 */
export const GATEWAY_REQUEST_TIMEOUT_MS = {
  status: 12_000,
  start: 20_000,
  health: 12_000,
  stop: 35_000,
};

export interface GatewayClientDependencies {
  serviceUrl: () => Promise<string>;
  /** Gateway の資格だけを持つヘッダー（アプリの認証は含まない）。 */
  gatewayHeaders: (target: string, serviceUrl: string) => Promise<Record<string, string>>;
  refreshGateway: (serviceUrl: string) => Promise<unknown>;
  isGatewayAuthResponse: (response: Response) => boolean;
  /** 停止依頼に使う Gateway とアプリの認証ヘッダー（接続先の同一性を確認する）。 */
  appHeaders: (target: string, serviceUrl: string) => Promise<Record<string, string>>;
  hasAppSession: () => Promise<boolean>;
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  newOperationId: () => string;
  timeouts?: Partial<typeof GATEWAY_REQUEST_TIMEOUT_MS>;
}

interface Reply {
  response: Response;
  payload: Record<string, unknown>;
}

function reasonCode(value: unknown): string | null {
  return typeof value === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(value) ? value : null;
}

export function createGatewayPowerClient(deps: GatewayClientDependencies): ServerPowerRouteClient {
  const timeoutFor = (kind: keyof typeof GATEWAY_REQUEST_TIMEOUT_MS) =>
    deps.timeouts?.[kind] ?? GATEWAY_REQUEST_TIMEOUT_MS[kind];

  async function send(
    url: string,
    init: RequestInit,
    timeoutMs: number,
    unreachable: ServerPowerError,
    signal?: AbortSignal,
  ): Promise<Reply> {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(abort, timeoutMs);
    try {
      const response = await deps.fetch(url, { ...init, signal: controller.signal });
      let payload: Record<string, unknown> = {};
      try {
        const value = (await response.json()) as unknown;
        if (value && typeof value === "object" && !Array.isArray(value)) {
          payload = value as Record<string, unknown>;
        }
      } catch {
        // 本文の無い応答は HTTP status だけで判断する。
        if (controller.signal.aborted) throw unreachable;
      }
      return { response, payload };
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ServerPowerError(unreachable.code, { ambiguous: unreachable.ambiguous, cause: error });
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
    }
  }

  function runtimeStatus({ response, payload }: Reply): ServerPowerStatus {
    const state = payload.state;
    const known = payload.service === SERVICE_ID;
    let mapped: ServerPowerState | null = null;
    if (known && state === "ready" && response.status === 200) mapped = "running";
    else if (known && state === "starting" && response.status === 202) mapped = "starting";
    else if (known && state === "stopped" && response.status === 200) mapped = "stopped";
    else if (known && state === "failed" && response.status === 503) mapped = "error";
    if (!mapped) {
      throw new ServerPowerError(reasonCode(payload.error_code) ?? "gateway_error");
    }
    return {
      route: "external",
      state: mapped,
      errorCode: mapped === "error" ? reasonCode(payload.error_code) ?? "startup_failed" : null,
      bootId: null,
    };
  }

  async function runtime(
    method: "GET" | "POST",
    signal?: AbortSignal,
    allowAuthRetry = true,
  ): Promise<Reply> {
    const serviceUrl = await deps.serviceUrl();
    const target = `${serviceUrl}${GATEWAY_RUNTIME_PATH}`;
    const headers = await deps.gatewayHeaders(target, serviceUrl);
    const reply = await send(
      target,
      // Android の fetch は null の POST 本文を 1 byte にするため、空文字を指定する。
      { method, headers, ...(method === "POST" ? { body: "" } : {}) },
      timeoutFor(method === "GET" ? "status" : "start"),
      new ServerPowerError("gateway_unreachable", { ambiguous: method === "POST" }),
      signal,
    );
    if (reply.response.status === 401 && deps.isGatewayAuthResponse(reply.response)) {
      await deps.refreshGateway(serviceUrl);
      // 起動要求は自動で再送しない。読取だけを新しい資格でやり直す。
      if (method === "GET" && allowAuthRetry) return runtime(method, signal, false);
      throw new ServerPowerError("gateway_auth_retry");
    }
    return reply;
  }

  async function status(signal?: AbortSignal): Promise<ServerPowerStatus> {
    return runtimeStatus(await runtime("GET", signal));
  }

  return {
    route: "external",
    status,

    async start(signal) {
      return runtimeStatus(await runtime("POST", signal));
    },

    async stop(signal) {
      // 公開経路は要求の中継で停止中のサービスを起動するので、稼働中を確かめてから送る。
      const current = await status(signal);
      if (current.state === "stopped") return current;
      if (current.state === "starting") throw new ServerPowerError("start_in_progress");
      if (current.state !== "running") throw new ServerPowerError(current.errorCode ?? "server_unhealthy");
      if (!(await deps.hasAppSession())) throw new ServerPowerError("login_required");

      const serviceUrl = await deps.serviceUrl();
      const healthUrl = `${serviceUrl}/api/health`;
      const health = await send(
        healthUrl,
        {
          method: "GET",
          headers: {
            // 公開経路が /api/* を中継する条件を満たすための秘密でない値。
            Authorization: "Bearer aoitalk-route-probe",
            ...(await deps.gatewayHeaders(healthUrl, serviceUrl)),
          },
        },
        timeoutFor("health"),
        new ServerPowerError("server_unhealthy"),
        signal,
      );
      const bootId = health.payload.boot_id;
      if (!health.response.ok || typeof bootId !== "string" || !bootId) {
        throw new ServerPowerError("server_unhealthy");
      }

      const target = `${serviceUrl}/api/admin/shutdown`;
      const headers = await deps.appHeaders(target, serviceUrl);
      const reply = await send(
        target,
        {
          method: "POST",
          headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ expected_boot_id: bootId, operation_id: deps.newOperationId() }),
        },
        timeoutFor("stop"),
        new ServerPowerError("stop_unconfirmed", { ambiguous: true }),
        signal,
      );
      const { response, payload } = reply;
      if (response.ok) {
        if (payload.success !== true) throw new ServerPowerError("stop_rejected");
        return { route: "external", state: "stopping", errorCode: null, bootId };
      }
      if (response.status === 401) {
        if (deps.isGatewayAuthResponse(response)) {
          await deps.refreshGateway(serviceUrl);
          throw new ServerPowerError("gateway_auth_retry");
        }
        throw new ServerPowerError("app_auth_expired");
      }
      if (response.status === 403) throw new ServerPowerError("admin_required");
      if (response.status === 404) throw new ServerPowerError("server_outdated");
      const reason = reasonCode(payload.error);
      if (response.status === 409 || response.status === 503) {
        throw new ServerPowerError(reason ?? "stop_rejected", {
          busyReasons: Array.isArray(payload.busy_reasons)
            ? payload.busy_reasons.filter((item): item is string => typeof item === "string")
            : [],
        });
      }
      // 中継の失敗などは、本体へ届いたかを読み戻しで確かめる。
      throw new ServerPowerError("stop_unconfirmed", { ambiguous: response.status >= 500 });
    },
  };
}
