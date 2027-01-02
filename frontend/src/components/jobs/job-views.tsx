"use client";

import Link from "next/link";

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { useChatSessionsOptional } from "@/contexts/chat-session-context";
import { prepareChatAttachmentPayload, useWebSocket } from "@/hooks/use-websocket";
import { ComposerAttachmentPreview } from "@/components/chat/composer-attachment-preview";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { agentApi } from "@/lib/agents-api";
import { repositoriesApi, REPOSITORIES_KEY } from "@/lib/apps-repositories-api";
import { jobsApi, jobsListKey, type InterventionSource, type Difficulty, type Job, type JobStep, type JobAttachment, JobAnswerError } from "@/lib/jobs-api";
import { chatSessionHref } from "@/lib/job-work-session";
import { answeredText, attemptStatusLabel, isOpenHumanStep, jobStatusLabel, ownerJobText, plannedStepNames, stepKindLabel, stepStatusLabel, stepSummaryDisplay, structuredDisplay, withoutAnswer } from "@/lib/job-display";
import { AgentApiError } from "@/lib/agents-api";
import { formatBytes } from "@/lib/utils";
import { MeasuredFacts, parseOutput, StepReport } from "./step-report";
import { agentDisambiguation } from "@/lib/agent-display";

const control = "rounded border bg-background px-2 py-1 text-sm";
// Agent names can be long (「CLI Development Antigravity gemini-3.8-flash（推論の強さ 高）」). The open list grows up to
// 32rem but never past the screen, and each row wraps to its end (the text sits in the item's first child, Base UI's
// ItemText); the closed trigger never outgrows its row and ends with an ellipsis (the full name is its title).
const agentListClass = "w-auto min-w-(--anchor-width) max-w-[min(32rem,calc(100vw-2rem))] [&_[data-slot=select-item]]:h-auto [&_[data-slot=select-item]>*:first-child]:min-w-0 [&_[data-slot=select-item]>*:first-child]:shrink [&_[data-slot=select-item]>*:first-child]:whitespace-normal [&_[data-slot=select-item]>*:first-child]:break-words";
const agentTriggerClass = `${control} min-w-0 max-w-full *:data-[slot=select-value]:block *:data-[slot=select-value]:min-w-0 *:data-[slot=select-value]:truncate`;
const jobStepKindLabel = (step: JobStep) => step.human_input?.automatic === true
  ? (step.kind === "ask_human" ? (step.human_input.proxy === "gpt_dots" ? "GPT dots が回答" : "自動回答") : "自動承認")
  : stepKindLabel(step.kind);
const jobStepStatusLabel = (step: JobStep) => step.kind === "ask_human" && step.input?.nonblocking === true && step.status === "succeeded"
  ? (step.output?.pending_answer === true ? "質問送信済み" : "回答済み") : step.status === "waiting" && step.waiting_reason === "owner_proxy"
  ? "GPT dots に確認中" : step.status === "waiting" && step.waiting_reason === "resource" ? "資源待ち" : stepStatusLabel(step.status);
