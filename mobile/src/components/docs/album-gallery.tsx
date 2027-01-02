import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Alert, Image, Modal, Pressable, ScrollView, View } from "react-native";
import { ActivityIndicator, Button, Chip, Icon, SegmentedButtons, Surface, Switch, Text, TextInput, useTheme } from "react-native-paper";
import * as DocumentPicker from "expo-document-picker";
import * as Sharing from "expo-sharing";
import { ResizeMode, Video } from "expo-av";
import * as FileSystem from "expo-file-system/legacy";
import { router, useFocusEffect } from "expo-router";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";
import {
  albumApi,
  albumMediaUri,
  albumCachedOriginalUri,
  albumFindCachedOriginalUri,
  albumFindCachedThumbUri,
  albumFindCachedPreviewUri,
  invalidateAlbumCachedMedia,
  assertAlbumScope,
  captureAlbumScope,
  discardSharedAlbumOriginal,
  discardAlbumThumb,
  type AlbumItem,
  type AlbumPage,
  type AlbumScope,
} from "../../lib/album-api";
import { albumAccessDenied, albumDownloadPageKey, beginAlbumOnlineRead, invalidateAlbumOffline, readAlbumOffline, writeAlbumOffline } from "../../lib/album-offline";
import { getAuthPrincipalRevision, getAuthScopeRevision, subscribeAuthScope } from "../../lib/auth";
import { pinManagedMedia } from "../../lib/managed-media-cache";
import { getDocsCanonicalReadEpoch, getDocsPermissionReadEpoch, subscribeDocsPermissionReadEpoch } from "../../repositories/docs";
import { useNetworkStore } from "../../stores/network";
import { ZoomableImage } from "../../features/files/zoomable-image";

function PhotoImage({ item, scope, online }: { item: AlbumItem; scope: AlbumScope; online: boolean }) {
  const { colors } = useTheme();
  const [uri, setUri] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const c = new AbortController();
    setUri(null);
    setFailed(false);
    void (online ? albumMediaUri(scope, item, "thumb", c.signal) : albumFindCachedThumbUri(scope, item, c.signal))
      .then((value) => { if (!c.signal.aborted) { setUri(value); if (!value) setFailed(true); } })
      .catch((e: unknown) => {
        if (albumAccessDenied(e)) { void invalidateAlbumOffline(scope); void invalidateAlbumCachedMedia(scope, item); }
        if (!c.signal.aborted) setFailed(true);
      });
    return () => c.abort();
  }, [scope, item.id, retry, online]);
  return uri && !failed ? (
    <Image
      source={{ uri }}
      onError={() => setFailed(true)}
      resizeMode="cover"
      style={{ width: "100%", aspectRatio: 1, borderRadius: 8 }}
      accessibilityLabel={item.filename}
    />
  ) : (
    <View accessibilityLabel={failed ? "画像を表示できません" : "画像を取得中"} style={{ width: "100%", aspectRatio: 1, borderRadius: 8, backgroundColor: colors.surfaceVariant, alignItems: "center", justifyContent: "center" }}>
      {failed ? <Button compact onPress={(event) => { event.stopPropagation(); void (async () => { try { if (uri) await discardAlbumThumb(scope, item); setRetry((n) => n + 1); } catch { setFailed(true); } })(); }}>画像を再試行</Button> : <ActivityIndicator size="small" />}
    </View>
  );
}

