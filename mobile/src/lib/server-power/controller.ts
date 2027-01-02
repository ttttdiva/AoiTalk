/**
 * 起動・停止・状態確認の進め方。経路の選択、停止の読み戻し、停止ホールドを扱う。
 *
 * 状態の読取は経路を試し直してよいが、起動・停止の依頼は選んだ経路へ 1 回だけ送り、
 * 失敗や通信断で別の経路へ送り直さない。
 */

import type { ServerPowerHold, ServerPowerHoldPhase } from "./hold";
import {
  isServerPowerError,
  ServerPowerError,
  type ServerPowerRoute,
  type ServerPowerRouteClient,
  type ServerPowerRoutePreference,
  type ServerPowerStatus,
} from "./types";

export const SERVER_POWER_TIMING = {
  startTimeoutMs: 210_000,
  startPollMs: 2_000,
  /** 起動の受付後も停止のままなら失敗とみなすまでの猶予。 */
  startStoppedGraceMs: 30_000,
  stopTimeoutMs: 180_000,
  stopPollMs: { lan: 2_000, external: 5_000 } as Record<ServerPowerRoute, number>,
  /**
   * 停止受付から最初の読み戻しまで。公開経路の Gateway は終了途中（一部の
   * ポートだけ応答する状態）を読むと競合として覚えるため、少し待ってから読む。
   */
  stopSettleMs: { lan: 1_000, external: 30_000 } as Record<ServerPowerRoute, number>,
  /** 届いたか不明の停止依頼で、稼働が続けば不受理とみなすまで。 */
  stopUnconfirmedGraceMs: 40_000,
};

export type ServerPowerTiming = typeof SERVER_POWER_TIMING;

export interface ServerPowerReading {
  status: ServerPowerStatus;
  /** 自動選択で外部回線へ切り替えた理由。 */
  lanError: ServerPowerError | null;
}

export interface ServerPowerControllerDependencies {
  preference: () => Promise<ServerPowerRoutePreference>;
  /** 登録が無ければ null。 */
  lanClient: () => Promise<ServerPowerRouteClient | null>;
  externalClient: () => Promise<ServerPowerRouteClient>;
  /** いまの回線で自宅LANを試せるか（モバイル回線では試さない）。 */
  lanCandidate: () => Promise<boolean>;
  hold: {
    load: () => Promise<void>;
    get: () => ServerPowerHold | null;
    set: (phase: ServerPowerHoldPhase, since?: number) => Promise<void>;
    release: () => Promise<void>;
  };
  refreshAppSession: () => Promise<boolean>;
  now?: () => number;
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>;
  timing?: Partial<ServerPowerTiming>;
}

export interface ServerPowerOperationOptions {
  signal?: AbortSignal;
  onStatus?: (status: ServerPowerStatus) => void;
}

function abortError(): Error {
  const error = new Error("操作の確認を中止しました。");
  error.name = "AbortError";
  return error;
}

function defaultSleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(abortError());
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function asPowerError(error: unknown): ServerPowerError {
  if (isServerPowerError(error)) return error;
  if (error instanceof Error && (error as Error & { code?: unknown }).code === "gateway_reauth_required") {
    return new ServerPowerError("gateway_reauth_required", { cause: error });
  }
  if (error instanceof Error && error.name === "CredentialTargetError") {
    return new ServerPowerError("identity_unverified", { cause: error });
  }
  const code = (error as { code?: unknown } | null)?.code;
  return new ServerPowerError(
    typeof code === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(code) ? code : "unexpected_error",
    { cause: error },
  );
}

