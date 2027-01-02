import { RepositoryPicker } from "../../components/apps/repository-picker";
import { repositoryReads, type Read, type Repository } from "../../repositories/repository-reads";
import { useAuth } from "../../contexts/AuthContext";
import { useNetworkStore } from "../../stores/network";
import { saveJobArtifact } from "./save-job-artifact";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { Button, Switch, Text, TextInput } from "react-native-paper";
import { jobsApi, type InterventionSource, type Job, type JobStep } from "../../lib/jobs-api";
import { answeredText, isOpenHumanStep, stepKindLabel, stepStatusLabel, stepSummaryDisplay, structuredDisplay, withoutAnswer } from "./job-display";
import { ApiHttpError } from "../../lib/api-client";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { randomUUID } from "expo-crypto";
import { useRouter } from "expo-router";
import { elapsed } from "../resources/resource-display";

type PendingAmendment = { operation_id: string; expected_instruction_revision: number; instruction: string };
type PendingAnswer = { operation_id: string; answer_text: string; choice?: string };
const revisionOf = (job: Job) => job.instruction_revision ?? job.dossier?.instruction_revision ?? 0;
export function Amendment({ job, refresh, source }: { job: Job; refresh: () => void; source?: InterventionSource }) {
  const key = `job-amend:${job.id}`;
  const [instruction, setInstruction] = useState("");
  const [pending, setPending] = useState<PendingAmendment | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const inFlight = useRef(false);
  useEffect(() => { let active = true; void AsyncStorage.getItem(key).then(raw => { if (!active) return; if (raw) { const item = JSON.parse(raw) as PendingAmendment; if (typeof item.operation_id !== "string" || typeof item.instruction !== "string" || !Number.isInteger(item.expected_instruction_revision)) throw new Error("Invalid pending amendment"); setPending(item); setInstruction(item.instruction); } setLoaded(true); }).catch(() => { if (active) setError("保留中の修正指示を読み込めませんでした。"); }); return () => { active = false; }; }, [key]);
  const send = async () => {
    if (inFlight.current || !instruction.trim()) return;
    inFlight.current = true; setBusy(true); setError(""); setNotice("");
    try {
      // Stored before sending: an offline / reconnect resend reuses the id.
      const item = pending ?? { operation_id: randomUUID(), expected_instruction_revision: revisionOf(job), instruction: instruction.trim() };
      await AsyncStorage.setItem(key, JSON.stringify(item)); setPending(item);
      const receipt = await jobsApi.amend(job.id, { ...item, ...(source ? { source } : {}) });
      await AsyncStorage.removeItem(key); setPending(null); setInstruction("");
      setNotice(receipt.duplicate ? `同じ指示は既に受理済みです（第${receipt.instruction_revision}版）。二重には送っていません。`
        : `修正指示を受理しました（第${receipt.instruction_revision}版）。${receipt.superseded_attempts?.length ? "実行中の作業に停止を要求し、新しい指示で計画し直します。" : ""}`);
      refresh();
    } catch (e) {
      if (e instanceof ApiHttpError && e.status === 409) {
        await AsyncStorage.removeItem(key).catch(() => undefined); setPending(null);
        setError("修正指示は受理されませんでした（409）。別の画面からの指示や完了で状態が変わっています。最新の内容を確認してから送り直してください。");
      } else setError("送信結果を確認できません。同じ指示を再送してください（二重には反映されません）。");
      refresh();
    } finally { inFlight.current = false; setBusy(false); }
  };
  return <View><Text style={styles.muted}>指示 revision: 第{revisionOf(job)}版{job.plan_generation ? ` · 計画 第${job.plan_generation + 1}世代` : ""}</Text><TextInput label="修正指示" accessibilityLabel="修正指示" value={instruction} onChangeText={setInstruction} disabled={!loaded || busy || !!pending} multiline /><Button disabled={!loaded || busy || !instruction.trim()} onPress={() => void send()}>{pending ? "同じ指示を再送" : "修正指示を送信"}</Button>{pending ? <Button disabled={busy} onPress={() => void AsyncStorage.removeItem(key).then(() => { setPending(null); setError(""); }).catch(() => setError("保留を破棄できませんでした。"))}>保留を破棄</Button> : null}{notice ? <Text accessibilityRole="text" style={styles.text}>{notice}</Text> : null}{error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}</View>;
}

