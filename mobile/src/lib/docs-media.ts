import * as FileSystem from "expo-file-system/legacy";
import * as Crypto from "expo-crypto";
import { getBaseUrl, getCredentialIdentityRevision } from "./api-client";
import { captureMediaStorageIdentity } from "./media-storage-identity";
import { cacheProtectedMediaResource, isProtectedMediaDenied, type MediaCacheProgress } from "./media-cache";
import { touchManagedMedia, withManagedMediaLock } from "./managed-media-cache";
import { sendWithTransportAuth } from "./transport-auth";

/** Private, account/server-scoped media cache. Offline reads never start a request. */
export async function docsMediaUri(id: string, online: boolean, thumbnail = true, signal?: AbortSignal, onProgress?: (progress: MediaCacheProgress) => void): Promise<string | null> {
  if (signal?.aborted) throw Object.assign(new Error("ファイル取得を中止しました"), { name: "AbortError" });
  if (!FileSystem.cacheDirectory) return null;
  const { revision, storageIdentity } = await captureMediaStorageIdentity();
  const key = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256,
    `${storageIdentity}:${id}:${thumbnail ? "thumbnail-320" : "original"}`);
  const target = `${FileSystem.cacheDirectory}docs-${key}`;
  if (!online) {
    const cached = await withManagedMediaLock(async () => {
      if (signal?.aborted) throw Object.assign(new Error("ファイル取得を中止しました"), { name: "AbortError" });
      if (!(await FileSystem.getInfoAsync(target)).exists) return false;
      if (await getCredentialIdentityRevision() !== revision) return false;
      await touchManagedMedia(target);
      return await getCredentialIdentityRevision() === revision;
    });
    if (signal?.aborted) throw Object.assign(new Error("ファイル取得を中止しました"), { name: "AbortError" });
    return cached ? target : null;
  }
  const base = await getBaseUrl();
  const url = `${base}/api/docs/attachments/${encodeURIComponent(id)}${thumbnail ? "/thumbnail?w=320" : ""}`;
  try { return await cacheProtectedMediaResource(url, target, {}, signal, {
    managed: true,
    revalidate: true,
    revision,
    onProgress,
    revisionReader: getCredentialIdentityRevision,
    request: async (send, signal) => await sendWithTransportAuth(url, { targetBaseUrl: base, signal }, async (headers) => await send(headers, signal)),
  }); } catch (error) {
    if (isProtectedMediaDenied(error)) await invalidateDocsMedia(id);
    throw error;
  }
}


/** Fetch on demand to the private cache; offline playback never starts a request. */
export async function docsVideoSource(id: string, online: boolean, signal?: AbortSignal, onProgress?: (progress: MediaCacheProgress) => void): Promise<{ uri: string } | null> {
  const uri = await docsMediaUri(id, online, false, signal, onProgress);
  return uri ? { uri } : null;
}

/** Discard a particular attachment after an authoritative 401/403/404. */
export async function invalidateDocsMedia(id: string): Promise<void> {
  if (!FileSystem.cacheDirectory) return;
  const { revision, storageIdentity } = await captureMediaStorageIdentity();
  const prefix = `${storageIdentity}:${id}:`;
  const keys = await Promise.all(["thumbnail-320", "original"].map((variant) =>
    Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, prefix + variant)));
  await withManagedMediaLock(async () => {
    if (await getCredentialIdentityRevision() !== revision) throw new Error("認証状態が変更されました");
    for (const key of keys) await FileSystem.deleteAsync(`${FileSystem.cacheDirectory}docs-${key}`, { idempotent: true });
  });
}
