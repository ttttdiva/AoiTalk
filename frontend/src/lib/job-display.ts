/**
 * Job の画面表示用の整形。画面に出すのは人が読む内容だけで、内部 ID（user_id・
 * operation_id・担当 Agent の ID など）と生の JSON 本文は既定では見せない。
 * mobile/src/features/jobs/job-display.ts と同じ契約（Web と Mobile で同じ挙動にする）。
 */

const isInternalKey = (key: string) =>
  /^(id|ids|uuid|sha256)$|_(id|ids|uuid)$/i.test(key) || /[a-z](Id|Ids|Uuid)$/.test(key);

/** Owner-facing prose can contain legacy stored internal references. */
export function ownerJobText(value: unknown): string {
  return (typeof value === "string" ? value : "")
    .replace(/\[([^\]]+)\]\(([^)]*\/api\/jobs\/[^)]*)\)/gi, "$1")
    .replace(/(?:https?:\/\/[^\s]+)?\/api\/jobs\/[^\s\])）]+\/artifacts\/[^\s\])）]+/gi, "")
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "")
    .replace(/\b[0-9a-f]{64}\b/gi, "")
    .replace(/\b(?:job_id|artifact_id|取得URL)\s*[=:：]\s*/gi, "")
    .replace(/\[ローカルのパス\]/g, "")
    .replace(/(?:[A-Za-z]:[\\/]|\/)[^\r\n"'`<>|、。！？\u3040-\u30ff\u3400-\u9fff]*?(?:[\\/]workspaces[\\/]agent_(?:jobs|job_inputs|job_internal)|[\\/]data[\\/]agents[\\/](?:jobs|inputs|internal)|[\\/]artifacts[\\/]agent_jobs|[\\/]\.runtime[\\/]|[\\/]aoitalk-chat-)[^\r\n"'`<>|、。！？\u3040-\u30ff\u3400-\u9fff]*/gi, "")
    .replace(/\n{3,}/g, "\n\n").trim();
}

/** 構造化データから内部 ID のキー（`id` / `*_id` / `*_ids`）を再帰的に取り除く。 */
export function stripInternalIds(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stripInternalIds);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .filter(([key]) => !isInternalKey(key))
        .map(([key, item]) => [key, stripInternalIds(item)]),
    );
  }
  return value;
}

/** 出力の「要約」として先頭に見せる文字列のキー（先に見つかったものを使う）。 */
const HEADLINE_KEYS = ["summary", "text", "answer_text", "message", "note", "result", "error"] as const;

export type StructuredDisplay = {
  /** 要約として常に見せる文章（無ければ null）。 */
  headline: string | null;
  /** 「詳細」で開く JSON 本文（内部 ID は除去済み。無ければ null）。 */
  detail: string | null;
};

/**
 * 構造化出力を「要約＋折りたたみ詳細」に分ける。`headlineFromValue` が false のときは
 * 要約を取り出さず、全体を詳細に入れる（既に別の場所に要約を出している場合）。
 */
export function structuredDisplay(
  value: Record<string, unknown> | null | undefined,
  options: { headlineFromValue?: boolean } = {},
): StructuredDisplay {
  if (!value || typeof value !== "object" || !Object.keys(value).length) return { headline: null, detail: null };
  let headline: string | null = null;
  let rest: Record<string, unknown> = value;
  if (options.headlineFromValue !== false) {
    const key = HEADLINE_KEYS.find((candidate) => typeof value[candidate] === "string" && (value[candidate] as string).trim());
    if (key) {
      headline = (value[key] as string).trim();
      rest = Object.fromEntries(Object.entries(value).filter(([name]) => name !== key));
    }
  }
  const cleaned = stripInternalIds(rest) as Record<string, unknown>;
  const detail = Object.keys(cleaned).length ? JSON.stringify(cleaned, null, 2) : null;
  return { headline, detail };
}

const QUOTED_JSON_STRING = String.raw`"((?:[^"\\]|\\.)*)"`;

function decodeJsonString(raw: string): string | null {
  try {
    const value: unknown = JSON.parse(`"${raw}"`);
    return typeof value === "string" ? value.trim() : null;
  } catch {
    return null;
  }
}

/**
 * JSON オブジェクトの文字列を読む。工程の要約は 2048 文字で切られるため、長い計画は
 * 途中で切れた JSON になる。その場合は先頭の `summary` と各工程の `title` だけを拾う。
 */
function parseJsonObjectText(text: string): Record<string, unknown> | null {
  try {
    const value: unknown = JSON.parse(text);
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
  } catch {
    // 切れた JSON は下で拾う。
  }
  const summary = new RegExp(`"summary"\\s*:\\s*${QUOTED_JSON_STRING}`).exec(text);
  const titles = [...text.matchAll(new RegExp(`"title"\\s*:\\s*${QUOTED_JSON_STRING}`, "g"))]
    .map(match => decodeJsonString(match[1]))
    .filter((title): title is string => Boolean(title));
  const decodedSummary = summary ? decodeJsonString(summary[1]) : null;
  if (!decodedSummary && !titles.length) return null;
  return {
    ...(decodedSummary ? { summary: decodedSummary } : {}),
    ...(titles.length ? { steps: titles.map(title => ({ title })) } : {}),
  };
}

/** Read the planned step names without exposing the planner's internal fields. */
export function plannedStepNames(summary: string | null | undefined, output: Record<string, unknown> | null | undefined): string[] {
  const fromSummary = typeof summary === "string" && summary.trim().startsWith("{") ? parseJsonObjectText(summary.trim()) : null;
  const fromOutput = output && Array.isArray(output.steps) ? output : typeof output?.text === "string" ? parseJsonObjectText(output.text) : null;
  const steps = Array.isArray(fromSummary?.steps) ? fromSummary.steps : fromOutput?.steps;
  if (!Array.isArray(steps)) return [];
  return steps.map(step => step && typeof step === "object" && typeof step.title === "string" ? step.title.trim() : "").filter(Boolean);
}