type PendingAmendment = { operation_id: string; expected_instruction_revision: number; instruction: string; attachments?: JobAttachment[] };
type PendingAnswer = { operation_id: string; answer_text: string; choice?: string; attachments?: JobAttachment[] };
function Attachments({ files, setFiles, disabled, emphasized = false }: { files: File[]; setFiles: (files: File[]) => void; disabled: boolean; emphasized?: boolean }) {
  return <div className={`rounded border p-2 ${emphasized ? "border-primary bg-primary/5" : ""}`} onDragOver={event => event.preventDefault()} onDrop={event => { event.preventDefault(); if (!disabled) setFiles([...files, ...Array.from(event.dataTransfer.files)]); }}>
    <label>ファイルを添付 <input type="file" multiple disabled={disabled} onChange={event => { setFiles([...files, ...Array.from(event.target.files ?? [])]); event.target.value = ""; }} /></label>
    {files.map((file, index) => <ComposerAttachmentPreview key={`${file.name}-${index}`} file={file} disabled={disabled} onRemove={() => setFiles(files.filter((_, i) => i !== index))} />)}
  </div>;
}
async function uploadFiles(files: File[], projectId?: string | null): Promise<JobAttachment[]> {
  if (!files.length) return [];
  const result = await prepareChatAttachmentPayload("", files, projectId || undefined);
  return result.attachments;
}
const failedAttachmentNotice = (items?: JobAttachment[]) => {
  const failed = items?.filter(item => item.upload_failed) ?? [];
  return failed.length ? `次の添付は受け取れませんでした: ${failed.map(item => `${item.name}（アップロードに失敗しました）`).join("、")}` : "";
};
const revisionOf = (job: Job) => job.instruction_revision ?? job.dossier?.instruction_revision ?? 0;
function readPending<T>(key: string, valid: (item: T) => boolean): T | null {
  const raw = localStorage.getItem(key);
  if (!raw) return null;
  const item = JSON.parse(raw) as T;
  if (!valid(item)) throw new Error("Invalid pending intervention");
  return item;
}
export function Amendment({ job, refresh, source }: { job: Job; refresh: () => void; source?: InterventionSource }) {
  const key = `job-amend:${job.id}`;
  const [instruction, setInstruction] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [pending, setPending] = useState<PendingAmendment | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const inFlight = useRef(false);
  useEffect(() => { let active = true; void Promise.resolve().then(() => { if (!active) return; try { const item = readPending<PendingAmendment>(key, value => typeof value.operation_id === "string" && typeof value.instruction === "string" && Number.isInteger(value.expected_instruction_revision)); if (item) { setPending(item); setInstruction(item.instruction); } setLoaded(true); } catch { setError("保留中の修正指示を読み込めませんでした。"); } }); return () => { active = false; }; }, [key]);
  const send = async () => {
    if (inFlight.current || (!instruction.trim() && !files.length && !pending)) return;
    inFlight.current = true; setBusy(true); setError(""); setNotice("");
    try {
      // The operation id is stored before sending: a reload, reconnect or
      // offline resend repeats the same id, so the server applies it once.
      const item = pending ?? { operation_id: crypto.randomUUID(), expected_instruction_revision: revisionOf(job), instruction: instruction.trim(), ...(files.length ? { attachments: await uploadFiles(files, job.project_id) } : {}) };
      localStorage.setItem(key, JSON.stringify(item)); setPending(item);
      const receipt = await jobsApi.amend(job.id, { ...item, ...(source ? { source } : {}) });
      localStorage.removeItem(key); setPending(null); setInstruction(""); setFiles([]);
      setNotice(receipt.duplicate ? `同じ指示は既に受理済みです（第${receipt.instruction_revision}版）。二重には送っていません。`
        : `修正指示を受理しました（第${receipt.instruction_revision}版）。${receipt.superseded_attempts?.length ? "実行中の作業に停止を要求し、新しい指示で計画し直します。" : ""}${failedAttachmentNotice(item.attachments)}`);
      refresh();
    } catch (e) {
      if (e instanceof AgentApiError && e.status === 409) {
        // Not accepted: the Job changed (another place already instructed,
        // or it finished).  Nothing was applied; keep the text to revise.
        localStorage.removeItem(key); setPending(null);
        setError("修正指示は受理されませんでした（409）。別の画面からの指示や完了で状態が変わっています。最新の内容を確認してから送り直してください。");
      } else setError("送信結果を確認できません。同じ指示を再送してください（二重には反映されません）。");
      refresh();
    } finally { inFlight.current = false; setBusy(false); }
  };
  return <div className="space-y-2"><p>指示 revision: 第{revisionOf(job)}版{job.plan_generation ? ` · 計画 第${job.plan_generation + 1}世代` : ""}</p><textarea aria-label="修正指示" className={`${control} w-full`} value={instruction} disabled={!loaded || busy || !!pending} onChange={e => setInstruction(e.target.value)} /><Attachments files={files} setFiles={setFiles} disabled={!loaded || busy || !!pending} /><div className="flex gap-2"><button className={control} disabled={!loaded || busy || (!instruction.trim() && !files.length && !pending)} onClick={() => void send()}>{pending ? "同じ指示を再送" : "修正指示を送信"}</button>{pending && <button className={control} disabled={busy} onClick={() => { localStorage.removeItem(key); setPending(null); setError(""); }}>保留を破棄</button>}</div>{notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}</div>;
}
export function QuestionFollowup({ jobId, step }: { jobId?: string | null; step?: JobStep }) {
  const target = jobId ?? step?.human_input?.followup_job_id ?? step?.output?.followup_job_id;
  if (typeof target !== "string" || !target.trim()) return null;
  return <div className="space-y-1 rounded border border-primary/40 bg-primary/5 p-2">
    <p>回答を受け付け、追加の仕事を開始しました。</p>
    <Link className="text-primary underline" href={`/operations/jobs/${encodeURIComponent(target)}`}>回答を反映する仕事を見る</Link>
  </div>;
}
export function Question({ job, step, refresh, source, onNotice, compact = false }: { job: Job; step: JobStep; refresh: () => void; source?: InterventionSource; onNotice: (notice: string) => void; compact?: boolean }) {
  const key = `job-answer:${job.id}:${step.id}`;
  const [followupId, setFollowupId] = useState<string | null>(null);
  const [answer, setAnswer] = useState(""); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [pending, setPending] = useState<PendingAnswer | null>(null);
  const inFlight = useRef(false);
  useEffect(() => { let active = true; void Promise.resolve().then(() => { if (!active) return; try { const item = readPending<PendingAnswer>(key, value => typeof value.operation_id === "string" && typeof value.answer_text === "string"); if (item) { setPending(item); setAnswer(item.choice ? "" : item.answer_text); } } catch { localStorage.removeItem(key); } }); return () => { active = false; }; }, [key]);
  const submit = async (choice?: string) => {
    if (inFlight.current) return;
    const text = choice ?? answer;
    if (!text.trim() && !files.length && !pending) return;
    inFlight.current = true; setBusy(true); setError("");
    // A resend after a lost response reuses the stored id (once on the server).
    try {
      const item = pending && pending.answer_text === text && pending.choice === choice ? pending : { operation_id: crypto.randomUUID(), answer_text: text, ...(choice ? { choice } : {}), ...(files.length ? { attachments: await uploadFiles(files, job.project_id) } : {}) };
      localStorage.setItem(key, JSON.stringify(item)); setPending(item);
      const result = await jobsApi.answer(job.id, step.id, item.answer_text, item.choice, { operation_id: item.operation_id, ...(item.attachments?.length ? { attachments: item.attachments } : {}), ...(source ? { source } : {}) });
      const rejected = result.rejected_files_current;
      const notice = rejected ? (rejected.length ? `次の添付は受け取れませんでした: ${rejected.map(file => `${file.name}（${file.reason}）`).join("、")}` : "") : failedAttachmentNotice(item.attachments);
      setFollowupId(result.followup_job_id ?? null);
      const accepted = result.nonblocking && !result.followup_job_id ? "回答を受け付けました。進行中の作業と成果に反映します。" : "";
      localStorage.removeItem(key); setPending(null); setAnswer(""); setFiles([]); onNotice([accepted, notice].filter(Boolean).join("\n")); refresh();
    } catch (e) {
      if (e instanceof JobAnswerError && e.reason === "closed") { localStorage.removeItem(key); setPending(null); setError(e.notice); refresh(); }
      else if (e instanceof JobAnswerError) { localStorage.removeItem(key); setPending(null); setError(e.notice); }
      else if (e instanceof AgentApiError && e.status === 409) { localStorage.removeItem(key); setPending(null); setError("回答を受け付けられませんでした。内容を確認してください。"); }
      else setError("回答を送信できませんでした。同じ回答を再送してください（二重には反映されません）。");
    } finally { inFlight.current = false; setBusy(false); }
  };
  const options = Array.isArray(step.input?.options) ? step.input.options.filter((x): x is string => typeof x === "string") : [];
  if (followupId) return <QuestionFollowup jobId={followupId} />;
  return <div className="space-y-2 rounded border p-2"><p className="whitespace-pre-wrap break-words">{ownerJobText(step.instruction || "回答してください")}</p>{step.input?.nonblocking === true && <p className="text-muted-foreground">{job.status === "succeeded" ? "作業は完了しています。回答に応じて追加対応します。" : "回答を待たずに作業を進めています。"}</p>}{step.input?.nonblocking === true && typeof step.input.assumption === "string" && step.input.assumption && <p className="whitespace-pre-wrap">暫定判断: {ownerJobText(step.input.assumption)}</p>}{typeof step.input?.context === "string" && step.input.context && <p className="whitespace-pre-wrap text-muted-foreground">{ownerJobText(step.input.context)}</p>}{options.map(option => <button key={option} className={`${control} mr-2`} disabled={busy} onClick={() => void submit(option)}>{option}</button>)}<Attachments files={files} setFiles={setFiles} disabled={busy || !!pending} emphasized={step.input?.expects_files === true} /><form className="flex gap-2" onSubmit={e => { e.preventDefault(); void submit(); }}><input aria-label={compact ? "自由入力" : "回答"} placeholder={compact ? "その他の回答を入力" : undefined} className={`${control} min-w-0 flex-1`} value={answer} onChange={e => setAnswer(e.target.value)} /><button className={control} disabled={busy}>{pending && !pending.choice ? "同じ回答を再送" : "回答"}</button></form>{error && <p role="alert">{error}</p>}</div>;
}
function AttemptElapsed({ started, ended }: { started: string; ended?: string | null }) {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer); }, []);
  const end = ended ? Date.parse(ended) : now;
  const seconds = end === null ? null : Math.max(0, Math.floor((end - Date.parse(started)) / 1000));
  return seconds !== null && Number.isFinite(seconds) ? <span> · 経過 {Math.floor(seconds / 60)}分{seconds % 60}秒</span> : null;
}
/** 構造化出力は要約文だけを見せ、残りの JSON は「詳細」で開く（内部 ID は出さない）。 */
function StructuredOutput({ value, label = "詳細", headlineFromValue = true, openWithoutHeadline = false, ariaLabel }: { value: Record<string, unknown> | null | undefined; label?: string; headlineFromValue?: boolean; /** 要約文が無いとき（これが唯一の結果のとき）は詳細を開いた状態で出す。 */ openWithoutHeadline?: boolean; ariaLabel?: string }) {
  const { headline, detail } = structuredDisplay(value, { headlineFromValue });
  if (!headline && !detail) return null;
  return <div className="space-y-1" aria-label={ariaLabel}>
    {headline && <p className="whitespace-pre-wrap break-words">{ownerJobText(headline)}</p>}
    {detail && <details className="text-xs" open={openWithoutHeadline && !headline}><summary className="cursor-pointer text-muted-foreground">{label}</summary><StepReport data={JSON.parse(detail) as Record<string, unknown>} raw="" /></details>}
  </div>;
}
type DeletionCandidate = { path?: unknown; size?: unknown; reason?: unknown; decision?: unknown; verification?: unknown; issues?: unknown };

