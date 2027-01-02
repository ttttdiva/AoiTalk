import * as Crypto from "expo-crypto";
import * as FileSystem from "expo-file-system/legacy";
import type { components } from "../types/api-types.gen";
import {
  fetchApiForAuthScopeAtServer,
  getBaseUrl,
  getConfiguredApiServerFingerprint,
  getCredentialIdentityRevision,
} from "./api-client";
import { getTokenAuthScope, getTokenSnapshot } from "./auth";
import { cacheProtectedMediaResource, isProtectedMediaDenied, type MediaCacheProgress } from "./media-cache";
import { touchManagedMedia, withManagedMediaLock } from "./managed-media-cache";
import { captureMediaStorageIdentity } from "./media-storage-identity";
import { nativeMultipartUpload, type NativeMultipartFile } from "./native-multipart";
import { sendWithTransportAuth } from "./transport-auth";

export type AlbumItem = components["schemas"]["AlbumItem"];
export type AlbumPage = components["schemas"]["AlbumPage"];
export type AlbumMediaPage = components["schemas"]["MediaPage"];
export type AlbumEdit = components["schemas"]["AlbumEdit"];
export type AlbumScope = { server: string; auth: string; revision: string; storageIdentity: string };
export async function captureAlbumScope(): Promise<AlbumScope> {
  return captureMediaStorageIdentity();
}
export async function assertAlbumScope(scope: AlbumScope, signal?: AbortSignal) {
  const [server, snapshot, revision] = await Promise.all([getConfiguredApiServerFingerprint(), getTokenSnapshot(), getCredentialIdentityRevision()]);
  if (
    signal?.aborted ||
    server !== scope.server ||
    getTokenAuthScope(snapshot.token) !== scope.auth ||
    revision !== scope.revision
  )
    throw new Error("接続先またはログイン状態が変更されました。再読込してください。");
}
async function request<T>(scope: AlbumScope, path: string, init: RequestInit = {}): Promise<T> {
  await assertAlbumScope(scope, init.signal ?? undefined);
  const value = await fetchApiForAuthScopeAtServer<T>(scope.auth, scope.server, path, init);
  await assertAlbumScope(scope, init.signal ?? undefined);
  return value;
}
const nodePath = (id: string) => `/api/docs/nodes/${encodeURIComponent(id)}/album-media`;
const itemPath = (id: string) => `/api/docs/album-media/${encodeURIComponent(id)}`;
export type AlbumQuery = Record<string, string | string[] | boolean | undefined>;
export function albumQuery(values: AlbumQuery): string {
  const p = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (Array.isArray(value)) value.forEach((entry) => { if (entry) p.append(key, entry); });
    else if (value !== undefined && value !== "" && value !== false) p.set(key, String(value));
  });
  const q = p.toString();
  return q ? `?${q}` : "";
}
export const albumApi = {
  albums: (scope: AlbumScope, filters: AlbumQuery = {}) =>
    request<AlbumPage>(scope, `/api/docs/albums${albumQuery(filters)}`),
  tags: (scope: AlbumScope, nodeId: string | null, signal: AbortSignal) =>
    request<components["schemas"]["AlbumTagSuggestions"]>(scope, `/api/docs/album-media/tags${albumQuery({ node_id: nodeId ?? undefined })}`, { signal }),
  media: (
    scope: AlbumScope,
    nodeId: string | null,
    filters: AlbumQuery,
    signal: AbortSignal,
  ) =>
    request<AlbumMediaPage>(
      scope,
      `${nodeId ? nodePath(nodeId) : "/api/docs/album-media"}${albumQuery(filters)}`,
      { signal },
    ),
  suggestTags: (scope: AlbumScope, id: string, signal: AbortSignal) =>
    request<components["schemas"]["AlbumTagSuggestions"]>(scope, `${itemPath(id)}/suggest-tags`, {
      method: "POST",
      signal,
    }),
  edit: (scope: AlbumScope, id: string, body: AlbumEdit, signal: AbortSignal) =>
    request<AlbumItem>(scope, itemPath(id), { method: "PATCH", body: JSON.stringify(body), signal }),
  cover: (scope: AlbumScope, nodeId: string, itemId: string | null, signal: AbortSignal) =>
    request<components["schemas"]["CoverInput"]>(
      scope,
      `/api/docs/nodes/${encodeURIComponent(nodeId)}/album-cover`,
      {
        method: "PUT",
        body: JSON.stringify({ item_id: itemId }),
        signal,
      },
    ),
  remove: (scope: AlbumScope, id: string, signal: AbortSignal) =>
    request(scope, itemPath(id), { method: "DELETE", signal }),
  async upload(scope: AlbumScope, nodeId: string, file: NativeMultipartFile, signal: AbortSignal) {
    await assertAlbumScope(scope, signal);
    const base = await getBaseUrl();
    await assertAlbumScope(scope, signal);
    const url = base + nodePath(nodeId);
    const response = await sendWithTransportAuth(
      url,
      { primaryBaseUrl: scope.server, targetBaseUrl: base, identityRevision: scope.revision, signal },
      (headers) => nativeMultipartUpload({ url, headers, file, signal }),
    );
    await assertAlbumScope(scope, signal);
    if (!response.ok) {
      if (response.status === 413) throw new Error("20 MiB を超えるファイルは保存できません。");
      if (response.status === 422) {
        const body = await response.json<{ detail?: unknown }>().catch(() => null);
        if (typeof body?.detail === "string") throw new Error(body.detail);
      }
      throw new Error(`ファイルを保存できませんでした (${response.status})`);
    }
    return response.json<components["schemas"]["UploadResult"]>();
  },
};
export function safeAlbumFilename(name: string): string {
  const clean = name.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").replace(/^\.+$/, "photo") || "photo";
  if (clean.length <= 180) return clean;
  const dot = clean.lastIndexOf(".");
  const extension = dot > 0 && clean.length - dot <= 20 ? clean.slice(dot) : "";
  return clean.slice(0, 180 - extension.length) + extension;
}
export async function discardAlbumThumb(scope: AlbumScope, item: AlbumItem): Promise<void> {
  if (!FileSystem.cacheDirectory) return;
  await assertAlbumScope(scope);
  const hash = await Crypto.digestStringAsync(
    Crypto.CryptoDigestAlgorithm.SHA256,
    `${scope.storageIdentity}\n${item.id}\nthumb`,
  );
  await assertAlbumScope(scope);
  await withManagedMediaLock(async () => {
    await assertAlbumScope(scope);
    await FileSystem.deleteAsync(`${FileSystem.cacheDirectory}album-${hash}`, { idempotent: true });
  });
}

