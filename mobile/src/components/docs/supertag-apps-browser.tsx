import React, { useEffect, useState, useSyncExternalStore } from "react";
import { Linking, Pressable, View } from "react-native";
import { ActivityIndicator, Button, Icon, Searchbar, Text, useTheme } from "react-native-paper";
import { FullScreenModalShell } from "../full-screen-modal-shell";
import { AlbumBrowser, AlbumGallery } from "./album-gallery";
import { ContactMediaPanel } from "./contact-media-panel";
import { SupertagLedgerApp } from "./supertag-ledger-app";
import { assertAlbumScope, captureAlbumScope, type AlbumPage, type AlbumScope } from "../../lib/album-api";
import { fetchApiForAuthScopeAtServer } from "../../lib/api-client";
import { getAuthPrincipalRevision, getAuthScopeRevision, subscribeAuthScope } from "../../lib/auth";
import { getDocsCanonicalReadEpoch, subscribeDocsPermissionReadEpoch } from "../../repositories/docs";
import { useNetworkStore } from "../../stores/network";
import type { components } from "../../types/api-types.gen";

type Catalog = components["schemas"]["SupertagAppCatalog"];
type Album = AlbumPage["items"][number];
type Selection = { kind: "photo"; initialMode?: "photos" | "albums" } | { kind: "album"; album: Album } | { kind: "contact" } | { kind: "contact-detail"; id: string; title: string; description?: string | null } | { kind: "music" } | { kind: "ledger" };

async function scoped<T>(scope: AlbumScope, path: string, signal: AbortSignal): Promise<T> {
  await assertAlbumScope(scope, signal);
  const result = await fetchApiForAuthScopeAtServer<T>(scope.auth, scope.server, path, { signal });
  await assertAlbumScope(scope, signal);
  return result;
}

