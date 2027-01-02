/**
 * 自宅PCの AoiTalk サーバーの起動・停止（モバイル側の組み立て）。
 *
 * 経路は 2 つ。自宅LANは PC で常駐する電源エージェント、外部回線は公開ポータルの
 * runtime と AoiTalk の正常終了 API。仕様は engineering/mobile_server_power.md。
 */

import NetInfo from "@react-native-community/netinfo";
import { isGatewayAuthResponse } from "@aoi-talk/mobile-gateway-auth";
import { DEFAULT_API_URL, DEFAULT_PORTAL_URL } from "../../constants/config";
import {
  fetchApi,
  isApiHttpError,
  normalizeApiServerFingerprint,
  tryRefreshToken,
} from "../api-client";
import { getApiUrl, getTokenSnapshot } from "../auth";
import { getRequestAuthHeaders } from "../auth-headers";
import { getNetworkEndpointRoutingConfig } from "../connection-routing";
import {
  getGatewayProbeHeaders,
  normalizeGatewayServiceUrl,
  normalizePortalUrl,
  refreshPortalAuth,
} from "../portal-auth";
import { protectedFetch } from "../protected-fetch";
import { createServerPowerController } from "./controller";
import { createGatewayPowerClient } from "./gateway-client";
import {
  ensureServerPowerHoldLoaded,
  getServerPowerHold,
  releaseServerPowerHold,
  setServerPowerHold,
} from "./hold";
import { createLanPowerClient } from "./lan-client";
import {
  isPairingKey,
  normalizeLanAgentUrl,
  pairingForServer,
  readServerPowerSettings,
  updateServerPowerSettings,
  type LanPairing,
} from "./settings";
import { POWER_PROTOCOL_VERSION } from "./signature";
import { ServerPowerError } from "./types";

export * from "./types";
export * from "./messages";
export {
  readServerPowerSettings,
  updateServerPowerSettings,
  normalizeLanAgentUrl,
  pairingForServer,
  type LanPairing,
  type ServerPowerSettings,
} from "./settings";
export { releaseServerPowerHold, useServerPowerHoldStore } from "./hold";

async function getPrimaryServerUrl(): Promise<string> {
  return (await getApiUrl()) || DEFAULT_API_URL;
}

export async function getPowerServerFingerprint(): Promise<string> {
  return normalizeApiServerFingerprint(await getPrimaryServerUrl());
}

/** 接続設定のポータルが公開する AoiTalk の `/at`。 */
export async function getPowerGatewayServiceUrl(): Promise<string> {
  const routing = await getNetworkEndpointRoutingConfig();
  return normalizeGatewayServiceUrl(
    `${normalizePortalUrl(routing.portalUrl || DEFAULT_PORTAL_URL)}at`,
  );
}

const gatewayClient = createGatewayPowerClient({
  serviceUrl: getPowerGatewayServiceUrl,
  gatewayHeaders: (target, serviceUrl) =>
    getGatewayProbeHeaders(target, serviceUrl, { powerControl: true }),
  refreshGateway: (serviceUrl) => refreshPortalAuth(serviceUrl),
  isGatewayAuthResponse,
  appHeaders: async (target, serviceUrl) => getRequestAuthHeaders(target, {
    gateway: true,
    gatewayServiceUrl: serviceUrl,
    primaryBaseUrl: (await getPrimaryServerUrl()) || serviceUrl,
    targetBaseUrl: serviceUrl,
    powerControl: true,
  }),
  hasAppSession: async () => Boolean((await getTokenSnapshot()).token),
  fetch: protectedFetch,
  newOperationId: () =>
    `mobile-power-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`,
});

export const serverPower = createServerPowerController({
  preference: async () => (await readServerPowerSettings()).route,
  lanClient: async () => {
    const pairing = pairingForServer(
      await readServerPowerSettings(),
      await getPowerServerFingerprint(),
    );
    return pairing ? createLanPowerClient(pairing, { fetch: protectedFetch }) : null;
  },
  externalClient: async () => gatewayClient,
  lanCandidate: async () => {
    try {
      const network = await NetInfo.fetch();
      return network.isConnected !== false && network.type !== "cellular";
    } catch {
      return true;
    }
  },
  hold: {
    load: ensureServerPowerHoldLoaded,
    get: getServerPowerHold,
    set: setServerPowerHold,
    release: releaseServerPowerHold,
  },
  refreshAppSession: async () => {
    try {
      return await tryRefreshToken();
    } catch {
      return false;
    }
  },
});

interface LanControlResponse {
  enabled?: boolean;
  error?: string;
  protocol?: number;
  lan_url?: string;
  key?: string;
  agent_running?: boolean;
}

export interface LanPairingResult {
  pairing: LanPairing;
  /** PC の電源エージェントが待ち受けているか。 */
  agentRunning: boolean;
}

/**
 * 稼働中の AoiTalk から自宅LANの接続先と鍵を受け取って保存する（管理者のみ）。
 * 手で直した接続先は残して鍵だけを更新する。`resetUrl` は PC の接続先へ戻す。
 */
export async function pairLanAgent(options: { resetUrl?: boolean } = {}): Promise<LanPairingResult> {
  const fingerprint = await getPowerServerFingerprint();
  let data: LanControlResponse;
  try {
    data = await fetchApi<LanControlResponse>("/api/power/lan-control");
  } catch (error) {
    if (isApiHttpError(error)) {
      if (error.status === 401) throw new ServerPowerError("login_required");
      if (error.status === 403) throw new ServerPowerError("admin_required");
      if (error.status === 404) throw new ServerPowerError("server_outdated");
    }
    throw error;
  }
  if (!data.enabled) throw new ServerPowerError(data.error ?? "pc_agent_disabled");
  let url: string;
  try {
    url = normalizeLanAgentUrl(data.lan_url ?? "");
  } catch {
    throw new ServerPowerError("pairing_invalid");
  }
  if (data.protocol !== POWER_PROTOCOL_VERSION || !isPairingKey(data.key)) {
    throw new ServerPowerError("pairing_invalid");
  }
  // 受け取りの途中で接続先を変えたら、別のサーバーの鍵として保存しない。
  if ((await getPowerServerFingerprint()) !== fingerprint) {
    throw new ServerPowerError("config_invalid");
  }
  const key = data.key;
  const saved = await updateServerPowerSettings((current) => {
    const previous = pairingForServer(current, fingerprint);
    const manual = !options.resetUrl && previous?.manual === true;
    return {
      ...current,
      lan: {
        url: manual && previous ? previous.url : url,
        key,
        serverFingerprint: fingerprint,
        pairedAt: Date.now(),
        manual,
      },
    };
  });
  return { pairing: saved.lan as LanPairing, agentRunning: data.agent_running === true };
}

/** 停止ホールド中の読取専用の確認。別の経路で起動されていればホールドを解除する。 */
export async function refreshServerPowerHold(): Promise<void> {
  await ensureServerPowerHoldLoaded();
  if (!getServerPowerHold()) return;
  try {
    await serverPower.read();
  } catch {
    // 状態を読めない間はホールドを保つ。
  }
}
