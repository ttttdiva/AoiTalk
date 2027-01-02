import React, { useCallback, useEffect, useRef, useState } from "react";
import { ActivityIndicator, Pressable, RefreshControl, ScrollView, StyleSheet, View } from "react-native";
import { useFocusEffect } from "expo-router";
import { Button, Text, TextInput, useTheme } from "react-native-paper";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { fetchApi } from "../../../lib/api-client";
import { useAuth } from "../../../contexts/AuthContext";
import { useNetworkStore } from "../../../stores/network";
import type { components } from "../../../types/api-types.gen";

type Snapshot = components["schemas"]["ProviderUsageLimitsResponse"];
type Provider = components["schemas"]["ProviderUsage"];
type UsageWindow = components["schemas"]["UsageWindow"];
const statuses: Record<string, string> = { ok: "取得済み", stale: "古い観測値", unavailable: "取得不可", not_configured: "未設定", auth_required: "再ログインが必要", error: "取得失敗" };
const units: Record<string, string> = { tokens: "トークン", requests: "リクエスト", usd: "USD", percent: "%" };
const date = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString("ja-JP") : "不明";
const valueText = (value: number | null | undefined, unit: string) => value == null ? "不明" : `${new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 4 }).format(value)} ${units[unit] ?? unit}`;
function resetText(value: string | null | undefined, now: number) {
  if (!value || !Number.isFinite(Date.parse(value))) return "リセット時刻不明";
  const ms = Date.parse(value) - now;
  if (ms <= 0) return "リセット済み（再取得待ち）";
  const minutes = Math.ceil(ms / 60000);
  return `リセットまで あと${Math.floor(minutes / 60)}時間${minutes % 60}分`;
}
function Meter({ provider, item, now }: { provider: Provider; item: UsageWindow; now: number }) {
  const { colors } = useTheme();
  const [open, setOpen] = useState(false);
  const percent = item.used_percent == null || !Number.isFinite(item.used_percent) ? null : Math.max(0, Math.min(100, item.used_percent));
  const color = percent != null && percent >= 90 ? colors.error : percent != null && percent >= 70 ? "#c47b00" : colors.primary;
  return <View style={styles.meter}>
    <Pressable accessibilityRole="button" accessibilityLabel={`${item.label}の詳細`} accessibilityState={{ expanded: open }} onPress={() => setOpen(!open)}>
      <Text variant="titleSmall">{item.label} ⓘ</Text>
      <Text>{percent == null ? "取得不可" : `${Number(percent.toFixed(1))}%`} · {provider.id === "jev" ? "確認時点" : resetText(item.resets_at, now)}</Text>
      {percent == null ? <View accessibilityLabel={`${item.label}: 使用率不明`} style={[styles.track, styles.unknownTrack, { backgroundColor: colors.surfaceVariant, borderColor: colors.outline, borderWidth: 1 }]}>{Array.from({ length: 40 }, (_, index) => <View key={index} style={styles.stripeCell}><View style={[styles.stripe, { backgroundColor: colors.onSurfaceVariant }]} /></View>)}</View> :
        <View accessible accessibilityRole="progressbar" accessibilityLabel={item.label} accessibilityValue={{ min: 0, max: 100, now: percent }} style={[styles.track, { backgroundColor: colors.surfaceVariant }]}><View style={{ width: `${percent}%`, height: "100%", backgroundColor: color }} /></View>}
    </Pressable>
    {open &&<View style={styles.details}>
      <Text>使用済み: {valueText(item.used, item.unit)}</Text><Text>上限: {valueText(item.limit, item.unit)}</Text><Text>残量: {valueText(item.remaining, item.unit)}</Text>
      <Text>リセット: {date(item.resets_at)}</Text><Text>期間: {item.window_duration_seconds == null ? "不明" : `${Math.round(item.window_duration_seconds / 60)}分`}</Text>
      <Text>取得元: {provider.source || "不明"}</Text><Text>観測時刻: {date(provider.observed_at)}</Text>{item.note ? <Text>{item.note}</Text> : null}
    </View>}
  </View>;
}
type JevCredit = components["schemas"]["JevCreditObservation"];
const creditFields = [
  ["grant_usd", "月次付与額 (USD)"],
  ["remaining_usd", "月次残額 (USD)"],
  ["expires_on", "有効期限 (YYYY-MM-DD)"],
  ["cumulative_spend_usd", "累計利用額 (USD・任意)"],
  ["cumulative_tokens", "累計トークン (任意)"],
  ["cumulative_paid_usd", "累計自己負担額 (USD・任意)"],
] as const;
function JevCreditEditor({ onSaved, connected }: { onSaved: (snapshot: Snapshot) => void; connected: boolean }) {
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const save = async () => {
    setSaving(true);
    setNotice("");
    const body: JevCredit = {
      grant_usd: values.grant_usd,
      remaining_usd: values.remaining_usd,
      expires_on: values.expires_on,
      cumulative_spend_usd: values.cumulative_spend_usd || null,
      cumulative_tokens: values.cumulative_tokens ? Number(values.cumulative_tokens) : null,
      cumulative_paid_usd: values.cumulative_paid_usd || null,
    };
    try {
      onSaved(await fetchApi<Snapshot>("/api/provider-usage/jev/credit", {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }, 30000));
      setNotice("公式確認値を保存しました。");
      setValues({});
    } catch {
      setNotice("保存できませんでした。金額・日付・管理者権限を確認してください。");
    } finally { setSaving(false); }
  };
  return <View style={styles.details}>
    <Button mode="text" onPress={() => setOpen(!open)}>{open ? "入力を閉じる" : "公式残高を記録"}</Button>
    {open && <>
      <Text>TypeSafe BillingのMonthly creditを入力。自動更新値ではありません。</Text>
      {creditFields.map(([key, label]) => <TextInput key={key} mode="outlined" label={label}
        accessibilityLabel={label} value={values[key] ?? ""}
        keyboardType={key === "expires_on" ? "default" : key === "cumulative_tokens" ? "number-pad" : "decimal-pad"}
        editable={!saving} onChangeText={(value) => setValues((previous) => ({ ...previous, [key]: value }))} />)}
      <Button mode="contained" loading={saving}
        disabled={!connected || saving || !values.grant_usd || !values.remaining_usd || !values.expires_on}
        onPress={() => void save()}>保存</Button>
    </>}
    {!!notice && <Text accessibilityLiveRegion="polite">{notice}</Text>}
  </View>;
}
function UsageScreen({ cacheKey, isAdmin }: { cacheKey: string; isAdmin: boolean }) {
  const { colors } = useTheme();
  const connected = useNetworkStore((state) => state.connected);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [now, setNow] = useState(Date.now());
  const sequence = useRef(0);
  const busy = useRef(false);
  const load = useCallback(async (refresh = false) => {
    if (busy.current) return;
    const current = ++sequence.current;
    if (refresh) { busy.current = true; setRefreshing(true); }
    try {
      const result = await fetchApi<Snapshot>(`/api/provider-usage/limits${refresh ? "/refresh" : ""}`, refresh ? { method: "POST" } : undefined, refresh ? 60000 : 10000);
      if (current === sequence.current) { setSnapshot(result); setError(""); setNow(Date.now()); }
      void AsyncStorage.setItem(cacheKey, JSON.stringify(result)).catch(() => undefined);
    } catch { if (current === sequence.current) setError("AI利用枠の取得に失敗しました"); }
    finally { if (refresh && current === sequence.current) { busy.current = false; setRefreshing(false); } }
  }, [cacheKey]);
  useEffect(() => {
    AsyncStorage.getItem(cacheKey).then((raw) => {
      if (!raw) return;
      const cached = JSON.parse(raw) as Snapshot;
      setSnapshot((value) => value ?? cached);
    }).catch(() => undefined);
  }, [cacheKey]);
  useFocusEffect(useCallback(() => {
    void load();
    const timer = setInterval(() => { setNow(Date.now()); void load(); }, 60000);
    return () => { clearInterval(timer); sequence.current++; busy.current = false; setRefreshing(false); };
  }, [load]));
  return <ScrollView style={{ flex: 1, backgroundColor: colors.background }} contentContainerStyle={styles.content} refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => void load(true)} />}>
    <Button mode="outlined" onPress={() => void load(true)} disabled={refreshing} loading={refreshing}>再取得</Button>
    {!connected && <Text>オフラインです</Text>}
    {!!error && <Text accessibilityRole="alert" style={{ color: colors.error }}>{error}</Text>}
    {snapshot && (!!error || !connected) ? <Text>古い値を表示しています（取得: {date(snapshot.generated_at)}）</Text> : null}
    {!snapshot && !error && <ActivityIndicator accessibilityLabel="取得中" />}
    {snapshot?.providers.map((provider) => <View key={provider.id} style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant }]}>
      <View style={styles.heading}><Text variant="titleMedium">{provider.label}</Text><Text style={[styles.badge, { borderColor: colors.outline }]}>{statuses[provider.status] ?? provider.status}</Text></View>
      {provider.detail_message ? <Text>{provider.detail_message}</Text> : null}
      {!provider.windows?.length && provider.observed_at ? <Text>{provider.id === "grok_bot" && provider.detail_message?.includes("を検知") ? "検知時刻" : "観測時刻"}: {date(provider.observed_at)}</Text> : null}
      {!provider.windows?.length ? <Text>利用率を取得できません</Text> : provider.windows.map((item) => <Meter key={item.key} provider={provider} item={item} now={now} />)}
      {provider.id === "jev" && isAdmin && <JevCreditEditor connected={connected} onSaved={(result) => {
        sequence.current++; busy.current = false; setRefreshing(false); setSnapshot(result); setError("");
        void AsyncStorage.setItem(cacheKey, JSON.stringify(result)).catch(() => undefined);
      }} />}
    </View>)}
  </ScrollView>;
}
export default function ProviderUsageSettingsScreen() {
  const { isAuthenticated, user } = useAuth();
  if (!isAuthenticated) return <Text>ログイン後にAI利用枠を表示します。</Text>;
  const userKey = user?.user_id ?? "authenticated";
  return <UsageScreen key={userKey} isAdmin={user?.role === "admin"} cacheKey={`aoitalk.providerUsage.v1:${userKey}`} />;
}
const styles = StyleSheet.create({ content: { padding: 16, gap: 12, paddingBottom: 32 }, card: { borderWidth: 1, borderRadius: 12, padding: 14, gap: 8 }, heading: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }, badge: { borderWidth: 1, borderRadius: 12, paddingHorizontal: 8, paddingVertical: 2 }, meter: { gap: 6, paddingVertical: 4 }, track: { height: 10, borderRadius: 5, overflow: "hidden", marginTop: 6 }, unknownTrack: { flexDirection: "row" }, stripeCell: { flex: 1, alignItems: "center", justifyContent: "center" }, stripe: { width: 1.5, height: 18, opacity: 0.5, transform: [{ rotate: "30deg" }] }, details: { gap: 3, padding: 10 } });

