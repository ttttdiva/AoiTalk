import * as Crypto from "expo-crypto";
import * as FileSystem from "expo-file-system/legacy";
import { fetchApiAtServerFingerprint, getBaseUrl, getConfiguredApiServerFingerprint, getCredentialIdentityRevision } from "./api-client";
import { getTokenAuthScope, getTokenSnapshot } from "./auth";
import { cacheProtectedMediaResource, isProtectedMediaDenied } from "./media-cache";
import { withManagedMediaLock } from "./managed-media-cache";
import { captureMediaStorageIdentity } from "./media-storage-identity";
import { nativeMultipartUpload, type NativeMultipartFile } from "./native-multipart";
import { sendWithTransportAuth } from "./transport-auth";
import type { components } from "../types/api-types.gen";

export type ContactMediaItem = components["schemas"]["ContactMediaItem"];
export type ContactMediaScope = { server: string; auth: string; revision: string; storageIdentity: string };
export type ContactMediaFields = { shared_at?: string; source_url?: string; message?: string; note?: string; preserve_original: boolean };

export async function captureContactMediaScope(): Promise<ContactMediaScope> {
  const scope = await captureMediaStorageIdentity();
  await assertContactMediaScope(scope);
  return scope;
}
async function assertContactMediaScope(scope: ContactMediaScope, signal?: AbortSignal) {
  const [server, snapshot, revision] = await Promise.all([getConfiguredApiServerFingerprint(), getTokenSnapshot(), getCredentialIdentityRevision()]);
  if (signal?.aborted || server !== scope.server || getTokenAuthScope(snapshot.token) !== scope.auth || revision !== scope.revision) {
    throw new Error("接続先またはログイン状態が変更されました。再読込してください。");
  }
}
const nodePath = (nodeId: string) => `/api/docs/nodes/${encodeURIComponent(nodeId)}/contact-media`;
export async function listContactMedia(scope: ContactMediaScope, nodeId: string, signal: AbortSignal): Promise<ContactMediaItem[]> {
  await assertContactMediaScope(scope, signal);
  const result = await fetchApiAtServerFingerprint<components["schemas"]["ContactMediaList"]>(scope.server, nodePath(nodeId), { signal });
  await assertContactMediaScope(scope, signal);
  return result.items;
}
export async function uploadContactMedia(scope: ContactMediaScope, nodeId: string, file: NativeMultipartFile, fields: ContactMediaFields, signal: AbortSignal): Promise<void> {
  await assertContactMediaScope(scope, signal);
  const base = await getBaseUrl();
  await assertContactMediaScope(scope, signal);
  const url = base + nodePath(nodeId);
  const form: Record<string, string> = { preserve_original: String(fields.preserve_original) };
  for (const name of ["shared_at", "source_url", "message", "note"] as const) {
    const value = fields[name]?.trim();
    if (value) form[name] = value;
  }
  const response = await sendWithTransportAuth(url, { primaryBaseUrl: scope.server, targetBaseUrl: base, signal }, (headers) => nativeMultipartUpload({ url, headers, file, fields: form, signal }));
  await assertContactMediaScope(scope, signal);
  if (!response.ok) {
    const body = await response.json<{ detail?: unknown }>().catch(() => ({} as { detail?: unknown }));
    throw new Error(typeof body.detail === "string" ? body.detail : `画像を保存できませんでした (${response.status})`);
  }
}
export async function contactMediaUri(scope: ContactMediaScope, id: string, signal: AbortSignal): Promise<string | null> {
  if (!FileSystem.cacheDirectory) return null;
  await assertContactMediaScope(scope, signal);
  const key = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, `${scope.storageIdentity}\n${id}`);
  const target = `${FileSystem.cacheDirectory}contact-media-${key}`;
  const base = await getBaseUrl();
  await assertContactMediaScope(scope, signal);
  const url = `${base}/api/docs/contact-media/${encodeURIComponent(id)}/file`;
  let uri: string;
  try { uri = await cacheProtectedMediaResource(url, target, {}, signal, {
    managed: true,
    revalidate: true,
    revision: scope.revision, revisionReader: getCredentialIdentityRevision,
    request: async (send, requestSignal) => await sendWithTransportAuth(url, { primaryBaseUrl: scope.server, targetBaseUrl: base, signal: requestSignal }, async (headers) => await send(headers, requestSignal)),
  }); } catch (error) {
    if (isProtectedMediaDenied(error)) await invalidateContactMedia(scope, id);
    throw error;
  }
  await assertContactMediaScope(scope, signal);
  return uri;
}

/** Discard a particular contact attachment after an authoritative denial. */
export async function invalidateContactMedia(scope: ContactMediaScope, id: string): Promise<void> {
  if (!FileSystem.cacheDirectory) return;
  await assertContactMediaScope(scope);
  const key = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, `${scope.storageIdentity}\n${id}`);
  await withManagedMediaLock(async () => {
    await assertContactMediaScope(scope);
    await FileSystem.deleteAsync(`${FileSystem.cacheDirectory}contact-media-${key}`, { idempotent: true });
  });
}
