import { useEffect } from "react";
import { readAuthActor, subscribeAuthScope } from "../lib/auth";
import { subscribeNetworkEndpointRouting } from "../lib/connection-routing";
import { captureAlbumScope, assertAlbumScope } from "../lib/album-api";
import { downloadAlbumMedia } from "../lib/media-bulk-download";
import { getMediaCacheSettings, isAutoMediaScanDue, readAutoMediaScan, saveAutoMediaScan, subscribeMediaCacheSettings } from "../lib/media-cache-settings";
import { useAuth } from "../contexts/AuthContext";
import { useSyncStatusStore } from "../stores/sync-status";
import { registerSyncV3ProductRuntime, syncV3ProductEngine } from "./engine-control";

/** Auth-bound product entry for the single shared Sync Engine. */
export function SyncV3Lifecycle() {
  const { isLoading, isAuthenticated, reauthRequired, user, authServerFingerprint } = useAuth();

  useEffect(() => registerSyncV3ProductRuntime(), []);

  useEffect(() => {
    if (isLoading) return;
    if (isAuthenticated && !reauthRequired && user?.user_id) {
      syncV3ProductEngine.start(`auth:${user.user_id}`);
    } else {
      void syncV3ProductEngine.stop();
    }
  }, [isAuthenticated, isLoading, reauthRequired, user?.user_id]);

  useEffect(() => {
    if (isLoading || !isAuthenticated || reauthRequired || !user?.user_id) return;
    let active = true;
    let running = false;
    let rerun = false;
    let controller = new AbortController();
    let lastFinishedAt = useSyncStatusStore.getState().lastFinishedAt;
    const run = async () => {
      if (!active || running) return;
      running = true;
      const signal = controller.signal;
      try {
        const albumScope = await captureAlbumScope();
        if (!active || signal.aborted || (authServerFingerprint && albumScope.server !== authServerFingerprint)) return;
        const actor = (await readAuthActor()).actor;
        if (!actor || actor.user_id !== user.user_id || actor.serverFingerprint !== albumScope.server || signal.aborted) return;
        const scope = { server: albumScope.server, userId: user.user_id };
        const settings = await getMediaCacheSettings(scope);
        if (!active || signal.aborted || (!settings.autoPhotos && !settings.autoVideos)) return;
        const scan = await readAutoMediaScan(scope);
        const now = Date.now();
        if (!isAutoMediaScanDue(scan.startedAt, now)) return;
        await assertAlbumScope(albumScope, signal);
        await saveAutoMediaScan(scope, { ...scan, startedAt: now });
        if (!active || signal.aborted) return;
        const result = await downloadAlbumMedia({ photos: settings.autoPhotos, videos: settings.autoVideos }, signal, undefined, { scope: albumScope, cursor: scan.cursor, maxPages: 1 });
        await assertAlbumScope(albumScope, signal);
        if (active && !signal.aborted && result.failed === 0) {
          await saveAutoMediaScan(scope, { startedAt: now, cursor: result.nextCursor });
        }
      } catch { /* Media download failure must not affect metadata synchronization. */ }
      finally { running = false; if (active && rerun) { rerun = false; void run(); } }
    };
    const unsubscribe = useSyncStatusStore.subscribe((state) => {
      if (state.lastFinishedAt && state.lastFinishedAt !== lastFinishedAt) {
        lastFinishedAt = state.lastFinishedAt;
        void run();
      }
    });
    const changed = () => { controller.abort(); controller = new AbortController(); if (running) rerun = true; else void run(); };
    const removeAuth = subscribeAuthScope(changed);
    const removeRouting = subscribeNetworkEndpointRouting(changed);
    const removeSettings = subscribeMediaCacheSettings(changed);
    void run();
    return () => { active = false; controller.abort(); unsubscribe(); removeAuth(); removeRouting(); removeSettings(); };
  }, [isAuthenticated, isLoading, reauthRequired, user?.user_id, authServerFingerprint]);

  return null;
}
