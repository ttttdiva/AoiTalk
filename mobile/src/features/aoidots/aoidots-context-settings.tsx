import React, { useEffect, useState } from "react";
import { ScrollView, StyleSheet, TextInput, View } from "react-native";
import { Button, Text } from "react-native-paper";
import { AoiDotsPrioritySettings } from "./aoidots-priority-settings";
import { AoiDotsFastshSettings } from "./aoidots-fastsh-settings";
import { aoidotsApi, type AoiDotsContextSettings, type AoiDotsContextSettingsResponse } from "../../lib/aoidots-api";

const fields = [
  ["max_output_tokens", "出力上限", "tokens", 1, undefined, "Auto: モデルの既定"],
  ["context_window_tokens", "コンテキスト窓", "tokens", 1024, 1050000, "Auto: モデルと接続先から判定"],
  ["compaction_percent", "圧縮開始", "%", 1, 100, "Auto: 80%"],
  ["retain_history_tokens", "圧縮後に残す履歴", "tokens", 1, undefined, "Auto: コンテキスト窓の16%"],
  ["cache_min_prefix_tokens", "キャッシュ対象の最小入力", "tokens", 1, undefined, "Auto: 1024 tokens"],
] as const;
type Field = typeof fields[number][0];
type Draft = Record<Field, string> & { cache_reuse: "auto" | "off"; cache_retention: "auto" | "short" | "long" };
const toDraft = (s: AoiDotsContextSettings): Draft => ({
  max_output_tokens: s.max_output_tokens?.toString() ?? "",
  context_window_tokens: s.context_window_tokens?.toString() ?? "", compaction_percent: s.compaction_percent?.toString() ?? "",
  retain_history_tokens: s.retain_history_tokens?.toString() ?? "", cache_min_prefix_tokens: s.cache_min_prefix_tokens?.toString() ?? "",
  cache_reuse: s.cache_reuse, cache_retention: s.cache_retention,
});

export function AoiDotsContextSettings({ online, header }: { online: boolean; header?: React.ReactNode }) {
  const [data, setData] = useState<AoiDotsContextSettingsResponse | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    if (!online) return () => { active = false; };
    setBusy(true); setError(null);
    aoidotsApi.getContextSettings().then((value) => { if (active) { setData(value); setDraft(toDraft(value.settings)); } })
      .catch(() => { if (active) setError("設定を取得できませんでした。"); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [online, revision]);
  const save = async () => {
    if (!draft || !data?.can_update || !online) return;
    const payload: AoiDotsContextSettings = { ...data.settings, cache_reuse: draft.cache_reuse, cache_retention: draft.cache_retention };
    for (const [key, label, , min, max] of fields) {
      const text = draft[key].trim();
      if (text && (!/^\d+$/.test(text) || !Number.isSafeInteger(Number(text)) || Number(text) < min || (max !== undefined && Number(text) > max))) {
        setError(`${label}は${min}${max === undefined ? "以上" : `〜${max}`}の整数を入力してください。`); return;
      }
      payload[key] = text ? Number(text) : null;
    }
    setBusy(true); setError(null); setNotice(null);
    try { const result = await aoidotsApi.patchContextSettings(payload); setData(result); setDraft(toDraft(result.settings)); setNotice("設定を保存しました。"); }
    catch { setError("設定を保存できませんでした。接続と権限を確認してください。"); }
    finally { setBusy(false); }
  };
  const editable = Boolean(data?.can_update && online && !busy);
  return <ScrollView style={styles.screen} contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled" testID="aoidots-context-settings">
    {header}
    <AoiDotsPrioritySettings online={online} />
    <AoiDotsFastshSettings online={online} />
    <Text style={styles.heading}>コンテキストとキャッシュ</Text>
    <Text style={styles.text}>空欄は Auto です。接続先や実行方式が対応しない設定は適用されません。</Text>
    {!online ? <Text style={styles.text}>オフラインのため設定を取得・保存できません。</Text> : null}
    {data && !data.can_update ? <Text style={styles.text}>この設定は閲覧のみです。</Text> : null}
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {notice ? <Text style={styles.text}>{notice}</Text> : null}
    {!data && online ? <Button onPress={() => setRevision((v) => v + 1)} disabled={busy}>{busy ? "読み込み中…" : "再取得"}</Button> : null}
    {draft && data ? <>
      {fields.map(([key, label, unit, min, max, auto]) => <View key={key} style={styles.field}>
        <Text style={styles.label}>{label} ({unit})</Text>
        <TextInput testID={`aoidots-setting-${key}`} accessibilityLabel={`${label} (${unit})`} editable={editable} keyboardType="number-pad" value={draft[key]} onChangeText={(value) => setDraft({ ...draft, [key]: value })} placeholder="Auto" placeholderTextColor="#a6adc8" style={styles.input} />
        <Text style={styles.hint}>{auto} / {min}{max === undefined ? "以上" : `〜${max}`} / 既定: {data.defaults[key] ?? "Auto"}</Text>
      </View>)}
      {([ ["cache_reuse", "キャッシュ再利用", ["auto", "off"]], ["cache_retention", "キャッシュ保持", ["auto", "short", "long"]] ] as const).map(([key, label, options]) => <View key={key} style={styles.field}>
        <Text style={styles.label}>{label}（既定: {data.defaults[key]}）</Text>
        <View style={styles.row}>{options.map((option) => <Button key={option} compact mode={draft[key] === option ? "contained" : "outlined"} disabled={!editable} onPress={() => setDraft({ ...draft, [key]: option })}>{option}</Button>)}</View>
      </View>)}
      <Text style={styles.hint}>キャッシュの再利用・保持は対応する接続先のみで有効です。対応しない接続先では指定できません。</Text>
      <View style={styles.row}><Button mode="contained" testID="aoidots-settings-save" disabled={!editable} onPress={() => void save()}>保存</Button><Button testID="aoidots-settings-reset" disabled={!editable} onPress={() => { setDraft(toDraft(data.defaults)); setError(null); setNotice("既定値を入力しました。保存すると反映されます。"); }}>既定値に戻す</Button></View>
    </> : null}
  </ScrollView>;
}
const styles = StyleSheet.create({ screen: { flex: 1, backgroundColor: "#11111b" }, content: { padding: 16, gap: 12 }, heading: { color: "#cdd6f4", fontSize: 18, fontWeight: "bold" }, text: { color: "#cdd6f4" }, label: { color: "#cdd6f4", fontWeight: "bold" }, hint: { color: "#a6adc8", fontSize: 12 }, error: { color: "#f38ba8" }, field: { gap: 4 }, input: { color: "#cdd6f4", backgroundColor: "#262637", borderRadius: 6, padding: 8 }, row: { flexDirection: "row", flexWrap: "wrap", gap: 6 } });