function ContactList({ onSelect }: { onSelect: (record: { id: string; title: string; description?: string | null }) => void }) {
  const [query, setQuery] = useState("");
  const [rows, setRows] = useState<components["schemas"]["SupertagAppRecord"][] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setRows(null); setError(false);
    void captureAlbumScope().then((scope) => scoped<components["schemas"]["SupertagAppRecordList"]>(scope, `/api/docs/supertag-apps/contact/records?q=${encodeURIComponent(query)}`, controller.signal))
      .then((result) => { if (!controller.signal.aborted) setRows(result.items); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [query, retry]);
  return <View style={{ gap: 8 }}>
    <Searchbar placeholder="連絡先を検索" accessibilityLabel="連絡先を検索" value={query} onChangeText={setQuery} />
    {!rows && !error ? <ActivityIndicator /> : null}
    {error ? <><Text accessibilityRole="alert">連絡先を取得できませんでした</Text><Button onPress={() => setRetry((n) => n + 1)}>再試行</Button></> : null}
    {rows?.length === 0 ? <Text>連絡先はありません</Text> : null}
    {rows?.map((row) => <Button key={row.id} mode="outlined" onPress={() => onSelect(row)}>{row.title || "無題"}</Button>)}
  </View>;
}

function ContactDetail({ id, onOpen }: { id: string; onOpen: (id: string) => void }) {
  const [detail, setDetail] = useState<components["schemas"]["ContactAppDetail"] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setDetail(null); setError(false);
    void captureAlbumScope().then((scope) => scoped<components["schemas"]["ContactAppDetail"]>(scope, `/api/docs/supertag-apps/contact/records/${encodeURIComponent(id)}`, controller.signal))
      .then((value) => { if (!controller.signal.aborted) setDetail(value); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [id, retry]);
  return <View style={{ gap: 8 }}>
    {!detail && !error ? <ActivityIndicator /> : null}
    {error ? <><Text accessibilityRole="alert">連絡先の詳細を取得できませんでした</Text><Button onPress={() => setRetry((n) => n + 1)}>再試行</Button></> : null}
    {detail ? <><Text variant="titleMedium">{detail.contact.title}</Text>{detail.contact.description ? <Text>{detail.contact.description}</Text> : null}
      <Text variant="titleSmall">アカウント</Text>{detail.accounts.length ? detail.accounts.map((row) => <Button key={row.id} onPress={() => onOpen(row.id)}>{row.title || "無題"}</Button>) : <Text>アカウントはありません</Text>}
      <Text variant="titleSmall">やりとり</Text>{detail.interactions.length ? detail.interactions.map((row) => <Button key={row.id} onPress={() => onOpen(row.id)}>{row.title || "無題"}</Button>) : <Text>やりとりはありません</Text>}
      <ContactMediaPanel nodeId={id} canEdit={false} /><Button onPress={() => onOpen(id)}>Docsページを開く</Button></> : null}
  </View>;
}

function openSpotify(url: string, onError: () => void) {
  if (/^https:\/\/open\.spotify\.com\/(track|playlist)\/[A-Za-z0-9]+(?:\?.*)?$/.test(url)) void Linking.openURL(url).catch(onError);
  else onError();
}

function MusicLibrary({ onOpen }: { onOpen: (id: string) => void }) {
  const [items, setItems] = useState<components["schemas"]["MusicLibraryItem"][] | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setItems(null); setError("");
    void captureAlbumScope().then((scope) => scoped<components["schemas"]["MusicLibrary"]>(scope, "/api/docs/supertag-apps/music/library", controller.signal))
      .then((value) => { if (!controller.signal.aborted) setItems(value.items); })
      .catch(() => { if (!controller.signal.aborted) setError("音楽ライブラリを取得できませんでした"); });
    return () => controller.abort();
  }, [retry]);
  return <View style={{ gap: 8 }}>
    {!items && !error ? <ActivityIndicator /> : null}
    {error ? <><Text accessibilityRole="alert">{error}</Text><Button onPress={() => setRetry((n) => n + 1)}>再試行</Button></> : null}
    {items?.length === 0 ? <Text>Docs に保存された音楽はありません</Text> : null}
    {items?.map((item) => <View key={`${item.node_id}:${item.type}:${item.id}`} style={{ gap: 4, padding: 8 }}>
      <Text variant="titleSmall">{item.name}</Text>{item.artists.length ? <Text>{item.artists.join("、")}</Text> : null}
      <View style={{ flexDirection: "row", flexWrap: "wrap" }}><Button onPress={() => openSpotify(item.external_url, () => setError("Spotify を開けませんでした"))}>Spotify で開く</Button><Button onPress={() => onOpen(item.node_id)}>Docsページを開く</Button></View>
    </View>)}
  </View>;
}

function MusicApp({ onOpen }: { onOpen: (id: string) => void }) {
  const [view, setView] = useState<"library" | "search">("library");
  return <View style={{ gap: 8 }}><View style={{ flexDirection: "row" }}>
    <Button mode={view === "library" ? "contained" : "text"} onPress={() => setView("library")}>Docs ライブラリ</Button>
    <Button mode={view === "search" ? "contained" : "text"} onPress={() => setView("search")}>Spotify 検索</Button>
  </View>{view === "library" ? <MusicLibrary onOpen={onOpen} /> : <MusicSearch />}</View>;
}

