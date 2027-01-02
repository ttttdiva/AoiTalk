/**
 * 自宅LANの電源エージェント（PC で常駐する ``scripts/aoitalk_power_agent.py``）のクライアント。
 *
 * AoiTalk 本体が停止中でも応答する。要求と応答は登録した鍵で署名し、署名を確認できない
 * 成功応答は信用しない。
 */

import {
  POWER_SIGNATURE_HEADER,
  signPowerRequest,
  verifyPowerResponse,
} from "./signature";
import {
  ServerPowerError,
  type ServerPowerRouteClient,
  type ServerPowerState,
  type ServerPowerStatus,
} from "./types";

type Action = "status" | "start" | "stop";

/** 停止中の PC では状態の確認に数秒かかる。停止依頼は処理中の確認を待つ。 */
export const LAN_REQUEST_TIMEOUT_MS: Record<Action, number> = {
  status: 8_000,
  start: 20_000,
  stop: 35_000,
};

const STATES: readonly ServerPowerState[] = ["running", "starting", "stopping", "stopped", "error"];

export interface LanClientDependencies {
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  now?: () => number;
  timeouts?: Partial<Record<Action, number>>;
}

interface AgentPayload {
  state?: unknown;
  error?: unknown;
  boot_id?: unknown;
  busy_reasons?: unknown;
}

function parsePayload(bytes: Uint8Array): AgentPayload {
  try {
    const value = JSON.parse(new TextDecoder().decode(bytes)) as unknown;
    return value && typeof value === "object" && !Array.isArray(value) ? value as AgentPayload : {};
  } catch {
    return {};
  }
}

function code(value: unknown): string | null {
  return typeof value === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(value) ? value : null;
}

export function createLanPowerClient(
  pairing: { url: string; key: string },
  deps: LanClientDependencies,
): ServerPowerRouteClient {
  async function call(action: Action, signal?: AbortSignal): Promise<ServerPowerStatus> {
    const method = action === "status" ? "GET" : "POST";
    const path = `/power/v1/${action}`;
    // 状態の読取は何も変えないので、通信断でも「届いたか不明」にしない。
    const ambiguous = action !== "status";
    const signed = await signPowerRequest({
      key: pairing.key,
      method,
      path,
      body: "",
      nowMs: deps.now?.(),
    });
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(abort, deps.timeouts?.[action] ?? LAN_REQUEST_TIMEOUT_MS[action]);
    let status: number;
    let bytes: Uint8Array;
    let signature: string | null;
    try {
      const response = await deps.fetch(`${pairing.url}${path}`, {
        method,
        headers: signed.headers,
        ...(method === "POST" ? { body: "" } : {}),
        signal: controller.signal,
      });
      status = response.status;
      signature = response.headers.get(POWER_SIGNATURE_HEADER);
      bytes = new Uint8Array(await response.arrayBuffer());
    } catch (error) {
      if (signal?.aborted) throw error;
      throw new ServerPowerError("lan_unreachable", { ambiguous, cause: error });
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
    }
    const payload = parsePayload(bytes);
    if (!signature) {
      // 署名前の拒否（鍵の不一致・時計ずれなど）。成功としては扱わない。
      const reason = status >= 400 ? code(payload.error) : null;
      throw new ServerPowerError(reason ?? "agent_unverified");
    }
    if (!(await verifyPowerResponse({ key: pairing.key, nonce: signed.nonce, status, body: bytes, signature }))) {
      throw new ServerPowerError("agent_unverified");
    }
    const reason = code(payload.error);
    if (status >= 400) {
      throw new ServerPowerError(reason ?? `lan_http_${status}`, {
        busyReasons: Array.isArray(payload.busy_reasons)
          ? payload.busy_reasons.filter((item): item is string => typeof item === "string")
          : [],
        // PC 側が本体の応答を確認できなかった停止依頼は、届いた可能性がある。
        ambiguous: reason === "stop_unconfirmed",
      });
    }
    const state = STATES.find((item) => item === payload.state);
    if (!state) throw new ServerPowerError("agent_protocol_error", { ambiguous });
    return {
      route: "lan",
      state,
      errorCode: reason,
      bootId: typeof payload.boot_id === "string" ? payload.boot_id : null,
    };
  }

  return {
    route: "lan",
    status: (signal) => call("status", signal),
    start: (signal) => call("start", signal),
    stop: (signal) => call("stop", signal),
  };
}