export function QuestionFollowup({ jobId, step }: { jobId?: string | null; step?: JobStep }) {
  const router = useRouter();
  const target = jobId ?? step?.human_input?.followup_job_id ?? step?.output?.followup_job_id;
  if (typeof target !== "string" || !target.trim()) return null;
  return <View style={styles.open}>
    <Text style={styles.text}>回答を受け付け、追加の仕事を開始しました。</Text>
    <Button accessibilityRole="link" onPress={event => { event.stopPropagation(); router.push({ pathname: "/operations/jobs/[jobId]", params: { jobId: target } }); }}>回答を反映する仕事を見る</Button>
  </View>;
}

export function Question({ job, step, refresh, source, hidePrompt = false, horizontalOptions = false }: { job: Job; step: JobStep; refresh: () => void; source?: InterventionSource; hidePrompt?: boolean; horizontalOptions?: boolean }) {
  const key = `job-answer:${job.id}:${step.id}`;
  const [followupId, setFollowupId] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [answer, setAnswer] = useState("");
  const [pending, setPending] = useState<PendingAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  useEffect(() => { let active = true; void AsyncStorage.getItem(key).then(raw => { if (!active || !raw) return; const item = JSON.parse(raw) as PendingAnswer; if (typeof item.operation_id === "string" && typeof item.answer_text === "string") { setPending(item); if (!item.choice) setAnswer(item.answer_text); } }).catch(() => undefined); return () => { active = false; }; }, [key]);
  const submit = async (choice?: string) => {
    const text = (choice ?? answer).trim();
    if (inFlight.current || !text) return;
    inFlight.current = true; setBusy(true); setError("");
    // A resend after a lost response (offline, reconnect) reuses the stored id.
    const item: PendingAnswer = pending && pending.answer_text === text && pending.choice === choice ? pending : { operation_id: randomUUID(), answer_text: text, ...(choice ? { choice } : {}) };
    try {
      await AsyncStorage.setItem(key, JSON.stringify(item)); setPending(item);
      const result = await jobsApi.answer(job.id, step.id, item.answer_text, item.choice, { operation_id: item.operation_id, ...(source ? { source } : {}) });
      setFollowupId(result?.followup_job_id ?? null);
      setNotice(result?.nonblocking ? "回答を受け付けました。進行中の作業と成果に反映します。" : "");
      await AsyncStorage.removeItem(key); setPending(null); setAnswer(""); refresh();
    } catch (e) {
      if (e instanceof ApiHttpError && e.status === 409) { await AsyncStorage.removeItem(key).catch(() => undefined); setPending(null); setError("この質問には既に回答済みか、指示の更新で不要になりました（409）。"); refresh(); }
      else setError("回答を送信できませんでした。同じ回答を再送してください（二重には反映されません）。");
    } finally { inFlight.current = false; setBusy(false); }
  };
  const options = Array.isArray(step.input?.options) ? step.input.options.filter((option): option is string => typeof option === "string") : [];
  if (followupId) return <QuestionFollowup jobId={followupId} />;
  return <>
    {notice ? <Text style={styles.text}>{notice}</Text> : null}
    {!hidePrompt ? <Text style={styles.text}>{String(step.instruction || step.input?.question || step.input?.instruction || "質問")}</Text> : null}
    {step.input?.nonblocking === true ? <Text style={styles.muted}>{job.status === "succeeded" ? "作業は完了しています。回答に応じて追加対応します。" : "回答を待たずに作業を進めています。"}</Text> : null}
    {step.input?.nonblocking === true && typeof step.input.assumption === "string" && step.input.assumption ? <Text style={styles.text}>暫定判断: {step.input.assumption}</Text> : null}
    {!hidePrompt && typeof step.input?.context === "string" && step.input.context ? <Text style={styles.muted}>{step.input.context}</Text> : null}
    {options.length ? (
      horizontalOptions
        ? <View style={styles.optionRow}>{options.map((option, idx) => <Button key={option} mode={idx === 0 ? "contained" : "outlined"} compact disabled={busy} onPress={() => void submit(option)}>{option}</Button>)}</View>
        : options.map(option => <Button key={option} disabled={busy} onPress={() => void submit(option)}>{option}</Button>)
    ) : null}
    <TextInput label="回答" accessibilityLabel="回答" value={answer} onChangeText={setAnswer} disabled={busy} multiline dense={horizontalOptions} />
    <Button disabled={busy || !answer.trim()} onPress={() => void submit()}>回答する</Button>
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
  </>;
}