function MusicSearch() {
  const [status, setStatus] = useState<components["schemas"]["MusicStatus"] | null>(null);
  const [statusError, setStatusError] = useState(false);
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState<{ query: string; type: "track" | "playlist"; sequence: number } | null>(null);
  const [type, setType] = useState<"track" | "playlist">("track");
  const [items, setItems] = useState<components["schemas"]["MusicSearchResult"][] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void captureAlbumScope().then((scope) => scoped<components["schemas"]["MusicStatus"]>(scope, "/api/docs/supertag-apps/music/status", controller.signal))
      .then((value) => { if (!controller.signal.aborted) setStatus(value); })
      .catch(() => { if (!controller.signal.aborted) setStatusError(true); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setItems(null); setError("");
    if (submitted && status?.available) void captureAlbumScope().then((scope) => scoped<components["schemas"]["MusicSearchResultList"]>(scope, `/api/docs/supertag-apps/music/search?q=${encodeURIComponent(submitted.query)}&type=${submitted.type}`, controller.signal))
      .then((value) => { if (!controller.signal.aborted) setItems(value.items); })
      .catch(() => { if (!controller.signal.aborted) setError("音楽を検索できませんでした。接続設定を確認してください。"); });
    return () => controller.abort();
  }, [submitted, status]);
  const search = () => { const value = query.trim(); if (value && status?.available) setSubmitted((old) => ({ query: value, type, sequence: (old?.sequence ?? 0) + 1 })); };
  return <View style={{ gap: 8 }}>
    {statusError ? <Text accessibilityRole="alert">音楽の接続状態を取得できませんでした</Text> : null}
    {status && !status.available ? <Text>{status.reason === "disabled" ? "音楽連携は無効です" : "Spotify の設定が必要です"}</Text> : null}
    <Searchbar placeholder="音楽を検索" accessibilityLabel="音楽を検索" value={query} onChangeText={setQuery} onSubmitEditing={search} />
    <Button disabled={!status?.available || !query.trim()} onPress={search}>検索</Button>
    <View style={{ flexDirection: "row" }}><Button mode={type === "track" ? "contained" : "text"} onPress={() => setType("track")}>曲</Button><Button mode={type === "playlist" ? "contained" : "text"} onPress={() => setType("playlist")}>プレイリスト</Button></View>
    {submitted && !items && !error ? <ActivityIndicator /> : null}
    {error ? <Text accessibilityRole="alert">{error}</Text> : null}
    {items?.length === 0 ? <Text>検索結果はありません</Text> : null}
    {items?.map((item) => <View key={`${item.type}:${item.id}`} style={{ gap: 4, padding: 8 }}><Text variant="titleSmall">{item.name}</Text><Text>{item.artists.join("、")}</Text><Button onPress={() => {
      openSpotify(item.external_url, () => setError("Spotify を開けませんでした"));
    }}>Spotify で開く</Button></View>)}
  </View>;
}

