import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, View } from "react-native";
import { Button, Text, TextInput } from "react-native-paper";
import * as Crypto from "expo-crypto";
import { resetSharedCharacterContext, sharedCharacterError, sharedCharacterApi, type SharedListItem, type SharedProfile, type SharedRevision } from "../lib/shared-character-api";

const fields = [
  ["management_name", "管理名", 100], ["name", "物語・会話中の名前", 100],
  ["description", "説明", 4000], ["personality_summary", "性格", 1000], ["tone", "口調", 1000],
  ["example_messages", "会話例", 4000], ["appearance", "外見", 2000],
] as const;
const diffLabels: Record<string, string> = { management_name: "管理名", name: "名前", kind: "種別", base_shared_id: "一般版", aliases: "別名", description: "説明", personality_summary: "性格", tone: "口調", example_messages: "会話例", appearance: "外見" };
const displayValue = (value: unknown) => Array.isArray(value) ? value.join("、") : value == null ? "なし" : String(value);
export function profileDifferences(a: SharedProfile, b: SharedProfile) {
  return (["management_name", "name", "kind", "base_shared_id", "aliases", "description", "personality_summary", "tone", "example_messages", "appearance"] as (keyof SharedProfile)[]).filter((key) => JSON.stringify(a[key]) !== JSON.stringify(b[key]));
}
export function SharedCharacterPanel({ onEditorLayout }: { onEditorLayout?: (y: number) => void } = {}) {
  const editorY = useRef(0);
  const scrollPending = useRef(false);
  const [items, setItems] = useState<SharedListItem[]>([]);
  const [query, setQuery] = useState(""); const [filter, setFilter] = useState<"all" | "general" | "u1">("all"); const [success, setSuccess] = useState("");
  const [error, setError] = useState("");
  const [history, setHistory] = useState<SharedRevision[]>([]);
  const [profile, setProfile] = useState<SharedProfile | null>(null);
  const [aliases, setAliases] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [compareA, setCompareA] = useState(0);
  const [compareB, setCompareB] = useState(0);
  const [withdrawn, setWithdrawn] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadingList, setLoadingList] = useState(false);
  const lock = useRef(false);
  const operation = useRef<string | null>(null);
  const refresh = useCallback(async () => {
    setLoadingList(true);
    try { const result = await sharedCharacterApi.list(); setItems(result.data.shared_characters); setError(""); }
    catch (e) { setItems([]); setError(sharedCharacterError(e)); }
    finally { setLoadingList(false); }
  }, []);
  useEffect(() => { resetSharedCharacterContext(); void refresh(); }, [refresh]);
  const open = async (id: string, scroll = false) => {
    setBusy(true); setError(""); setSuccess("");
    try {
      const list = (await sharedCharacterApi.list()).data.shared_characters;
      setItems(list);
      const item = list.find((entry) => entry.shared_id === id) as (SharedListItem & { withdrawn?: boolean; head_revision_id?: string }) | undefined;
      if (!item) throw new Error("共有キャラクターが見つかりません");
      const headId = item.head_revision_id ?? (await sharedCharacterApi.head(id)).data.head_revision_id;
      const chain: SharedRevision[] = [];
      let next: string | null = headId;
      while (next) { const rev: SharedRevision = (await sharedCharacterApi.revision(next)).data.revision; chain.push(rev); next = rev.previous_revision_id; }
      const status = (await sharedCharacterApi.checkUpdate(id, chain[0].revision)).data;
      setWithdrawn(status.withdrawn); setHistory(chain); setSelected(id); setProfile(chain[0].profile); setAliases(chain[0].profile.aliases.join("\n")); setCompareA(0); setCompareB(Math.min(1, chain.length - 1)); operation.current = null; scrollPending.current = scroll; requestAnimationFrame(() => { if (scrollPending.current) { onEditorLayout?.(editorY.current); scrollPending.current = false; } });
    } catch (e) { setError(sharedCharacterError(e)); }
    finally { setBusy(false); }
  };
  const create = () => { setSuccess(""); setError(""); setSelected(null); setHistory([]); setWithdrawn(false); setAliases(""); operation.current = null; setProfile({ shared_id: Crypto.randomUUID(), kind: "general", base_shared_id: null, management_name: "", name: "", aliases: [], description: "", personality_summary: "", tone: "", example_messages: "", appearance: "", representative_asset: null, owner: "41" }); };
  const edit = (patch: Partial<SharedProfile>) => { operation.current = null; setProfile((old) => old ? { ...old, ...patch } : old); };
  const save = async () => {
    if (!profile || lock.current) return;
    lock.current = true; setBusy(true); setError(""); setSuccess("");
    const key = operation.current ?? Crypto.randomUUID(); operation.current = key;
    try { await sharedCharacterApi.register({ ...profile, aliases: aliases.split("\n").map((x) => x.trim()).filter(Boolean) }, history[0]?.revision ?? 0, key); operation.current = null; await refresh(); await open(profile.shared_id); setSuccess("保存しました"); }
    catch (e) { setError(sharedCharacterError(e)); }
    finally { lock.current = false; setBusy(false); }
  };
  const withdraw = () => { if (!selected) return; setError(""); setSuccess(""); Alert.alert("共有キャラクターを撤回", "この共有キャラクターを撤回しますか？適用済みの設定は残ります。", [{ text: "キャンセル", style: "cancel" }, { text: "撤回", style: "destructive", onPress: () => { void (async () => { try { await sharedCharacterApi.withdraw(selected); await open(selected); await refresh(); setSuccess("撤回しました"); } catch (e) { setError(sharedCharacterError(e)); } })(); } }]); };
  return <View style={{ padding: 16, gap: 10 }}>
    <Text>共有キャラクターは会話キャラやエージェントとは別の共通設定です。オンライン時のみ利用できます。オフラインの変更は保存・送信待ちにしません。</Text>
    {success ? <Text accessibilityLiveRegion="polite">{success}</Text> : null}{busy || loadingList ? <Text>読み込み中...</Text> : null}{error ? <Text accessibilityLiveRegion="polite">{error}</Text> : null}
    <Button disabled={busy} onPress={() => void refresh()}>一覧を再読み込み</Button><Button disabled={busy} onPress={create}>新規作成</Button>
    <TextInput accessibilityLabel="名前・別名を検索" label="検索" value={query} onChangeText={setQuery} /><View style={{ flexDirection: "row" }}>{(["all", "general", "u1"] as const).map(k => <Button key={k} onPress={() => setFilter(k)}>{k === "all" ? "すべて" : k === "general" ? "一般版" : "独自版_U1"}{filter === k ? " ✓" : ""}</Button>)}</View>{items.filter(item => (filter === "all" || item.kind === filter) && (item.management_name.includes(query) || item.name.includes(query) || (item.aliases ?? []).some(alias => alias.includes(query)))).map((item) => <Button key={item.shared_id} disabled={busy} onPress={() => void open(item.shared_id, true)}>{item.management_name} / {item.kind === "general" ? "一般版" : "独自版 _U1"} / 最新版 {item.revision}{(item as SharedListItem & { withdrawn?: boolean }).withdrawn ? " / 撤回済み" : ""}{item.base_shared_id ? ` / 一般版 ${items.find((x) => x.shared_id === item.base_shared_id)?.management_name ?? item.base_shared_id}` : ""}</Button>)}
    {profile ? <View style={{ gap: 8 }} onLayout={(event) => { editorY.current = event.nativeEvent.layout.y; if (scrollPending.current) { onEditorLayout?.(editorY.current); scrollPending.current = false; } }}>
      {error ? <Text accessibilityLiveRegion="polite">{error}</Text> : null}{success ? <Text accessibilityLiveRegion="polite">{success}</Text> : null}
      <Text variant="titleMedium">{selected ? (withdrawn ? `閲覧（撤回済み・版 ${history[0]?.revision}）` : `詳細・編集（最新版 ${history[0]?.revision}）`) : "新規作成"}</Text>
      <View style={{ flexDirection: "row" }}><Button disabled={withdrawn} onPress={() => edit({kind: "general", base_shared_id: null})}>一般版{profile.kind === "general" ? " ✓" : ""}</Button><Button disabled={withdrawn} onPress={() => edit({kind: "u1"})}>独自版 _U1{profile.kind === "u1" ? " ✓" : ""}</Button></View>
      {profile.kind === "u1" ? <><Text>一般版へのリンク</Text><Button disabled={withdrawn} onPress={() => edit({base_shared_id: null})}>リンクなし</Button>{items.filter((i) => i.kind === "general").map((i) => <Button key={i.shared_id} disabled={withdrawn} onPress={() => edit({base_shared_id: i.shared_id})}>{i.management_name}{profile.base_shared_id === i.shared_id ? " ✓" : ""}</Button>)}</> : null}
      {fields.map(([key, label, max]) => <TextInput key={key} label={`${label}（最大${max}文字）`} value={profile[key]} maxLength={max} editable={!withdrawn} accessibilityLabel={label} multiline={max > 100} onChangeText={(value) => edit({ [key]: value })} />)}
      <TextInput label="別名（1行1件、最大20件・各100文字）" value={aliases} editable={!withdrawn} accessibilityLabel="別名" multiline onChangeText={(value) => { operation.current = null; setAliases(value); }} />
      <Button mode="contained" disabled={busy || withdrawn || (profile.kind === "u1" && !profile.base_shared_id)} onPress={() => void save()}>保存して新版を登録</Button>
      {selected ? <><Button disabled={busy} onPress={() => Alert.alert("再読み込み", "編集中の内容が失われます。再読み込みしますか？", [{ text: "キャンセル", style: "cancel" }, { text: "再読み込み", onPress: () => void open(selected) }])}>詳細を再読み込み</Button><Button disabled={busy || withdrawn} onPress={withdraw}>撤回</Button></> : null}
      {history.length ? <><Text variant="titleMedium">版履歴・比較する2版を選択</Text>{history.map((rev, index) => <View key={rev.revision_id} style={{ flexDirection: "row", alignItems: "center" }}><Text>版 {rev.revision}　{new Date(rev.created_at).toLocaleString()}</Text><Button onPress={() => setCompareA(index)}>比較元{compareA === index ? " ✓" : ""}</Button><Button onPress={() => setCompareB(index)}>比較先{compareB === index ? " ✓" : ""}</Button></View>)}{profileDifferences(history[compareA].profile, history[compareB].profile).length === 0 ? <Text>差分なし</Text> : null}{profileDifferences(history[compareA].profile, history[compareB].profile).map((key) => <Text key={key}>{diffLabels[key] ?? key}: 旧: {key === "base_shared_id" ? items.find(i => i.shared_id === history[compareA].profile[key])?.management_name ?? "なし" : displayValue(history[compareA].profile[key])} → 新: {key === "base_shared_id" ? items.find(i => i.shared_id === history[compareB].profile[key])?.management_name ?? "なし" : displayValue(history[compareB].profile[key])}</Text>)}</> : null}
    </View> : null}
  </View>;
}
