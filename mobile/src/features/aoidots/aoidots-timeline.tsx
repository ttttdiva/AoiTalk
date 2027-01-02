import React, { useCallback, useEffect, useMemo, useState } from "react";
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, TextInput, View } from "react-native";
import { Button, Text } from "react-native-paper";
import { fetchApi } from "../../lib/api-client";
import { useNetworkStore } from "../../stores/network";
import type { components } from "../../types/api-types.gen";

type Timeline = components["schemas"]["ExecutionTimelineResponse"];
type Run = Timeline["runs"][number];
type Range = "1h" | "24h" | "7d";
const HOURS: Record<Range, number> = { "1h": 1, "24h": 24, "7d": 168 };
const C = { bg: "#11111b", card: "#262637", text: "#cdd6f4", sub: "#a6adc8", blue: "#89b4fa", red: "#f38ba8", yellow: "#f9e2af", green: "#a6e3a1" };
const stamp = (v: string | null | undefined) => {
  if (!v || !Number.isFinite(Date.parse(v))) return "不明";
  return new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(v));
};
const statusLabel = (s: string) => ({ running: "実行中", waiting: "待機中", failed: "失敗", succeeded: "完了", pending: "未開始", queued: "待機中" } as Record<string, string>)[s] ?? s;
const statusColor = (s: string) => s === "failed" ? C.red : s === "running" ? C.blue : ["waiting", "queued", "pending"].includes(s) ? C.yellow : s === "succeeded" ? C.green : C.sub;

const modelLabel = (run: Run) => run.model_source === "provider_response"
  ? `実績モデル: ${run.model ?? "不明"}`
  : run.model_source === "requested_route" ? `指定モデル: ${run.model ?? "不明"}（応答未確認）`
  : run.model_source === "multiple" ? "実績モデル: 複数応答" : "実績モデル不明";
const runStatus = (run: Run) => run.stale ? "前回起動時・終了不明" : statusLabel(run.status);

const assignmentLabel = (value: string | null | undefined) => ({ librarian: "司書", task_recorder: "仕事記録", execution_audit: "実行監査", integration_review: "統合レビュー" } as Record<string, string>)[value ?? ""] ?? value;
const effortLabel = (run: Run) => run.effort_source === "observed" ? `観測 effort: ${run.effort ?? "不明"}` : run.effort_source === "requested_route" ? `指定 effort: ${run.effort ?? "不明"}（未確認）` : "effort 不明";