export function createServerPowerController(deps: ServerPowerControllerDependencies) {
  const now = deps.now ?? Date.now;
  const sleep = deps.sleep ?? defaultSleep;
  const timing: ServerPowerTiming = { ...SERVER_POWER_TIMING, ...deps.timing };

  /** 読み取った実状態に合わせて停止ホールドを進める・解除する。 */
  async function reconcile(status: ServerPowerStatus): Promise<ServerPowerStatus> {
    const hold = deps.hold.get();
    if (!hold) return status;
    if (status.state === "stopped") {
      if (hold.phase === "stopping") await deps.hold.set("stopped", now());
      return status;
    }
    if (status.state !== "running" && status.state !== "starting") return status;
    if (hold.phase === "stopped") {
      // 停止を確認した後の稼働は、PC など別の経路から起動されたもの。
      await deps.hold.release();
      return status;
    }
    if (now() - hold.since <= timing.stopTimeoutMs) {
      return { ...status, state: "stopping" };
    }
    // 停止の期限を過ぎても稼働中なら、停止は行われなかった。
    if (status.state === "running") await deps.hold.release();
    return status;
  }

  async function select(
    signal?: AbortSignal,
  ): Promise<{ client: ServerPowerRouteClient; status: ServerPowerStatus; lanError: ServerPowerError | null }> {
    await deps.hold.load();
    const preference = await deps.preference();
    let lanError: ServerPowerError | null = null;
    if (preference !== "external") {
      const lan = await deps.lanClient();
      if (!lan) {
        lanError = new ServerPowerError("lan_not_paired");
        if (preference === "lan") throw lanError;
      } else if (preference === "lan" || (await deps.lanCandidate())) {
        try {
          return { client: lan, status: await lan.status(signal), lanError: null };
        } catch (error) {
          if (signal?.aborted) throw error;
          lanError = asPowerError(error);
          if (preference === "lan") throw lanError;
        }
      }
    }
    try {
      const external = await deps.externalClient();
      return { client: external, status: await external.status(signal), lanError };
    } catch (error) {
      if (signal?.aborted) throw error;
      const failure = asPowerError(error);
      throw Object.assign(failure, { lanError });
    }
  }

  async function readBack(client: ServerPowerRouteClient, signal?: AbortSignal): Promise<ServerPowerStatus | null> {
    try {
      return await client.status(signal);
    } catch (error) {
      if (signal?.aborted) throw error;
      return null;
    }
  }

  async function read(signal?: AbortSignal): Promise<ServerPowerReading> {
    const selected = await select(signal);
    return { status: await reconcile(selected.status), lanError: selected.lanError };
  }

  async function start(options: ServerPowerOperationOptions = {}): Promise<ServerPowerStatus> {
    const { signal, onStatus } = options;
    const selected = await select(signal);
    const { client } = selected;
    let status = selected.status;
    if (status.state === "stopping") throw new ServerPowerError("stop_in_progress");
    if (status.state !== "running" && status.state !== "starting") {
      try {
        status = await client.start(signal);
      } catch (error) {
        if (signal?.aborted) throw error;
        const failure = asPowerError(error);
        // 届いたか不明のときは、起動し直さずに状態を読み戻す。
        if (!failure.ambiguous) throw failure;
        status = { ...status, state: "starting", errorCode: null };
      }
    }
    if (status.state === "error") throw new ServerPowerError(status.errorCode ?? "start_failed");
    // 起動を受け付けたら、アプリの通常の接続と同期を再開してよい。
    await deps.hold.release();
    const started = now();
    onStatus?.(status);
    while (status.state !== "running") {
      if (status.state === "error") throw new ServerPowerError(status.errorCode ?? "start_failed");
      if (status.state === "stopped" && now() - started > timing.startStoppedGraceMs) {
        throw new ServerPowerError(status.errorCode ?? "start_failed");
      }
      if (now() - started > timing.startTimeoutMs) throw new ServerPowerError("start_timeout");
      await sleep(timing.startPollMs, signal);
      const next = await readBack(client, signal);
      if (next) {
        status = next;
        onStatus?.(status);
      }
    }
    return status;
  }

  async function requestStop(
    client: ServerPowerRouteClient,
    signal?: AbortSignal,
    allowSessionRetry = true,
  ): Promise<{ status: ServerPowerStatus | null; ambiguous: boolean }> {
    // 停止の途中に届くアプリの通信が再起動させないよう、依頼の前にホールドする。
    await deps.hold.set("stopping", now());
    try {
      return { status: await client.stop(signal), ambiguous: false };
    } catch (error) {
      const failure = asPowerError(error);
      if (failure.ambiguous) return { status: null, ambiguous: true };
      await deps.hold.release();
      if (failure.code === "app_auth_expired") {
        if (allowSessionRetry && (await deps.refreshAppSession())) {
          return requestStop(client, signal, false);
        }
        throw new ServerPowerError("login_required");
      }
      throw failure;
    }
  }

  async function stop(options: ServerPowerOperationOptions = {}): Promise<ServerPowerStatus> {
    const { signal, onStatus } = options;
    const selected = await select(signal);
    const { client } = selected;
    const before = selected.status;
    if (before.state === "stopped") {
      await deps.hold.set("stopped", now());
      return before;
    }
    if (before.state === "starting") throw new ServerPowerError("start_in_progress");
    // 状態が確かめられないときは依頼を送らず、既存のホールドも変えない。
    if (before.state === "error") throw new ServerPowerError(before.errorCode ?? "server_unhealthy");
    let ambiguous = false;
    if (before.state === "stopping") {
      await deps.hold.set("stopping", now());
    } else {
      const requested = await requestStop(client, signal);
      ambiguous = requested.ambiguous;
      if (requested.status?.state === "stopped") {
        await deps.hold.set("stopped", now());
        return requested.status;
      }
    }

    // 受付は停止の完了ではない。停止を確認できるまで状態を読み戻す。
    const accepted = now();
    let status: ServerPowerStatus = { ...before, state: "stopping", errorCode: null };
    onStatus?.(status);
    let last: ServerPowerStatus | null = null;
    await sleep(timing.stopSettleMs[client.route], signal);
    for (;;) {
      last = (await readBack(client, signal)) ?? last;
      if (last?.state === "stopped") {
        await deps.hold.set("stopped", now());
        return last;
      }
      if (last?.errorCode === "stop_timeout") {
        await deps.hold.release();
        throw new ServerPowerError("stop_timeout");
      }
      if (last?.state === "running") {
        if (last.bootId && before.bootId && last.bootId !== before.bootId) {
          await deps.hold.release();
          throw new ServerPowerError("server_restarted");
        }
        if (ambiguous && now() - accepted > timing.stopUnconfirmedGraceMs) {
          await deps.hold.release();
          throw new ServerPowerError("stop_unconfirmed");
        }
      }
      if (now() - accepted > timing.stopTimeoutMs) {
        if (last?.state === "running") {
          await deps.hold.release();
          throw new ServerPowerError("stop_timeout");
        }
        // 停止を確認できないままのときは、起こし直さないようホールドを保つ。
        throw new ServerPowerError("stop_unverified");
      }
      status = { ...status, state: "stopping" };
      onStatus?.(status);
      await sleep(timing.stopPollMs[client.route], signal);
    }
  }

  return { read, start, stop };
}

export type ServerPowerController = ReturnType<typeof createServerPowerController>;