/** Let the native player request byte ranges with the captured account's credentials. */
export async function albumVideoSource(
  scope: AlbumScope,
  item: AlbumItem,
  signal: AbortSignal,
): Promise<{ uri: string; headers: Record<string, string> }> {
  await assertAlbumScope(scope, signal);
  const base = await getBaseUrl();
  await assertAlbumScope(scope, signal);
  const uri = `${base}${itemPath(item.id)}/file/preview`;
  const source = await sendWithTransportAuth(
    uri,
    { primaryBaseUrl: scope.server, targetBaseUrl: base, identityRevision: scope.revision, signal },
    (headers) => ({ uri, headers }),
  );
  await assertAlbumScope(scope, signal);
  return source;
}
export async function albumMediaUri(
  scope: AlbumScope,
  item: AlbumItem,
  variant: "original" | "preview" | "thumb",
  signal: AbortSignal,
): Promise<string> {
  if (!FileSystem.cacheDirectory) throw new Error("画像キャッシュを利用できません");
  await assertAlbumScope(scope, signal);
  const hash = await Crypto.digestStringAsync(
    Crypto.CryptoDigestAlgorithm.SHA256,
    `${scope.storageIdentity}\n${item.id}\n${variant}`,
  );
  let target = `${FileSystem.cacheDirectory}album-${hash}`;
  if (variant === "original") {
    const folder = `${target}-${Crypto.randomUUID()}/`;
    await FileSystem.makeDirectoryAsync(folder, { intermediates: true });
    const safeName = safeAlbumFilename(item.filename);
    target = folder + encodeURIComponent(safeName);
  }
  try {
    const base = await getBaseUrl();
    await assertAlbumScope(scope, signal);
    const url = `${base}${itemPath(item.id)}/file/${variant}`;
    const uri = await cacheProtectedMediaResource(url, target, {}, signal, {
      managed: variant !== "original",
      revalidate: variant !== "original",
      revision: scope.revision,
      revisionReader: getCredentialIdentityRevision,
      request: async (send, requestSignal) =>
        await sendWithTransportAuth(
          url,
          {
            primaryBaseUrl: scope.server,
            targetBaseUrl: base,
            identityRevision: scope.revision,
            signal: requestSignal,
          },
          (headers) => send(headers, requestSignal),
        ),
    });
    await assertAlbumScope(scope, signal);
    return uri;
  } catch (error) {
    if (variant === "original") await discardSharedAlbumOriginal(target);
    if (isProtectedMediaDenied(error)) await invalidateAlbumCachedMedia(scope, item);
    throw error;
  }
}

/** Return an existing scoped thumbnail without initiating a network request. */
export async function albumFindCachedThumbUri(scope: AlbumScope, item: AlbumItem, signal: AbortSignal): Promise<string | null> {
  return albumFindCachedVariantUri(scope, item, "thumb", signal);
}

export async function albumFindCachedPreviewUri(scope: AlbumScope, item: AlbumItem, signal: AbortSignal): Promise<string | null> {
  return albumFindCachedVariantUri(scope, item, "preview", signal);
}

