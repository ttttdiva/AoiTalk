import AsyncStorage from "@react-native-async-storage/async-storage";
import * as Crypto from "expo-crypto";
import { assertAlbumScope, type AlbumScope } from "./album-api";
import { useNetworkStore } from "../stores/network";
import { subscribeDocsPermissionReadEpoch } from "../repositories/docs";

const prefix = "album-offline-v1:";
const scopePrefix = (scope: AlbumScope) => `${prefix}${scope.storageIdentity}:`;
export const albumDownloadPageKey = (cursor?: string | null) => ["downloaded-library", cursor ?? null];
let lastPrunedScope: string | null = null;
let queue: Promise<unknown> = Promise.resolve();
let connectionEpoch = 0;
const refreshedScopes = new Map<string, number>();
useNetworkStore.subscribe((current, previous) => {
  if (current.connected && !previous.connected) connectionEpoch += 1;
});
subscribeDocsPermissionReadEpoch(() => { connectionEpoch += 1; });
function locked<T>(action: () => Promise<T>): Promise<T> {
  const result = queue.then(action, action);
  queue = result.catch(() => undefined);
  return result;
}
async function keyFor(scope: AlbumScope, query: unknown) {
  return scopePrefix(scope) + await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, JSON.stringify(query));
}

async function prunePreviousScopes(scope: AlbumScope): Promise<void> {
  const current = scopePrefix(scope);
  if (lastPrunedScope === current) return;
  const stale = (await AsyncStorage.getAllKeys()).filter((key) => key.startsWith(prefix) && !key.startsWith(current));
  await assertAlbumScope(scope);
  if (stale.length) await AsyncStorage.multiRemove(stale);
  lastPrunedScope = current;
}
export function readAlbumOffline<T>(scope: AlbumScope, query: unknown): Promise<T | null> {
  return locked(async () => {
    await assertAlbumScope(scope);
    if (connectionEpoch > 0 && refreshedScopes.get(scope.storageIdentity) !== connectionEpoch) return null;
    await prunePreviousScopes(scope);
    const key = await keyFor(scope, query);
    const raw = await AsyncStorage.getItem(key);
    await assertAlbumScope(scope);
    if (!raw) return null;
    try { return JSON.parse(raw) as T; } catch { return null; }
  });
}
export function beginAlbumOnlineRead(scope: AlbumScope): Promise<number> {
  const epoch = connectionEpoch;
  return locked(async () => {
    await assertAlbumScope(scope);
    if (refreshedScopes.get(scope.storageIdentity) !== epoch) {
      // A successful list can silently omit a revoked item. Never reuse pages
      // from the previous connection after starting a new online refresh.
      const current = scopePrefix(scope);
      const keys = (await AsyncStorage.getAllKeys()).filter((key) => key.startsWith(current));
      if (keys.length) await AsyncStorage.multiRemove(keys);
      refreshedScopes.clear();
      refreshedScopes.set(scope.storageIdentity, epoch);
    }
    return epoch;
  });
}

export function writeAlbumOffline(scope: AlbumScope, query: unknown, value: unknown, epoch: number): Promise<void> {
  return locked(async () => {
    await assertAlbumScope(scope);
    if (epoch !== connectionEpoch || refreshedScopes.get(scope.storageIdentity) !== epoch) return;
    await prunePreviousScopes(scope);
    await assertAlbumScope(scope);
    await AsyncStorage.setItem(await keyFor(scope, query), JSON.stringify(value));
    try { await assertAlbumScope(scope); } catch (error) {
      await AsyncStorage.removeItem(await keyFor(scope, query));
      throw error;
    }
  });
}
export function invalidateAlbumOffline(scope: AlbumScope): Promise<void> {
  return locked(async () => {
    const current = scopePrefix(scope);
    const keys = (await AsyncStorage.getAllKeys()).filter((key) => key.startsWith(current));
    if (keys.length) await AsyncStorage.multiRemove(keys);
    refreshedScopes.delete(scope.storageIdentity);
  });
}
export function albumAccessDenied(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status;
  return status === 401 || status === 403 || status === 404 || (error instanceof Error && /\bHTTP (401|403|404)\b/.test(error.message));
}
