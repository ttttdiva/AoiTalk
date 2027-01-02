import { FullScreenModalShell } from "../full-screen-modal-shell";
import React, { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Image, Pressable, StyleSheet, View, useWindowDimensions } from "react-native";
import { ActivityIndicator, Button, Icon, Searchbar, Text, useTheme } from "react-native-paper";
import { Video, ResizeMode } from "expo-av";
import { fetchApi } from "../../lib/api-client";
import { getAuthScopeRevision, subscribeAuthScope } from "../../lib/auth";
import { docsMediaUri, docsVideoSource } from "../../lib/docs-media";
import { pinManagedMedia } from "../../lib/managed-media-cache";
import { getDocsCovers } from "../../lib/docs-covers";
import { queryLocalDocs } from "../../lib/docs-local-query";
import type { DocsSupertag } from "../../types/api";
import { docsRepo, getDocsPermissionReadEpoch, subscribeDocsPermissionReadEpoch } from "../../repositories/docs";
import { useNetworkStore } from "../../stores/network";
import { useSyncStatusStore } from "../../stores/sync-status";

export type DocsCover = { attachment_id: string; mime_type: string } | null;
export type DocsCard = { id: string; title: string; description?: string | null; cover?: DocsCover; tags?: string[]; fields?: string[] };
type Attachment = { id: string; file_name?: string; mime_type?: string; sort_order?: number | null; created_at?: string | null; alt_text?: string | null; caption?: string | null };

