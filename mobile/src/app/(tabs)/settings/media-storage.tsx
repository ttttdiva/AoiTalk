import React, { useEffect, useRef, useState } from "react";
import { View } from "react-native";
import { Button, RadioButton, Switch, Text, useTheme } from "react-native-paper";
import { useAuth } from "../../../contexts/AuthContext";
import { readAuthActor, subscribeAuthScope } from "../../../lib/auth";
import { subscribeNetworkEndpointRouting } from "../../../lib/connection-routing";
import { captureAlbumScope } from "../../../lib/album-api";
import { ScreenShell } from "../../../components/screen-primitives";
import { clearManagedMediaCache, trimManagedMediaCache } from "../../../lib/managed-media-cache";
import { downloadAlbumMedia, type MediaDownloadProgress } from "../../../lib/media-bulk-download";
import { DEFAULT_MEDIA_CACHE_SETTINGS, getMediaCacheSettings, MEDIA_CACHE_LIMITS, saveMediaCacheSettings, type MediaCacheSettings } from "../../../lib/media-cache-settings";

export default function MediaStorageSettingsScreen() {
  const { user, authServerFingerprint } = useAuth();
  const { colors } = useTheme();
  const [settingsScope, setSettingsScope] = useState<{ server: string; userId: string } | null>(null);
  const [settings, setSettings] = useState<MediaCacheSettings>(DEFAULT_MEDIA_CACHE_SETTINGS);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<MediaDownloadProgress | null>(null);
  const [message, setMessage] = useState("");
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    let active = true;
    let generation = 0;
    const load = async () => {
      const current = ++generation;
      controller.current?.abort();
      controller.current = null;
      setProgress(null);
      setBusy(false);
      setMessage("");
      setSettingsScope(null);
      setSettings(DEFAULT_MEDIA_CACHE_SETTINGS);
      if (!user?.user_id) return;
      const albumScope = await captureAlbumScope();
      if (authServerFingerprint && albumScope.server !== authServerFingerprint) throw new Error("接続先が変更されました");
      const actor = (await readAuthActor()).actor;
      if (!actor || actor.user_id !== user.user_id || actor.serverFingerprint !== albumScope.server) throw new Error("アカウントが変更されました");
      const scope = { server: albumScope.server, userId: user.user_id };
      const value = await getMediaCacheSettings(scope);
      if (active && current === generation) { setSettingsScope(scope); setSettings(value); }
    };
    const refresh = () => { void load().catch(() => { if (active) setMessage("設定を読み込めませんでした"); }); };
    const removeAuth = subscribeAuthScope(refresh);
    const removeRouting = subscribeNetworkEndpointRouting(refresh);
    refresh();
    return () => { active = false; controller.current?.abort(); removeAuth(); removeRouting(); };
  }, [user?.user_id, authServerFingerprint]);
  const update = async (patch: Partial<MediaCacheSettings>) => {
    if (!settingsScope) return;
    const next = { ...settings, ...patch };
    setBusy(true);
    try { await saveMediaCacheSettings(next, settingsScope); setSettings(next); if (patch.maxBytes !== undefined) await trimManagedMediaCache(); setMessage(""); }
    catch { setMessage("設定を保存できませんでした"); }
    finally { setBusy(false); }
  };
  const download = async (photos: boolean, videos: boolean) => {
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true);
    setProgress(null);
    setMessage("");
    try {
      const result = await downloadAlbumMedia({ photos, videos }, abort.signal, (next) => {
        if (controller.current === abort && !abort.signal.aborted) setProgress(next);
      });
      if (controller.current !== abort) return;
      setMessage(result.failed ? `${result.failed} 件を取得できませんでした。再実行で再試行できます。容量上限に応じて古いキャッシュは削除されます。` : "取得処理が完了しました。容量上限に応じて古いキャッシュは削除されます。");
    } catch {
      if (controller.current === abort) setMessage(abort.signal.aborted ? "ダウンロードを中止しました" : "ダウンロードできませんでした。再実行してください。");
    } finally {
      if (controller.current === abort) {
        controller.current = null;
        setBusy(false);
      }
    }
  };
  const clear = async () => {
    setBusy(true); setMessage("");
    try { await clearManagedMediaCache(); setMessage("キャッシュを削除しました"); }
    catch { setMessage("キャッシュを削除できませんでした"); }
    finally { setBusy(false); }
  };
  const disabled = busy || !settingsScope;
  const row = { flexDirection: "row", alignItems: "center", justifyContent: "space-between" } as const;
  return <ScreenShell scroll style={{ flex: 1, backgroundColor: colors.background }} contentContainerStyle={{ padding: 16, gap: 12 }}>
    <Text variant="titleSmall">写真・動画の自動ダウンロード</Text>
    <View style={row}><Text>写真</Text><Switch accessibilityLabel="写真を自動ダウンロード" value={settings.autoPhotos} disabled={disabled} onValueChange={(autoPhotos) => void update({ autoPhotos })} /></View>
    <View style={row}><Text>動画</Text><Switch accessibilityLabel="動画を自動ダウンロード" value={settings.autoVideos} disabled={disabled} onValueChange={(autoVideos) => void update({ autoVideos })} /></View>
    <Text variant="titleSmall">キャッシュ上限</Text>
    <RadioButton.Group value={String(settings.maxBytes === Infinity ? 0 : settings.maxBytes / 1024 ** 3)} onValueChange={(value) => void update({ maxBytes: value === "0" ? Infinity : Number(value) * 1024 ** 3 })}>
      {MEDIA_CACHE_LIMITS.map((limit) => <RadioButton.Item key={limit} label={limit ? `${limit} GB` : "無制限"} value={String(limit)} disabled={disabled} />)}
    </RadioButton.Group>
    <Button disabled={disabled} onPress={() => void download(true, false)}>写真を一括ダウンロード</Button>
    <Button disabled={disabled} onPress={() => void download(false, true)}>動画を一括ダウンロード</Button>
    {controller.current ? <Button onPress={() => controller.current?.abort()}>中止</Button> : null}
    <Button disabled={disabled} onPress={() => void clear()}>キャッシュを削除</Button>
    {progress ? <Text>対象 {progress.scanned} 件・処理成功 {progress.completed} 件・失敗 {progress.failed} 件{progress.current ? ` / ${progress.current}` : ""}</Text> : null}
    {message ? <Text accessibilityLiveRegion="polite">{message}</Text> : null}
  </ScreenShell>;
}
