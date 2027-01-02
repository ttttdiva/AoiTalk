import AsyncStorage from "@react-native-async-storage/async-storage";
import * as FileSystem from "expo-file-system/legacy";
import { getMediaCacheSettings } from "./media-cache-settings";

const ACCESS_KEY = "managed-media-cache-access-v1";
const RESERVE_BYTES = 16 * 1024 * 1024;
type Entry = { uri: string; size: number; accessed: number };
let queue: Promise<unknown> = Promise.resolve();
const pinned = new Map<string, number>();

/** Keep an open native player or image source out of automatic eviction. */
export function pinManagedMedia(uri: string): () => void {
  pinned.set(uri, (pinned.get(uri) ?? 0) + 1);
  let released = false;
  return () => {
    if (released) return;
    released = true;
    const remaining = (pinned.get(uri) ?? 1) - 1;
    if (remaining) pinned.set(uri, remaining);
    else pinned.delete(uri);
  };
}

export function withManagedMediaLock<T>(action: () => Promise<T>): Promise<T> {
  const operation = queue.then(action, action);
  queue = operation.catch(() => undefined);
  return operation;
}

async function accessTimes(): Promise<Record<string, number>> {
  try {
    const value: unknown = JSON.parse((await AsyncStorage.getItem(ACCESS_KEY)) ?? "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, number> : {};
  }
  catch { return {}; }
}

/** Track actual cache reads rather than treating download time as usage. */
export async function touchManagedMedia(uri: string): Promise<void> {
  const times = await accessTimes();
  times[uri] = Date.now();
  await AsyncStorage.setItem(ACCESS_KEY, JSON.stringify(times));
}

async function entries(): Promise<Entry[]> {
  const root = FileSystem.cacheDirectory;
  if (!root) throw new Error("メディアキャッシュを利用できません");
  const times = await accessTimes();
  const names = await FileSystem.readDirectoryAsync(root);
  const uris: string[] = [];
  const stalePartial = async (uri: string) => {
    const info = await FileSystem.getInfoAsync(uri);
    if (info.exists && !info.isDirectory && Date.now() - info.modificationTime * 1000 > 24 * 60 * 60 * 1000)
      await FileSystem.deleteAsync(uri, { idempotent: true });
  };
  for (const name of names) {
    if (/^(?:album|docs|contact-media)-[a-f0-9]+$/i.test(name)) uris.push(root + name);
    else if (/^(?:album|docs|contact-media)-[a-f0-9]+\.[a-z0-9]+-[a-f0-9]+\.partial$/i.test(name)) await stalePartial(root + name);
    else if (/^album-offline-[a-f0-9]+$/i.test(name)) {
      const folder = `${root}${name}/`;
      for (const child of await FileSystem.readDirectoryAsync(folder).catch(() => [])) {
        if (/^[a-f0-9]+$/i.test(child)) uris.push(folder + child);
        else if (/^[a-f0-9]+\.[a-z0-9]+-[a-f0-9]+\.partial$/i.test(child)) await stalePartial(folder + child);
      }
    }
  }
  const infos: (Entry | null)[] = [];
  for (let index = 0; index < uris.length; index += 32) {
    infos.push(...await Promise.all(uris.slice(index, index + 32).map(async (uri) => {
      const info = await FileSystem.getInfoAsync(uri);
      return info.exists && !info.isDirectory
        ? { uri, size: info.size, accessed: times[uri] ?? info.modificationTime * 1000 }
        : null;
    })));
  }
  const present = new Set(infos.filter((entry): entry is Entry => entry !== null).map((entry) => entry.uri));
  let pruned = false;
  for (const uri of Object.keys(times)) if (!present.has(uri)) { delete times[uri]; pruned = true; }
  if (pruned) await AsyncStorage.setItem(ACCESS_KEY, JSON.stringify(times));
  return infos.filter((entry): entry is Entry => entry !== null).sort((a, b) => a.accessed - b.accessed);
}

/** Called with the managed lock held; reserve bytes not yet written to disk. */
export async function createManagedMediaAdmission(protectedUri?: string): Promise<(bytes: number, diskBytes?: number) => Promise<void>> {
  const { maxBytes } = await getMediaCacheSettings();
  const files = await entries();
  let used = files.reduce((sum, file) => sum + file.size, 0);
  return async (bytes, diskBytes = bytes) => {
    if (bytes > maxBytes) throw new Error("メディアキャッシュの容量上限を超えています");
    let free = await FileSystem.getFreeDiskStorageAsync();
    while (files.length && (used + bytes > maxBytes || free < diskBytes + RESERVE_BYTES)) {
      const file = files.shift()!;
      if (file.uri === protectedUri || pinned.has(file.uri)) continue;
      await FileSystem.deleteAsync(file.uri, { idempotent: true });
      used -= file.size;
      free = await FileSystem.getFreeDiskStorageAsync();
    }
    if (used + bytes > maxBytes) throw new Error("メディアキャッシュの容量上限を超えています");
    if (free < diskBytes + RESERVE_BYTES) throw new Error("端末の空き容量が不足しています");
  };
}

export async function admitManagedMedia(bytes: number, protectedUri?: string, diskBytes = bytes): Promise<void> {
  return (await createManagedMediaAdmission(protectedUri))(bytes, diskBytes);
}

export function trimManagedMediaCache(): Promise<void> {
  return withManagedMediaLock(() => admitManagedMedia(0));
}

export function clearManagedMediaCache(): Promise<void> {
  return withManagedMediaLock(async () => {
    const files = await entries();
    if (files.some((file) => pinned.has(file.uri))) throw new Error("再生中のメディアを閉じてからキャッシュを消去してください");
    for (const file of files) await FileSystem.deleteAsync(file.uri, { idempotent: true });
    await AsyncStorage.removeItem(ACCESS_KEY);
  });
}
