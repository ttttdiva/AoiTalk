import * as Crypto from "expo-crypto";
import { getConfiguredApiServerFingerprint, getCredentialIdentityRevision } from "./api-client";
import { getTokenAuthScope, getTokenSnapshot } from "./auth";
import { getNetworkEndpointRoutingConfig } from "./connection-routing";

/** Durable opaque identity for local protected bytes; never store the token itself. */
export async function captureMediaStorageIdentity(): Promise<{ server: string; auth: string; revision: string; storageIdentity: string }> {
  const revision = await getCredentialIdentityRevision();
  const [server, token, route] = await Promise.all([
    getConfiguredApiServerFingerprint(), getTokenSnapshot(), getNetworkEndpointRoutingConfig(),
  ]);
  const storageIdentity = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256,
    JSON.stringify(["media-storage-v1", server, token.token, route.mode ?? "direct", route.portalUrl ?? "", route.enabled, route.wifiSsid, route.wifiApiUrl, route.cellularApiUrl]));
  if (await getCredentialIdentityRevision() !== revision) throw new Error("認証または接続設定が変更されました");
  return { server, auth: getTokenAuthScope(token.token), revision, storageIdentity };
}