function Content({ onClose, onOpen, onOpenRoster, epoch, revision }: { onClose: () => void; onOpen: (id: string) => void; onOpenRoster?: () => void; epoch: number; revision: number }) {
  const { colors } = useTheme();
  const online = Boolean(useNetworkStore((state) => state.connected ?? state.online));
  const [catalogResult, setCatalogResult] = useState<{ epoch: number; revision: number; data: Catalog } | null>(null);
  const catalog = catalogResult?.epoch === epoch && catalogResult.revision === revision ? catalogResult.data : null;
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [selection, setSelection] = useState<Selection | null>(null);
  const showCatalog = selection === null;
  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    if (online && showCatalog) void captureAlbumScope().then((scope) => scoped<Catalog>(scope, "/api/docs/supertag-apps", controller.signal))
      .then((value) => { if (!controller.signal.aborted) setCatalogResult({ epoch, revision, data: value }); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [online, retry, epoch, revision, showCatalog]);
  const openDocs = (id: string) => { onClose(); onOpen(id); };
  const back = selection ? () => setSelection(selection.kind === "album" ? { kind: "photo", initialMode: "albums" } : selection.kind === "contact-detail" ? { kind: "contact" } : null) : undefined;
  const title = selection?.kind === "album" ? selection.album.title || "アルバム" : selection?.kind === "contact-detail" ? selection.title : selection?.kind === "photo" ? "Photo" : selection?.kind === "contact" ? "Contact" : selection?.kind === "music" ? "Music" : selection?.kind === "ledger" ? "家計簿" : "スーパータグ";
  return <FullScreenModalShell visible title={title} onClose={onClose} onBack={back} testID="supertag-apps">
    {!selection ? <View style={{ gap: 8 }}>
      {!online ? (
        <View style={{ gap: 8 }}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="家計簿"
            onPress={() => setSelection({ kind: "ledger" })}
            style={{ flexDirection: "row", alignItems: "center", gap: 12, borderRadius: 14, padding: 14, backgroundColor: colors.surface, borderLeftWidth: 4, borderLeftColor: "#10b981" }}
          >
            <Icon source="wallet-outline" size={24} color="#10b981" />
            <View style={{ flex: 1 }}>
              <Text variant="titleSmall">家計簿</Text>
              <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>オフラインで利用可能（同期対応）</Text>
            </View>
          </Pressable>
          <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>Photo・Music・Contactの表示には接続が必要です。</Text>
        </View>
      ) : null}
      {online && !catalog && !error ? <ActivityIndicator /> : null}
      {error ? <><Text accessibilityRole="alert">スーパータグを取得できませんでした</Text><Button onPress={() => setRetry((n) => n + 1)}>再試行</Button></> : null}
      {online && catalog?.apps.map((app) => {
        const iconName = app.id === "photo" ? "image-multiple-outline" : app.id === "music" ? "music" : app.id === "contact" ? "account-outline" : "wallet-outline";
        const accent = app.id === "photo" ? "#0e7490" : app.id === "music" ? "#8b5cf6" : app.id === "contact" ? "#ec4899" : "#10b981";
        const desc = app.id === "photo" ? "アルバムと写真・動画" : app.id === "music" ? "保存した曲とプレイリスト" : app.id === "contact" ? "知人・アカウント・交流履歴" : "月次集計・予算・支出カレンダー";
        return (
          <Pressable
            key={app.id}
            accessibilityRole="button"
            accessibilityLabel={app.name}
            onPress={() => { if (app.id === "photo" || app.id === "music" || app.id === "contact" || app.id === "ledger") setSelection({ kind: app.id }); }}
            style={{ flexDirection: "row", alignItems: "center", gap: 12, borderRadius: 14, padding: 14, backgroundColor: colors.surface, borderLeftWidth: 4, borderLeftColor: accent }}
          >
            <Icon source={iconName} size={24} color={accent} />
            <View style={{ flex: 1 }}>
              <Text variant="titleSmall">{app.name}</Text>
              <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>{desc}</Text>
            </View>
          </Pressable>
        );
      })}
    </View> : null}
    {selection?.kind === "photo" ? <AlbumBrowser initialMode={selection.initialMode} onOpen={openDocs} onSelectAlbum={(album) => setSelection({ kind: "album", album })} /> : null}
    {selection?.kind === "album" ? <><Button onPress={() => openDocs(selection.album.node_id)}>Docsページを開く</Button><AlbumGallery nodeId={selection.album.node_id} canEdit={selection.album.can_edit} hideTitle /></> : null}
    {selection?.kind === "contact" ? <><ContactList key={JSON.stringify([revision, epoch])} onSelect={(record) => setSelection({ kind: "contact-detail", ...record })} />{onOpenRoster ? <Button onPress={() => { onClose(); onOpenRoster(); }}>アカウント名簿</Button> : null}</> : null}
    {selection?.kind === "contact-detail" ? <ContactDetail key={JSON.stringify([revision, epoch])} id={selection.id} onOpen={openDocs} /> : null}
    {selection?.kind === "music" ? <MusicApp key={JSON.stringify([revision, epoch])} onOpen={openDocs} /> : null}
    {selection?.kind === "ledger" ? <SupertagLedgerApp onOpenNode={openDocs} /> : null}
  </FullScreenModalShell>;
}

export function SupertagAppsBrowser({ visible, onClose, onOpen, onOpenRoster }: { visible: boolean; onClose: () => void; onOpen: (id: string) => void; onOpenRoster?: () => void }) {
  const revision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const principalRevision = useSyncExternalStore(subscribeAuthScope, getAuthPrincipalRevision, getAuthPrincipalRevision);
  const epoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsCanonicalReadEpoch, getDocsCanonicalReadEpoch);
  // Local Project/Space projection and permission fences revalidate content,
  // not the native modal. A real account/server transition discards the session.
  return visible ? <Content key={principalRevision} revision={revision} epoch={epoch} onClose={onClose} onOpen={onOpen} onOpenRoster={onOpenRoster} /> : null;
}