function AttemptElapsed({ started, ended }: { started: string; ended?: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (ended) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [ended]);
  const seconds = Math.max(0, Math.floor(((ended ? Date.parse(ended) : now) - Date.parse(started)) / 1000));
  return Number.isFinite(seconds) ? <Text style={styles.muted}>経過 {Math.floor(seconds / 60)}分{seconds % 60}秒</Text> : null;
}

type OpenSession = (sessionId: string) => void;
/** 構造化出力は要約文だけを見せ、残りの JSON は「詳細」で開く（内部 ID は出さない）。 */
function StructuredOutput({ value, label = "詳細", headlineFromValue = true, openWithoutHeadline = false, accessibilityLabel }: { value: Record<string, unknown> | null | undefined; label?: string; headlineFromValue?: boolean; /** 要約文が無いとき（これが唯一の結果のとき）は詳細を開いた状態で出す。 */ openWithoutHeadline?: boolean; accessibilityLabel?: string }) {
  const { headline, detail } = structuredDisplay(value, { headlineFromValue });
  const [open, setOpen] = useState(openWithoutHeadline && !headline);
  if (!headline && !detail) return null;
  return <View>
    {headline ? <Text style={styles.text}>{headline}</Text> : null}
    {detail ? <>
      <Button compact accessibilityLabel={open ? `${label}を閉じる` : label} onPress={() => setOpen(current => !current)}>{open ? `${label}を閉じる` : label}</Button>
      {open ? <Text accessibilityLabel={accessibilityLabel} style={styles.muted}>{detail}</Text> : null}
    </> : null}
  </View>;
}
/** 工程の要約。計画・レビューの JSON 文字列は文だけを見せ、工程の一覧などは「詳細」で開く。 */
function StepSummary({ summary }: { summary: string | null | undefined }) {
  const { headline, detail } = stepSummaryDisplay(summary);
  const [open, setOpen] = useState(false);
  if (!headline && !detail) return null;
  return <View>
    {headline ? <Text style={styles.text}>{headline}</Text> : null}
    {detail ? <>
      <Button compact accessibilityLabel={open ? "詳細を閉じる" : "詳細"} onPress={() => setOpen(current => !current)}>{open ? "詳細を閉じる" : "詳細"}</Button>
      {open ? <Text style={styles.muted}>{detail}</Text> : null}
    </> : null}
  </View>;
}
function ResourceInfo({ step }: { step: JobStep }) {
  const router = useRouter();
  const wait = step.status === "waiting" && step.waiting_reason === "resource" ? step.resource_wait : null;
  return <View>
    {wait ? <View style={styles.resourceWait}>
      <Text style={styles.text}>{wait.resource_name} を待っています · 前に{Math.max(0, wait.position - 1)}人 · {elapsed(wait.requested_at)}</Text>
      <Text style={styles.text}>理由: {wait.reason_text}</Text>
      <Button compact onPress={() => router.push({ pathname: "/operations/resources/[resourceId]", params: { resourceId: wait.resource_id } })}>共有リソースで見る</Button>
    </View> : null}
    {(step.resource_holds ?? []).map(hold => <Text key={hold.resource_id} style={styles.muted}>{hold.resource_name} を使用中 · {elapsed(hold.acquired_at)}</Text>)}
  </View>;
}
function jobHeaderStatus(job: Job) {
  if (job.management_state === "paused") return "再開予定";
  if (job.management_state === "review") return "整理・要確認";
  if (job.management_state === "archived") return "アーカイブ";
  const labels: Record<string, string> = { queued: "待機中", running: "実行中", waiting_human: "回答待ち", waiting_child: "子Job待ち", succeeded: "完了", failed: "失敗", cancelled: "中止" };
  const count = (job.steps ?? []).filter(step => step.status === "waiting" && step.waiting_reason === "resource").length;
  return `${labels[job.status] ?? "処理中"}${count ? `（${count} 工程が資源待ち）` : ""}`;
}
const FINISHED = ["succeeded", "failed", "cancelled"];
export function JobCard({ job, refresh, source, onOpenSession, compact = false }: { job: Job; refresh: () => void; source?: InterventionSource; onOpenSession?: OpenSession; /** 回答待ちの質問だけを見せる（作業セッションの子孫 Job 用）。 */ compact?: boolean }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [error, setError] = useState("");
  const openConversation = () => router.push({ pathname: "/operations/jobs/[jobId]", params: { jobId: job.id } });
  const run = async (action: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setError("");
    try {
      await action();
      refresh();
    } catch { setError("操作できませんでした。接続を確認してください。"); } finally { inFlight.current = false; setBusy(false); }
  };
  const steps = job.steps ?? [];
  // 回答待ちの質問・承認は、他の内容より先（カードの先頭）に出す。
  const followups = steps.filter(step => step.kind === "ask_human").map(step => <QuestionFollowup key={step.id} step={step} />);
  const current = job.dossier?.engine === "aoidots_assignments";
  const canControl = current && job.origin_kind !== "parent_job";
  const openSteps = steps.filter(step => current && isOpenHumanStep(job, step));
  const open = openSteps.length ? <View style={styles.open} testID="job-open-questions">
    {openSteps.map(step => step.kind === "ask_human" ? <Question key={step.id} job={job} step={step} refresh={refresh} source={source} /> : <View key={step.id}><Text style={styles.text}>{step.instruction}</Text><View style={styles.row}>
      <Button disabled={busy} onPress={() => void run(() => jobsApi.approve(job.id, step.id, true))}>承認</Button>
      <Button disabled={busy} onPress={() => void run(() => jobsApi.approve(job.id, step.id, false))}>却下</Button>
    </View></View>)}
  </View> : null;
  if (compact) return <View style={styles.card}><View style={styles.headerRow}><Text variant="titleMedium" style={[styles.text, styles.headerTitle]}>{job.title} · {jobHeaderStatus(job)}</Text><Button compact accessibilityLabel="やり取りを開く" onPress={openConversation}>やり取り</Button></View>{followups}{open}{steps.filter(step => step.resource_wait || step.resource_holds?.length).map(step => <ResourceInfo key={step.id} step={step} />)}</View>;
  return <View style={styles.card}>
    <View style={styles.headerRow}>
      <Text variant="titleMedium" style={[styles.text, styles.headerTitle]}>{job.title} · {jobHeaderStatus(job)}</Text>
      <Button compact accessibilityLabel="やり取りを開く" onPress={openConversation}>やり取り</Button>
    </View>
    {followups}
    {open}
    {job.work_session_id && source !== "work_session" && onOpenSession ? <Button onPress={() => onOpenSession(job.work_session_id as string)}>作業セッションを開く</Button> : null}
    {source === "work_session" && job.origin_kind === "chat_session" && job.origin_ref && onOpenSession ? <Button onPress={() => onOpenSession(job.origin_ref as string)}>相談元のチャットへ戻る</Button> : null}
    <Text style={styles.text}>{job.goal}</Text>
    {job.workspace?.repo_path ? <Text style={styles.muted}>リポジトリ {job.workspace.repo_path} · ブランチ {job.workspace.branch || job.workspace.base_ref || "現在"}</Text> : null}
    {steps.map(step => {
      const answer = step.kind === "ask_human" ? answeredText(step.human_input) : null;
      return <View key={step.id} style={styles.step} testID="job-step">
        <Text style={styles.text}>{`${stepKindLabel(step.kind)}${step.title ? ` · ${step.title}` : ""} · ${stepStatusLabel(step.status, step.waiting_reason)}`}</Text>
        <ResourceInfo step={step} />
        <StepSummary summary={step.summary} />
        {answer ? <Text style={styles.text}>{`回答: ${answer}`}</Text> : null}
        <StructuredOutput value={answer ? withoutAnswer(step.output) : step.output} label="出力の詳細" headlineFromValue={!step.summary && !answer} />
        {step.current_attempt ? <><Text style={styles.muted}>{step.current_attempt.executor} {step.current_attempt.model} {step.current_attempt.status}</Text><StructuredOutput value={step.current_attempt.progress} label="進捗の詳細" />{step.current_attempt.started_at ? <AttemptElapsed started={step.current_attempt.started_at} ended={step.current_attempt.ended_at} /> : null}</> : null}
      </View>;
    })}
    {(job.artifacts ?? []).map(item => <View key={item.id}><Button disabled={busy} onPress={() => void run(() => saveJobArtifact(job.id, item))}>成果物: {item.title || item.kind} を保存</Button>{item.content ? <Text style={styles.muted}>{item.content}</Text> : null}</View>)}
    {job.result_summary ? <Text style={styles.text}>{job.result_summary}</Text> : null}
    <StructuredOutput value={job.result} label="結果の詳細" headlineFromValue={!job.result_summary} openWithoutHeadline={!job.result_summary} accessibilityLabel="Jobの構造化結果" />
    {job.dossier?.superseded_side_effects?.length ? <View style={styles.step}><Text style={styles.text}>前の指示で既に実行された操作（取り消していません。新しい計画でも繰り返しません）</Text>{job.dossier.superseded_side_effects.map(item => <Text key={item.attempt_id} style={styles.muted}>{item.title || item.step_key || "作業"}: {item.side_effects}{item.summary ? ` — ${item.summary}` : ""}</Text>)}</View> : null}
    {current && !FINISHED.includes(job.status) ? (job.amendable === false ? <Text style={styles.muted} testID="amend-unavailable">修正指示は受け付けません: {job.amend_unavailable_reason}</Text> : <Amendment job={job} refresh={refresh} source={source} />) : null}
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    <View style={styles.row}>{canControl && !FINISHED.includes(job.status) ? <Button disabled={busy} onPress={() => void run(() => jobsApi.cancel(job.id))}>Jobを中止</Button> : null}{canControl && ["failed", "cancelled"].includes(job.status) ? <Button disabled={busy} onPress={() => void run(() => jobsApi.retry(job.id))}>再試行</Button> : null}</View>
  </View>;
}

