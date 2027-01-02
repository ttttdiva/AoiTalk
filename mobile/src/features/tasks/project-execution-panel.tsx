import React, { useEffect, useState } from "react";
import { View } from "react-native";
import { Button, Text, useTheme } from "react-native-paper";
import { jobsApi, type ProjectExecution } from "../../lib/jobs-api";
import { ExecutionView, executionLabel, executionTime } from "./task-execution-view";

export function ProjectExecutionPanel({ projectId, online, onOpenTask, onOpenJob, onOpenConversation }: {
  projectId: string; online: boolean; onOpenTask: (id: string) => void;
  onOpenJob: (id: string) => void; onOpenConversation: (id: string) => void;
}) {
  const theme = useTheme();
  const [data, setData] = useState<ProjectExecution | null>(null);
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    setData(null);
    setError(false);
    if (!online) return;
    let alive = true;
    let busy = false;
    async function load() {
      if (busy) return;
      busy = true;
      try {
        const result = await jobsApi.projectExecution(projectId);
        if (alive) { setData(result); setError(false); }
      } catch { if (alive) setError(true); }
      finally { busy = false; }
    }
    void load();
    const timer = setInterval(() => void load(), 30_000);
    return () => { alive = false; clearInterval(timer); };
  }, [online, projectId, revision]);
  if (!online) return <Text variant="bodySmall">オフライン: 実行状況はオンライン時に取得します。</Text>;
  if (error && !data) return <View><Text style={{ color: theme.colors.error }}>実行状況を取得できませんでした。</Text>
    <Button onPress={() => setRevision(value => value + 1)}>再取得</Button></View>;
  if (!data || data.project_id !== projectId) return <Text variant="bodySmall">実行状況を取得中…</Text>;
  const needsAttention = (row: ProjectExecution["active"][number]) => row.stalled || row.status === "waiting_human" || row.current?.some(step => ["blocked", "awaiting_approval", "uncertain"].includes(step.status));
  return <View style={{ gap: 8 }}>
    {error ? <Text style={{ color: theme.colors.error }}>最新情報を取得できませんでした。前回の取得結果を表示しています。</Text> : null}
    <Text variant="titleMedium">現在の仕事 {data.active_count}件</Text>
    {!data.active.length ? <Text variant="bodySmall">実行中・待機中のJobはありません。</Text> : null}
    {[...data.active].sort((a, b) => Number(needsAttention(b)) - Number(needsAttention(a))).map(row => <View key={row.job_id}>
      <Button compact onPress={() => row.task_id ? onOpenTask(row.task_id) : onOpenJob(row.job_id)}>{row.title}</Button>
      <ExecutionView execution={row} onOpenJob={onOpenJob} onOpenConversation={onOpenConversation} />
    </View>)}
    {data.active_count > data.active.length ? <Text variant="bodySmall">最新 {data.active.length} 件を表示</Text> : null}
    <Text variant="titleMedium">未完了Task {data.open_task_count}件</Text>
    {data.open_tasks.map(task => <View key={task.id} style={{ paddingVertical: 4 }}>
      <Text variant="bodyMedium" style={{ color: theme.colors.primary }} onPress={() => onOpenTask(task.id)}>{task.title}</Text>
      <Text variant="bodySmall">{({ open: "未着手", todo: "未着手", in_progress: "作業中", blocked: "停止中", review: "レビュー中" } as Record<string, string>)[task.status] ?? task.status}</Text>
    </View>)}
    {!data.open_tasks.length ? <Text variant="bodySmall">未完了Taskなし</Text> : null}
    <Text variant="titleMedium">最近の結果</Text>
    {data.recent.map(row => <View key={row.job_id} style={{ paddingVertical: 4 }}>
      <Text onPress={() => row.task_id ? onOpenTask(row.task_id) : onOpenJob(row.job_id)} variant="bodyMedium" style={{ color: theme.colors.primary }}>{row.title}</Text>
      <Text variant="bodySmall">{executionLabel(row)} · {executionTime(row.last_activity_at)}</Text>
    </View>)}
    {!data.recent.length ? <Text variant="bodySmall">記録なし</Text> : null}
    <Text variant="titleMedium">エージェント・モデル使用実績</Text>
    <Text variant="labelSmall" style={{ color: theme.colors.onSurfaceVariant }}>全期間のJob試行。時間は終了済み試行の累計。トークンは記録値のみ。</Text>
    {data.usage.map((row, index) => <View key={`${row.agent}/${row.model}/${index}`} style={{ borderBottomWidth: 1, borderColor: theme.colors.outlineVariant, paddingVertical: 6 }}>
      <Text variant="titleSmall">{row.agent} · {row.model}</Text>
      <Text variant="bodySmall">{row.executor} · {row.attempts}試行 · {(row.seconds / 3600).toFixed(2)}h</Text>
      <Text variant="bodySmall">入力 {row.input_tokens == null ? "不明" : `${row.tokens_complete ? "" : "≥"}${row.input_tokens.toLocaleString()}`} / 出力 {row.output_tokens == null ? "不明" : `${row.tokens_complete ? "" : "≥"}${row.output_tokens.toLocaleString()}`}</Text>
    </View>)}
    {!data.usage.length ? <Text variant="bodySmall">実行記録なし</Text> : null}
  </View>;
}
