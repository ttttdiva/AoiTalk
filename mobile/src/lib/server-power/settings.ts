/**
 * PCサーバーの起動・停止の端末内設定。
 *
 * 経路の選び方と、自宅LANの電源エージェントの接続先・鍵を SecureStore に保存する。
 * 鍵は登録元の AoiTalk サーバーに結び付け、接続先を別のサーバーへ変えたら使わない。
 */

import * as SecureStore from "expo-secure-store";
import type { ServerPowerRoutePreference } from "./types";

export const SERVER_POWER_SETTINGS_KEY = "aoitalk_server_power_settings_v1";
const PAIRING_KEY_PATTERN = /^[A-Za-z0-9_-]{32,128}$/;

export interface LanPairing {
  url: string;
  key: string;
  /** 登録した AoiTalk サーバー（基本API URL）の識別子。 */
  serverFingerprint: string;
  pairedAt: number;
  /** 接続先を手で直した場合は、自動の再登録で上書きしない。 */
  manual: boolean;
}

export interface ServerPowerSettings {
  route: ServerPowerRoutePreference;
  lan: LanPairing | null;
}

export const DEFAULT_SERVER_POWER_SETTINGS: ServerPowerSettings = {
  route: "auto",
  lan: null,
};

function isPrivateHost(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  const octets = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host)?.slice(1).map(Number);
  if (octets) {
    if (octets.some((value) => value > 255)) return false;
    const [first, second] = octets;
    return first === 10 || first === 127 ||
      (first === 172 && second >= 16 && second <= 31) ||
      (first === 192 && second === 168) ||
      (first === 169 && second === 254);
  }
  return host === "::1" || /^f[cd][0-9a-f]{2}:/.test(host) || /^fe[89ab][0-9a-f]:/.test(host);
}

/** 電源エージェントの接続先は宅内の IP アドレスの http URL だけを受け付ける。 */
export function normalizeLanAgentUrl(value: string): string {
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    throw new Error("自宅LANの接続先は http://192.168.x.x:6197 の形で入力してください。");
  }
  if (
    url.protocol !== "http:" || url.username || url.password || url.search || url.hash ||
    !["", "/"].includes(url.pathname) || !isPrivateHost(url.hostname)
  ) {
    throw new Error("自宅LANの接続先は http://192.168.x.x:6197 の形で入力してください。");
  }
  return `http://${url.host}`;
}

export function isPairingKey(value: unknown): value is string {
  return typeof value === "string" && PAIRING_KEY_PATTERN.test(value);
}

function parsePairing(value: unknown): LanPairing | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<LanPairing>;
  if (
    typeof candidate.url !== "string" || !isPairingKey(candidate.key) ||
    typeof candidate.serverFingerprint !== "string" || !candidate.serverFingerprint
  ) return null;
  try {
    return {
      url: normalizeLanAgentUrl(candidate.url),
      key: candidate.key,
      serverFingerprint: candidate.serverFingerprint,
      pairedAt: typeof candidate.pairedAt === "number" ? candidate.pairedAt : 0,
      manual: candidate.manual === true,
    };
  } catch {
    return null;
  }
}

export async function readServerPowerSettings(): Promise<ServerPowerSettings> {
  const raw = await SecureStore.getItemAsync(SERVER_POWER_SETTINGS_KEY);
  if (!raw) return { ...DEFAULT_SERVER_POWER_SETTINGS };
  try {
    const value = JSON.parse(raw) as Partial<ServerPowerSettings>;
    return {
      route: value.route === "lan" || value.route === "external" ? value.route : "auto",
      lan: parsePairing(value.lan),
    };
  } catch {
    return { ...DEFAULT_SERVER_POWER_SETTINGS };
  }
}

let writes: Promise<unknown> = Promise.resolve();

export function updateServerPowerSettings(
  change: (current: ServerPowerSettings) => ServerPowerSettings,
): Promise<ServerPowerSettings> {
  const write = writes.then(async () => {
    const next = change(await readServerPowerSettings());
    await SecureStore.setItemAsync(SERVER_POWER_SETTINGS_KEY, JSON.stringify(next));
    return next;
  });
  writes = write.catch(() => undefined);
  return write;
}

/** 現在のサーバーに結び付いた登録だけを返す。 */
export function pairingForServer(
  settings: ServerPowerSettings,
  serverFingerprint: string,
): LanPairing | null {
  return settings.lan && settings.lan.serverFingerprint === serverFingerprint
    ? settings.lan
    : null;
}
