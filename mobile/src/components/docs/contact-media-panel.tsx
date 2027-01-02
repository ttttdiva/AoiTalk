import React, { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { Image, Linking, View } from "react-native";
import { Button, Surface, Switch, Text, TextInput } from "react-native-paper";
import { useFocusEffect } from "expo-router";
import * as DocumentPicker from "expo-document-picker";
import { getAuthScopeRevision, subscribeAuthScope } from "../../lib/auth";
import { getDocsPermissionReadEpoch, subscribeDocsPermissionReadEpoch } from "../../repositories/docs";
import { useNetworkStore } from "../../stores/network";
import { captureContactMediaScope, contactMediaUri, listContactMedia, uploadContactMedia, type ContactMediaItem, type ContactMediaScope } from "../../lib/contact-media-api";

function ContactImage({ item, scope }: { item: ContactMediaItem; scope: ContactMediaScope }) {
  const [uri, setUri] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setUri(null);
    void contactMediaUri(scope, item.id, controller.signal).then((value) => { if (!controller.signal.aborted) setUri(value); }).catch(() => {});
    return () => controller.abort();
  }, [item.id, scope]);
  return uri ? <Image source={{ uri }} accessibilityLabel="共有画像" style={{ width: "100%", height: 180 }} resizeMode="contain" /> : <Text>画像を取得できません</Text>;
}

function ContactMediaContent({ nodeId, online, canEdit }: { nodeId: string; online: boolean; canEdit: boolean }) {
  const [scope, setScope] = useState<ContactMediaScope | null>(null);
  const [items, setItems] = useState<ContactMediaItem[] | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const [file, setFile] = useState<DocumentPicker.DocumentPickerAsset | null>(null);
  const [sourceUrl, setSourceUrl] = useState("");
  const [sharedAt, setSharedAt] = useState("");
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");
  const [preserve, setPreserve] = useState(false);
  const [controller, setController] = useState<AbortController | null>(null);
  useFocusEffect(useCallback(() => {
    const active = new AbortController();
    setController(active); setScope(null); setItems(null); setError(""); setBusy(false); setFile(null);
    if (online) void (async () => {
      const current = await captureContactMediaScope();
      const rows = await listContactMedia(current, nodeId, active.signal);
      if (!active.signal.aborted) { setScope(current); setItems(rows); }
    })().catch((e: unknown) => { if (!active.signal.aborted) setError(e instanceof Error ? e.message : "共有画像を取得できませんでした"); });
    return () => { active.abort(); };
  }, [nodeId, online, retry]));
  async function pick() {
    try {
      const result = await DocumentPicker.getDocumentAsync({ type: "image/*", multiple: false, copyToCacheDirectory: true });
      if (!controller?.signal.aborted && !result.canceled) setFile(result.assets[0] ?? null);
    } catch (e) { if (!controller?.signal.aborted) setError(e instanceof Error ? e.message : "画像を選択できませんでした"); }
  }
  async function save() {
    if (!canEdit || busy || !scope || !file || !controller || controller.signal.aborted) return;
    setBusy(true); setError("");
    try {
      await uploadContactMedia(scope, nodeId, file, { source_url: sourceUrl, shared_at: sharedAt, message, note, preserve_original: preserve }, controller.signal);
      if (!controller.signal.aborted) { setFile(null); setSourceUrl(""); setSharedAt(""); setMessage(""); setNote(""); setPreserve(false); }
      try {
        const rows = await listContactMedia(scope, nodeId, controller.signal);
        if (!controller.signal.aborted) setItems(rows);
      } catch {
        if (!controller.signal.aborted) setError("画像は保存されましたが、一覧を更新できませんでした。再読込してください。");
      }
    } catch (e) { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "画像を保存できませんでした"); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <Surface elevation={0} style={{ padding: 12, gap: 8 }}>
    <Text variant="titleMedium">共有画像</Text>
    {!online ? <Text>共有画像の表示と保存には接続が必要です。</Text> : !items && !error ? <Text>読み込み中…</Text> : null}
    {items?.length === 0 && <Text>共有画像はありません。</Text>}
    {items && items.length > 0 ? <TextInput label="共有画像を検索" value={query} onChangeText={setQuery} /> : null}
    {scope && items?.filter((item) => !query || [item.shared_at, item.source_url, item.message, item.note].some(
      (value) => value?.toLocaleLowerCase().includes(query.toLocaleLowerCase()),
    )).map((item) => <View key={item.id} style={{ gap: 4, paddingVertical: 8 }}>
      <ContactImage item={item} scope={scope} />
      {item.shared_at ? <Text>共有日時: {item.shared_at}</Text> : null}
      {item.source_url ? <Text selectable>出典: {item.source_url}</Text> : null}
      {item.source_url && /^https?:\/\//i.test(item.source_url) ? <Button compact onPress={() => void Linking.openURL(item.source_url!).catch(() => setError("出典を開けませんでした"))}>出典を開く</Button> : null}
      {item.message ? <Text>メッセージ: {item.message}</Text> : null}
      {item.note ? <Text>メモ: {item.note}</Text> : null}
    </View>)}
    {online && scope && canEdit && <>
      <Button disabled={busy} onPress={() => void pick()}>画像を選択</Button>
      {file && <>
        <Text>選択中: {file.name}</Text>
        <TextInput label="出典 URL（任意）" value={sourceUrl} onChangeText={setSourceUrl} disabled={busy} autoCapitalize="none" />
        <TextInput label="共有日時（任意、ISO 8601）" value={sharedAt} onChangeText={setSharedAt} disabled={busy} />
        <TextInput label="メッセージ（任意）" value={message} onChangeText={setMessage} disabled={busy} multiline />
        <TextInput label="メモ（任意）" value={note} onChangeText={setNote} disabled={busy} multiline />
        <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}><Text>原本を保持</Text><Switch accessibilityLabel="原本を保持" value={preserve} onValueChange={setPreserve} disabled={busy} /></View>
        <Button mode="contained" disabled={busy} onPress={() => void save()}>{busy ? "保存中…" : "画像を保存"}</Button>
      </>}
    </>}
    {error ? <><Text accessibilityLiveRegion="polite">{error}</Text><Button disabled={busy} onPress={() => setRetry((value) => value + 1)}>再読込</Button></> : null}
  </Surface>;
}

/** Mount only for the Contact system page. */
export function ContactMediaPanel({ nodeId, canEdit }: { nodeId: string; canEdit: boolean }) {
  const authRevision = useSyncExternalStore(subscribeAuthScope, getAuthScopeRevision, getAuthScopeRevision);
  const permissionEpoch = useSyncExternalStore(subscribeDocsPermissionReadEpoch, getDocsPermissionReadEpoch, getDocsPermissionReadEpoch);
  const online = Boolean(useNetworkStore((state) => state.connected ?? state.online));
  return <ContactMediaContent key={JSON.stringify([nodeId, authRevision, permissionEpoch, canEdit])} nodeId={nodeId} online={online} canEdit={canEdit} />;
}