type AlbumSummary = AlbumPage["items"][number];
function mediaReadEpoch(online: boolean): number {
  // Offline reads still depend on every local permission fence.
  return online ? getDocsCanonicalReadEpoch() : getDocsPermissionReadEpoch();
}
function useMediaReadEpoch(online: boolean): number {
  const snapshot = useCallback(() => mediaReadEpoch(online), [online]);
  return useSyncExternalStore(subscribeDocsPermissionReadEpoch, snapshot, snapshot);
}
function AlbumBrowserContent({ onOpen, onSelectAlbum, initialMode }: { onOpen: (id: string) => void; onSelectAlbum?: (album: AlbumSummary) => void; initialMode: "photos" | "albums" }) {
  const { colors } = useTheme();
  const online = Boolean(useNetworkStore((s) => s.connected ?? s.online));
  const revision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const epoch = useMediaReadEpoch(online);
  const [scope, setScope] = useState<AlbumScope | null>(null);
  const authorization = useRef(-1);
  const [loaded, setLoaded] = useState<{ epoch: number; revision: number; online: boolean; page: AlbumPage } | null>(null);
  const page = loaded?.epoch === epoch && loaded.revision === revision && loaded.online === online ? loaded.page : null;
  const requestGeneration = useRef(0);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [all, setAll] = useState(initialMode === "photos");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<Sort>("date_desc");
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [tagOptions, setTagOptions] = useState<string[]>([]);
  const [tagError, setTagError] = useState(false);
  const [showTags, setShowTags] = useState(false);
  const toggleTag = (tag: string) => setSelectedTags((old) => old.includes(tag) ? old.filter((t) => t !== tag) : [...old, tag]);
  useEffect(() => {
    let active = true;
    const generation = ++requestGeneration.current;
    const controller = new AbortController();
    setScope(null);
    setLoaded(null);
    setError("");
    setTagError(false);
    setTagOptions([]);
    if (!all)
      void captureAlbumScope()
        .then(async (s) => {
          const query = ["albums", search, sort, selectedTags];
          if (!online) {
            const p = await readAlbumOffline<AlbumPage>(s, query);
            if (active) { setScope(s); setLoaded(p ? { epoch, revision, online, page: { ...p, next_cursor: null } } : null); }
            return;
          }
          const authorizedEpoch = await beginAlbumOnlineRead(s);
          // Album covers should not wait for a potentially large tag catalog.
          void albumApi.tags(s, null, controller.signal)
            .then((candidates) => { if (active) setTagOptions(candidates.tags); })
            .catch(() => { if (active) setTagError(true); });
          const p = await albumApi.albums(s, { q: search, sort, tags: selectedTags })
            .catch(async (e) => { if (albumAccessDenied(e)) await invalidateAlbumOffline(s); throw e; });
          if (active) {
            authorization.current = authorizedEpoch;
            void writeAlbumOffline(s, query, p, authorizedEpoch).catch(() => {});
            setScope(s);
            setLoaded({ epoch, revision, online, page: p });
          }
        })
        .catch((e: unknown) => {
          if (active) setError(e instanceof Error ? e.message : "アルバムを取得できませんでした");
        });
    return () => {
      active = false;
      controller.abort();
      if (requestGeneration.current === generation) requestGeneration.current += 1;
    };
  }, [online, revision, epoch, retry, all, search, sort, selectedTags]);
  const mode = all ? "photos" : "albums";
  return (
    <View style={{ gap: 12 }}>
      <SegmentedButtons
        density="small"
        value={mode}
        onValueChange={(value) => setAll(value === "photos")}
        buttons={[
          { value: "albums", label: "アルバム", icon: "folder-multiple-image" },
          { value: "photos", label: "すべての写真", icon: "image-multiple-outline" },
        ]}
      />
      {all ? <AlbumGallery nodeId={null} canEdit={false} hideTitle /> : <>
      <TextInput dense accessibilityLabel="アルバムを検索" label="アルバムを検索" value={query} onChangeText={setQuery} onSubmitEditing={() => setSearch(query)} right={<TextInput.Icon icon="magnify" onPress={() => setSearch(query)} />} />
      <SortControls value={sort} onChange={setSort} />
      <Button compact icon={showTags ? "chevron-up" : "filter-variant"} onPress={() => setShowTags((value) => !value)}>
        タグで絞り込む{selectedTags.length ? ` (${selectedTags.length})` : ""}
      </Button>
      {showTags ? <>
        {tagError ? <Button compact onPress={() => setRetry((n) => n + 1)}>タグ候補を再取得</Button> : null}
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 4 }}>{(page ? tagOptions : []).map((tag) => <Chip key={tag} compact selected={selectedTags.includes(tag)} onPress={() => toggleTag(tag)}>{tag}</Chip>)}</View>
      </> : null}
      {!online ? <Text>オフラインでは保存済みのアルバム情報を表示します。</Text> : null}
      {online && !page && !error ? <Text>読み込み中…</Text> : null}
      {error ? (
        <>
          <Text accessibilityRole="alert">{error}</Text>
          <Button onPress={() => setRetry((n) => n + 1)}>再試行</Button>
        </>
      ) : null}
      {page?.items.length === 0 ? <Text>アルバムはありません。</Text> : null}
      <View testID="album-cover-grid" style={{ flexDirection: "row", flexWrap: "wrap", justifyContent: "space-between", rowGap: 10 }}>
        {scope &&
          page?.items.map((album) => (
            <Pressable
              key={album.node_id}
              accessibilityRole="button"
              onPress={() => onSelectAlbum ? onSelectAlbum(album) : onOpen(album.node_id)}
              style={{ width: "48.5%", borderRadius: 12, padding: 6, gap: 6, overflow: "hidden", backgroundColor: colors.surface }}
            >
              {album.cover ? <PhotoImage scope={scope} item={album.cover} online={online} /> : <View accessibilityLabel="表紙画像なし" style={{ width: "100%", aspectRatio: 1, borderRadius: 8, backgroundColor: colors.surfaceVariant, alignItems: "center", justifyContent: "center" }}><Icon source="image-multiple-outline" size={32} color={colors.onSurfaceVariant} /></View>}
              <View style={{ paddingHorizontal: 4, paddingBottom: 4 }}>
                <Text variant="titleSmall" numberOfLines={2}>{album.title || "無題"}</Text>
                <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>{album.count} 枚{album.captured_at ? ` · ${album.captured_at.slice(0, 10)}` : ""}</Text>
                {album.tags?.length ? <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 4 }}>{album.tags.slice(0, 3).map((tag) => <Chip key={tag} compact accessibilityLabel={`${tag}で絞り込む`} selected={selectedTags.includes(tag)} onPress={(event) => { event.stopPropagation(); toggleTag(tag); }}>{tag}</Chip>)}{album.tags.length > 3 ? <Text variant="labelSmall" style={{ color: colors.onSurfaceVariant }}>+{album.tags.length - 3}</Text> : null}</View> : null}
              </View>
            </Pressable>
          ))}
      </View>
      {scope && page?.next_cursor ? (
        <Button
          onPress={() => {
            const authorizedEpoch = authorization.current;
            const generation = requestGeneration.current;
            void albumApi
              .albums(scope, { q: search, sort, tags: selectedTags, cursor: page.next_cursor ?? undefined })
              .then((next) => {
                if (requestGeneration.current !== generation || mediaReadEpoch(online) !== epoch || getAuthScopeRevision() !== revision) return;
                const combined = { ...next, items: [...page.items, ...next.items] };
                void writeAlbumOffline(scope, ["albums", search, sort, selectedTags], combined, authorizedEpoch).catch(() => {});
                setLoaded((current) => current?.epoch === epoch && current.revision === revision && current.online === online && current.page.next_cursor === page.next_cursor ? { epoch, revision, online, page: combined } : current);
              })
              .catch((e: unknown) => { if (requestGeneration.current === generation) setError(e instanceof Error ? e.message : "取得できませんでした"); });
          }}
        >
          続きを読み込む
        </Button>
      ) : null}
      </>}
    </View>
  );
}

