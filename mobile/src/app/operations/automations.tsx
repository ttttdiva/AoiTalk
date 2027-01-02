import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, ScrollView, StyleSheet, View } from "react-native";
import { useRouter } from "expo-router";
import * as Crypto from "expo-crypto";
import { Button, Chip, Text, TextInput } from "react-native-paper";
import { ScreenHeader } from "../../components/screen-header";
import { goBackOrReplace } from "../../lib/navigation";
import {
  automationRequest,
  captureAutomationScope,
  jsonRequest,
  type Automation,
  type AutomationInput,
  type Run,
  type Trigger,
  type AutomationList,
  type AutomationHistory,
} from "../../lib/automations-api";
import { useAuth } from "../../contexts/AuthContext";
import { useNetworkStore } from "../../stores/network";

const initial: AutomationInput = {
  name: "",
  goal: "",
  execution_mode: "direct",
  steps: [],
  enabled: true,
  trigger: {
    kind: "schedule",
    mode: "daily",
    timezone: "Asia/Tokyo",
    time: "09:00",
  },
  missed_policy: "skip",
  overlap_policy: "skip",
  notify: "failure",
};
const labels: Record<string, string> = {
  direct: "直接実行",
  job: "Job",
  schedule: "日時",
  event: "イベント",
  task: "タスク",
  once: "一回",
  interval: "間隔",
  daily: "毎日",
  weekly: "毎週",
  monthly: "毎月",
  cron: "cron",
  skip: "スキップ",
  run_latest: "最新を実行",
  wait: "待機",
  none: "通知なし",
  failure: "失敗時",
  all: "すべて",
  "chat.message": "チャット受信",
  "job.started": "Job 開始",
  "job.completed": "Job 完了",
  "job.failed": "Job 失敗",
  "task.changed": "タスク変更",
  "project.changed": "Project 完了",
  "external.event": "外部イベント",
};
const eventFilters: Record<string, string[]> = {
  "chat.message": ["conversation_id", "message_id"],
  "job.started": ["job_id", "status"],
  "job.completed": ["job_id", "status"],
  "job.failed": ["job_id", "status"],
  "task.changed": ["task_id", "activity_type"],
  "project.changed": ["project_id", "change"],
  "external.event": [],
};
const choices = <T extends string>(
  values: readonly T[],
  selected: T,
  change: (value: T) => void,
) => (
  <View style={styles.row}>
    {values.map((value) => (
      <Chip
        key={value}
        selected={selected === value}
        onPress={() => change(value)}
      >
        {labels[value] ?? value}
      </Chip>
    ))}
  </View>
);
const stateLabels: Record<string, string> = {
  pending: "待機中",
  queued: "待機中",
  running: "実行中",
  completed: "完了",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "キャンセル",
  skipped: "スキップ",
};
function stamp(value?: string | null): string {
  if (!value) return "未定";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("ja-JP");
}
function triggerSummary(trigger: Trigger): string {
  if (trigger.kind === "event")
    return `イベント: ${labels[trigger.event_type] ?? trigger.event_type}`;
  if (trigger.kind === "task") return `タスク: ${trigger.task_id ?? "すべて"}`;
  const mode = labels[trigger.mode] ?? trigger.mode;
  const detail =
    trigger.mode === "once"
      ? stamp(trigger.at)
      : trigger.mode === "interval"
        ? `${trigger.interval_minutes ?? "?"}分ごと`
        : trigger.mode === "cron"
          ? (trigger.cron ?? "未設定")
          : trigger.mode === "weekly"
            ? `${(trigger.weekdays ?? []).map((day) => ["月", "火", "水", "木", "金", "土", "日"][day] ?? String(day)).join("・")} ${trigger.time ?? ""}`
            : trigger.mode === "monthly"
              ? `${trigger.month_day === -1 ? "月末" : `${trigger.month_day ?? "?"}日`} ${trigger.time ?? ""}`
              : (trigger.time ?? "未設定");
  return `${mode}: ${detail} (${trigger.timezone})`;
}
function Field({
  label,
  value,
  onChangeText,
  multiline = false,
}: {
  label: string;
  value: string;
  onChangeText: (v: string) => void;
  multiline?: boolean;
}) {
  return (
    <TextInput
      mode="outlined"
      label={label}
      value={value}
      onChangeText={onChangeText}
      multiline={multiline}
    />
  );
}
export default function AutomationsScreen() {
  const router = useRouter();
  const { authServerFingerprint, user } = useAuth();
  const connected = useNetworkStore((s) => s.connected);
  const scopeRef = useRef<Awaited<
    ReturnType<typeof captureAutomationScope>
  > | null>(null);
  const generation = useRef(0);
  const createRequestId = useRef(Crypto.randomUUID());
  const runRequestIds = useRef<Record<string, string>>({});
  const [rows, setRows] = useState<Automation[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<AutomationInput | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [history, setHistory] = useState<{ id: string; runs: Run[] } | null>(
    null,
  );
  const [filters, setFilters] = useState("");
  const [stepsText, setStepsText] = useState("[]");
  const refresh = useCallback(async () => {
    const currentGeneration = ++generation.current;
    try {
      const scope = await captureAutomationScope();
      const result = await automationRequest<AutomationList>(scope, "");
      if (currentGeneration !== generation.current) return;
      scopeRef.current = scope;
      setRows(result.automations);
      setError("");
    } catch (e) {
      if (currentGeneration !== generation.current) return;
      setRows([]);
      setError(e instanceof Error ? e.message : "読み込みに失敗しました");
    }
  }, []);
  useEffect(() => {
    generation.current++;
    scopeRef.current = null;
    setRows([]);
    setDraft(null);
    setHistory(null);
    void refresh();
  }, [refresh, authServerFingerprint, user?.user_id]);
  const action = async (
    path: string,
    options: RequestInit,
    after?: () => void,
  ) => {
    setBusy(true);
    try {
      const scope = scopeRef.current;
      if (!scope) throw new Error("一覧を再読み込みしてください。");
      await automationRequest(scope, path, options);
      after?.();
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作に失敗しました");
    } finally {
      setBusy(false);
    }
  };
  const edit = (row?: Automation) => {
    createRequestId.current = Crypto.randomUUID();
    setEditing(row?.id ?? null);
    setDraft(
      row
        ? {
            name: row.name,
            goal: row.goal,
            execution_mode: row.execution_mode || "job",
            steps: row.steps || [],
            enabled: row.enabled,
            agent_id: row.agent_id,
            team_id: row.team_id,
            project_id: row.project_id,
            trigger: row.trigger,
            missed_policy: row.missed_policy,
            overlap_policy: row.overlap_policy,
            notify: row.notify,
          }
        : initial,
    );
    setStepsText(JSON.stringify(row?.steps || [], null, 2));
    setFilters(
      row?.trigger.kind === "event" && row.trigger.filters
        ? JSON.stringify(row.trigger.filters)
        : "",
    );
  };
  const save = () => {
    if (!draft) return;
    try {
      const steps = draft.execution_mode === "direct" ? JSON.parse(stepsText || "[]") : [];
      if (!Array.isArray(steps)) throw new Error("固定工程はJSON配列で入力してください。");
      let value: AutomationInput = { ...draft, steps };
      if (!draft.name.trim() || !draft.goal.trim())
        throw new Error("名前と目標を入力してください。");
      if (draft.trigger.kind === "event") {
        const parsed: unknown = filters.trim() ? JSON.parse(filters) : {};
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
          throw new Error("フィルターは JSON オブジェクトで入力してください。");
        const entries = Object.entries(parsed);
        if (
          entries.some(
            ([key, item]) =>
              !eventFilters[
                draft.trigger.kind === "event" ? draft.trigger.event_type : ""
              ]?.includes(key) ||
              typeof item !== "string" ||
              !item.trim() ||
              item.length > 200,
          )
        )
          throw new Error(
            "フィルターの項目と値を確認してください。値は200文字以内の文字列で入力してください。",
          );
        value = {
          ...value,
          trigger: {
            ...draft.trigger,
            filters: parsed as Record<string, string>,
          },
        };
      }
      void action(
        editing
          ? `/${encodeURIComponent(editing)}`
          : `?request_id=${createRequestId.current}`,
        jsonRequest(editing ? "PUT" : "POST", value),
        () => setDraft(null),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "入力を確認してください。");
    }
  };
  const trigger = draft?.trigger;
  const setTrigger = (t: Trigger) => setDraft((d) => d && { ...d, trigger: t });
  return (
    <View style={styles.screen}>
      <ScreenHeader
        title="オートメーション"
        onBack={() => goBackOrReplace(router, "/operations")}
      />
      <ScrollView
        contentContainerStyle={styles.content}
        keyboardShouldPersistTaps="handled"
      >
        <Text>
          サーバーで実行する自動化を管理します。変更には接続が必要です。
        </Text>
        {!connected ? (
          <Text accessibilityRole="alert">
            オフラインです。接続後に操作してください。
          </Text>
        ) : null}
        {error ? <Text accessibilityRole="alert">{error}</Text> : null}
        <View style={styles.row}>
          <Button disabled={busy || !connected} onPress={() => void refresh()}>
            更新
          </Button>
          <Button disabled={busy || !connected} onPress={() => edit()}>
            新規作成
          </Button>
        </View>
        {draft && trigger ? (
          <View style={styles.card}>
            <Text variant="titleMedium">{editing ? "編集" : "新規作成"}</Text>
            <Field
              label="名前"
              value={draft.name}
              onChangeText={(name) => setDraft({ ...draft, name })}
            />
            <Field
              label="実行する目標"
              value={draft.goal}
              onChangeText={(goal) => setDraft({ ...draft, goal })}
              multiline
            />
            <Text>実行方式</Text>
            {choices(["direct", "job"] as const, draft.execution_mode || "job", (execution_mode) =>
              setDraft({ ...draft, execution_mode }),
            )}
            {draft.execution_mode === "direct" ? (
              <Field label="固定工程（JSON・空配列なら単発AI）" value={stepsText}
                onChangeText={(value) => {
                  setStepsText(value);
                  try {
                    const parsed = JSON.parse(value);
                    if (Array.isArray(parsed)) setDraft({ ...draft, steps: parsed });
                  } catch { /* Keep input while editing; validate on submit. */ }
                }} multiline />
            ) : null}
            {(["agent_id", "team_id", "project_id"] as const).map((key) => (
              <Field
                key={key}
                label={`${key}（任意）`}
                value={draft[key] ?? ""}
                onChangeText={(value) =>
                  setDraft({ ...draft, [key]: value || null })
                }
              />
            ))}
            <Text>起動条件</Text>
            {choices(["schedule", "event"] as const, trigger.kind, (kind) =>
              setTrigger(
                kind === "schedule"
                  ? {
                      kind,
                      mode: "daily",
                      timezone: "Asia/Tokyo",
                      time: "09:00",
                    }
                  : { kind: "event", event_type: "chat.message" },
              ),
            )}
            {trigger.kind === "schedule" ? (
              <>
                <Text>スケジュール</Text>
                {choices(
                  [
                    "once",
                    "interval",
                    "daily",
                    "weekly",
                    "monthly",
                    "cron",
                  ] as const,
                  trigger.mode,
                  (mode) => setTrigger({ ...trigger, mode }),
                )}
                <Field
                  label="タイムゾーン"
                  value={trigger.timezone}
                  onChangeText={(timezone) =>
                    setTrigger({ ...trigger, timezone })
                  }
                />
                {trigger.mode === "once" ? (
                  <Field
                    label="日時（ISO 8601）"
                    value={trigger.at ?? ""}
                    onChangeText={(at) => setTrigger({ ...trigger, at })}
                  />
                ) : null}
                {["daily", "weekly", "monthly"].includes(trigger.mode) ? (
                  <Field
                    label="時刻（HH:MM）"
                    value={trigger.time ?? ""}
                    onChangeText={(time) => setTrigger({ ...trigger, time })}
                  />
                ) : null}
                {trigger.mode === "interval" ? (
                  <Field
                    label="間隔（分）"
                    value={String(trigger.interval_minutes ?? "")}
                    onChangeText={(v) =>
                      setTrigger({ ...trigger, interval_minutes: Number(v) })
                    }
                  />
                ) : null}
                {trigger.mode === "weekly" ? (
                  <Field
                    label="曜日（0=月、6=日、カンマ区切り）"
                    value={(trigger.weekdays ?? []).join(",")}
                    onChangeText={(v) =>
                      setTrigger({
                        ...trigger,
                        weekdays: v.split(",").filter(Boolean).map(Number),
                      })
                    }
                  />
                ) : null}
                {trigger.mode === "monthly" ? (
                  <Field
                    label="日（-1=月末）"
                    value={String(trigger.month_day ?? "")}
                    onChangeText={(v) =>
                      setTrigger({ ...trigger, month_day: Number(v) })
                    }
                  />
                ) : null}
                {trigger.mode === "cron" ? (
                  <Field
                    label="cron 式"
                    value={trigger.cron ?? ""}
                    onChangeText={(cron) => setTrigger({ ...trigger, cron })}
                  />
                ) : null}
                <Field
                  label="実行枠の開始（HH:MM、任意）"
                  value={trigger.window_start ?? ""}
                  onChangeText={(window_start) =>
                    setTrigger({
                      ...trigger,
                      window_start: window_start || undefined,
                    })
                  }
                />
                <Field
                  label="実行枠の終了（HH:MM、任意）"
                  value={trigger.window_end ?? ""}
                  onChangeText={(window_end) =>
                    setTrigger({
                      ...trigger,
                      window_end: window_end || undefined,
                    })
                  }
                />
              </>
            ) : null}
            {trigger.kind === "event" ? (
              <>
                <Text>イベント</Text>
                {choices(
                  [
                    "chat.message",
                    "job.started",
                    "job.completed",
                    "job.failed",
                    "task.changed",
                    "project.changed",
                  ] as const,
                  trigger.event_type,
                  (event_type) => setTrigger({ ...trigger, event_type }),
                )}
                <Field
                  label={`フィルター（JSON、任意: ${eventFilters[trigger.event_type].join(", ")}）`}
                  value={filters}
                  onChangeText={setFilters}
                  multiline
                />
                <Field
                  label="意味条件（任意）"
                  value={trigger.semantic_condition ?? ""}
                  onChangeText={(semantic_condition) =>
                    setTrigger({
                      ...trigger,
                      semantic_condition: semantic_condition || null,
                    })
                  }
                />
              </>
            ) : null}
            {trigger.kind === "task" ? (
              <Field
                label="タスク ID（任意）"
                value={trigger.task_id ?? ""}
                onChangeText={(task_id) =>
                  setTrigger({ ...trigger, task_id: task_id || undefined })
                }
              />
            ) : null}
            <Text>未実行時</Text>
            {choices(
              ["skip", "run_latest"] as const,
              draft.missed_policy,
              (missed_policy) => setDraft({ ...draft, missed_policy }),
            )}
            <Text>重複時</Text>
            {choices(
              ["skip", "wait"] as const,
              draft.overlap_policy,
              (overlap_policy) => setDraft({ ...draft, overlap_policy }),
            )}
            <Text>通知</Text>
            {choices(
              ["none", "failure", "all"] as const,
              draft.notify,
              (notify) => setDraft({ ...draft, notify }),
            )}
            {trigger.kind === "task" ||
            (trigger.kind === "event" &&
              trigger.event_type === "external.event") ? (
              <Text>
                この起動条件は現在作成・変更できません。別の条件を選択してください。
              </Text>
            ) : null}
            <View style={styles.row}>
              <Button
                disabled={
                  busy ||
                  !connected ||
                  trigger.kind === "task" ||
                  (trigger.kind === "event" &&
                    trigger.event_type === "external.event")
                }
                onPress={save}
              >
                保存
              </Button>
              <Button onPress={() => setDraft(null)}>キャンセル</Button>
            </View>
          </View>
        ) : null}
        {rows.map((row) => (
          <View key={row.id} style={styles.card}>
            <Text variant="titleMedium">
              {row.name} {row.system_key ? "（システム）" : ""}
            </Text>
            <Text>{row.goal}</Text>
            <Text>
              {row.enabled ? "有効" : "停止中"} · {triggerSummary(row.trigger)}
            </Text>
            <Text>次回: {stamp(row.next_run_at)}</Text>
            <Text>
              担当:{" "}
              {row.team_id
                ? `Team ${row.team_id}`
                : row.agent_id
                  ? `Agent ${row.agent_id}`
                  : "自動選択"}{" "}
              · Project: {row.project_id ?? "指定なし"}
            </Text>
            {row.last_run ? (
              <Text>
                最終実行: {stamp(row.last_run.created_at)} ·{" "}
                {stateLabels[row.last_run.state] ?? row.last_run.state}
                {row.last_run.job_status
                  ? ` · Job: ${stateLabels[row.last_run.job_status] ?? row.last_run.job_status}`
                  : ""}
                {row.last_run.error ? ` · エラー: ${row.last_run.error}` : ""}
              </Text>
            ) : (
              <Text>最終実行: なし</Text>
            )}
            {row.last_run?.job_id ? (
              <Button
                onPress={() =>
                  router.push({
                    pathname: "/operations/jobs/[jobId]",
                    params: { jobId: row.last_run!.job_id! },
                  })
                }
              >
                最後の Job を開く
              </Button>
            ) : null}
            <View style={styles.row}>
              {!row.system_key ? (
                <>
                  <Button
                    disabled={busy || !connected}
                    onPress={() => edit(row)}
                  >
                    編集
                  </Button>
                  <Button
                    disabled={busy || !connected}
                    onPress={() =>
                      void action(
                        `/${encodeURIComponent(row.id)}/state`,
                        jsonRequest("PATCH", { enabled: !row.enabled }),
                      )
                    }
                  >
                    {row.enabled ? "停止" : "再開"}
                  </Button>
                  <Button
                    disabled={busy || !connected || !row.enabled}
                    onPress={() => {
                      const requestId =
                        runRequestIds.current[row.id] ?? Crypto.randomUUID();
                      runRequestIds.current[row.id] = requestId;
                      void action(
                        `/${encodeURIComponent(row.id)}/run`,
                        jsonRequest("POST", { request_id: requestId }),
                        () => {
                          delete runRequestIds.current[row.id];
                        },
                      );
                    }}
                  >
                    今すぐ実行
                  </Button>
                  <Button
                    disabled={busy || !connected}
                    onPress={() =>
                      Alert.alert("削除", `${row.name}を削除しますか？`, [
                        { text: "キャンセル" },
                        {
                          text: "削除",
                          style: "destructive",
                          onPress: () =>
                            void action(
                              `/${encodeURIComponent(row.id)}`,
                              jsonRequest("DELETE"),
                            ),
                        },
                      ])
                    }
                  >
                    削除
                  </Button>
                </>
              ) : null}
              {row.system_key && row.execution_mode === "direct" ? (
                <Button disabled={busy || !connected}
                  onPress={() => void action("/" + encodeURIComponent(row.id) + "/state",
                    jsonRequest("PATCH", { enabled: !row.enabled }))}>
                  {row.enabled ? "停止" : "再開"}
                </Button>
              ) : null}
              {row.system_key?.startsWith("media:") ? (
                <Text>この設定は Web の専用画面で管理します。</Text>
              ) : row.system_key ? (
                <Button
                  onPress={() =>
                    router.push(
                      row.system_key?.startsWith("crowdworks:")
                        ? "/operations/crowdworks"
                        : row.management_url?.includes("memory")
                          ? "/(tabs)/settings/memory"
                          : "/(tabs)/settings",
                    )
                  }
                >
                  設定を開く
                </Button>
              ) : null}
              {!row.system_key ||
              row.system_key === "project_steward" ||
              row.system_key === "memory_maintenance" ||
              row.execution_mode === "direct" ? (
                <Button
                  disabled={busy || !connected}
                  onPress={() =>
                    void (async () => {
                      try {
                        const scope = scopeRef.current;
                        if (!scope)
                          throw new Error("一覧を再読み込みしてください。");
                        const data = await automationRequest<AutomationHistory>(
                          scope,
                          `/${encodeURIComponent(row.id)}/history`,
                        );
                        setHistory({ id: row.id, runs: data.runs });
                      } catch (e) {
                        setError(
                          e instanceof Error
                            ? e.message
                            : "履歴を読み込めませんでした",
                        );
                      }
                    })()
                  }
                >
                  履歴
                </Button>
              ) : null}
            </View>
            {history?.id === row.id ? (
              <View>
                <Text>実行履歴</Text>
                {history.runs.length === 0 ? (
                  <Text>履歴はありません。</Text>
                ) : (
                  history.runs.map((run) => (
                    <View key={run.id}>
                      <Text>
                        {stamp(run.created_at)} ·{" "}
                        {stateLabels[run.state] ?? run.state} · {run.source}
                        {run.job_status
                          ? ` · Job: ${stateLabels[run.job_status] ?? run.job_status}`
                          : ""}
                        {run.error ? ` · エラー: ${run.error}` : ""}
                      </Text>
                      {run.result ? <Text selectable>{JSON.stringify(run.result, null, 2)}</Text> : null}
                      {run.job_id ? (
                        <Button
                          onPress={() =>
                            router.push({
                              pathname: "/operations/jobs/[jobId]",
                              params: { jobId: run.job_id! },
                            })
                          }
                        >
                          Job を開く
                        </Button>
                      ) : null}
                    </View>
                  ))
                )}
              </View>
            ) : null}
          </View>
        ))}
      </ScrollView>
    </View>
  );
}
const styles = StyleSheet.create({
  screen: { flex: 1 },
  content: { padding: 16, gap: 12 },
  row: { flexDirection: "row", flexWrap: "wrap", gap: 4 },
  card: {
    padding: 12,
    gap: 8,
    borderWidth: 1,
    borderColor: "#777",
    borderRadius: 8,
  },
});
