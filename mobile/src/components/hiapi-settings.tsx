import React, { useCallback, useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { Button, Surface, Switch, Text, TextInput } from "react-native-paper";
import { hiapiApi, type CampaignStatus, type CampaignUpdate } from "../lib/hiapi-api";

const reasons: Record<string, string> = {
  header_unconfigured: "ヘッダー未設定のため無効", disabled: "キャンペーンは無効です",
  outside_period: "キャンペーン期間外です", invalid_limits: "上限設定を確認できません",
  quota_exhausted: "無料枠の上限に達したため無効",
  key_unconfigured: "APIキーが未設定です", accounting_unavailable: "使用量を取得できません",
};
function time(value: string | null): string {
  if (!value || !Number.isFinite(Date.parse(value))) return "取得不可";
  const d = new Date(Date.parse(value) + 9 * 60 * 60 * 1000);
  return `${d.getUTCFullYear()}/${String(d.getUTCMonth() + 1).padStart(2, "0")}/${String(d.getUTCDate()).padStart(2, "0")} ${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")} JST`;
}
const quantity = (value: number | null) => value == null ? "取得不可" : value.toLocaleString("ja-JP");

export function HiapiSettings({ isAdmin }: { isAdmin: boolean }) {
  const [status, setStatus] = useState<CampaignStatus | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [headerName, setHeaderName] = useState("");
  const [headerValue, setHeaderValue] = useState("");
  const [headerChanged, setHeaderChanged] = useState(false);
  const [mode, setMode] = useState<"native" | "text">("native");
  const [effort, setEffort] = useState<"none" | "high" | "max">("none");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const epoch = useRef(0);
  const apply = (s: CampaignStatus) => { setStatus(s); setEnabled(s.enabled); setHeaderName(s.header_name); setMode(s.tool_mode); setEffort(s.reasoning_effort === "high" || s.reasoning_effort === "max" ? s.reasoning_effort : "none"); setHeaderValue(""); setHeaderChanged(false); };
  const reload = useCallback(async (current: number) => {
    try { const result = await hiapiApi.get(); if (epoch.current === current) { apply(result); setMessage(""); } }
    catch { if (epoch.current === current) setMessage("キャンペーン設定を取得できませんでした。接続と権限を確認してください。"); }
  }, []);
  useEffect(() => { const current = ++epoch.current; setStatus(null); setKey(""); setHeaderValue(""); setMessage(""); if (isAdmin) void reload(current); return () => { epoch.current++; }; }, [isAdmin, reload]);
  async function save() {
    if (!isAdmin || !status || busy) return;
    const current = epoch.current; setBusy(true); setMessage("");
    const update: CampaignUpdate = { enabled, header_name: headerName, tool_mode: mode, reasoning_effort: effort };
    if (headerChanged) update.header_value = headerValue;
    try { const result = await hiapiApi.update(update); if (epoch.current === current) { apply(result); setMessage("キャンペーン設定を保存しました。"); } }
    catch { if (epoch.current === current) setMessage("保存できませんでした。入力内容と接続を確認してください。"); }
    finally { if (epoch.current === current) setBusy(false); }
  }
  async function saveKey() {
    if (!isAdmin || !key.trim() || busy) return;
    const current = epoch.current; setBusy(true); setMessage("");
    try { await hiapiApi.saveKey(key.trim()); if (epoch.current === current) { setKey(""); try { const result = await hiapiApi.get(); if (epoch.current === current) { apply(result); setMessage("APIキーを保存しました。"); } } catch { if (epoch.current === current) { setStatus(null); setMessage("APIキーを保存しましたが、状態を取得できませんでした。"); } } } }
    catch { if (epoch.current === current) setMessage("APIキーを保存できませんでした。接続と権限を確認してください。"); }
    finally { if (epoch.current === current) setBusy(false); }
  }
  if (!isAdmin) return null;
  return <Surface style={styles.surface} elevation={0}>
    <Text variant="titleMedium">HiAPI（サーバー経由）</Text>
    <Text variant="bodySmall">HiAPIはサーバー経由で利用します。キャンペーンの利用には過去に1回以上チャージした資格と専用ヘッダーが必要です。資格はHiAPI側で確認してください。</Text>
    <TextInput label="HiAPI APIキー" accessibilityLabel="HiAPI APIキー" value={key} onChangeText={setKey} secureTextEntry autoCapitalize="none" />
    <Button disabled={busy || !key.trim()} onPress={() => void saveKey()}>APIキーを保存</Button>
    {status ? <>
      <Text>状態: {status.active ? "利用可能" : (reasons[status.reason] || "利用不可（詳細を取得できません）")}</Text>
      <Text>期間: {time(status.starts_at)} ～ {time(status.ends_at)}</Text>
      <Text>期間内: {status.in_period ? "はい" : "いいえ"} / ヘッダー: {status.header_configured ? "設定済み" : "未設定"}</Text>
      <Text>今日: {quantity(status.daily_used)} / {quantity(status.daily_limit)} トークン</Text>
      <Text>合計: {quantity(status.total_used)} / {quantity(status.total_limit)} トークン</Text>
      <Text>毎分: {quantity(status.rpm)} / 同時: {quantity(status.concurrency)}</Text>
      <View style={styles.row}><Text>過去にチャージした資格と公式の当日ヘッダーを確認して有効にする</Text><Switch accessibilityLabel="過去にチャージした資格と公式の当日ヘッダーを確認して有効にする" value={enabled} disabled={busy} onValueChange={setEnabled} /></View>
      <TextInput accessibilityLabel="ヘッダー名" label="ヘッダー名" value={headerName} onChangeText={setHeaderName} autoCapitalize="none" />
      <TextInput label="ヘッダー値（変更時のみ入力）" value={headerValue} onChangeText={(v) => { setHeaderValue(v); setHeaderChanged(true); }} secureTextEntry autoCapitalize="none" />
      <Text>{headerChanged ? (headerValue ? "新しい値を保存します" : "保存時に解除します") : (status.header_value_configured ? "ヘッダー値は設定済みです（変更しない場合は空欄）" : "ヘッダー値は未設定です")}</Text>
      <Button disabled={busy} onPress={() => { setHeaderValue(""); setHeaderChanged(true); }}>ヘッダー値を解除</Button>
      <Text>ツール呼び出し: {mode === "native" ? "ネイティブ" : "テキスト"}</Text>
      <View style={styles.row}><Button disabled={busy} onPress={() => setMode("native")}>ネイティブ</Button><Button disabled={busy} onPress={() => setMode("text")}>テキスト</Button></View>
      <Text>思考の強さ: {effort === "none" ? "送らない" : effort}</Text>
      <View style={styles.row}><Button disabled={busy} onPress={() => setEffort("none")}>送らない</Button><Button disabled={busy} onPress={() => setEffort("high")}>high</Button><Button disabled={busy} onPress={() => setEffort("max")}>max</Button></View>
      <Button mode="outlined" disabled={busy} onPress={() => void save()}>キャンペーン設定を保存</Button>
    </> : <Button disabled={busy} onPress={() => void reload(epoch.current)}>再取得</Button>}
    {message ? <Text accessibilityRole="alert">{message}</Text> : null}
  </Surface>;
}
const styles = StyleSheet.create({ surface: { marginHorizontal: 12, marginTop: 16, padding: 16, borderRadius: 12, gap: 8 }, row: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" } });