export function AlbumBrowser({ tagId, onOpen, onSelectAlbum, initialMode = "albums" }: { tagId?: string; onOpen: (id: string) => void; onSelectAlbum?: (album: AlbumSummary) => void; initialMode?: "photos" | "albums" }) {
  const principalRevision = useSyncExternalStore(subscribeAuthScope, getAuthPrincipalRevision, getAuthPrincipalRevision);
  return <AlbumBrowserContent key={JSON.stringify([tagId ?? "album", principalRevision])} onOpen={onOpen} onSelectAlbum={onSelectAlbum} initialMode={initialMode} />;
}

async function discardPickerCopy(file: DocumentPicker.DocumentPickerAsset) {
  const root = FileSystem.cacheDirectory ? `${FileSystem.cacheDirectory}DocumentPicker/` : null;
  if (root && file.uri.startsWith(root) && !file.uri.slice(root.length).includes("/"))
    await FileSystem.deleteAsync(file.uri, { idempotent: true }).catch(() => {});
}
type Pending = {
  file: DocumentPicker.DocumentPickerAsset;
  status: "waiting" | "sending" | "done" | "duplicate" | "failed";
  error?: string;
};
type Sort = "date_desc" | "date_asc" | "name_asc";
function SortControls({ value, onChange }: { value: Sort; onChange: (value: Sort) => void }) {
  return <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 4 }}>
    {([ ["date_desc", "新しい順"], ["date_asc", "古い順"], ["name_asc", "名前順"] ] as const).map(([key, label]) =>
      <Chip key={key} compact selected={value === key} onPress={() => onChange(key)}>{label}</Chip>)}
  </View>;
}
type Filters = {
  q: string;
  tag: string;
  tags: string[];
  sort: Sort;
  date_from: string;
  date_to: string;
  place: string;
  favorites: boolean;
};
const emptyFilters: Filters = {
  q: "",
  tag: "",
  tags: [],
  sort: "date_desc",
  date_from: "",
  date_to: "",
  place: "",
  favorites: false,
};
function GalleryContent({
  nodeId,
  canEdit,
  online,
  hideTitle,
}: {
  nodeId: string | null;
  canEdit: boolean;
  online: boolean;
  hideTitle: boolean;
}) {
  const [scope, setScope] = useState<AlbumScope | null>(null);
  const authorization = useRef(-1);
  const [items, setItems] = useState<AlbumItem[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [offlineCatalog, setOfflineCatalog] = useState(false);
  const [cover, setCover] = useState<string | null>(null);
  const [serverEdit, setServerEdit] = useState(false);
  const [draft, setDraft] = useState<Filters>(emptyFilters);
  const [showFilters, setShowFilters] = useState(false);
  const [tagOptions, setTagOptions] = useState<string[]>([]);
  const [tagError, setTagError] = useState(false);
  const [filters, setFilters] = useState<Filters>(emptyFilters);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [controller, setController] = useState<AbortController | null>(null);
  const [pending, setPending] = useState<Pending[]>([]);
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  useEffect(
    () => () => {
      void Promise.all(pendingRef.current.map((p) => discardPickerCopy(p.file)));
    },
    [],
  );
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  useFocusEffect(
    useCallback(() => {
      const c = new AbortController();
      setController(c);
      setScope(null);
      setItems(null);
      setOfflineCatalog(false);
      setError("");
      setTagOptions([]);
      setTagError(false);
      setSelected(null);
      setBusy(false);
      setPending((old) =>
        old.map((p) =>
          p.status === "sending"
            ? { ...p, status: "failed", error: "送信結果を確認できません。再試行してください。" }
            : p,
        ),
      );
      void (async () => {
          const s = await captureAlbumScope();
          const query = ["media", nodeId, filters];
          if (!online) {
            type Page = Awaited<ReturnType<typeof albumApi.media>>;
            const defaultLibrary = nodeId === null && JSON.stringify(filters) === JSON.stringify(emptyFilters);
            const downloaded = defaultLibrary ? await readAlbumOffline<Page>(s, albumDownloadPageKey()) : null;
            const p = downloaded ?? await readAlbumOffline<Page>(s, query);
            if (!c.signal.aborted) {
              setOfflineCatalog(Boolean(downloaded));
              setScope(s);
              setItems(p?.items ?? []);
              setCursor(downloaded?.next_cursor ?? null);
              setCover(p?.cover_id ?? null);
              setServerEdit(false);
            }
            return;
          }
          const authorizedEpoch = await beginAlbumOnlineRead(s);
          const [p, tagResult] = await Promise.all([
            albumApi.media(s, nodeId, filters, c.signal).catch(async (e) => { if (albumAccessDenied(e)) await invalidateAlbumOffline(s); throw e; }),
            albumApi.tags(s, nodeId, c.signal).catch(() => {
              if (!c.signal.aborted) setTagError(true);
              return { tags: [] };
            }),
          ]);
          if (!c.signal.aborted) {
            authorization.current = authorizedEpoch;
            void writeAlbumOffline(s, query, p, authorizedEpoch).catch(() => {});
            setScope(s);
            setTagOptions(tagResult.tags);
            setItems(p.items);
            setCursor(p.next_cursor);
            setCover(p.cover_id);
            setServerEdit(p.can_edit);
          }
        })().catch((e: unknown) => {
          if (!c.signal.aborted) setError(e instanceof Error ? e.message : "写真を取得できませんでした");
        });
      return () => c.abort();
    }, [nodeId, online, filters, retry]),
  );
  async function more() {
    if (!scope || !controller || !cursor || busy) return false;
    const authorizedEpoch = authorization.current;
    setBusy(true);
    try {
      const p = offlineCatalog
        ? await readAlbumOffline<Awaited<ReturnType<typeof albumApi.media>>>(scope, albumDownloadPageKey(cursor))
        : await albumApi.media(scope, nodeId, { ...filters, cursor }, controller.signal);
      if (!controller.signal.aborted) {
        if (!p) { setCursor(null); return false; }
        const combined = [...(items ?? []), ...p.items];
        setItems(combined);
        if (!offlineCatalog) void writeAlbumOffline(scope, ["media", nodeId, filters], { ...p, items: combined.slice(0, 250) }, authorizedEpoch).catch(() => {});
        setCursor(p.next_cursor);
        return p.items.length > 0;
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "読み込めませんでした");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
    return false;
  }
  async function pick() {
    try {
      const result = await DocumentPicker.getDocumentAsync({
        type: ["image/*", "video/mp4"],
        multiple: true,
        copyToCacheDirectory: true,
      });
      if (!result.canceled) {
        if (controller && !controller.signal.aborted)
          setPending((old) => [
            ...old,
            ...result.assets.map((file): Pending => ({ file, status: "waiting" })),
          ]);
        else await Promise.all(result.assets.map(discardPickerCopy));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "写真を選べませんでした");
    }
  }
  async function upload() {
    if (!scope || !controller || !nodeId || busy) return;
    setBusy(true);
    setError("");
    const queue = [...pending];
    for (let i = 0; i < queue.length && !controller.signal.aborted; i++) {
      if (queue[i].status !== "waiting" && queue[i].status !== "failed") continue;
      queue[i] = { ...queue[i], status: "sending", error: undefined };
      setPending([...queue]);
      try {
        const result = await albumApi.upload(scope, nodeId, queue[i].file, controller.signal);
        queue[i] = { ...queue[i], status: result.duplicate ? "duplicate" : "done" };
        await discardPickerCopy(queue[i].file);
      } catch (e) {
        queue[i] = {
          ...queue[i],
          status: "failed",
          error: e instanceof Error ? e.message : "送信できませんでした",
        };
      }
      if (!controller.signal.aborted) setPending([...queue]);
    }
    if (!controller.signal.aborted) {
      setBusy(false);
      setRetry((n) => n + 1);
    }
  }
  const selectedItem = selected === null ? null : (items?.[selected] ?? null);
  return (
    <Surface elevation={0} style={{ padding: hideTitle ? 0 : 12, gap: 8, backgroundColor: "transparent" }}>
      {!hideTitle ? <Text variant="titleMedium">{nodeId ? "アルバム" : "すべての写真"}</Text> : null}
      {!online ? <Text>オフラインでは保存済みの写真と動画を表示します。</Text> : null}
      <Button compact onPress={() => router.push("/(tabs)/settings/media-storage")}>この端末の写真・動画の保存設定</Button>
      {online && !items && !error ? <Text>読み込み中…</Text> : null}
      {online && nodeId && canEdit && serverEdit ? (
        <Button disabled={busy} mode="outlined" onPress={() => void pick()}>
          写真・動画を選択
        </Button>
      ) : null}
      <TextInput dense accessibilityLabel="写真を検索" label="写真を検索" value={draft.q} onChangeText={(q) => setDraft({ ...draft, q })} onSubmitEditing={() => setFilters({ ...filters, q: draft.q })} right={<TextInput.Icon icon="magnify" onPress={() => setFilters({ ...filters, q: draft.q })} />} />
      <SortControls value={filters.sort} onChange={(sort) => setFilters({ ...filters, sort })} />
      {tagError ? <Button compact onPress={() => setRetry((n) => n + 1)}>タグ候補を再取得</Button> : null}
      {tagOptions.length ? <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 4 }}>{tagOptions.map((tag) => <Chip key={tag} compact selected={filters.tags.includes(tag)} onPress={() => setFilters({ ...filters, tags: filters.tags.includes(tag) ? filters.tags.filter((t) => t !== tag) : [...filters.tags, tag] })}>{tag}</Chip>)}</View> : null}
      <Button onPress={() => setShowFilters(!showFilters)}>
        {showFilters ? "検索条件を閉じる" : "写真を検索・絞り込む"}
      </Button>
      {showFilters ? (
        <>
          <TextInput
            label="タグ"
            value={draft.tag}
            onChangeText={(tag) => setDraft({ ...draft, tag })}
          />
          <TextInput
            label="撮影日から (YYYY-MM-DD)"
            value={draft.date_from}
            onChangeText={(date_from) => setDraft({ ...draft, date_from })}
          />
          <TextInput
            label="撮影日まで (YYYY-MM-DD)"
            value={draft.date_to}
            onChangeText={(date_to) => setDraft({ ...draft, date_to })}
          />
          <TextInput
            label="場所"
            value={draft.place}
            onChangeText={(place) => setDraft({ ...draft, place })}
          />
          <View style={{ flexDirection: "row", alignItems: "center" }}>
            <Text>お気に入りのみ</Text>
            <Switch
              accessibilityLabel="お気に入りのみ"
              value={draft.favorites}
              onValueChange={(favorites) => setDraft({ ...draft, favorites })}
            />
          </View>
          <Button onPress={() => setFilters({ ...draft, tags: filters.tags, sort: filters.sort })}>絞り込む</Button>
        </>
      ) : null}
      {items?.length === 0 ? <Text>写真はありません。</Text> : null}
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
        {scope &&
          items?.map((item, index) => (
            <Pressable
              key={item.id}
              accessibilityRole="button"
              accessibilityLabel={`${item.filename}を開く`}
              style={{ width: "31%" }}
              onPress={() => setSelected(index)}
            >
              <PhotoImage item={item} scope={scope} online={online} />
              {item.favorite ? <Text>★</Text> : null}
            </Pressable>
          ))}
      </View>
      {cursor ? (
        <Button disabled={busy} onPress={() => void more()}>
          続きを読み込む
        </Button>
      ) : null}
      {online && nodeId && canEdit && serverEdit ? (
        <>
          {pending.map((p, i) => (
            <Text key={`${p.file.uri}:${i}`}>
              {p.file.name}:{" "}
              {
                {
                  waiting: "待機中",
                  sending: "送信中",
                  done: "完了",
                  duplicate: "重複",
                  failed: "失敗",
                }[p.status]
              }{" "}
              {p.error ?? ""}
            </Text>
          ))}
          {pending.some((p) => p.status === "done" || p.status === "duplicate") ? (
            <Button
              disabled={busy}
              onPress={() =>
                setPending((old) => old.filter((p) => p.status !== "done" && p.status !== "duplicate"))
              }
            >
              完了した項目を消す
            </Button>
          ) : null}
          {pending.some((p) => p.status === "waiting" || p.status === "failed") ? (
            <Button
              disabled={busy}
              onPress={() => {
                const discarded = pending.filter((p) => p.status === "waiting" || p.status === "failed");
                setPending((old) => old.filter((p) => p.status !== "waiting" && p.status !== "failed"));
                void Promise.all(discarded.map((p) => discardPickerCopy(p.file)));
              }}
            >
              未送信の選択を破棄
            </Button>
          ) : null}
          {pending.some((p) => p.status === "waiting" || p.status === "failed") ? (
            <Button disabled={busy} mode="contained" onPress={() => void upload()}>
              {busy ? "送信中…" : "写真を保存・失敗分を再試行"}
            </Button>
          ) : null}
        </>
      ) : null}
      {error ? (
        <>
          <Text accessibilityRole="alert">{error}</Text>
          <Button onPress={() => setRetry((n) => n + 1)}>再読込</Button>
        </>
      ) : null}
      {scope && controller && selectedItem && items && selected !== null ? (
        <PhotoViewer
          key={selectedItem.id}
          scope={scope}
          controller={controller}
          item={selectedItem}
          tagOptions={tagOptions}
          index={selected}
          count={items.length}
          hasMore={Boolean(cursor)}
          loadingMore={busy}
          cover={cover}
          online={online}
          canEdit={online && selectedItem.can_edit && (nodeId === null || (canEdit && serverEdit))}
          onPage={(direction) => {
            const next = selected + direction;
            if (next >= 0 && next < items.length) setSelected(next);
            else if (next === items.length && cursor) {
              void more().then((loaded) => {
                if (loaded) setSelected((current) => (current === selected ? next : current));
              });
            }
          }}
          onClose={() => setSelected(null)}
          onChanged={() => {
            setSelected(null);
            setRetry((n) => n + 1);
          }}
        />
      ) : null}
    </Surface>
  );
}