async function albumFindCachedVariantUri(scope: AlbumScope, item: AlbumItem, variant: "thumb" | "preview", signal: AbortSignal): Promise<string | null> {
  if (!FileSystem.cacheDirectory) return null;
  await assertAlbumScope(scope, signal);
  const hash = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256,
    `${scope.storageIdentity}\n${item.id}\n${variant}`);
  const uri = `${FileSystem.cacheDirectory}album-${hash}`;
  return withManagedMediaLock(async () => {
    const info = await FileSystem.getInfoAsync(uri);
    await assertAlbumScope(scope, signal);
    if (!info.exists || info.isDirectory) return null;
    await touchManagedMedia(uri);
    await assertAlbumScope(scope, signal);
    return uri;
  });
}

/** A private, credential-scoped original for explicit offline use. */
async function albumOfflineDirectory(scope: AlbumScope): Promise<string> {
  if (!FileSystem.cacheDirectory) throw new Error("画像キャッシュを利用できません");
  const hash = await Crypto.digestStringAsync(
    Crypto.CryptoDigestAlgorithm.SHA256,
    scope.storageIdentity,
  );
  return `${FileSystem.cacheDirectory}album-offline-${hash}/`;
}

export async function albumFindCachedOriginalUri(
  scope: AlbumScope,
  item: AlbumItem,
  signal: AbortSignal,
): Promise<string | null> {
  return withManagedMediaLock(async () => {
    await assertAlbumScope(scope, signal);
    const folder = await albumOfflineDirectory(scope);
    const hash = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, item.id);
    const uri = `${folder}${hash}`;
    const info = await FileSystem.getInfoAsync(uri);
    await assertAlbumScope(scope, signal);
    if (!info.exists || info.isDirectory) return null;
    await touchManagedMedia(uri);
    await assertAlbumScope(scope, signal);
    return uri;
  });
}

export async function albumCachedOriginalUri(
  scope: AlbumScope,
  item: AlbumItem,
  signal: AbortSignal,
  onProgress?: (progress: MediaCacheProgress) => void,
): Promise<string> {
  await assertAlbumScope(scope, signal);
  const folder = await albumOfflineDirectory(scope);
  const hash = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, item.id);
  await assertAlbumScope(scope, signal);
  await FileSystem.makeDirectoryAsync(folder, { intermediates: true });
  const base = await getBaseUrl();
  await assertAlbumScope(scope, signal);
  const url = `${base}${itemPath(item.id)}/file/original`;
  let uri: string;
  try { uri = await cacheProtectedMediaResource(url, `${folder}${hash}`, {}, signal, {
    managed: true,
    revalidate: true,
    revision: scope.revision,
    revisionReader: getCredentialIdentityRevision,
    onProgress,
    request: async (send, requestSignal) => await sendWithTransportAuth(
      url,
      { primaryBaseUrl: scope.server, targetBaseUrl: base, identityRevision: scope.revision, signal: requestSignal },
      (headers) => send(headers, requestSignal),
    ),
  }); } catch (error) {
    if (isProtectedMediaDenied(error)) await invalidateAlbumCachedMedia(scope, item);
    throw error;
  }
  await assertAlbumScope(scope, signal);
  return uri;
}

export async function clearAlbumMediaCache(scope: AlbumScope): Promise<void> {
  return withManagedMediaLock(async () => {
  await assertAlbumScope(scope);
  const folder = await albumOfflineDirectory(scope);
  await assertAlbumScope(scope);
  await FileSystem.deleteAsync(folder, { idempotent: true });
  });
}

/** Call only after the server reports a definitive access denial or deletion. */
export async function invalidateAlbumCachedMedia(scope: AlbumScope, item: AlbumItem): Promise<void> {
  if (!FileSystem.cacheDirectory) return;
  await withManagedMediaLock(async () => {
    await assertAlbumScope(scope);
    const folder = await albumOfflineDirectory(scope);
    const originalHash = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, item.id);
    const variants = await Promise.all((["thumb", "preview"] as const).map((variant) =>
      Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256,
        `${scope.storageIdentity}\n${item.id}\n${variant}`)));
    await assertAlbumScope(scope);
    for (const uri of [`${folder}${originalHash}`, ...variants.map((hash) => `${FileSystem.cacheDirectory}album-${hash}`)])
      await FileSystem.deleteAsync(uri, { idempotent: true });
  });
}

/** Remove only this share operation's unique cache directory. */
export async function discardSharedAlbumOriginal(uri: string): Promise<void> {
  if (!FileSystem.cacheDirectory) return;
  const prefix = `${FileSystem.cacheDirectory}album-`;
  if (!uri.startsWith(prefix)) return;
  const rest = uri.slice(prefix.length);
  const slash = rest.indexOf("/");
  if (
    slash < 0 ||
    !/^[a-f0-9]+-[a-f0-9-]{36}$/i.test(rest.slice(0, slash)) ||
    rest.slice(slash + 1).includes("/")
  )
    return;
  await FileSystem.deleteAsync(`${prefix}${rest.slice(0, slash)}/`, { idempotent: true }).catch(
    () => {},
  );
}
