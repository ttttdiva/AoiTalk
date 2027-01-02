import { albumApi, albumCachedOriginalUri, captureAlbumScope, type AlbumScope } from "./album-api";
import { albumAccessDenied, albumDownloadPageKey, beginAlbumOnlineRead, invalidateAlbumOffline, writeAlbumOffline } from "./album-offline";

export type MediaDownloadSelection = { photos: boolean; videos: boolean };
export type MediaDownloadProgress = { completed: number; failed: number; scanned: number; current?: string; nextCursor?: string };

/** Enumerate one bounded page at a time; media bytes never enter Docs metadata sync. */
export async function downloadAlbumMedia(selection: MediaDownloadSelection, signal: AbortSignal, onProgress?: (value: MediaDownloadProgress) => void, options: { scope?: AlbumScope; cursor?: string; maxPages?: number } = {}): Promise<MediaDownloadProgress> {
  const progress: MediaDownloadProgress = { completed: 0, failed: 0, scanned: 0 };
  const scope = options.scope ?? await captureAlbumScope();
  const authorization = await beginAlbumOnlineRead(scope);
  let cursor: string | undefined = options.cursor;
  let pages = 0;
  const cursors = new Set<string>();
  do {
    if (cursors.size >= 10000) throw new Error("一覧の取得上限に達しました");
    if (signal.aborted) throw Object.assign(new Error("ダウンロードを中止しました"), { name: "AbortError" });
    const page = await albumApi.media(scope, null, { limit: "50", cursor }, signal).catch(async (error: unknown) => {
      if (albumAccessDenied(error)) await invalidateAlbumOffline(scope);
      throw error;
    });
    const denied = new Set<string>();
    for (const item of page.items) {
      if (signal.aborted) throw Object.assign(new Error("ダウンロードを中止しました"), { name: "AbortError" });
      const selected = item.mime_type.startsWith("image/") ? selection.photos : item.mime_type.startsWith("video/") && selection.videos;
      if (!selected) continue;
      progress.scanned++;
      progress.current = item.filename;
      onProgress?.({ ...progress });
      try {
        await albumCachedOriginalUri(scope, item, signal);
        if (signal.aborted) throw Object.assign(new Error("ダウンロードを中止しました"), { name: "AbortError" });
        progress.completed++;
      }
      catch (error) {
        if (signal.aborted) throw error;
        if (albumAccessDenied(error)) denied.add(item.id);
        progress.failed++;
      }
      onProgress?.({ ...progress });
    }
    if (denied.size) await invalidateAlbumOffline(scope);
    else await writeAlbumOffline(scope, albumDownloadPageKey(cursor), page, authorization).catch(() => {});
    pages++;
    cursor = page.next_cursor ?? undefined;
    if (cursor && cursors.has(cursor)) throw new Error("一覧のカーソルが循環しています");
    if (cursor) cursors.add(cursor);
    if (cursor && options.maxPages && pages >= options.maxPages) break;
  } while (cursor);
  if (cursor) progress.nextCursor = cursor;
  delete progress.current;
  onProgress?.({ ...progress });
  return progress;
}
