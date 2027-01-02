import React, { useCallback, useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { Text } from "react-native-paper";
import { format } from "date-fns";

import { ExecutionView } from "./task-execution-view";
import { TaskDetailAction, TaskDetailSection } from "../../components/task-detail-layout";
import { jobsApi, type TaskRecordJob, type TaskRecords } from "../../lib/jobs-api";

/** 進捗の記録は最新のこの件数だけを先に見せる。 */
export const PROGRESS_PREVIEW_LIMIT = 8;
/** これより長い結果は折りたたむ。 */
const RESULT_PREVIEW_CHARS = 200;
/** 進行中の仕事がある間だけ読み直す間隔。 */
const ACTIVE_REFRESH_MS = 15_000;
const ACTIVE_STATUSES = new Set(["queued", "running", "waiting_human", "waiting_child"]);
const STATUS_LABELS: Record<string, string> = {
  queued: "待機中", running: "実行中", waiting_human: "回答待ち", waiting_child: "子Job待ち",
  succeeded: "完了", failed: "失敗", cancelled: "中止",
};
const ORIGIN_LABELS: Record<string, string> = {
  chat: "会話から依頼", child: "親の仕事から", scheduler: "定期実行", recorder: "記録係",
};

function formatTime(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : format(date, "MM/dd HH:mm");
}

type LoadState =
  | { kind: "idle" }
  | { kind: "hidden" }
  | { kind: "error" }
  | { kind: "loaded"; data: TaskRecords };

function JobResult({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const long = text.length > RESULT_PREVIEW_CHARS || text.split("\n").length > 4;
  return (
    <View>
      <Text style={styles.meta}>結果</Text>
      <Text style={styles.body} numberOfLines={long && !expanded ? 4 : undefined}>{text}</Text>
      {long ? (
        <TaskDetailAction
          label={expanded ? "折りたたむ" : "続きを表示"}
          icon={expanded ? "chevron-up" : "chevron-down"}
          accessibilityLabel={expanded ? "結果を折りたたむ" : "結果の続きを表示"}
          color="#89b4fa"
          style={styles.inlineAction}
          onPress={() => setExpanded((value) => !value)}
        />
      ) : null}
    </View>
  );
}

function JobCard({ job, online, onChanged, onOpenJob, onOpenConversation, onOpenChat }: {
  job: TaskRecordJob;
  online: boolean;
  onChanged: () => Promise<void>;
  onOpenJob: (jobId: string) => void;
  onOpenConversation?: (jobId: string) => void;
  onOpenChat: (sessionId: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const restart = async () => {
    setBusy(true);
    setFailed(false);
    try {
      // 止まっている仕事は一度止めてから、同じ仕事をやり直す。
      if (job.stalled) await jobsApi.cancel(job.job_id);
      await jobsApi.retry(job.job_id);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
      await onChanged();
    }
  };
  const meta = [
    job.assignee_name ? `担当: ${job.assignee_name}` : null,
    ORIGIN_LABELS[job.origin] ?? null,
    formatTime(job.created_at) ? `受付 ${formatTime(job.created_at)}` : null,
  ].filter(Boolean).join(" · ");
  return (
    <View style={styles.card}>
      <Text style={styles.title}>{job.title}</Text>
      <Text style={styles.status}>
        {STATUS_LABELS[job.status] ?? "処理中"}{job.stalled ? " · 止まっている疑い" : ""}
      </Text>
      {meta ? <Text style={styles.meta}>{meta}</Text> : null}
      <View style={styles.actions}>
        <TaskDetailAction label="仕事を開く" icon="open-in-new" accessibilityLabel="仕事を開く" color="#89b4fa" onPress={() => onOpenJob(job.job_id)} />
        {onOpenConversation ? (
          <TaskDetailAction label="やり取り" icon="forum-outline" accessibilityLabel="やり取り" color="#89b4fa" onPress={() => onOpenConversation(job.job_id)} />
        ) : null}
        {job.origin_session_id ? (
          <TaskDetailAction label="依頼元の会話を開く" icon="chat-outline" accessibilityLabel="依頼元の会話を開く" color="#89b4fa" onPress={() => onOpenChat(job.origin_session_id!)} />
        ) : null}
        {job.stalled || job.resumable ? (
          <TaskDetailAction
            label={job.stalled ? "止めてやり直す" : "再開"}
            icon="restart"
            accessibilityLabel={job.stalled ? "止めてやり直す" : "再開"}
            disabled={busy || !online}
            onPress={() => void restart()}
          />
        ) : null}
      </View>
      {job.result_summary ? <JobResult text={job.result_summary} /> : null}
      {failed ? <Text style={styles.meta}>再開できませんでした。仕事の画面で状態を確認してください。</Text> : null}
    </View>
  );
}

/**
 * Task に結び付いた Agent の仕事と、その出来事から機械的に追記された進捗の記録。
 * オンラインのときだけ読み、ローカル DB には保存しない。
 */
export function TaskProgressRecords({ taskId, online, onOpenJob, onOpenConversation, onOpenChat, onOpenDoc }: {
  taskId: string;
  online: boolean;
  onOpenJob: (jobId: string) => void;
  onOpenConversation?: (jobId: string) => void;
  onOpenChat: (sessionId: string) => void;
  onOpenDoc: (nodeId: string) => void;
}) {
  const [state, setState] = useState<LoadState>({ kind: "idle" });
  const [showAll, setShowAll] = useState(false);
  const [showJobs, setShowJobs] = useState(false);
  const [showAttempts, setShowAttempts] = useState(false);
  const generation = useRef(0);

  const load = useCallback(async () => {
    const current = ++generation.current;
    try {
      const data = await jobsApi.taskRecords(taskId);
      if (current === generation.current) setState({ kind: "loaded", data });
    } catch (error) {
      if (current !== generation.current) return;
      // 読めない Task（404）には記録を出さない。
      const status = (error as { status?: unknown } | null)?.status;
      setState(status === 404 ? { kind: "hidden" } : { kind: "error" });
    }
  }, [taskId]);

  useEffect(() => {
    setState({ kind: "idle" });
    setShowAll(false);
    setShowJobs(false);
    setShowAttempts(false);
  }, [taskId]);

  useEffect(() => {
    if (online) void load();
  }, [load, online]);

  const active = state.kind === "loaded" && state.data.jobs.some((job) => ACTIVE_STATUSES.has(job.status));
  useEffect(() => {
    if (!online) return;
    const timer = setInterval(() => void load(), active ? ACTIVE_REFRESH_MS : 30_000);
    return () => clearInterval(timer);
  }, [active, load, online]);

  if (state.kind === "hidden") return null;
  if (state.kind !== "loaded") {
    if (online && state.kind === "idle") return null;
    return (
      <TaskDetailSection title="進捗の記録" icon="history">
        {!online ? (
          <Text style={styles.note}>オフラインのため表示できません。</Text>
        ) : (
          <View style={styles.row}>
            <Text style={styles.note}>進捗の記録を読み込めませんでした。</Text>
            <TaskDetailAction label="読み直す" icon="refresh" accessibilityLabel="進捗の記録を読み直す" color="#89b4fa" onPress={() => void load()} />
          </View>
        )}
      </TaskDetailSection>
    );
  }
  const { jobs, progress, docs, execution, attempts, more_attempts } = state.data;
  if (jobs.length === 0 && progress.length === 0) return null;
  const hidden = showAll ? 0 : Math.max(0, progress.length - PROGRESS_PREVIEW_LIMIT);
  const visible = progress.slice(hidden);
  const jobTitles = new Map(jobs.map((job) => [job.job_id, job.title]));
  return (
    <View>
    {execution ? <ExecutionView execution={execution} showSteps onOpenJob={onOpenJob} onOpenConversation={onOpenConversation} /> : null}
    {!!attempts?.length ? <TaskDetailSection title="担当・モデルの実行履歴" icon="account-clock-outline" initiallyExpanded>
      {(showAttempts ? attempts : attempts.slice(0, 8)).map(attempt => <View key={attempt.id} style={styles.entry}>
        <Text style={styles.entryTime}>{formatTime(attempt.started_at)}</Text>
        <View style={{ flex: 1, gap: 2 }}>
          <Text style={styles.title}>{attempt.title} · {STATUS_LABELS[attempt.status] ?? attempt.status}</Text>
          <Text style={styles.meta}>{[attempt.agent, attempt.model, attempt.executor].filter(Boolean).join(" / ") || "担当不明"}{attempt.ended_at ? ` · 終了 ${formatTime(attempt.ended_at)}` : ""}</Text>
          {attempt.reason ? <Text style={styles.body}>{attempt.reason}</Text> : null}
        </View>
      </View>)}
      {attempts.length > 8 ? <TaskDetailAction label={showAttempts ? "折りたたむ" : `さらに表示（${attempts.length - 8}件）`} accessibilityLabel="実行履歴を展開" icon={showAttempts ? "chevron-up" : "chevron-down"} onPress={() => setShowAttempts(!showAttempts)} /> : null}
      {more_attempts ? <Text style={styles.note}>最新100試行を表示。全履歴はJobの実行詳細で確認できます。</Text> : null}
    </TaskDetailSection> : null}
    <TaskDetailSection title="進捗の記録" icon="history" count={progress.length || undefined} initiallyExpanded={active}>
      {!online ? <Text style={styles.note}>オフライン表示: 最後に読み込んだ内容です</Text> : null}
      {execution && (execution.resumable || execution.stalled) ? jobs.filter(job => job.job_id === execution.job_id).map(job =>
        <JobCard key={job.job_id} job={job} online={online} onChanged={load} onOpenJob={onOpenJob} onOpenConversation={onOpenConversation} onOpenChat={onOpenChat} />) : null}
      {execution && jobs.length ? <TaskDetailAction accessibilityLabel="Jobの履歴・結果" label={`Jobの履歴・結果（${jobs.length}件）`} icon={showJobs ? "chevron-up" : "chevron-down"} onPress={() => setShowJobs(!showJobs)} /> : null}
      {(!execution || showJobs ? [...jobs].reverse() : []).map((job) => (
        <JobCard key={job.job_id} job={job} online={online} onChanged={load} onOpenJob={onOpenJob} onOpenConversation={onOpenConversation} onOpenChat={onOpenChat} />
      ))}
      {hidden > 0 ? (
        <TaskDetailAction
          label={`もっと見る（古い記録 ${hidden} 件）`}
          icon="chevron-up"
          accessibilityLabel={`もっと見る（古い記録 ${hidden} 件）`}
          color="#89b4fa"
          style={styles.inlineAction}
          onPress={() => setShowAll(true)}
        />
      ) : null}
      {visible.map((entry) => (
        <View key={entry.id} style={styles.entry} testID="task-progress-entry">
          <Text style={styles.entryTime}>{formatTime(entry.created_at)}</Text>
          <Text style={styles.body}>
            {jobs.length > 1 && entry.job_id && jobTitles.has(entry.job_id) ? `[${jobTitles.get(entry.job_id)}] ` : ""}
            {entry.message}
          </Text>
        </View>
      ))}
      {docs.length ? (
        <View style={styles.docs}>
          <Text style={styles.meta}>記録係の Docs</Text>
          {docs.map((doc) => (
            <TaskDetailAction
              key={doc.node_id}
              label={doc.title || "無題"}
              icon="book-open-outline"
              accessibilityLabel={`Docs を開く: ${doc.title || "無題"}`}
              color="#89b4fa"
              style={styles.inlineAction}
              onPress={() => onOpenDoc(doc.node_id)}
            />
          ))}
        </View>
      ) : null}
    </TaskDetailSection>
    </View>
  );
}

const styles = StyleSheet.create({
  card: { backgroundColor: "#1e1e2e", borderRadius: 10, padding: 10, marginBottom: 8, gap: 4 },
  title: { color: "#cdd6f4", fontSize: 14, fontWeight: "600" },
  status: { color: "#89b4fa", fontSize: 12 },
  meta: { color: "#9399b2", fontSize: 11 },
  body: { color: "#cdd6f4", fontSize: 13, lineHeight: 18, flexShrink: 1 },
  note: { color: "#9399b2", fontSize: 13, paddingVertical: 8, flexShrink: 1 },
  row: { flexDirection: "row", alignItems: "center", flexWrap: "wrap" },
  actions: { flexDirection: "row", flexWrap: "wrap", marginHorizontal: -8 },
  inlineAction: { alignSelf: "flex-start", marginHorizontal: -8 },
  entry: { flexDirection: "row", gap: 8, paddingVertical: 3, borderLeftWidth: 2, borderLeftColor: "#313244", paddingLeft: 8 },
  entryTime: { color: "#9399b2", fontSize: 11, fontVariant: ["tabular-nums"], minWidth: 72, paddingTop: 2 },
  docs: { marginTop: 8 },
});