/** List rows omit long bodies. Fetch the full record only when selected. */
function JobListCard({ job, refresh, source, onOpenSession, compact = false }: { job: Job; refresh: () => void; source?: InterventionSource; onOpenSession?: OpenSession; compact?: boolean }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<Job | null>(null);
  const [managing, setManaging] = useState(false);
  const [error, setError] = useState("");
  const active = useRef(false);
  const load = useCallback(async () => {
    try {
      const result = await jobsApi.get(job.id);
      if (active.current) { setDetail(result); setError(""); }
    } catch { if (active.current) setError("Job詳細を取得できませんでした。"); }
  }, [job.id]);
  useEffect(() => {
    if (!open) return;
    active.current = true;
    void load();
    const timer = setInterval(() => void load(), 15000);
    return () => { active.current = false; clearInterval(timer); };
  }, [open, load]);
  if (open && detail) return <View><JobCard job={detail} source={source} onOpenSession={onOpenSession} compact={compact} refresh={() => { void load(); refresh(); }} /><Button onPress={() => { setOpen(false); setDetail(null); }}>詳細を閉じる</Button></View>;
  return <View style={styles.card}>
    <Text variant="titleMedium" style={styles.text}>{job.title} · {jobHeaderStatus(job)}{job.difficulty ? ` · 難易度: ${{ light: "軽い", standard: "標準", hard: "難しい" }[job.difficulty] ?? job.difficulty}` : ""}</Text>
    {(job.steps ?? []).map(step => <View key={step.id}><Text style={styles.muted}>{stepKindLabel(step.kind)}{step.title ? ` · ${step.title}` : ""} · {step.kind === "ask_human" && step.input?.nonblocking === true && step.status === "succeeded" ? (step.output?.pending_answer === true ? "質問送信済み" : "回答済み") : stepStatusLabel(step.status, step.waiting_reason)}</Text>{<ResourceInfo step={step} />}{step.current_attempt ? <Text style={styles.muted}>{step.current_attempt.executor} {step.current_attempt.model} {step.current_attempt.status}</Text> : null}{isOpenHumanStep(job, step) && step.instruction ? <Text style={styles.text}>{step.instruction}</Text> : null}</View>)}
    {job.result_summary ? <Text style={styles.text}>{job.result_summary}</Text> : null}
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {FINISHED.includes(job.status) && <View style={styles.row}>{([["current","通常に戻す"],["paused","再開予定"],["review","要確認"],["archived","アーカイブ"]] as const).filter(([id]) => id !== (job.management_state ?? "current") && (id !== "paused" || job.status !== "succeeded")).map(([id,label]) => <Button key={id} compact disabled={managing} onPress={async () => {setManaging(true); try {await jobsApi.setManagement(job.id,id); refresh();} catch {setError("管理状態を更新できませんでした。");} finally {setManaging(false);}}}>{label}</Button>)}</View>}
    <View style={styles.row}>
      <Button onPress={() => { setOpen(true); if (open) void load(); }}>{open ? "再読み込み" : "詳細を開く"}</Button>
      <Button accessibilityLabel="やり取りを開く" onPress={() => router.push({ pathname: "/operations/jobs/[jobId]", params: { jobId: job.id } })}>やり取り</Button>
    </View>
  </View>;
}

