import { isOpenHumanStep } from "../jobs/job-display";
/**
 * 委任した Job の質問へ「この質問に回答」で返信するための参照。
 *
 * 相談元のチャットでは、質問の直後の発言でも返信指定がなければ通常の相談として
 * 扱われる。回答として Job に渡るのは、この参照（job_question_reply）を付けて
 * 送ったメッセージだけ。Web の frontend/src/lib/job-question-reply.ts と同じ契約。
 */
export type JobQuestionReply = { job_id: string; step_id?: string | null };

/** 返信モード中の composer に表示する、返信先の質問。 */
export type JobQuestionReplyTarget = JobQuestionReply & {
  /** 質問メッセージの ID（表示・解除の判定用。送信はしない）。 */
  message_id: string;
  /** 返信先として見せる質問文の抜粋。 */
  preview: string;
};

type MessageLike = {
  id: string;
  role: string;
  content?: string | null;
  metadata?: Record<string, unknown> | null;
};

const text = (value: unknown) =>
  typeof value === "string" && value.trim() ? value.trim() : null;

/** 保存済み・同期済みの metadata から参照を復元する（形式が不正なら null）。 */
export function sanitizeJobQuestionReply(value: unknown): JobQuestionReply | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  const jobId = text(record.job_id);
  if (!jobId) return null;
  const stepId = text(record.step_id);
  return { job_id: jobId, ...(stepId ? { step_id: stepId } : {}) };
}

/** Job が相談元へ配送した質問メッセージなら、その返信先を返す。 */
export function jobQuestionOf(message: MessageLike): JobQuestionReplyTarget | null {
  if (message.role !== "assistant") return null;
  const metadata = message.metadata ?? {};
  if (metadata.delivery_kind !== "question") return null;
  const reply = sanitizeJobQuestionReply(metadata);
  if (!reply) return null;
  const content = (message.content ?? "").replace(/\s+/g, " ").trim();
  return {
    ...reply,
    message_id: message.id,
    preview: content.length > 80 ? `${content.slice(0, 80)}…` : content,
  };
}

/** 送信 payload に載せる参照だけを取り出す。 */
export function jobQuestionReplyPayload(
  target: JobQuestionReply | null | undefined,
): JobQuestionReply | undefined {
  return sanitizeJobQuestionReply(target) ?? undefined;
}

/** 送信済み・送信待ちのユーザー発言が質問への返信だったか。 */
export function isJobQuestionReplyMessage(message: MessageLike): boolean {
  if (message.role !== "user") return false;
  return sanitizeJobQuestionReply(message.metadata?.job_question_reply) !== null;
}

const answerKey = (jobId: string, stepId: string | null | undefined) => `${jobId}:${stepId ?? ""}`;

/**
 * もう返信先にしない（回答済み・不要になった）質問の key を相談元の履歴から集める。
 *
 * - 相談元で回答すると `job_answer_step_id` つきの通知が残る。回答済み・不要と知らせる
 *   応答にも同じ印が付く。
 * - 作業セッションや Job API（パネル）で回答すると、本人の介入通知（delivery_kind:
 *   intervention）として届く。介入通知が質問の step_id を持つのは回答だけで、修正指示や
 *   再試行は step を持たない。
 * - `closedKeys` は Job の現在状態（closedJobQuestionKeys）から求めた key。
 */
export function answeredJobQuestionKeys(messages: MessageLike[], closedKeys: Iterable<string> = []): Set<string> {
  const keys = new Set<string>(closedKeys);
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    const jobId = text(message.metadata?.job_id);
    if (!jobId) continue;
    const stepId =
      text(message.metadata?.job_answer_step_id) ??
      (message.metadata?.delivery_kind === "intervention" ? text(message.metadata?.step_id) : null);
    if (stepId) keys.add(answerKey(jobId, stepId));
  }
  return keys;
}

type JobStateLike = { id: string; status: string; plan_generation?: number; steps?: ReadonlyArray<{
  id: string; kind: string; status: string; plan_generation?: number; waiting_reason?: string | null;
  input?: Record<string, unknown>; output?: Record<string, unknown> | null; human_input?: Record<string, unknown> | null;
}> | null };
const FINISHED = new Set(["succeeded", "failed", "cancelled"]);

/**
 * Job の現在状態から、もう回答できない質問の key を求める。質問の step が終わっている
 * （回答済み・修正指示で取り消された）か、Job 自体が終わっているもの。まだ待機前の
 * 古い一覧で誤って閉じないよう、終了状態だけを根拠にする。
 */
export function closedJobQuestionKeys(jobs: ReadonlyArray<JobStateLike> | null | undefined): Set<string> {
  const keys = new Set<string>();
  for (const job of jobs ?? []) {
    for (const step of job.steps ?? []) {
      if (step.kind !== "ask_human") continue;
      if (!isOpenHumanStep(job, step) && (FINISHED.has(job.status) || FINISHED.has(step.status))) keys.add(answerKey(job.id, step.id));
    }
  }
  return keys;
}

/** この質問には既に回答済み（もう「この質問に回答」の対象にしない）か。 */
export function isAnsweredJobQuestion(target: JobQuestionReply, answered: ReadonlySet<string>): boolean {
  return answered.has(answerKey(target.job_id, target.step_id));
}
