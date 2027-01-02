import React, { useEffect, useState } from "react";
import { View, StyleSheet } from "react-native";
import { Text, useTheme } from "react-native-paper";
import { jobsApi, type ExecutionSummary, type ExecutionStep } from "../../lib/jobs-api";
import { TaskDetailAction } from "../../components/task-detail-layout";
const labels: Record<string, string> = {
  queued: "着手待ち", running: "実行中", waiting_human: "回答待ち", waiting_child: "子Job待ち",
  succeeded: "完了", failed: "失敗", cancelled: "中止", pending: "未着手", claimed: "着手中",
  waiting: "待機中", retry_wait: "再試行待ち", blocked: "停止中", uncertain: "要確認",
  awaiting_approval: "承認待ち", dead_letter: "失敗",
};
export function executionLabel(row: ExecutionSummary) {
  if (row.stalled) return "停滞の疑い";
  if (row.status === "succeeded" && row.reason) return "残件あり";
  if (row.status === "running" && row.current?.length &&
      !row.current.some((step) => ["running", "claimed"].includes(step.status))) return "待機中";
  return labels[row.status] ?? row.status;
}
export function executionActor(step: ExecutionStep, fallback?: string | null) {
  return [step.agent || fallback, step.model, step.executor].filter(Boolean).join(" / ") || "担当未確定";
}
export function executionTime(value?: string | null) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "不明";
}
export function useTaskExecutionMap(ids: string[], scope: string, online: boolean) {
  const key = [...new Set(ids.filter(id => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)))].sort().join(",");
  const [snapshot, setSnapshot] = useState<{ key: string; scope: string; data: Record<string, ExecutionSummary> } | null>(null);
  useEffect(() => {
    if (!online || !key) return;
    let alive = true;
    let busy = false;
    async function load() {
      if (busy) return;
      busy = true;
      try {
        const data: Record<string, ExecutionSummary> = {};
        const ids = key.split(",");
        for (let i = 0; i < ids.length; i += 200) Object.assign(data, (await jobsApi.taskExecution(ids.slice(i, i + 200))).tasks);
        if (alive) setSnapshot({ key, scope, data });
      } catch { if (alive) setSnapshot(null); }
      finally { busy = false; }
    }
    void load();
    const timer = setInterval(() => void load(), 15_000);
    return () => { alive = false; clearInterval(timer); };
  }, [key, scope, online]);
  return online && snapshot?.key === key && snapshot.scope === scope ? snapshot.data : undefined;
}
export function TaskExecutionBadge({ execution }: { execution?: ExecutionSummary }) {
  const theme = useTheme();
  if (!execution) return null;
  const step = execution.current?.[0];
  return <Text numberOfLines={1} style={{ color: execution.stalled || ["failed", "waiting_human"].includes(execution.status) ? theme.colors.error : theme.colors.primary, fontSize: 11 }}>
    {[executionLabel(execution), step?.agent || execution.owner_agent, step?.model, execution.total_steps ? `${execution.completed_steps}/${execution.total_steps}工程` : null].filter(Boolean).join(" · ")}
  </Text>;
}
export function ExecutionView({ execution, onOpenJob, onOpenConversation, showSteps = false }: {
  execution: ExecutionSummary; onOpenJob: (id: string) => void;
  onOpenConversation?: (id: string) => void; showSteps?: boolean;
}) {
  const theme = useTheme();
  const [expanded, setExpanded] = useState(false);
  return <View style={[styles.card, { borderColor: theme.colors.outlineVariant, backgroundColor: theme.colors.surface }]} testID="task-execution-current">
    <Text variant="titleMedium" style={{ color: theme.colors.onSurface }}>{executionLabel(execution)}{execution.total_steps ? ` · ${execution.completed_steps}/${execution.total_steps}工程` : ""}</Text>
    <Text variant="labelSmall" style={{ color: theme.colors.onSurfaceVariant }}>最終活動 {executionTime(execution.last_activity_at)}</Text>
    {execution.current?.length ? execution.current.map((step) =>
      <View key={step.id} style={styles.step}>
        <Text variant="titleSmall">{step.title} · {labels[step.status] ?? step.status}</Text>
        <Text variant="bodySmall" style={{ color: theme.colors.onSurfaceVariant }}>{executionActor(step, execution.owner_agent)}</Text>
        {step.reason ? <Text variant="bodySmall">{step.reason}</Text> : null}
        {step.next_attempt_at ? <Text variant="labelSmall">次回試行 {executionTime(step.next_attempt_at)}</Text> : null}
        {step.job_id !== execution.job_id ? <TaskDetailAction accessibilityLabel="子Jobを開く" label="子Jobを開く" icon="open-in-new" onPress={() => onOpenJob(step.job_id)} /> : null}
      </View>) : execution.owner_agent ? <Text variant="bodyMedium">{execution.owner_agent}</Text> : null}
    {execution.reason ? <View style={styles.step}><Text variant="bodyMedium">{execution.reason}</Text>
      {execution.next_action ? <Text variant="bodySmall" style={{ color: theme.colors.onSurfaceVariant }}>{execution.next_action}</Text> : null}</View> : null}
    <View style={styles.actions}>
      <TaskDetailAction accessibilityLabel="実行詳細" label="実行詳細" icon="open-in-new" onPress={() => onOpenJob(execution.job_id)} />
      {onOpenConversation ? <TaskDetailAction accessibilityLabel="会話・追加指示・回答" label="会話・追加指示・回答" icon="forum-outline" onPress={() => onOpenConversation(execution.job_id)} /> : null}
    </View>
    {showSteps && !!execution.steps?.length ? <View>
      <TaskDetailAction accessibilityLabel="工程一覧" label="工程一覧" icon={expanded ? "chevron-up" : "chevron-down"} onPress={() => setExpanded(!expanded)} />
      {expanded ? execution.steps.map((step) => <Text key={step.id} variant="bodySmall" style={{ marginBottom: 4 }}>
        {labels[step.status] ?? step.status} · {step.title} · {executionActor(step)}{step.started_at ? ` · ${executionTime(step.started_at)}` : ""}
      </Text>) : null}
    </View> : null}
  </View>;
}
const styles = StyleSheet.create({
  card: { borderWidth: 1, borderRadius: 8, padding: 12, gap: 7, marginBottom: 8 },
  step: { paddingVertical: 3, gap: 3 },
  actions: { flexDirection: "row", flexWrap: "wrap", gap: 4 },
});