function PhotoViewer({
  scope,
  controller,
  item,
  tagOptions,
  index,
  count,
  hasMore,
  loadingMore,
  cover,
  canEdit,
  online,
  onPage,
  onClose,
  onChanged,
}: {
  scope: AlbumScope;
  controller: AbortController;
  item: AlbumItem;
  tagOptions: string[];
  index: number;
  count: number;
  hasMore: boolean;
  loadingMore: boolean;
  cover: string | null;
  canEdit: boolean;
  online: boolean;
  onPage: (delta: number) => void;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [uri, setUri] = useState<string | null>(null);
  const [videoSource, setVideoSource] = useState<{ uri: string } | null>(null);
  const [transfer, setTransfer] = useState<AbortController | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [suggestions, setSuggestions] = useState<string[] | null>(null);
  const [note, setNote] = useState(item.note ?? "");
  const [tags, setTags] = useState(item.tags.join(", "));
  const [place, setPlace] = useState(item.place ?? "");
  const [captured, setCaptured] = useState(item.captured_at ?? "");
  const [offset, setOffset] = useState(
    item.utc_offset_minutes == null ? "" : String(item.utc_offset_minutes),
  );
  useEffect(() => {
    const c = new AbortController();
    const stop = () => { c.abort(); setVideoSource(null); };
    if (controller.signal.aborted) stop();
    else controller.signal.addEventListener("abort", stop, { once: true });
    const load = item.mime_type === "video/mp4"
      ? (online ? Promise.resolve(null) : albumFindCachedOriginalUri(scope, item, c.signal)).then((value) => { if (!c.signal.aborted && value) setVideoSource({ uri: value }); })
      : (online ? albumMediaUri(scope, item, "preview", c.signal) : albumFindCachedOriginalUri(scope, item, c.signal).then(async (value) => value ?? await albumFindCachedPreviewUri(scope, item, c.signal) ?? await albumFindCachedThumbUri(scope, item, c.signal))).then((value) => { if (!c.signal.aborted) setUri(value); });
    void load
      .catch((e: unknown) => {
        if (albumAccessDenied(e)) { void invalidateAlbumOffline(scope); void invalidateAlbumCachedMedia(scope, item); }
        if (!c.signal.aborted) setError(e instanceof Error ? e.message : "写真を表示できませんでした");
      });
    return () => { controller.signal.removeEventListener("abort", stop); c.abort(); };
  }, [scope, item.id, item.mime_type, controller, online]);
  useEffect(() => videoSource ? pinManagedMedia(videoSource.uri) : undefined, [videoSource]);
  useEffect(() => () => { transfer?.abort(); }, [transfer]);
  async function loadVideo() {
    if (transfer || !online) return;
    const c = new AbortController();
    const stop = () => c.abort();
    controller.signal.addEventListener("abort", stop, { once: true });
    setTransfer(c); setProgress(null); setError("");
    try {
      const value = await albumCachedOriginalUri(scope, item, c.signal, (value) => setProgress(value.percent ?? null));
      if (!c.signal.aborted) setVideoSource({ uri: value });
    } catch (e) {
      if (!c.signal.aborted) {
        if (albumAccessDenied(e)) { await invalidateAlbumOffline(scope); await invalidateAlbumCachedMedia(scope, item); }
        setError(e instanceof Error ? e.message : "動画を取得できませんでした");
      }
    } finally {
      controller.signal.removeEventListener("abort", stop);
      setTransfer(null);
    }
  }
  async function mutate(action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await action();
      if (!controller.signal.aborted) onChanged();
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "操作できませんでした");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  async function suggest() {
    if (busy) return;
    setBusy(true);
    setError("");
    setSuggestions(null);
    try {
      const result = await albumApi.suggestTags(scope, item.id, controller.signal);
      if (!controller.signal.aborted) setSuggestions(result.tags);
    } catch {
      if (!controller.signal.aborted)
        setError("タグ候補を取得できませんでした。ローカル画像認識の設定と状態を確認してください。");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  async function download() {
    if (busy) return;
    setBusy(true);
    setError("");
    let file: string | null = null;
    try {
      file = await albumMediaUri(scope, item, "original", controller.signal);
      if (!(await Sharing.isAvailableAsync())) throw new Error("この端末では保存先を選択できません");
      await assertAlbumScope(scope, controller.signal);
      await Sharing.shareAsync(file, { mimeType: item.mime_type, dialogTitle: "原本を保存" });
    } catch (e) {
      if (!controller.signal.aborted)
        setError(e instanceof Error ? e.message : "原本を保存できませんでした");
    } finally {
      if (file) await discardSharedAlbumOriginal(file);
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <Modal visible onRequestClose={onClose} animationType="fade">
      <SafeAreaProvider style={{ backgroundColor: "#11111b" }}>
      <SafeAreaView edges={["top", "bottom", "left", "right"]} style={{ flex: 1, backgroundColor: "#11111b" }}>
        <View style={{ flex: 1 }}>
          {item.mime_type === "video/mp4" ? (
            videoSource ? (
              <Video
                source={videoSource}
                style={{ flex: 1 }}
                resizeMode={ResizeMode.CONTAIN}
                useNativeControls
                shouldPlay
                onError={() => setError("動画を再生できませんでした")}
              />
            ) : (
              <View>
                {transfer ? <><Text>動画を取得中{progress == null ? "…" : ` ${Math.round(progress)}%`}</Text><Button onPress={() => transfer.abort()}>取得をキャンセル</Button></> : <Button disabled={!online} onPress={() => void loadVideo()}>{online ? "動画を取得して再生" : "動画は保存されていません"}</Button>}
              </View>
            )
          ) : (
            <ZoomableImage
              source={uri ? { uri } : null}
              direction={0}
              hasPrevious={index > 0}
              hasNext={!loadingMore && (index < count - 1 || hasMore)}
              onLoad={() => {}}
              onError={() => setError("画像を表示できませんでした")}
              onSingleTap={() => {}}
              onPage={onPage}
              onClose={onClose}
            />
          )}
        </View>
        <ScrollView style={{ maxHeight: "55%" }} keyboardShouldPersistTaps="handled">
          <View style={{ padding: 12, gap: 6 }}>
            <Text>
              {item.filename} {index + 1} / {count}
            </Text>
            {item.captured_at ? (
              <Text>
                撮影日時: {item.captured_at}
                {item.utc_offset_minutes != null
                  ? ` (UTC${item.utc_offset_minutes >= 0 ? "+" : "−"}${Math.floor(Math.abs(item.utc_offset_minutes) / 60)}:${String(Math.abs(item.utc_offset_minutes) % 60).padStart(2, "0")})`
                  : ""}
              </Text>
            ) : null}
            {item.place ? <Text>場所: {item.place}</Text> : null}
            {item.latitude != null && item.longitude != null ? (
              <Text>
                GPS: {item.latitude}, {item.longitude}
              </Text>
            ) : null}
            {item.note ? <Text>{item.note}</Text> : null}
            {item.tags.length ? <Text>{item.tags.map((t) => `#${t}`).join(" ")}</Text> : null}
            <View style={{ flexDirection: "row", flexWrap: "wrap" }}>
              <Button onPress={onClose}>閉じる</Button>
              <Button disabled={index === 0} onPress={() => onPage(-1)}>
                前へ
              </Button>
              <Button
                disabled={loadingMore || (index >= count - 1 && !hasMore)}
                onPress={() => onPage(1)}
              >
                {loadingMore ? "読み込み中…" : "次へ"}
              </Button>
              <Button disabled={busy} onPress={() => void download()}>
                原本を保存
              </Button>
            </View>
            {canEdit ? (
              <>
                <View style={{ flexDirection: "row", flexWrap: "wrap" }}>
                  <Button
                    disabled={busy}
                    onPress={() =>
                      void mutate(() =>
                        albumApi.edit(scope, item.id, { favorite: !item.favorite }, controller.signal),
                      )
                    }
                  >
                    {item.favorite ? "お気に入り解除" : "お気に入り"}
                  </Button>
                  <Button
                    disabled={busy}
                    onPress={() =>
                      void mutate(() =>
                        albumApi.cover(
                          scope,
                          item.node_id,
                          cover === item.id ? null : item.id,
                          controller.signal,
                        ),
                      )
                    }
                  >
                    {cover === item.id ? "表紙を解除" : "表紙にする"}
                  </Button>
                  <Button disabled={busy} onPress={() => setEditing(!editing)}>
                    編集
                  </Button>
                  <Button
                    disabled={busy}
                    onPress={() =>
                      Alert.alert("写真を削除", "この写真をアルバムから削除しますか？", [
                        { text: "キャンセル", style: "cancel" },
                        {
                          text: "削除",
                          style: "destructive",
                          onPress: () =>
                            void mutate(() => albumApi.remove(scope, item.id, controller.signal)),
                        },
                      ])
                    }
                  >
                    削除
                  </Button>
                </View>
                {editing ? (
                  <>
                    <TextInput label="メモ" value={note} onChangeText={setNote} multiline />
                    <TextInput label="タグ（カンマ区切り）" value={tags} onChangeText={setTags} />
                    {tagOptions.length ? (
                      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 4 }}>
                        {tagOptions.map((tag) => {
                          const current = tags.split(",").map((value) => value.trim()).filter(Boolean);
                          return <Chip key={tag} compact accessibilityLabel={`タグ ${tag}`} selected={current.includes(tag)} onPress={() => setTags((value) => {
                            const selected = value.split(",").map((entry) => entry.trim()).filter(Boolean);
                            return (selected.includes(tag) ? selected.filter((entry) => entry !== tag) : [...selected, tag]).join(", ");
                          })}>{tag}</Chip>;
                        })}
                      </View>
                    ) : null}
                    {item.mime_type !== "video/mp4" ? (
                      <Button disabled={busy} onPress={() => void suggest()}>
                        AIタグ候補を取得
                      </Button>
                    ) : null}
                    {suggestions ? (
                      <>
                        <Text>候補: {suggestions.join("、") || "候補なし"}</Text>
                        {suggestions.length ? (
                          <Button
                            onPress={() => {
                              setTags(
                                Array.from(
                                  new Set([
                                    ...tags
                                      .split(",")
                                      .map((t) => t.trim())
                                      .filter(Boolean),
                                    ...suggestions,
                                  ]),
                                ).join(", "),
                              );
                              setSuggestions(null);
                            }}
                          >
                            候補をタグに追加
                          </Button>
                        ) : null}
                      </>
                    ) : null}
                    <TextInput label="場所" value={place} onChangeText={setPlace} />
                    <TextInput label="撮影日時 (ISO 8601)" value={captured} onChangeText={setCaptured} />
                    <TextInput
                      label="UTCとの差（分）"
                      value={offset}
                      onChangeText={setOffset}
                      keyboardType="numbers-and-punctuation"
                    />
                    <Button
                      disabled={busy}
                      onPress={() => {
                        const parsed = offset.trim() === "" ? null : Number(offset);
                        if (
                          parsed !== null &&
                          (!Number.isInteger(parsed) || parsed < -840 || parsed > 840)
                        ) {
                          setError("UTCとの差は分単位で入力してください");
                          return;
                        }
                        void mutate(() =>
                          albumApi.edit(
                            scope,
                            item.id,
                            {
                              note: note || null,
                              tags: tags
                                .split(",")
                                .map((t) => t.trim())
                                .filter(Boolean),
                              place: place || null,
                              captured_at: captured || null,
                              utc_offset_minutes: parsed,
                            },
                            controller.signal,
                          ),
                        );
                      }}
                    >
                      保存
                    </Button>
                  </>
                ) : null}
              </>
            ) : null}
            {error ? <Text accessibilityRole="alert">{error}</Text> : null}
          </View>
        </ScrollView>
      </SafeAreaView>
      </SafeAreaProvider>
    </Modal>
  );
}

export function AlbumGallery({ nodeId, canEdit, hideTitle = false }: { nodeId: string | null; canEdit: boolean; hideTitle?: boolean }) {
  const revision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const online = Boolean(useNetworkStore((s) => s.connected ?? s.online));
  const epoch = useMediaReadEpoch(online);
  return (
    <GalleryContent
      key={JSON.stringify([nodeId, revision, epoch, canEdit])}
      nodeId={nodeId}
      canEdit={canEdit}
      online={online}
      hideTitle={hideTitle}
    />
  );
}
