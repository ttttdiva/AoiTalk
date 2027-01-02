import AsyncStorage from "@react-native-async-storage/async-storage";
import * as Crypto from "expo-crypto";

const KEY = "media-cache-settings-v1";
const listeners = new Set<() => void>();
export function subscribeMediaCacheSettings(listener: () => void): () => void { listeners.add(listener); return () => { listeners.delete(listener); }; }
const GIB = 1024 ** 3;
export const MEDIA_CACHE_LIMITS = [2, 5, 10, 20, 0] as const;
export type MediaSettingsScope = { server: string; userId: string };
export type MediaCacheSettings = { maxBytes: number; autoPhotos: boolean; autoVideos: boolean };
export const DEFAULT_MEDIA_CACHE_SETTINGS: MediaCacheSettings = { maxBytes: 5 * GIB, autoPhotos: false, autoVideos: false };

async function scopeKey(scope: MediaSettingsScope): Promise<string> {
  if (!scope.server || !scope.userId) throw new Error("アカウントを確認できません");
  return Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, JSON.stringify([scope.server, scope.userId]));
}
export async function getMediaCacheSettings(scope?: MediaSettingsScope): Promise<MediaCacheSettings> {
  const raw = await AsyncStorage.getItem(KEY);
  let maxBytes = DEFAULT_MEDIA_CACHE_SETTINGS.maxBytes;
  try {
    const value = raw ? JSON.parse(raw) as { limitGb?: unknown } : {};
    const limit = MEDIA_CACHE_LIMITS.find((entry) => entry === value.limitGb);
    if (limit !== undefined) maxBytes = limit === 0 ? Infinity : limit * GIB;
  } catch { /* Use the safe default. */ }
  if (!scope) return { maxBytes, autoPhotos: false, autoVideos: false };
  try {
    const value = JSON.parse((await AsyncStorage.getItem(`${KEY}-scope-${await scopeKey(scope)}`)) ?? "{}");
    return { maxBytes, autoPhotos: value.autoPhotos === true, autoVideos: value.autoVideos === true };
  } catch { return { maxBytes, autoPhotos: false, autoVideos: false }; }
}
export async function saveMediaCacheSettings(settings: MediaCacheSettings, scope: MediaSettingsScope): Promise<void> {
  const previous = await getMediaCacheSettings(scope);
  const limitGb = settings.maxBytes === Infinity ? 0 : settings.maxBytes / GIB;
  if (!MEDIA_CACHE_LIMITS.some((value) => value === limitGb)) throw new Error("無効なキャッシュ上限です");
  await AsyncStorage.setItem(KEY, JSON.stringify({ limitGb }));
  await AsyncStorage.setItem(`${KEY}-scope-${await scopeKey(scope)}`, JSON.stringify({ autoPhotos: settings.autoPhotos, autoVideos: settings.autoVideos }));
  if (previous.autoPhotos !== settings.autoPhotos || previous.autoVideos !== settings.autoVideos) {
    await saveAutoMediaScan(scope, { startedAt: 0 });
  }
  listeners.forEach((listener) => listener());
}
export function isAutoMediaScanDue(startedAt: number, now: number): boolean {
  return startedAt <= 0 || now - startedAt >= 60 * 60 * 1000;
}
export async function readAutoMediaScan(scope: MediaSettingsScope): Promise<{ startedAt: number; cursor?: string }> {
  try {
    const value = JSON.parse((await AsyncStorage.getItem(`${KEY}-scan-${await scopeKey(scope)}`)) ?? "{}");
    return { startedAt: typeof value.startedAt === "number" ? value.startedAt : 0, cursor: typeof value.cursor === "string" ? value.cursor : undefined };
  } catch { return { startedAt: 0 }; }
}
export async function saveAutoMediaScan(scope: MediaSettingsScope, value: { startedAt: number; cursor?: string }): Promise<void> {
  await AsyncStorage.setItem(`${KEY}-scan-${await scopeKey(scope)}`, JSON.stringify(value));
}