/** Older Jobs can contain the JSON report in the saved instruction itself. */
function approvalContent(step: JobStep): { instruction: string; candidates: DeletionCandidate[] } {
  let instruction = step.instruction || "";
  const candidates: DeletionCandidate[] = Array.isArray(step.input?.deletion_candidates)
    ? step.input.deletion_candidates.filter((item): item is DeletionCandidate => !!item && typeof item === "object" && !Array.isArray(item)) : [];
  const report = instruction.indexOf("調査結果:");
  if (report >= 0) {
    const start = instruction.indexOf("{", report);
    if (start >= 0) {
      let depth = 0, quoted = false, escaped = false;
      for (let i = start; i < instruction.length; i++) {
        const ch = instruction[i];
        if (quoted) {
          if (escaped) escaped = false;
          else if (ch === "\\") escaped = true;
          else if (ch === '"') quoted = false;
        } else if (ch === '"') quoted = true;
        else if (ch === "{") depth++;
        else if (ch === "}" && --depth === 0) {
          try {
            const data: unknown = JSON.parse(instruction.slice(start, i + 1));
            if (data && typeof data === "object" && !Array.isArray(data) && "deletion_candidates" in data && Array.isArray(data.deletion_candidates)) {
              if (!candidates.length) candidates.push(...data.deletion_candidates.filter((item: unknown): item is DeletionCandidate => !!item && typeof item === "object" && !Array.isArray(item)));
              instruction = instruction.slice(0, report) + instruction.slice(i + 1);
            }
          } catch {
            // The previous projection unescaped Windows paths in JSON. If the
            // API supplied the parsed candidates, hide only that broken JSON.
            if (candidates.length && /"deletion_candidates"\s*:/.test(instruction.slice(start, i + 1))) {
              instruction = instruction.slice(0, report) + instruction.slice(i + 1);
            }
          }
          break;
        }
      }
    }
  }
  instruction = instruction.replace(/((?:合計|確認済み)\s+)(\d+) B/g, (_, prefix: string, bytes: string) => `${prefix}${sizeText(Number(bytes))}`)
    .replace(/(?:成果物:\s*)?\/api\/jobs\/[^\s]+/g, "").replace(/\n[ \t]*\n[ \t]*\n/g, "\n\n").trim();
  return { instruction, candidates };
}
const sizeText = (value: unknown) => typeof value === "number" && value === 0 ? "0 B" : typeof value === "number" ? formatBytes(value) : "不明";
const candidateText = (value: unknown) => typeof value === "string" && value.trim() ? value : "不明";
const candidateDecision = (value: unknown) => {
  const text = candidateText(value);
  // An entry without a decision is a deletion candidate (the list is of deletion candidates).
  if (value === undefined || value === null || value === "") return "削除";
  return ({ delete: "削除", remove: "削除", keep: "保持", retain: "保持", hold: "保留", defer: "保留" } as Record<string, string>)[text.toLowerCase()] ?? text;
};
export function Approval({ job, step, busy, action }: { job: Job; step: JobStep; busy: boolean; action: (fn: () => Promise<unknown>) => Promise<void> }) {
  const refs = Array.isArray(step.input?.artifacts) ? step.input.artifacts : [];
  const { instruction, candidates } = approvalContent(step);
  return <div className="space-y-2">
    {instruction && <p className="whitespace-pre-wrap break-words">{ownerJobText(instruction)}</p>}
    {candidates.length > 0 && <ul className="space-y-2" aria-label="削除候補">{candidates.map((candidate, index) => <li key={index} className="min-w-0 rounded border p-2">
      <p className="break-all font-medium">{candidateText(candidate.path)}</p>
      <dl className="mt-1 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs"><dt>サイズ</dt><dd>{sizeText(candidate.size)}</dd><dt>根拠</dt><dd className="break-words">{candidateText(candidate.reason)}</dd><dt>判定</dt><dd className="break-words">{candidateDecision(candidate.decision)}</dd>{typeof candidate.verification === "string" && <><dt>システムの確認</dt><dd className="break-words">{candidate.verification}{Array.isArray(candidate.issues) && candidate.issues.filter((issue): issue is string => typeof issue === "string").map((issue, i) => <span className="block" key={i}>{issue}</span>)}</dd></>}</dl>
    </li>)}</ul>}
    {refs.map((ref, index) => {
      if (!ref || typeof ref !== "object" || !("artifact_id" in ref) || typeof ref.artifact_id !== "string") return null;
      return <a key={ref.artifact_id || index} className="block text-primary underline" href={jobsApi.artifactUrl(job.id, ref.artifact_id)}>{refs.length > 1 ? `一覧の全文を開く（${index + 1}）` : "一覧の全文を開く"}</a>;
    })}
    <div className="flex flex-wrap gap-2"><button className={control} disabled={busy} onClick={() => void action(() => jobsApi.approve(job.id, step.id, true))}>承認</button><button className={control} disabled={busy} onClick={() => void action(() => jobsApi.approve(job.id, step.id, false))}>却下</button></div>
  </div>;
}
const AutonomyBadge = ({ job }: { job: Job }) => job.autonomy === "autonomous" ? <span className="ml-2 rounded border px-1.5 py-0.5 text-xs font-normal text-muted-foreground">確認なし</span> : null;
const jobHeaderStatus = (job: Job) => {
  if (job.outcome === "deletion_not_approved") return "承認されなかったため未実行";
  const waiting = (job.steps ?? []).filter(step => step?.status === "waiting" && step.waiting_reason === "resource").length;
  return `${jobStatusLabel(job.status)}${waiting ? `（${waiting} 工程が資源待ち）` : ""}`;
};
const noChangeText = (text: string) => text.replace(/\{\s*"deletion_candidates"\s*:\s*\[\s*\]\s*\}/g, "").trim();
const difficultyLabel: Record<Difficulty, string> = { light: "軽い", standard: "標準", hard: "難しい" };
const FINISHED = ["succeeded", "failed", "cancelled"];
function ChildJobStatuses({ root }: { root: Job }) {
  const scope = root.origin_kind === "chat_session" && root.origin_ref ? root.origin_ref : root.id;
  const { data } = useSWR(["job-descendants", root.id, scope], () => jobsApi.list({ origin_ref: scope, limit: "200" }), { refreshInterval: 15000 });
  const children = descendantJobs(root.id, data || []);
  if (!children.length) return null;
  return <section aria-label="子の仕事" className="space-y-1"><p className="font-medium">担当ごとの仕事</p><ul className="space-y-1">{children.map(child => <li key={child.id} className="flex flex-wrap items-center gap-2"><span>{child.title || "題名なしの仕事"} · {jobStatusLabel(child.status)}</span><Link className="text-xs text-primary underline" href={`/operations/jobs/${encodeURIComponent(root.id)}?focus=${encodeURIComponent(child.id)}`}>やり取り</Link></li>)}</ul></section>;
}

