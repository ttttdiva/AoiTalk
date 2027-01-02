/**
 * このアプリから停止した AoiTalk を、アプリ自身の通信で起こし直さないための停止ホールド。
 *
 * 公開経路（Gateway）は AoiTalk 宛ての要求をすべて起動のきっかけにするため、停止後の
 * 定期同期や再接続がそのまま再起動させてしまう。停止を依頼する前にホールドを立て、
 * 明示的な起動・ログイン・接続先の変更、または読取専用の状態確認で別の経路からの起動を
 * 確認するまで、中央の通信経路ではアプリの要求を送らない。
 */

import * as SecureStore from "expo-secure-store";
import { create } from "zustand";

export const SERVER_POWER_HOLD_KEY = "aoitalk_server_power_hold_v1";

/** `stopping` は停止の確認待ち、`stopped` は停止を確認済み。 */
export type ServerPowerHoldPhase = "stopping" | "stopped";

export interface ServerPowerHold {
  phase: ServerPowerHoldPhase;
  /** ホールドを現在の phase にした時刻（epoch ms）。 */
  since: number;
}

export class ServerPowerHeldError extends Error {
  readonly code = "server_power_held";

  constructor() {
    super(
      "このアプリから AoiTalk サーバーを停止しています。使うには「設定 → PCサーバーの起動・停止」で起動してください。",
    );
    this.name = "ServerPowerHeldError";
  }
}

export function isServerPowerHeldError(error: unknown): boolean {
  return error instanceof Error && error.name === "ServerPowerHeldError";
}

interface ServerPowerHoldState {
  loaded: boolean;
  hold: ServerPowerHold | null;
}

export const useServerPowerHoldStore = create<ServerPowerHoldState>(() => ({
  loaded: false,
  hold: null,
}));

let revision = 0;
let loadFlight: Promise<void> | null = null;
let writes: Promise<void> = Promise.resolve();

function parseHold(raw: string | null | undefined): ServerPowerHold | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as Partial<ServerPowerHold>;
    if (
      (value.phase !== "stopping" && value.phase !== "stopped") ||
      typeof value.since !== "number" ||
      !Number.isFinite(value.since)
    ) return null;
    return { phase: value.phase, since: value.since };
  } catch {
    return null;
  }
}

export function getServerPowerHold(): ServerPowerHold | null {
  return useServerPowerHoldStore.getState().hold;
}

export function isServerPowerHeld(): boolean {
  return getServerPowerHold() !== null;
}

/** 保存済みのホールドを一度だけ読む。読めなかった場合は次の呼び出しで再試行する。 */
export function ensureServerPowerHoldLoaded(): Promise<void> {
  if (useServerPowerHoldStore.getState().loaded) return Promise.resolve();
  if (!loadFlight) {
    const startedAt = revision;
    loadFlight = (async () => {
      try {
        const raw = await SecureStore.getItemAsync(SERVER_POWER_HOLD_KEY);
        // 読み込み中の明示操作（立てる・解除する）を古い保存値で上書きしない。
        if (revision === startedAt) {
          useServerPowerHoldStore.setState({ loaded: true, hold: parseHold(raw) });
        }
      } catch {
        // 保存領域の一時的な失敗でアプリの通信全体を止めない。
      }
    })().finally(() => {
      loadFlight = null;
    });
  }
  return loadFlight;
}

function persist(value: string | null): Promise<void> {
  const write = writes.then(async () => {
    if (value === null) await SecureStore.deleteItemAsync(SERVER_POWER_HOLD_KEY);
    else await SecureStore.setItemAsync(SERVER_POWER_HOLD_KEY, value);
  });
  writes = write.catch(() => undefined);
  return writes;
}

export function setServerPowerHold(
  phase: ServerPowerHoldPhase,
  since: number = Date.now(),
): Promise<void> {
  revision += 1;
  const hold: ServerPowerHold = { phase, since };
  useServerPowerHoldStore.setState({ loaded: true, hold });
  return persist(JSON.stringify(hold));
}

export function releaseServerPowerHold(): Promise<void> {
  revision += 1;
  useServerPowerHoldStore.setState({ loaded: true, hold: null });
  return persist(null);
}

/** アプリの通常要求を送ってよいかを確かめる。停止ホールド中は送らない。 */
export async function assertServerPowerAllows(): Promise<void> {
  if (!useServerPowerHoldStore.getState().loaded) await ensureServerPowerHoldLoaded();
  if (isServerPowerHeld()) throw new ServerPowerHeldError();
}