export function AoiDotsTimeline({ active }: { active: boolean }) {
  const online = useNetworkStore((state) => Boolean(state.connected ?? state.online));
  const [range, setRange] = useState<Range>("1h");
  const [zoom, setZoom] = useState(1);
  const [filter, setFilter] = useState("");
  const [data, setData] = useState<Timeline | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<Run | null>(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let current = true;
    if (!active) return;
    setError(null);
    if (!online) { setData(null); setLoading(false); return () => { current = false; }; }
    setLoading(true);
    fetchApi<Timeline>(`/api/aoidots/execution-timeline?range=${range}`)
      .then((value) => { if (current) setData(value); })
      .catch(() => { if (current) { setData(null); setError("実行履歴を取得できませんでした。接続を確認してください。"); } })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [active, range, online, revision]);
  useEffect(() => {
    if (!active || !online) return undefined;
    const timer = setInterval(() => setRevision((value) => value + 1), 15000);
    return () => clearInterval(timer);
  }, [active, online]);
  const runs = useMemo(() => {
    const q = filter.trim().toLocaleLowerCase();
    return (data?.runs ?? []).filter((r) => !q || [r.title, r.role, r.agent_name, r.model, r.status, r.executor].some((x) => x?.toLocaleLowerCase().includes(q)));
  }, [data, filter]);
  const width = Math.max(640, HOURS[range] * (range === "1h" ? 640 : range === "24h" ? 40 : 8)) * zoom;
  const start = data ? Date.parse(data.from) : 0;
  const end = data ? Date.parse(data.to) : 0;
  const span = Math.max(1, end - start);
  const ticks = range === "1h" ? 6 : range === "24h" ? 8 : 7;
  const known = runs.filter((r) => r.started_at && Number.isFinite(Date.parse(r.started_at)));
  const unknown = runs.filter((r) => !r.started_at || !Number.isFinite(Date.parse(r.started_at)));
  const modelSummary = useMemo(() => {
    if (!data) return null;
    const active = data.runs.filter((r) => r.status === "running" && !r.stale);
    const models = [...new Set(active.map((r) => modelLabel(r)))];
    const activeSummary = active.length ? `実行中 ${active.length}件 · ${models.join("、")}` : "実行中のモデルはありません";
    const labels: Record<Timeline["roles"][number]["role"], string> = {
      desk: "窓口", supervisor: "統括", team_lead: "委任先の統括", design: "設計",
      coding: "実装", research: "調査・情報収集", worker: "作業", verify: "検証", review: "レビュー", secretary: "秘書", librarian: "司書",
    };
    const roleLines = data.roles.map((role) => {
      const configured = role.mode === "dynamic" ? "自動選択" : (role.configured.model ?? "不明");
      const latestRun = data.runs.find((run) => run.id === role.latest?.run_id);
      const observed = latestRun?.model_source === "provider_response" ? (role.latest?.model ?? "不明") : "未確認";
      return `${labels[role.role]}: 設定 ${configured} / 期間内の直近応答 ${observed}`;
    });
    return [activeSummary, ...roleLines].join("\n");
  }, [data]);
  const reload = useCallback(() => setRevision((n) => n + 1), []);
  return <View style={styles.screen}>
    <View style={styles.controls}>
      <View style={styles.row}>{(["1h", "24h", "7d"] as Range[]).map((v) => <Button key={v} compact mode={range === v ? "contained" : "outlined"} onPress={() => { if (v !== range) { setData(null); setSelected(null); setRange(v); } }}>{v}</Button>)}<Button compact onPress={() => setZoom((v) => Math.max(1, v / 2))}>−</Button><Text style={styles.muted}>{zoom}倍</Text><Button compact onPress={() => setZoom((v) => Math.min(4, v * 2))}>＋</Button><Button compact onPress={reload} disabled={!online}>更新</Button></View>
      <TextInput accessibilityLabel="ジョブ、役割、モデル、状態で絞り込み" placeholder="ジョブ・役割・モデルで絞り込み" placeholderTextColor={C.sub} value={filter} onChangeText={setFilter} style={styles.input} />
      <Text style={styles.muted}>横にスクロールして時刻を確認・行をタップして詳細</Text>
    </View>
    {!online ? <Text style={styles.notice}>オフラインのため履歴を取得できません。接続後に更新してください。</Text> : null}
    {loading ? <ActivityIndicator accessibilityLabel="実行履歴を読み込み中" /> : null}
    {error ? <Text accessibilityRole="alert" style={styles.notice}>{error}</Text> : null}
    {data ? <ScrollView style={styles.body}>
      <Text testID="aoidots-model-summary" style={styles.summary}>{modelSummary}</Text>
      <Text style={styles.muted}>実績 {runs.length}件{data.truncated ? "（上限により一部のみ）" : ""} / {stamp(data.from)} − {stamp(data.to)} JST</Text>
      <Text style={styles.muted}>GPT dots VM 枠（全体枠ではありません・{data.capacity.source === "shared_resource" ? "資源観測" : "設定値"}）: 使用中 {data.capacity.busy ?? "不明"} / 上限 {data.capacity.limit ?? "不明"} / 空き {data.capacity.free ?? "不明"}</Text>
      {runs.length === 0 ? <Text style={styles.notice}>表示できる実行履歴はありません。</Text> : null}
      {known.length > 0 ? <ScrollView horizontal nestedScrollEnabled><View style={{ width }}>
        <View style={styles.axis}>{Array.from({ length: ticks + 1 }, (_, i) => <Text key={i} style={[styles.tick, { left: Math.min(width - 75, i * width / ticks) }]}>{stamp(new Date(start + span * i / ticks).toISOString())}</Text>)}</View>
        {known.map((r) => {
          const a = Math.max(0, Math.min(1, (Date.parse(r.started_at!) - start) / span));
          const actualEnd = r.ended_at ? Date.parse(r.ended_at) : r.status === "running" && !r.stale ? end : NaN;
          const b = Number.isFinite(actualEnd) ? Math.max(a, Math.min(1, (actualEnd - start) / span)) : a;
          return <Pressable accessibilityRole="button" accessibilityLabel={`${r.title} ${modelLabel(r)} ${runStatus(r)} 詳細`} key={r.id} onPress={() => setSelected(r)} style={styles.timelineRow}>
            <View style={[styles.bar, { left: a * width, width: Math.max(6, (b - a) * width), backgroundColor: r.stale ? C.sub : statusColor(r.status) }]} />
            <View style={[styles.barLabel, { left: Math.min(Math.max(0, a * width), width - 220) }]}><Text numberOfLines={1} style={styles.model}>{modelLabel(r)}</Text><Text numberOfLines={1} style={styles.rowText}>{r.title ?? "仕事名不明"} · {r.role ?? "役割不明"}{r.assignment ? ` (${assignmentLabel(r.assignment)})` : ""} / {r.agent_name ?? "担当不明"} · {runStatus(r)}</Text></View>
          </Pressable>;
        })}
      </View></ScrollView> : null}
      {unknown.length ? <View><Text style={styles.heading}>開始時刻不明</Text>{unknown.map((r) => <Pressable key={r.id} style={styles.unknown} onPress={() => setSelected(r)}><Text style={styles.model}>{modelLabel(r)}</Text><Text style={styles.rowText}>{r.title ?? "仕事名不明"} · {r.role ?? "役割不明"}{r.assignment ? ` (${assignmentLabel(r.assignment)})` : ""} / {r.agent_name ?? "担当不明"} · {runStatus(r)}</Text></Pressable>)}</View> : null}
      {selected ? <View style={styles.detail}><Text style={styles.heading}>実行の詳細</Text><Text style={styles.model}>{modelLabel(selected)}</Text><Text style={styles.rowText}>仕事: {selected.title ?? "不明"}{"\n"}役割: {selected.role ?? "不明"}{selected.assignment ? ` (${assignmentLabel(selected.assignment)})` : ""} / エージェント: {selected.agent_name ?? "不明"}{"\n"}状態: {runStatus(selected)}{selected.waiting_reason ? ` / ${selected.waiting_reason}` : ""}{selected.failure_class ? ` / 失敗分類: ${selected.failure_class}` : ""}{"\n"}開始: {stamp(selected.started_at)} / 終了: {stamp(selected.ended_at)} JST{"\n"}記録 provider: {selected.provider ?? "不明"} / {effortLabel(selected)} / harness: {selected.executor ?? "不明"}{"\n"}選択時モデル: {selected.selected_model ?? "不明"} / provider: {selected.selected_provider ?? "不明"} / effort: {selected.selected_effort ?? "不明"}{"\n"}選択理由: {selected.route_reason ?? "記録なし"}</Text>
        {selected.score ? <Text style={styles.rowText}>スコア: 基礎 {String(selected.score.base ?? "不明")} / 調整 {String(selected.score.adjustment ?? "不明")} / 有効 {String(selected.score.effective ?? "不明")} / 用途 {String(selected.score.use ?? "不明")}</Text> : <Text style={styles.muted}>スコアの記録なし</Text>}
        <Button compact onPress={() => setSelected(null)}>閉じる</Button></View> : null}
      <Text style={styles.heading}>現在の候補設定（実行実績ではありません）</Text>
      {data.candidates.length ? data.candidates.map((c) => <View key={c.id} style={styles.unknown}><Text style={styles.rowText}>{c.label} · {c.enabled ? "有効" : "無効"}</Text><Text style={styles.muted}>{c.model ?? "モデル未設定"} / {c.provider ?? "provider未設定"} / {c.executor ?? "harness未設定"} / effort {c.effort ?? "未設定"}</Text><Text style={styles.muted}>性能点: {c.score ?? "未採点"}　同時実行: {c.concurrency}</Text></View>) : <Text style={styles.muted}>候補設定はありません。</Text>}
    </ScrollView> : null}
  </View>;
}