export function JobCard({ job, refresh, source, compact = false }: { job: Job; refresh: () => void; source?: InterventionSource; /** 回答待ちの質問だけを見せる（作業セッションの子孫 Job 用）。 */ compact?: boolean }) {
  const [error, setError] = useState(""); const [busy, setBusy] = useState(false); const [notice, setNotice] = useState("");
  const inFlight = useRef(false);
  const action = async (fn: () => Promise<unknown>) => { if (inFlight.current) return; inFlight.current = true; setBusy(true); setError(""); try { await fn(); refresh(); } catch { setError("操作できませんでした。状態を更新して再試行してください。"); } finally { inFlight.current = false; setBusy(false); } };
  const steps = Array.isArray(job.steps) ? job.steps.filter((step): step is JobStep => !!step && typeof step === "object") : [];
  const title = typeof job.title === "string" && job.title.trim() ? job.title : "題名なしの仕事";
  const difficulty = job.difficulty ?? job.dossier?.difficulty;
  const conversationHref = `/operations/jobs/${encodeURIComponent(job.id)}`;
  // 回答待ちの質問・承認は、他の内容より先（カードの先頭）に出す。
  const followups = steps.filter(step => step.kind === "ask_human").map(step => <QuestionFollowup key={step.id} step={step} />);
  const current = job.dossier?.engine === "aoidots_assignments";
  const canControl = current && job.origin_kind !== "parent_job";
  const openSteps = steps.filter(step => current && step.human_input?.automatic !== true && isOpenHumanStep(job, step));
  const open = openSteps.length > 0 && <section className="space-y-2 rounded border border-primary/40 bg-primary/5 p-2" aria-label={openSteps.every(step => step.input?.nonblocking === true) ? "未回答の確認事項" : "回答待ち"} data-testid="job-open-questions">
    {openSteps.map(step => step.kind === "ask_human" ? <Question key={step.id} job={job} step={step} refresh={refresh} source={source} onNotice={setNotice} /> : <Approval key={step.id} job={job} step={step} busy={busy} action={action} />)}
  </section>;
  if (compact) return <article className="space-y-2 rounded-xl border bg-card p-3 text-sm" data-testid="job-card"><header className="flex flex-wrap justify-between gap-2"><strong className="flex flex-wrap items-center gap-2"><span>{title}<AutonomyBadge job={job} />{difficulty && <small className="ml-2 font-normal text-muted-foreground">難易度: {difficultyLabel[difficulty]}</small>}</span><Link className="text-xs font-normal text-primary underline" href={conversationHref}>やり取り</Link></strong><span>{jobHeaderStatus(job)}</span></header>{notice && <p role="status">{notice}</p>}{followups}{open}</article>;
  return <article className="space-y-2 rounded-xl border bg-card p-3 text-sm" data-testid="job-card"><header className="flex flex-wrap justify-between gap-2"><strong className="flex flex-wrap items-center gap-2"><span>{title}<AutonomyBadge job={job} />{difficulty && <small className="ml-2 font-normal text-muted-foreground">難易度: {difficultyLabel[difficulty]}</small>}</span><Link className="text-xs font-normal text-primary underline" href={conversationHref}>やり取り</Link></strong><span>{jobHeaderStatus(job)}</span></header>
    {notice && <p role="status">{notice}</p>}
    {followups}
    {open}
    {job.work_session_id && source !== "work_session" && <a className="text-primary underline" href={chatSessionHref(job.work_session_id)}>作業セッションを開く</a>}{source === "work_session" && job.origin_kind === "chat_session" && job.origin_ref && <a className="text-primary underline" href={chatSessionHref(job.origin_ref)}>相談元のチャットへ戻る</a>}<p className="whitespace-pre-wrap text-muted-foreground">{ownerJobText(job.goal)}</p>
    {steps.some(step => step.kind === "child_job") && <ChildJobStatuses root={job} />}
    {job.workspace?.repo_path && <p>リポジトリ: {job.workspace.repo_path} / ブランチ: {job.workspace.branch || job.workspace.base_ref || "現在のブランチ"}</p>}
    <ol className="space-y-1">{steps.map(step => {
      const answer = step.kind === "ask_human" ? answeredText(step.human_input) : null;
      const attempt = step.current_attempt;
      const stepDifficulty = step.difficulty ?? step.input?.difficulty;
      // 計画・レビューの要約は JSON 文字列で保存されている。文だけを要約に出し、残りは「詳細」へ。
      const summary = stepSummaryDisplay(step.summary);
      const reportText = typeof step.output?.text === "string" && parseOutput(step.output.text) ? step.output.text : step.summary;
      const parsedReport = parseOutput(reportText);
      const directReport = step.output && !answer && !step.output.text && Object.keys(step.output).some(key => !["in_place_facts", "tool_calls", "measurements"].includes(key))
        ? Object.fromEntries(Object.entries(step.output).filter(([key]) => !["in_place_facts", "tool_calls", "measurements"].includes(key))) : null;
      const report = parsedReport ?? directReport;
      const planNames = step.kind === "plan" ? plannedStepNames(step.summary, step.output) : [];
      return <li key={step.id} className="min-w-0 rounded border p-2" data-testid="job-step">
        <div>{jobStepKindLabel(step)}{step.title ? ` · ${step.title}` : ""} · {jobStepStatusLabel(step)}{typeof stepDifficulty === "string" && stepDifficulty in difficultyLabel && stepDifficulty !== difficulty && <small className="ml-2 text-muted-foreground">難易度: {difficultyLabel[stepDifficulty as Difficulty]}</small>}</div>
        {step.status === "waiting" && step.waiting_reason === "resource" && (step.resource_waits?.length ? step.resource_waits : step.resource_wait ? [step.resource_wait] : []).map(wait => <div key={wait.resource_id} className="mt-1 space-y-1 rounded border border-amber-500/50 bg-amber-500/10 p-2 text-xs">
          <p>{wait.resource_name} を待っています · {wait.position} 番目（前に {Math.max(0, wait.position - 1)} 人）<AttemptElapsed started={wait.requested_at} /></p>
          <p>理由: {wait.reason_text}{wait.holder_step_title ? `（${wait.holder_name || "利用者"} · ${wait.holder_step_title}）` : ""}</p>
          <Link className="text-primary underline" href={`/operations?tab=resources&resource=${encodeURIComponent(wait.resource_id)}`}>→ 共有リソースで見る</Link>
        </div>)}
        {(step.resource_holds ?? []).map(hold => <p key={hold.resource_id} className="mt-1 text-xs text-muted-foreground">{hold.resource_name} を使用中{hold.acquired_at && <AttemptElapsed started={hold.acquired_at} />}</p>)}
        {(!parsedReport || planNames.length > 0) && summary.headline && <p className="whitespace-pre-wrap break-words">{ownerJobText(summary.headline)}</p>}
        {planNames.length > 0 && <p className="whitespace-pre-wrap break-words">計画: {planNames.map((name, index) => `${index + 1}. ${name}`).join(" → ")}</p>}
        {!parsedReport && !planNames.length && summary.detail && <details className="text-xs" data-testid="job-step-summary-detail"><summary className="cursor-pointer text-muted-foreground">詳細</summary><p className="whitespace-pre-wrap break-words">{ownerJobText(summary.detail)}</p></details>}
        {answer && <p>回答: {answer}</p>}
        {!planNames.length && (report ? <StepReport data={report} raw="" /> : <StructuredOutput value={answer ? withoutAnswer(step.output) : step.output} label="出力の詳細" headlineFromValue={!step.summary && !answer} />)}
        <MeasuredFacts value={step.output?.in_place_facts} />
        {attempt && <div className="text-xs text-muted-foreground">{attempt.status && attemptStatusLabel(attempt.status)} {attempt.started_at && <AttemptElapsed started={attempt.started_at} ended={attempt.ended_at} />}</div>}
      </li>;
    })}</ol>
    {job.outcome === "nothing_to_change" && !job.result_summary?.includes("変更不要（確認済み）") && <p>変更不要（確認済み）</p>}
    {job.outcome === "deletion_not_approved" && <p>承認されなかったため未実行</p>}
    {job.result_summary && <p className="whitespace-pre-wrap break-words" data-testid="job-result">{ownerJobText(job.outcome === "nothing_to_change" ? noChangeText(job.result_summary) : job.result_summary)}</p>}
    <StructuredOutput value={job.outcome === "nothing_to_change" && job.result ? Object.fromEntries(Object.entries(job.result).filter(([key]) => key !== "investigation_report").map(([key, value]) => [key, typeof value === "string" ? noChangeText(value) : value])) : job.result} label="結果の詳細" headlineFromValue={!job.result_summary} openWithoutHeadline={!job.result_summary} ariaLabel="Jobの構造化結果" />
    {!!job.artifacts?.length && <ul>{job.artifacts.map(item => <li key={item.id}><a className="text-primary underline" href={jobsApi.artifactUrl(job.id, item.id)}>{item.title || item.kind}</a></li>)}</ul>}
    {!!(job.received_files?.length || job.rejected_files?.length) && <section><h3 className="font-medium">受け取ったファイル</h3><ul>{job.received_files?.map(item => <li className="break-words" key={item.id}>{item.name} · {sizeText(item.size)} · {{ answer: "回答", amendment: "修正", request: "依頼" }[item.source] || item.source}</li>)}</ul>{!!job.rejected_files?.length && <><h4 className="font-medium">受け取れなかった添付</h4><ul>{job.rejected_files.map((item, index) => <li className="break-words" key={`${item.name}-${index}`}>{item.name} · {item.reason}</li>)}</ul></>}</section>}
    {!!job.dossier?.superseded_side_effects?.length && <div className="rounded border border-dashed p-2"><p>前の指示で既に実行された操作（取り消していません。新しい計画でも繰り返しません）</p><ul>{job.dossier.superseded_side_effects.map(item => <li key={item.attempt_id}>{item.title || item.step_key || "作業"}: {item.side_effects}{item.summary ? ` — ${item.summary}` : ""}</li>)}</ul></div>}
    {current && !FINISHED.includes(job.status) && (job.amendable === false ? <p className="text-muted-foreground" data-testid="amend-unavailable">修正指示は受け付けません: {job.amend_unavailable_reason}</p> : <Amendment job={job} refresh={refresh} source={source} />)}<div className="flex gap-2">{canControl && !FINISHED.includes(job.status) && <button className={control} disabled={busy} onClick={() => void action(() => jobsApi.cancel(job.id))}>Jobを中止</button>}{canControl && ["failed", "cancelled"].includes(job.status) && <button className={control} disabled={busy} onClick={() => void action(() => jobsApi.retry(job.id))}>再試行</button>}</div>{error && <p role="alert">{error}</p>}</article>;
}
type JobEvent = { type: string; job_id?: string } | null;