/**
 * 工程の要約（`step.summary`）の表示。計画・レビューの工程は、結果の本文として JSON
 * 文字列（`{"summary":"…","steps":[…]}`）がそのまま保存されている（過去の Job も同じ）。
 * JSON と読める場合は `summary` の文だけを要約として出し、工程の一覧（title）などは
 * 「詳細」に回す。内部 ID は出さない。JSON でない通常の文はそのまま要約にする。
 */
export function stepSummaryDisplay(summary: string | null | undefined): StructuredDisplay {
  const text = typeof summary === "string" ? summary.trim() : "";
  if (!text) return { headline: null, detail: null };
  if (!text.startsWith("{")) return { headline: text, detail: null };
  const parsed = parseJsonObjectText(text);
  if (!parsed) return { headline: text, detail: null };
  const titles = Array.isArray(parsed.steps)
    ? parsed.steps
        .map(step => (step && typeof step === "object" && typeof (step as { title?: unknown }).title === "string" ? ((step as { title: string }).title).trim() : ""))
        .filter(Boolean)
    : [];
  // 工程の title を一覧にした場合は、同じ内容を JSON で重ねて出さない。
  const rest = titles.length ? Object.fromEntries(Object.entries(parsed).filter(([key]) => key !== "steps")) : parsed;
  const { headline, detail } = structuredDisplay(rest);
  const parts = [titles.length ? titles.map((title, index) => `${index + 1}. ${title}`).join("\n") : null, detail].filter((part): part is string => Boolean(part));
  return { headline, detail: parts.length ? parts.join("\n\n") : null };
}

/** 回答済みの質問の出力から、回答の文面（別に「回答: …」として出す分）を除く。 */
export function withoutAnswer(output: Record<string, unknown> | null | undefined): Record<string, unknown> | null {
  if (!output) return null;
  return Object.fromEntries(Object.entries(output).filter(([key]) => key !== "answer_text" && key !== "choice"));
}

/** 回答済みの質問（ask_human）に記録された回答の文面。 */
export function answeredText(humanInput: Record<string, unknown> | null | undefined): string | null {
  for (const key of ["choice", "answer_text"]) {
    const value = humanInput?.[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return null;
}

const STEP_KIND_LABELS: Record<string, string> = {
  plan: "計画", ask_human: "確認", work: "作業", verify: "検証", review: "レビュー", revise: "修正",
  child_job: "子Job", wait_approval: "承認待ち", return: "結果", delegate: "委任", team_reply: "チームへの返信",
};
export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "待機中", running: "実行中", waiting_human: "回答待ち", waiting_child: "子Job待ち",
  succeeded: "完了", failed: "失敗", cancelled: "中止",
};
export const STEP_STATUS_LABELS: Record<string, string> = {
  pending: "待機中", waiting: "待機", claimed: "実行準備中", running: "実行中", awaiting_approval: "承認待ち",
  blocked: "対応待ち", retry_wait: "再試行待ち", uncertain: "結果確認待ち", succeeded: "完了", failed: "失敗",
  cancelled: "中止", dead_letter: "再試行停止",
};
export const ATTEMPT_STATUS_LABELS: Record<string, string> = {
  queued: "待機中", running: "実行中", awaiting_approval: "承認待ち", uncertain: "結果確認待ち",
  succeeded: "完了", failed: "失敗", cancelled: "中止",
};
export const stepKindLabel = (kind: string) => STEP_KIND_LABELS[kind] ?? kind;
/** 工程の内部キー（`impl_import` などの英小文字・数字・区切りだけの名前）。画面にはそのまま出さない。 */
export const STEP_KEY_LIKE = /^[a-z0-9]+(?:[_.-][a-z0-9]+)*$/;
/** 人が読める工程名ならその文字列、内部キーや空なら null。 */
export function readableStepTitle(value: string | null | undefined): string | null {
  const text = value?.trim();
  return text && !STEP_KEY_LIKE.test(text) ? text : null;
}
const statusLabel = (labels: Record<string, string>, status: string) => Object.hasOwn(labels, status) ? labels[status] : "処理中";
export const stepStatusLabel = (status: string) => statusLabel(STEP_STATUS_LABELS, status);
export const jobStatusLabel = (status: string) => statusLabel(JOB_STATUS_LABELS, status);
export const attemptStatusLabel = (status: string) => statusLabel(ATTEMPT_STATUS_LABELS, status);

/** 回答欄を出せる質問。非同期の確認は実行中・完了後も受け付ける。 */
export function isOpenHumanStep(
  job: { status: string; plan_generation?: number },
  step: { kind: string; status: string; waiting_reason?: string | null; plan_generation?: number;
    input?: Record<string, unknown>; output?: Record<string, unknown> | null; human_input?: Record<string, unknown> | null },
): boolean {
  if (job.status === "failed" || job.status === "cancelled" || (job.plan_generation ?? 0) !== (step.plan_generation ?? 0)) return false;
  if (step.kind === "ask_human" && step.input?.nonblocking === true) {
    return step.status === "succeeded" && step.output?.pending_answer === true && !Object.keys(step.human_input ?? {}).length;
  }
  return (
    job.status === "waiting_human" &&
    step.status === "waiting" &&
    step.waiting_reason === "human" &&
    (step.kind === "ask_human" || step.kind === "wait_approval")
  );
}