type JobsPanelProps = { originRef?: string; allowCreate?: boolean; defaultProjectId?: string | null; projectId?: string | null; source?: InterventionSource; onOpenSession?: OpenSession; /** 取得した一覧を親へ知らせる（チャットが「この質問に回答」の対象を判断するために使う）。 */ onJobsChange?: (jobs: Job[]) => void };
export function JobsPanel(props: JobsPanelProps) {
  return <JobsPanelContent key={`${props.originRef ?? ""}:${props.projectId ?? ""}`} {...props} />;
}
function JobsPanelContent({ originRef, allowCreate = false, defaultProjectId, projectId, source, onOpenSession, onJobsChange }: JobsPanelProps) {
  const { user, isAuthenticated } = useAuth();
  const online = useNetworkStore(state => state.connected ?? state.online);
  const actor = useRef(user?.user_id); actor.current = user?.user_id;
  const [repositories, setRepositories] = useState<Read<Repository[]>>({state: "unavailable", data: null});
  const [repositoryId, setRepositoryId] = useState<string | null>(null);
  useEffect(() => { let active = true; setRepositories({state: "unavailable", data: null}); setRepositoryId(null); if (allowCreate && isAuthenticated) void repositoryReads.list().then(result => { if (active) setRepositories(result); }); return () => { active = false; }; }, [user?.user_id, isAuthenticated, online, allowCreate]);
  const onJobsChangeRef = useRef(onJobsChange);
  onJobsChangeRef.current = onJobsChange;
  const [jobs, setJobs] = useState<Job[]>([]); const [error, setError] = useState(""); const [loading, setLoading] = useState(true); const [page, setPage] = useState(0);
  const [management, setManagement] = useState<"current" | "paused" | "review" | "archived">("current");
  const [owner, setOwner] = useState(""); const [title, setTitle] = useState(""); const [goal, setGoal] = useState(""); const [project, setProject] = useState(defaultProjectId ?? ""); const [repo, setRepo] = useState(""); const [branch, setBranch] = useState("");
  const [keep, setKeep] = useState(false); const [creating, setCreating] = useState(false);
  const previousDefaultProject = useRef(defaultProjectId ?? "");
  useEffect(() => {
    const next = defaultProjectId ?? "";
    const previous = previousDefaultProject.current;
    setProject(current => current === previous ? next : current);
    previousDefaultProject.current = next;
  }, [defaultProjectId]);
  const createInFlight = useRef(false);
  const generation = useRef(0);
  const scope = useMemo(() => ({ active: false }), [originRef, projectId, page, management]);
  const refresh = useCallback(async () => {
    if (!scope.active) return;
    const request = ++generation.current;
    setLoading(true);
    try {
      const result = await jobsApi.list(originRef, page * 50, projectId, undefined, originRef ? undefined : management);
      if (scope.active && request === generation.current) { setJobs(result); setError(""); onJobsChangeRef.current?.(result); }
    } catch {
      if (scope.active && request === generation.current) setError("Job を取得できませんでした。");
    } finally {
      if (scope.active && request === generation.current) setLoading(false);
    }
  }, [originRef, projectId, page, scope, management]);
  useEffect(() => {
    scope.active = true;
    setJobs([]); setError("");
    void refresh();
    const timer = setInterval(() => void refresh(), 15000);
    return () => { scope.active = false; ++generation.current; clearInterval(timer); };
  }, [refresh, scope]);
  const create = async () => {
    if (createInFlight.current || !online || !isAuthenticated || repositories.state !== "fresh") return;
    createInFlight.current = true; setCreating(true); setError("");
    try { const requestedActor = user?.user_id; const current = await repositoryReads.list(); if (current.state !== "fresh") setRepositories(current); if (actor.current !== requestedActor || current.state !== "fresh" || (repositoryId && !current.data.some(r => r.id === repositoryId && r.owner_user_id === user?.user_id))) throw new Error("repository unavailable"); await jobsApi.create({ owner_agent_id: owner.trim(), title: title.trim(), goal: goal.trim(), project_id: project.trim() || null, workspace: { ...(repositoryId ? { repository_id: repositoryId } : { repo_path: repo.trim() || null }), base_ref: branch.trim() || null, write: true, keep } }); setTitle(""); setGoal(""); await refresh(); }
    catch { setError("Job を起票できませんでした。"); }
    finally { createInFlight.current = false; setCreating(false); }
  };
  if (originRef && !allowCreate && !jobs.length && !error && !loading && page === 0) return null;
  return <View style={styles.panel}>
    <Text variant="titleMedium" style={styles.text}>Job</Text>
    {!originRef && <View style={styles.row}>{([["current","通常"],["paused","再開予定"],["review","要確認"],["archived","アーカイブ"]] as const).map(([id,label]) => <Button key={id} compact mode={management === id ? "contained" : "text"} onPress={() => {setPage(0);setManagement(id);}}>{label}</Button>)}</View>}
    {allowCreate ? <><TextInput label="担当 Agent ID" value={owner} onChangeText={setOwner} /><TextInput label="タイトル" value={title} onChangeText={setTitle} /><TextInput label="目標" value={goal} onChangeText={setGoal} multiline /><TextInput label="Project ID（任意）" value={project} onChangeText={setProject} /><RepositoryPicker repositories={(repositories.data ?? []).filter(r => r.owner_user_id === user?.user_id)} value={repositoryId} onChange={setRepositoryId} disabled={!online || repositories.state !== "fresh"} /><TextInput label="リポジトリパス（任意）" value={repo} onChangeText={setRepo} disabled={!!repositoryId} /><TextInput label="基準ブランチ（任意）" value={branch} onChangeText={setBranch} /><View style={styles.row}><Text style={styles.text}>完了後も worktree を保持</Text><Switch accessibilityLabel="完了後も worktree を保持" value={keep} onValueChange={setKeep} disabled={creating} /></View><Button loading={creating} disabled={creating || !online || !isAuthenticated || repositories.state !== "fresh" || !owner.trim() || !title.trim() || !goal.trim()} onPress={() => void create()}>Job を起票</Button></> : null}
    {loading && !error && !jobs.length ? <Text style={styles.muted}>Job を読み込み中…</Text> : null}
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {jobs.map(job => <JobListCard key={job.id} job={job} source={source} onOpenSession={onOpenSession} refresh={() => void refresh()} />)}
    {allowCreate && !jobs.length && !error && !loading ? <Text style={styles.muted}>Job はありません</Text> : null}
    {page > 0 || jobs.length === 50 ? <View style={styles.row}><Button disabled={page === 0} onPress={() => setPage(page - 1)}>前へ</Button><Text style={styles.text}>{page + 1}ページ</Text><Button disabled={jobs.length < 50} onPress={() => setPage(page + 1)}>次へ</Button></View> : null}
    <Button onPress={() => void refresh()}>更新</Button>
  </View>;
}
/** Descendant Jobs (child, grandchild, …) of `rootId` in a Job list, nearest first. */
export function descendantJobs(rootId: string, jobs: Job[]): Job[] {
  const children = new Map<string, Job[]>();
  for (const job of jobs) {
    if (job.origin_kind !== "parent_job" || !job.origin_ref) continue;
    children.set(job.origin_ref, [...(children.get(job.origin_ref) ?? []), job]);
  }
  const result: Job[] = [];
  const seen = new Set([rootId]);
  const queue = [rootId];
  while (queue.length) {
    for (const child of children.get(queue.shift() as string) ?? []) {
      if (seen.has(child.id)) continue;
      seen.add(child.id); result.push(child); queue.push(child.id);
    }
  }
  return result;
}
/** Questions of the delegated Job's descendants that wait for the user. */
function DescendantQuestions({ root, refreshRoot, onOpenSession }: { root: Job; refreshRoot: () => void; onOpenSession?: OpenSession }) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState("");
  const active = useRef(true);
  // The origin chat lists every Job whose parent chain reaches it (root and all
  // descendants); a root without a chat origin lists its direct children.
  const scope = root.origin_kind === "chat_session" && root.origin_ref ? root.origin_ref : root.id;
  const refresh = useCallback(async () => {
    try { const result = await jobsApi.list(scope, undefined, undefined, 200); if (active.current) { setJobs(result); setError(""); } }
    catch { if (active.current) setError("子 Job の質問を取得できませんでした。"); }
  }, [scope]);
  // A change of the root (status / steps) can mean a child asked or finished.
  useEffect(() => {
    active.current = true;
    void refresh();
    const timer = setInterval(() => void refresh(), 15000);
    return () => { active.current = false; clearInterval(timer); };
  }, [refresh, root.status, root.steps?.length]);
  const waiting = descendantJobs(root.id, jobs).filter(job => job.dossier?.engine === "aoidots_assignments" && (job.steps ?? []).some(step => isOpenHumanStep(job, step)));
  if (error) return <Text accessibilityRole="alert" style={styles.error}>{error}</Text>;
  if (!waiting.length) return null;
  return <View style={styles.panel} testID="work-session-descendant-questions">
    <Text style={styles.text}>子 Job からの質問があります（{waiting.length}件）。ここから回答できます。</Text>
    {waiting.map(job => <JobListCard key={job.id} job={job} source="work_session" onOpenSession={onOpenSession} compact refresh={() => { void refresh(); refreshRoot(); }} />)}
  </View>;
}
/** The work session conversation of a delegated Job: state, questions, result and interventions. */
export function WorkSessionJobPanel({ jobId, onOpenSession }: { jobId: string; onOpenSession?: OpenSession }) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState("");
  const active = useRef(true);
  const refresh = useCallback(async () => {
    try { const value = await jobsApi.get(jobId); if (active.current) { setJob(value); setError(""); } }
    catch { if (active.current) setError("作業の状態を取得できませんでした。"); }
  }, [jobId]);
  useEffect(() => {
    active.current = true;
    void refresh();
    const timer = setInterval(() => void refresh(), 15000);
    return () => { active.current = false; clearInterval(timer); };
  }, [refresh]);
  return <View style={styles.panel}>
    <Text style={styles.muted}>作業セッション: 委任した仕事の状態・質問・成果を確認し、回答・修正指示・停止・再開をここから行います。内容は相談元のチャットにも反映されます。</Text>
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {!job && !error ? <Text style={styles.muted}>読み込み中…</Text> : null}
    {job ? <DescendantQuestions root={job} refreshRoot={() => void refresh()} onOpenSession={onOpenSession} /> : null}
    {job ? <JobCard job={job} source="work_session" onOpenSession={onOpenSession} refresh={() => void refresh()} /> : null}
    <Button onPress={() => void refresh()}>更新</Button>
  </View>;
}
const styles = StyleSheet.create({ panel: { padding: 12, gap: 8 }, card: { backgroundColor: "#313244", padding: 12, borderRadius: 8, gap: 6 }, headerRow: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 4 }, headerTitle: { flexShrink: 1 }, optionRow: { flexDirection: "row", flexWrap: "wrap", gap: 6 }, open: { borderWidth: 1, borderColor: "#89b4fa", borderRadius: 8, padding: 8, gap: 6 }, step: { paddingVertical: 4 }, resourceWait: { borderWidth: 1, borderColor: "#f9e2af", borderRadius: 8, padding: 8 }, row: { flexDirection: "row", flexWrap: "wrap" }, text: { color: "#cdd6f4" }, muted: { color: "#a6adc8" }, error: { color: "#f38ba8" } });