/**
 * Revalidate on Job events without overlapping requests.  Events that arrive while a request is in flight are folded
 * into one follow-up request: a slow list would otherwise never finish loading while Jobs keep emitting events
 * (each new revalidation discards the response of the one before it).
 */
export function useJobEventRevalidate(event: JobEvent | undefined, jobId: string | null, revalidate: () => Promise<unknown>) {
  const state = useRef({ running: false, queued: false });
  useEffect(() => {
    if (event?.type !== "job.updated" || (jobId && event.job_id && event.job_id !== jobId)) return;
    const current = state.current;
    if (current.running) { current.queued = true; return; }
    current.running = true;
    void (async () => {
      try { do { current.queued = false; await revalidate(); } while (current.queued); }
      catch { /* the next event or the refresh interval retries */ }
      finally { current.running = false; }
    })();
  }, [event, jobId, revalidate]);
}
type JobListProps = { originRef?: string; agentId?: string; event?: JobEvent; controls?: boolean; defaultProjectId?: string | null; projectId?: string | null; source?: InterventionSource };
export function JobList(props: JobListProps) {
  return <JobListContent key={`${props.originRef || ""}:${props.agentId || ""}:${props.projectId || ""}`} {...props} />;
}
function JobListContent({ originRef, agentId, event, controls = false, defaultProjectId, projectId, source }: JobListProps) {
  const sessions = useChatSessionsOptional();
  const [selectedJobId] = useState(() => controls && typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("job_id") || "" : "");
  const selectedJob = useSWR(selectedJobId ? ["job", selectedJobId] : null, () => jobsApi.get(selectedJobId), { refreshInterval: 15000 });
  // Chat supplies its existing socket event. Operations uses one readable chat
  // session to receive user-scoped notifications; polling covers empty histories.
  const { lastMessage } = useWebSocket(event === undefined ? sessions?.sessions[0]?.id ?? null : null);
  const jobEvent = event === undefined ? lastMessage : event;
  useJobEventRevalidate(jobEvent, selectedJobId || null, selectedJob.mutate);
  const [status, setStatus] = useState(""); const [filterAgent, setFilterAgent] = useState(""); const [since, setSince] = useState(""); const [page, setPage] = useState(0);
  // With controls, projectId is only a filter candidate: the default lists every
  // Job, including Chat / CLI Jobs that have no Project.
  const [filterProject, setFilterProject] = useState("");
  const listProjectId = (controls ? filterProject : projectId) || undefined;
  const jobs = useSWR(jobsListKey({ originRef, projectId: listProjectId, agentId: agentId || filterAgent, status, since, page }), () => jobsApi.list({ project_id: listProjectId, origin_ref: originRef, agent_id: agentId || filterAgent, status, since, limit: "50", offset: String(page * 50) }), { refreshInterval: 15000 });
  const mutateJobs = jobs.mutate;
  useJobEventRevalidate(jobEvent, null, mutateJobs);
  const agents = useSWR(controls ? "jobs-agents" : null, agentApi.list); const agentNames = agentDisambiguation(agents.data?.agents ?? []);
  const filtered = (jobs.data || []).filter(item => item.id !== selectedJobId);
  return <section className="space-y-3" aria-label="Job一覧">{controls && <><JobCreateForm defaultProjectId={defaultProjectId} onCreated={() => void jobs.mutate()} /><div className="flex flex-wrap gap-2"><AppSelect aria-label="Projectで絞り込み" className={control} value={filterProject} onChange={e => { setFilterProject(e.target.value); setPage(0); }}><option value="">すべてのProject</option>{projectId && <option value={projectId}>選択中のProject</option>}</AppSelect><AppSelect aria-label="Agentで絞り込み" className={agentTriggerClass} title={filterAgent ? agentNames.get(filterAgent) ?? agents.data?.agents.find(item => item.id === filterAgent)?.display_name : undefined} contentClassName={agentListClass} value={filterAgent} onChange={e => { setFilterAgent(e.target.value); setPage(0); }}><option value="">全Agent</option>{agents.data?.agents.map(agent => <option key={agent.id} value={agent.id}>{agentNames.get(agent.id) ?? agent.display_name}</option>)}</AppSelect><AppSelect aria-label="状態で絞り込み" className={control} value={status} onChange={e => { setStatus(e.target.value); setPage(0); }}><option value="">全状態</option>{["queued", "running", "waiting_human", "waiting_child", "succeeded", "failed", "cancelled"].map(s => <option key={s} value={s}>{jobStatusLabel(s)}</option>)}</AppSelect><label>開始日 <input className={control} type="date" value={since} onChange={e => { setSince(e.target.value); setPage(0); }} /></label></div></>}{selectedJob.error && <p role="alert">指定された仕事を取得できませんでした。</p>}{selectedJob.data && <section aria-label="指定された仕事"><JobCard job={selectedJob.data} refresh={() => void selectedJob.mutate()} /></section>}{jobs.error && <p role="alert">Jobを取得できませんでした。</p>}{jobs.isLoading && !jobs.error && <p>読み込み中…</p>}{!jobs.isLoading && !jobs.error && filtered.length === 0 && controls && !selectedJobId && <p>Jobはありません。</p>}{filtered.map(job => <JobDetail key={job.id} job={job} event={jobEvent} source={source} refresh={() => void jobs.mutate()} />)}{(page > 0 || filtered.length === 50) && <div className="flex gap-2"><button className={control} disabled={page === 0} onClick={() => setPage(page - 1)}>前へ</button><span>{page + 1}ページ</span><button className={control} disabled={filtered.length < 50} onClick={() => setPage(page + 1)}>次へ</button></div>}</section>;
}
function JobDetail({ job, event, refresh, source, compact }: { job: Job; event?: JobEvent; refresh: () => void; source?: InterventionSource; compact?: boolean }) {
  const detail = useSWR(["job", job.id], () => jobsApi.get(job.id), { refreshInterval: 15000 });
  const mutateDetail = detail.mutate;
  useJobEventRevalidate(event, job.id, mutateDetail);
  return <>{detail.error && <p role="alert">Job詳細を取得できませんでした。</p>}{detail.data ? <JobCard job={detail.data} source={source} compact={compact} refresh={() => { void detail.mutate(); refresh(); }} /> : <article className="space-y-2 rounded-xl border bg-card p-3 text-sm" data-testid="job-card"><header className="flex flex-wrap justify-between gap-2"><strong>{job.title}<AutonomyBadge job={job} />{job.difficulty && <small className="ml-2 font-normal text-muted-foreground">難易度: {difficultyLabel[job.difficulty]}</small>}</strong><span>{jobHeaderStatus(job)}</span></header>{(job.steps || []).map(step => <div key={step.id}><p>{jobStepKindLabel(step)}{step.title ? ` · ${step.title}` : ""} · {jobStepStatusLabel(step)}{step.difficulty && step.difficulty !== job.difficulty && <small className="ml-2 text-muted-foreground">難易度: {difficultyLabel[step.difficulty as Difficulty]}</small>}</p>{step.human_input?.automatic !== true && isOpenHumanStep(job, step) && step.instruction && <p>{step.instruction}</p>}{step.current_attempt && <p className="text-xs text-muted-foreground">{attemptStatusLabel(step.current_attempt.status || "running")}</p>}</div>)}{job.result_summary && <p className="whitespace-pre-wrap break-words">{ownerJobText(job.result_summary)}</p>}</article>}</>;
}
export function JobCreateForm({ onCreated, defaultProjectId }: { onCreated: () => void; defaultProjectId?: string | null }) {
  const agents = useSWR("jobs-agents", agentApi.list); const agentNames = agentDisambiguation(agents.data?.agents ?? []); const [agent, setAgent] = useState(""); const [title, setTitle] = useState(""); const [goal, setGoal] = useState(""); const [project, setProject] = useState(defaultProjectId ?? ""); const [repo, setRepo] = useState(""); const [branch, setBranch] = useState(""); const [keep, setKeep] = useState(false); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  const [difficulty, setDifficulty] = useState<"" | Difficulty>("");
  const repositories = useSWR(REPOSITORIES_KEY, repositoriesApi.list);
  const previousDefaultProject = useRef(defaultProjectId ?? "");
  useEffect(() => {
    const next = defaultProjectId ?? "";
    const previous = previousDefaultProject.current;
    setProject(current => current === previous ? next : current);
    previousDefaultProject.current = next;
  }, [defaultProjectId]);
  const createInFlight = useRef(false);
  return <form className="space-y-2 rounded-xl border p-3" onSubmit={async e => { e.preventDefault(); if (createInFlight.current) return; createInFlight.current = true; setBusy(true); setError(""); try { await jobsApi.create({ owner_agent_id: agent, title, goal, ...(difficulty && { difficulty }), ...(project && { project_id: project }), workspace: { ...(repo && { repository_id: repo }), ...(branch.trim() && { base_ref: branch.trim() }), write: true, keep } }); setTitle(""); setGoal(""); onCreated(); } catch { setError("Jobを作成できませんでした。"); } finally { createInFlight.current = false; setBusy(false); } }}><h2 className="font-semibold">Jobを起票</h2><div className="flex flex-wrap gap-2"><AppSelect className={agentTriggerClass} aria-label="担当Agent" title={agent ? agentNames.get(agent) ?? agents.data?.agents.find(item => item.id === agent)?.display_name : undefined} contentClassName={agentListClass} value={agent} onChange={e => setAgent(e.target.value)} required><option value="">担当Agent</option>{agents.data?.agents.map(a => <option key={a.id} value={a.id}>{agentNames.get(a.id) ?? a.display_name}</option>)}</AppSelect><AppSelect className={control} aria-label="難易度" value={difficulty} onValueChange={value => setDifficulty(value as "" | Difficulty)}><option value="">難易度を指定しない</option><option value="light">軽い</option><option value="standard">標準</option><option value="hard">難しい</option></AppSelect><input className={control} aria-label="タイトル" placeholder="タイトル" value={title} onChange={e => setTitle(e.target.value)} required /><input className={control} aria-label="Project ID" placeholder="Project ID（任意）" value={project} onChange={e => setProject(e.target.value)} /><AppSelect className={control} aria-label="リポジトリ" value={repo} onChange={e => setRepo(e.target.value)}><option value="">Projectの設定を使う / 指定しない</option>{repositories.data?.filter(r => r.kind !== "parent" && !r.archived).map(r => <option key={r.id} value={r.id}>{r.name} · {r.path}</option>)}</AppSelect><input className={control} aria-label="基準ブランチ" placeholder="基準ブランチ（任意）" value={branch} onChange={e => setBranch(e.target.value)} /><label><Checkbox checked={keep} onCheckedChange={setKeep} /> worktreeを保持</label></div><textarea className={`${control} w-full`} aria-label="目標" placeholder="目標" value={goal} onChange={e => setGoal(e.target.value)} required /><button className={control} disabled={busy}>起票</button>{repositories.error && <p role="alert">登録リポジトリを取得できませんでした。</p>}{error && <p role="alert">{error}</p>}</form>;
}
export function AgentJobs({ agentId }: { agentId: string }) {
  const memories = useSWR(["job-memories", agentId], () => jobsApi.memories(agentId));
  return <div className="space-y-3"><h3 className="font-semibold">Job</h3><JobList agentId={agentId} /><h3 className="font-semibold">Agentの記憶</h3>{memories.error && <p role="alert">記憶を取得できませんでした。</p>}<ul>{memories.data?.map(memory => <li key={memory.id} className="rounded border p-2"><strong>{memory.kind}</strong> {memory.content}</li>)}</ul></div>;
}
/** Descendant Jobs (child, grandchild, …) of ``rootId`` in a Job list, nearest first. */
export function descendantJobs(rootId: string, jobs: Job[]): Job[] {
  const children = new Map<string, Job[]>();
  for (const job of jobs) {
    if (job.origin_kind !== "parent_job" || !job.origin_ref) continue;
    children.set(job.origin_ref, [...(children.get(job.origin_ref) || []), job]);
  }
  const result: Job[] = []; const seen = new Set([rootId]); const queue = [rootId];
  while (queue.length) {
    for (const child of children.get(queue.shift()!) || []) {
      if (seen.has(child.id)) continue;
      seen.add(child.id); result.push(child); queue.push(child.id);
    }
  }
  return result;
}
/** Questions of the delegated Job's descendants that wait for the user. */
function DescendantQuestions({ root, event }: { root: Job; event?: JobEvent }) {
  // The origin chat lists every Job whose parent chain reaches it (root and
  // all descendants); a root without a chat origin lists its direct children.
  const scope = root.origin_kind === "chat_session" && root.origin_ref ? root.origin_ref : root.id;
  const list = useSWR(["job-descendants", root.id, scope], () => jobsApi.list({ origin_ref: scope, limit: "200" }), { refreshInterval: 15000 });
  const mutateList = list.mutate;
  useJobEventRevalidate(event, null, mutateList);
  const waiting = descendantJobs(root.id, list.data || []).filter(job => job.dossier?.engine === "aoidots_assignments" && (job.steps ?? []).some(step => isOpenHumanStep(job, step)));
  if (list.error) return <p role="alert">子 Job の質問を取得できませんでした。</p>;
  if (!waiting.length) return null;
  return <section className="space-y-2" aria-label="子Jobの質問" data-testid="work-session-descendant-questions"><p className="text-xs font-medium">子 Job からの質問があります（{waiting.length}件）。ここから回答できます。</p>{waiting.map(job => <JobDetail key={job.id} job={job} event={event} source="work_session" compact refresh={() => void list.mutate()} />)}</section>;
}
/** The work session conversation of a delegated Job: state, questions, result and interventions. */
export function WorkSessionPanel({ jobId, event }: { jobId: string; event?: JobEvent }) {
  const detail = useSWR(["job", jobId], () => jobsApi.get(jobId), { refreshInterval: 15000 });
  const mutateDetail = detail.mutate;
  useJobEventRevalidate(event, jobId, mutateDetail);
  return <section className="space-y-2" aria-label="作業セッション"><p className="text-xs text-muted-foreground">作業セッション: 委任した仕事の状態・質問・成果を確認し、回答・修正指示・停止・再開をここから行います。内容は相談元のチャットにも反映されます。</p>{detail.error && <p role="alert">作業の状態を取得できませんでした。</p>}{detail.isLoading && <p>読み込み中…</p>}{detail.data && <DescendantQuestions root={detail.data} event={event} />}{detail.data && <JobCard job={detail.data} source="work_session" refresh={() => void detail.mutate()} />}</section>;
}
