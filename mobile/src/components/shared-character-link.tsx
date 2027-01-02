import React, { useEffect, useRef, useState } from "react";
import { Alert, View } from "react-native";
import { Button, Text, TextInput } from "react-native-paper";
import * as Crypto from "expo-crypto";
import { resetSharedCharacterContext, sharedCharacterError, sharedCharacterApi, type SharedListItem, type SharedLinkUpdate } from "../lib/shared-character-api";

const diffLabels: Record<string, string> = { management_name: "管理名", name: "名前", kind: "種別", base_shared_id: "一般版", aliases: "別名", description: "説明", personality_summary: "性格", tone: "口調", example_messages: "会話例", appearance: "外見" };
const displayValue = (value: unknown, items: SharedListItem[], key: string) => key === "base_shared_id" ? items.find(i => i.shared_id === value)?.management_name ?? String(value ?? "なし") : Array.isArray(value) ? value.join("、") : value == null ? "なし" : String(value);
type Props = { characterId: string; characterName: string; initial?: { description?: string | null; system_prompt?: string | null; personality_summary?: string | null; example_messages?: string | null; shared_profile_snapshot?: { revision?: number; profile?: { management_name?: string } } | null }; sharedId?: string | null; onChanged: () => void };
export function SharedCharacterLink({ characterId, characterName, initial, sharedId, onChanged }: Props) {
  const [items, setItems] = useState<SharedListItem[]>([]);
  const [status, setStatus] = useState<SharedLinkUpdate | null>(null);
  const [selectedLink, setSelectedLink] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [kind, setKind] = useState<"general" | "u1">(characterName.endsWith("_U1") ? "u1" : "general");
  const [base, setBase] = useState<string | null>(null);
  const [description, setDescription] = useState(initial?.description || initial?.system_prompt || ""); const [personality, setPersonality] = useState(initial?.personality_summary || ""); const [examples, setExamples] = useState(initial?.example_messages || ""); const [appearance, setAppearance] = useState(""); const [success, setSuccess] = useState(""); const [tone, setTone] = useState("");
  const [name, setName] = useState(characterName.replace(/_U1$/, ""));
  const [managementName, setManagementName] = useState(characterName);
  const [aliases, setAliases] = useState("");
  const initializedRevision = useRef("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const operation = useRef<string | null>(null);
  const refreshVersion = useRef(0);
  const run = async (fn: () => Promise<void>) => { if (lock.current) return; lock.current = true; setBusy(true); setError(""); setSuccess(""); try { await fn(); } catch (e) { setError(sharedCharacterError(e)); } finally { lock.current = false; setBusy(false); } };
  const refresh = async () => {
    const version = ++refreshVersion.current;
    const result = await sharedCharacterApi.list();
    const link = sharedId ? (await sharedCharacterApi.checkLink(characterId)).shared_link : null;
    if (version === refreshVersion.current) { setItems(result.data.shared_characters); setStatus(link); }
  };
  useEffect(() => { resetSharedCharacterContext(); }, []);
  useEffect(() => {
    setItems([]); setStatus(null); setSelectedLink(null); setName(characterName.replace(/_U1$/, "")); setManagementName(characterName);
    void refresh().catch((e) => setError(sharedCharacterError(e)));
    return () => { refreshVersion.current += 1; };
  }, [characterId, characterName, sharedId]);
  useEffect(() => { if (!status?.profile) return; const key = `${status.shared_id}:${status.revision}`; if (initializedRevision.current === key) return; initializedRevision.current = key; const p = status.profile; setName(p.name); setManagementName(p.management_name); setDescription(p.description); setPersonality(p.personality_summary); setTone(p.tone); setExamples(p.example_messages); setAppearance(p.appearance); setAliases(p.aliases.join("\n")); setKind(p.kind); setBase(p.base_shared_id ?? null); }, [status]);
  const changed = async () => { const pending = refresh(); onChanged(); await pending; };
  const linkName = items.find((i) => i.shared_id === sharedId)?.management_name ?? initial?.shared_profile_snapshot?.profile?.management_name ?? "オフライン（未取得）";
  const linkRevision = status?.revision ?? initial?.shared_profile_snapshot?.revision;
  const candidate = items.find((i) => i.shared_id === selectedLink);
  if (sharedId && status?.managed_by_other_user === true) return <View style={{ margin: 16, padding: 16, backgroundColor: "#1e1e2e", gap: 8 }}>
    <Text variant="titleMedium">共有キャラクター連携</Text>
    {error ? <Text accessibilityLiveRegion="polite">{error}</Text> : null}
    <Text>リンク先: {linkName} / 適用中: 版 {linkRevision}</Text>
    <Text>この共有キャラクターは別のユーザーが管理しています。適用中の版の内容は確認できます。版の確認・適用・リンク解除・新版の登録は、管理しているユーザーが行ってください。</Text>
    <Button disabled>リンク解除</Button>
  </View>;
  return <View style={{ margin: 16, padding: 16, backgroundColor: "#1e1e2e", gap: 8 }}>
    <Text variant="titleMedium">共有キャラクター連携</Text><Text>オンライン時のみ操作できます。適用中の版は自動更新されません。</Text>
    {error ? <Text accessibilityLiveRegion="polite">{error}</Text> : null}{success ? <Text accessibilityLiveRegion="polite">{success}</Text> : null}
    <Button disabled={busy} onPress={() => void run(refresh)}>連携情報を再読み込み</Button>
    {sharedId ? <><Text>リンク先: {linkName} / 適用中: {linkRevision != null ? `版 ${linkRevision}` : "オフライン（未取得）"}{status?.withdrawn ? "（撤回済み）" : ""}</Text><Button disabled={busy} onPress={() => Alert.alert("リンク解除", `${linkName}（${linkRevision != null ? `版 ${linkRevision}` : "版未取得"}）のリンクを解除しますか？`, [{ text: "キャンセル", style: "cancel" }, { text: "解除", style: "destructive", onPress: () => void run(async () => { await sharedCharacterApi.unlink(characterId); await changed(); }) }])}>リンク解除</Button></> : <Text>未連携</Text>}
    {status?.has_update ? <><Text>最新版 {status.head_revision} との差分</Text>{Object.entries(status.differences ?? {}).map(([key, diff]) => <View key={key} style={{ backgroundColor: "#38384a", padding: 6 }}><Text>{diffLabels[key] ?? key}</Text><View style={{ flexDirection: "row" }}><Text style={{ flex: 1 }}>旧: {displayValue(diff.current, items, key)}</Text><Text style={{ flex: 1 }}>新: {displayValue(diff.head, items, key)}</Text></View></View>)}<Button disabled={busy || !status.head_revision_id || !!status.withdrawn} onPress={() => Alert.alert("この版を適用", `${linkName}（版 ${status.head_revision}）を適用しますか？`, [{ text: "キャンセル", style: "cancel" }, { text: "適用", onPress: () => void run(async () => { await sharedCharacterApi.apply(characterId, status.head_revision_id!); await changed(); setSuccess("最新版を適用しました"); }) }])}>この版を適用</Button></> : null}
    <Text>リンク先を選択して最新版を適用</Text>{items.filter((item) => !(item as SharedListItem & { withdrawn?: boolean }).withdrawn).map((item) => <Button key={item.shared_id} disabled={busy || !item.head_revision_id} onPress={() => setSelectedLink(item.shared_id)}>{item.management_name}（版 {item.revision}）{selectedLink === item.shared_id ? " ✓" : ""}</Button>)}<Button disabled={busy || !candidate?.head_revision_id} onPress={() => void run(async () => { if (!candidate?.head_revision_id) return; await sharedCharacterApi.link(characterId, candidate.head_revision_id); await changed(); setSuccess("共有キャラを適用しました"); })}>リンク</Button>
    <Text>このキャラの現在設定から{sharedId ? "新版を登録" : "共有キャラを作成"}</Text>
    <View style={{ flexDirection: "row" }}><Button onPress={() => {operation.current = null; setKind("general"); setBase(null);}}>一般版{kind === "general" ? " ✓" : ""}</Button><Button onPress={() => {operation.current = null; setKind("u1");}}>独自版 _U1{kind === "u1" ? " ✓" : ""}</Button></View>
    {kind === "u1" ? <><Text>一般版へのリンク</Text><Button onPress={() => {operation.current = null; setBase(null);}}>リンクなし{!base ? " ✓" : ""}</Button>{items.filter((item) => item.kind === "general" && !(item as SharedListItem & { withdrawn?: boolean }).withdrawn).map((item) => <Button key={item.shared_id} onPress={() => {operation.current = null; setBase(item.shared_id);}}>{item.management_name}{base === item.shared_id ? " ✓" : ""}</Button>)}</> : null}
    <TextInput label="管理名（最大100文字）" maxLength={100} value={managementName} onChangeText={(v) => {operation.current = null; setManagementName(v);}} />
    <TextInput label="物語・会話中の名前（最大100文字）" maxLength={100} value={name} onChangeText={(v) => {operation.current = null; setName(v);}} />
    {([["説明", description, setDescription], ["性格", personality, setPersonality], ["会話例", examples, setExamples], ["外見", appearance, setAppearance]] as const).map(([label, value, setter]) => <TextInput key={label} accessibilityLabel={label} label={label} multiline value={value} onChangeText={(v) => { operation.current = null; setter(v); }} />)}
    <TextInput accessibilityLabel="口調" label="口調（最大1000文字）" maxLength={1000} multiline value={tone} onChangeText={(v) => {operation.current = null; setTone(v);}} />
    <TextInput label="別名（1行1件）" multiline value={aliases} onChangeText={(value) => { operation.current = null; setAliases(value); }} />
    {status?.has_update ? <Text>新版の登録前に最新版を適用してください。</Text> : null}
    {!sharedId ? <Button disabled={busy || (kind === "u1" && !base)} onPress={() => void run(async () => { const key = operation.current ?? Crypto.randomUUID(); operation.current = key; const result = await sharedCharacterApi.createFromCharacter(characterId, { aliases: aliases.split("\n").map(s => s.trim()).filter(Boolean), tone, name, description, personality_summary: personality, example_messages: examples, appearance, management_name: managementName, kind, base_shared_id: kind === "u1" ? base : null, operation_key: key, expected_revision: 0 }); await sharedCharacterApi.link(characterId, result.revision.revision_id); operation.current = null; setSuccess("共有キャラを作成して適用しました"); await changed(); })}>共有キャラを作成</Button> : null}
    {sharedId && status ? <Button disabled={busy || !!status.withdrawn || !!status.has_update} onPress={() => void run(async () => { const key = operation.current ?? Crypto.randomUUID(); operation.current = key; await sharedCharacterApi.createFromCharacter(characterId, { aliases: aliases.split("\n").map(s => s.trim()).filter(Boolean), tone, name, description, personality_summary: personality, example_messages: examples, appearance, management_name: managementName, shared_id: sharedId, expected_revision: status.head_revision ?? undefined, operation_key: key }); operation.current = null; setSuccess("新版を登録しました"); await refresh(); })}>共有キャラの新版を登録</Button> : null}
  </View>;
}