export function sortDocsAttachments(rows: Attachment[]): Attachment[] {
  return [...rows].sort((a, b) => {
    const av = a.sort_order, bv = b.sort_order;
    if (av == null && bv != null) return 1;
    if (av != null && bv == null) return -1;
    if (av != null && bv != null && av !== bv) return av - bv;
    return (a.created_at ?? "").localeCompare(b.created_at ?? "") || a.id.localeCompare(b.id);
  });
}
function Media({ id, video = false, label }: { id: string; video?: boolean; label: string }) {
  const online = useNetworkStore((state) => state.connected ?? state.online);
  const authRevision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const permissionEpoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsPermissionReadEpoch, getDocsPermissionReadEpoch);
  const key = JSON.stringify([id, authRevision, permissionEpoch, online, video]);
  const [media, setMedia] = useState<{ key: string; source: { uri: string } } | null>(null);
  const [transfer, setTransfer] = useState<{ key: string; label: string; active: boolean } | null>(null);
  const controller = useRef<AbortController | null>(null);
  const source = media?.key === key ? media.source : null;
  useEffect(() => {
    const read = new AbortController();
    if (!video || !online) {
      void docsMediaUri(id, Boolean(online), !video, read.signal).then((uri) => {
        if (!read.signal.aborted && uri) setMedia({ key, source: { uri } });
      }).catch(() => {});
    }
    return () => {
      read.abort();
      controller.current?.abort();
      controller.current = null;
    };
  }, [id, key, online, video]);
  useEffect(() => video && source ? pinManagedMedia(source.uri) : undefined, [video, source]);

  const download = async () => {
    if (!online || controller.current) return;
    const current = new AbortController();
    controller.current = current;
    setTransfer({ key, active: true, label: "動画を取得中…" });
    try {
      const result = await docsVideoSource(id, true, current.signal, ({ receivedBytes, percent }) => {
        if (current.signal.aborted) return;
        const amount = percent === undefined ? `${(receivedBytes / 1024 ** 2).toFixed(1)} MB` : `${Math.round(percent)}%`;
        setTransfer({ key, active: true, label: `動画を取得中 ${amount}` });
      });
      if (current.signal.aborted) return;
      if (!result) throw new Error("Video unavailable");
      setMedia({ key, source: result });
      setTransfer(null);
    } catch {
      if (controller.current === current) setTransfer({ key, active: false, label: current.signal.aborted ? "取得を中止しました" : "動画を取得できませんでした" });
    } finally {
      if (controller.current === current) controller.current = null;
    }
  };

  if (video && !source) {
    const status = transfer?.key === key ? transfer : null;
    return <View style={styles.placeholder}>
      {status ? <Text accessibilityLiveRegion="polite">{status.label}</Text> : null}
      {status?.active
        ? <Button onPress={() => controller.current?.abort()}>取得をキャンセル</Button>
        : online && <Button onPress={() => void download()}>{status ? "再試行" : "動画を取得して再生"}</Button>}
      {!online && <Text>動画は保存されていません</Text>}
    </View>;
  }
  if (!source) return <View style={styles.placeholder} accessibilityLabel={`${label}（未取得）`}><Text>画像なし</Text></View>;
  return video
    ? <Video source={source} useNativeControls resizeMode={ResizeMode.CONTAIN} style={styles.media} />
    : <Image source={source} accessibilityLabel={label} style={styles.media} resizeMode="cover" />;
}
export function DocsCards({ cards, onOpen }: { cards: DocsCard[]; onOpen: (id: string) => void }) {
  return <View style={styles.grid}>{cards.map((card) => <Pressable key={card.id} style={styles.card} onPress={() => onOpen(card.id)} accessibilityRole="button">
    {card.cover?.attachment_id ? <Media id={card.cover.attachment_id} label={card.title} /> : <View style={styles.placeholder}><Text>{(card.title || "?").trim().slice(0, 1)}</Text></View>}
    <Text style={styles.title}>{card.title || "無題"}</Text>
    {card.description ? <Text numberOfLines={2}>{card.description}</Text> : null}
    {(card.tags ?? []).concat(card.fields ?? []).length ? <Text style={styles.chips}>{(card.tags ?? []).map((tag) => `#${tag}`).concat((card.fields ?? []).slice(0, 3)).join("  ")}</Text> : null}
  </Pressable>)}</View>;
}
export function DocsAttachments({ nodeId, reloadToken }: { nodeId: string; reloadToken: number }) {
  const online = useNetworkStore((state) => state.connected ?? state.online);
  const authRevision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const permissionEpoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsPermissionReadEpoch, getDocsPermissionReadEpoch);
  const scope = JSON.stringify([nodeId, authRevision, permissionEpoch]);
  const [attachments, setAttachments] = useState<{ scope: string; rows: Attachment[] } | null>(null);
  const rows = attachments?.scope === scope ? attachments.rows : [];
  useEffect(() => {
    const read = new AbortController();
    if (online) void fetchApi<{ attachments?: Attachment[] }>(`/api/docs/nodes/${encodeURIComponent(nodeId)}/attachments`, { signal: read.signal })
      .then((data) => { if (!read.signal.aborted) setAttachments({ scope, rows: sortDocsAttachments(data.attachments ?? []) }); })
      .catch(() => { if (!read.signal.aborted) setAttachments(null); });
    return () => read.abort();
  }, [nodeId, online, reloadToken, scope]);
  return <View>{rows.map((row) => <View key={row.id} style={styles.attachment}>
    <Media id={row.id} video={row.mime_type?.startsWith("video/")} label={row.alt_text || row.caption || row.file_name || "添付"} />
    <Text>{row.caption || row.file_name}</Text>
  </View>)}</View>;
}
export function DocsQueryCards({ query, onOpen, supertagId, reloadToken = 0 }: { query: Record<string, unknown> | null; onOpen: (id: string) => void; supertagId?: string; reloadToken?: number }) {
  const online = useNetworkStore((state) => state.connected ?? state.online);
  const syncFinished = useSyncStatusStore((state) => state.lastFinishedAt);
  const authRevision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const permissionEpoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsPermissionReadEpoch, getDocsPermissionReadEpoch);
  const [result, setResult] = useState<{ key: string; epoch: number; cards: DocsCard[]; status: "loading" | "unsupported" | "error" | "ready" } | null>(null);
  const [retry, setRetry] = useState(0);
  const queryKey = JSON.stringify(query);
  const requestKey = JSON.stringify([queryKey, supertagId ?? null, reloadToken, syncFinished, online, authRevision, retry]);
  useEffect(() => {
    let active = true;
    const epoch = getDocsPermissionReadEpoch();
    const current = () => active && getAuthScopeRevision() === authRevision;
    const valid = () => current() && getDocsPermissionReadEpoch() === epoch;
    const discardChangedPermissions = () => {
      if (current() && getDocsPermissionReadEpoch() !== epoch) setResult({ key: requestKey, epoch: getDocsPermissionReadEpoch(), cards: [], status: "error" });
    };
    setResult({ key: requestKey, epoch, cards: [], status: "loading" });
    if (queryKey === "null") { setResult({ key: requestKey, epoch, cards: [], status: "unsupported" }); return () => { active = false; }; }
    void (async () => {
      const found = await queryLocalDocs(JSON.parse(queryKey), supertagId);
      if (!valid()) { discardChangedPermissions(); return; }
      if (!found.supported) { setResult({ key: requestKey, epoch, cards: [], status: "unsupported" }); return; }
      const covers = await getDocsCovers(found.cards.map((card) => card.id), Boolean(online));
      if (!valid()) { discardChangedPermissions(); return; }
      setResult({ key: requestKey, epoch, cards: found.cards.map((card) => ({ ...card, cover: covers[card.id] ?? null })), status: "ready" });
    })().catch(() => { if (current()) setResult({ key: requestKey, epoch: getDocsPermissionReadEpoch(), cards: [], status: "error" }); });
    return () => { active = false; };
  }, [online, queryKey, supertagId, authRevision, requestKey]);
  const stalePermissions = result?.key === requestKey && result.epoch !== permissionEpoch;
  const current = result?.key === requestKey && !stalePermissions ? result : null;
  return <View><Text>端末に保存されたデータを検索します</Text>
    {!stalePermissions && (!current || current.status === "loading") ? <Text>検索中…</Text> : null}
    {current?.status === "unsupported" ? <Text>この条件は端末で評価できません</Text> : null}
    {stalePermissions || current?.status === "error" ? <><Text>検索結果を取得できませんでした</Text><Button onPress={() => setRetry((value) => value + 1)}>再試行</Button></> : null}
    {current?.status === "ready" && current.cards.length === 0 ? <Text>検索結果はありません</Text> : null}
    {current?.status === "ready" ? <DocsCards cards={current.cards} onOpen={onOpen} /> : null}</View>;
}
type BrowserSelection = { kind: "tag"; tag: DocsSupertag };