const styles = StyleSheet.create({
  screen: { flex: 1, minHeight: 0, backgroundColor: C.bg }, summary: { color: C.blue, fontSize: 12, paddingVertical: 8 }, body: { flex: 1, paddingHorizontal: 12 }, controls: { paddingHorizontal: 12, gap: 6 }, row: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 4 }, input: { color: C.text, backgroundColor: C.card, borderRadius: 6, padding: 8 }, muted: { color: C.sub, fontSize: 12 }, notice: { color: C.sub, padding: 14 }, axis: { height: 32, position: "relative", borderBottomWidth: 1, borderColor: C.sub }, tick: { position: "absolute", color: C.sub, fontSize: 10, top: 4 }, timelineRow: { height: 64, borderBottomWidth: 1, borderColor: C.card }, bar: { position: "absolute", height: 5, top: 4, borderRadius: 3 }, barLabel: { position: "absolute", top: 11, width: 215 }, model: { color: C.blue, fontSize: 16, fontWeight: "bold" }, rowText: { color: C.text, fontSize: 13 }, heading: { color: C.text, fontSize: 16, fontWeight: "bold", marginTop: 16, marginBottom: 6 }, unknown: { backgroundColor: C.card, borderRadius: 6, padding: 10, marginBottom: 4 }, detail: { backgroundColor: C.card, padding: 12, borderRadius: 8, marginTop: 12, gap: 5 },
});