function tagSearchText(tag: DocsSupertag) {
  return [tag.name, tag.description ?? "", tag.system_key ?? ""].join(" ").normalize("NFKC").toLocaleLowerCase();
}

function TagTile({ name, icon, color, wide, onPress, detail }: {
  name: string; icon: string; color?: string | null; wide?: boolean; onPress: () => void; detail?: string;
}) {
  const { colors } = useTheme();
  const tint = color && /^#[0-9a-f]{6}$/i.test(color) ? color : colors.primary;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={name}
      android_ripple={{ color: colors.surfaceVariant }}
      onPress={onPress}
      style={[styles.tagTile, {
        width: wide ? "100%" : "48.7%",
        backgroundColor: colors.surface,
        borderColor: colors.outlineVariant,
      }]}
    >
      <View style={[styles.tagIcon, { backgroundColor: /^#[0-9a-f]{6}$/i.test(tint) ? tint + "20" : colors.surfaceVariant }]}>
        <Icon source={icon} size={20} color={tint} />
      </View>
      <View style={styles.tagLabel}>
        <Text variant="bodyMedium" numberOfLines={2} style={{ fontWeight: "600", color: colors.onSurface }}>{name}</Text>
        {detail ? <Text variant="labelSmall" style={{ color: colors.onSurfaceVariant }}>{detail}</Text> : null}
      </View>
      {wide ? <Icon source="chevron-right" size={20} color={colors.onSurfaceVariant} /> : null}
    </Pressable>
  );
}

function SupertagBrowserContent({ onClose, onOpen }: { onClose: () => void; onOpen: (id: string) => void }) {
  const { colors } = useTheme();
  const { width, fontScale } = useWindowDimensions();
  const syncFinished = useSyncStatusStore((state) => state.lastFinishedAt);
  const [tags, setTags] = useState<DocsSupertag[] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<"label" | "record">("label");
  const [selected, setSelected] = useState<BrowserSelection | null>(null);
  useEffect(() => {
    let active = true;
    setError(false);
    void docsRepo.listSupertags().then((result) => {
      if (active) setTags(result);
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [syncFinished, retry]);
  const search = query.trim().replace(/^#/, "").normalize("NFKC").toLocaleLowerCase();
  const visibleTags = (tags ?? []).filter((tag) => (category === "label" ? (tag.definition_role ?? "label") === "label" : tag.definition_role === "record_schema" || tag.definition_role === "app_record") && (!search || tagSearchText(tag).includes(search)));
  const singleColumn = width < 340 || fontScale > 1.35;
  const back = selected ? () => setSelected(null) : undefined;
  const openDocs = (id: string) => { onClose(); onOpen(id); };
  return (
    <FullScreenModalShell
      visible
      title={selected?.tag.name ?? "タグから探す"}
      onClose={onClose}
      onBack={back}
      testID="docs-supertag-browser"
      headerContent={!selected ? (
        <Searchbar
          placeholder="タグを検索"
          accessibilityLabel="タグを検索"
          value={query}
          onChangeText={setQuery}
          autoCorrect={false}
          autoCapitalize="none"
          style={{ height: 44, backgroundColor: colors.surfaceVariant, borderRadius: 12 }}
          inputStyle={{ minHeight: 0, fontSize: 14 }}
        />
      ) : undefined}
    >
      {selected?.kind === "tag" ? (
        <DocsQueryCards key={selected.tag.id} query={{}} supertagId={selected.tag.id} onOpen={openDocs} />
      ) : (
        <View style={styles.tagBrowserContent}>
          <View style={{ flexDirection: "row" }}><Button mode={category === "label" ? "contained" : "text"} onPress={() => setCategory("label")}>タグ</Button><Button mode={category === "record" ? "contained" : "text"} onPress={() => setCategory("record")}>レコード定義</Button></View>
          {tags === null && !error ? <ActivityIndicator size="small" style={{ marginVertical: 12 }} /> : null}
          {error ? <View style={styles.tagStatus}><Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>タグ一覧を取得できませんでした</Text><Button compact onPress={() => setRetry((n) => n + 1)}>再試行</Button></View> : null}
          {visibleTags.length > 0 ? <View style={styles.tagGrid}>
            {visibleTags.map((tag) => (
              <TagTile key={tag.id} name={tag.name || "無題"} icon="pound" color={tag.color} wide={singleColumn} onPress={() => setSelected({ kind: "tag", tag })} />
            ))}
          </View> : null}
          {tags !== null && !error && visibleTags.length === 0 ? <Text variant="bodyMedium" style={{ textAlign: "center", paddingVertical: 20, color: colors.onSurfaceVariant }}>{search ? "一致するタグがありません" : "タグはありません"}</Text> : null}
        </View>
      )}
    </FullScreenModalShell>
  );
}

export function DocsSupertagBrowser({ visible, onClose, onOpen }: { visible: boolean; onClose: () => void; onOpen: (id: string) => void }) {
  const revision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const permissionEpoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsPermissionReadEpoch, getDocsPermissionReadEpoch);
  return visible ? <SupertagBrowserContent key={JSON.stringify([revision, permissionEpoch])} onClose={onClose} onOpen={onOpen} /> : null;
}
const styles = StyleSheet.create({
  tagBrowserContent: { gap: 12 },
  tagGrid: { flexDirection: "row", flexWrap: "wrap", justifyContent: "space-between", gap: 8 },
  tagTile: { minHeight: 48, borderWidth: StyleSheet.hairlineWidth, borderRadius: 12, paddingHorizontal: 10, paddingVertical: 8, flexDirection: "row", alignItems: "center", gap: 8, overflow: "hidden" },
  tagIcon: { width: 30, height: 30, borderRadius: 8, alignItems: "center", justifyContent: "center", flexShrink: 0 },
  tagLabel: { flex: 1, minWidth: 0, gap: 2 },
  tagStatus: { flexDirection: "row", alignItems: "center", flexWrap: "wrap", justifyContent: "space-between" },
  grid: { flexDirection: "row", flexWrap: "wrap", gap: 8, paddingVertical: 8 },
  card: { width: "48%", padding: 8, borderRadius: 8, backgroundColor: "#303446", gap: 5 },
  title: { fontWeight: "700", color: "#cdd6f4" }, chips: { color: "#a6adc8", fontSize: 12 },
  media: { width: "100%", height: 130, borderRadius: 6, backgroundColor: "#181825" },
  placeholder: { width: "100%", height: 130, borderRadius: 6, backgroundColor: "#181825", alignItems: "center", justifyContent: "center" },
  attachment: { marginVertical: 6 },
});
