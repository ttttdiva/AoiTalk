import type { FinanceImportCandidate, FinanceImportRow } from "@/components/personal-finance/personal-finance-api";

/** サーバーが返す理由コードを、画面で読める日本語にする。未知のコードは握りつぶさずコードのまま出す。 */
const MATCH_REASON_LABELS: Record<string, string> = {
  amount_exact: "金額が一致",
  date_same: "同じ日",
  date_within_1d: "日付が1日違い",
  date_within_3d: "日付が3日以内",
  account_same: "同じ口座",
  description_similar: "内容が似ている",
  external_id_same: "同じ明細ID",
  same_row_pending: "同じ行（別ファイルで未登録）",
};

const REVIEW_REASON_LABELS: Record<string, string> = {
  date_invalid: "日付を読み取れません",
  amount_invalid: "金額を読み取れません",
  amount_zero: "金額が0です",
  amount_ambiguous: "入金・出金の判別ができません",
  kind_unresolved: "収入か支出かを選んでください",
  refund_suspected: "返金の可能性があります（収入か支出かを選んでください）",
  account_missing: "口座名がありません",
  account_too_long: "口座名が長すぎます",
  column_mismatch: "列の数が合いません",
  duplicate_external_id: "同じIDの行が複数あります",
  calc_flag_invalid: "計算対象の値を判別できません",
  transfer_flag_invalid: "振替の値を判別できません",
};

const ROW_STATUS_LABELS: Record<string, string> = {
  new: "新規",
  likely_duplicate: "重複の疑い（高）",
  possible_duplicate: "重複の疑い（低）",
  already_registered: "登録済み（別の取込）",
  registered: "登録済み",
  excluded: "除外",
  needs_review: "要修正",
};

const CANDIDATE_KIND_LABELS: Record<FinanceImportCandidate["kind"], string> = {
  entry: "記録済みの明細",
  import_row: "別の取込ファイルの行",
  receipt: "レシート",
};

const CONFIDENCE_LABELS: Record<FinanceImportCandidate["confidence"], string> = {
  high: "確度 高",
  medium: "確度 中",
  low: "確度 低",
};

const FLAG_LABELS: Record<string, string> = {
  transfer: "振替（登録できません）",
  calc_excluded: "集計対象外",
};

const SOURCE_KIND_LABELS: Record<string, string> = {
  statement_csv: "明細ファイルの行",
  receipt: "レシート画像",
  other: "その他",
};

export const matchReasonLabel = (code: string) => MATCH_REASON_LABELS[code] ?? code;
export const reviewReasonLabel = (code: string) => REVIEW_REASON_LABELS[code] ?? code;
export const rowStatusLabel = (status: string) => ROW_STATUS_LABELS[status] ?? status;
export const candidateKindLabel = (kind: FinanceImportCandidate["kind"]) => CANDIDATE_KIND_LABELS[kind];
export const confidenceLabel = (value: FinanceImportCandidate["confidence"]) => CONFIDENCE_LABELS[value];
export const flagLabel = (flag: string) => FLAG_LABELS[flag] ?? flag;
export const sourceKindLabel = (kind: string) => SOURCE_KIND_LABELS[kind] ?? kind;

export function formatMinor(amount: number, currency: string): string {
  return currency === "JPY" ? `¥${amount.toLocaleString("ja-JP")}` : `${amount.toLocaleString("ja-JP")} ${currency}`;
}

export function formatSigned(row: FinanceImportRow): string {
  const proposal = row.proposal as { amount_minor?: number | null; currency?: string | null };
  if (typeof row.signed_amount === "number") {
    const sign = row.signed_amount < 0 ? "−" : row.signed_amount > 0 ? "+" : "";
    return `${sign}${formatMinor(Math.abs(row.signed_amount), proposal.currency ?? "JPY")}`;
  }
  return typeof proposal.amount_minor === "number" ? formatMinor(proposal.amount_minor, proposal.currency ?? "JPY") : "—";
}

/** 画面で直せる項目。サーバーの選択（selection.row）と同じ項目だけ。 */
export type RowValues = {
  occurred_on: string;
  kind: "income" | "expense" | "";
  amount_minor: number;
  currency: string;
  account_alias: string;
  category: string | null;
  description: string | null;
  memo: string | null;
};

export function valuesFromRow(row: FinanceImportRow): RowValues {
  const proposal = row.proposal as Record<string, unknown>;
  const text = (name: string) => (typeof proposal[name] === "string" ? (proposal[name] as string) : null);
  return {
    occurred_on: text("occurred_on") ?? "",
    kind: proposal.kind === "income" || proposal.kind === "expense" ? proposal.kind : "",
    amount_minor: typeof proposal.amount_minor === "number" ? proposal.amount_minor : 0,
    currency: text("currency") ?? "JPY",
    account_alias: text("account_alias") ?? "",
    category: text("category"),
    description: text("description"),
    memo: text("memo"),
  };
}

export function valuesComplete(values: RowValues): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(values.occurred_on)
    && (values.kind === "income" || values.kind === "expense")
    && Number.isSafeInteger(values.amount_minor) && values.amount_minor > 0
    && /^[A-Z]{3}$/.test(values.currency)
    && values.account_alias.trim().length > 0 && values.account_alias.trim().length <= 64;
}

export function selectionRow(values: RowValues): Record<string, unknown> {
  return {
    occurred_on: values.occurred_on,
    kind: values.kind,
    amount_minor: values.amount_minor,
    currency: values.currency,
    account_alias: values.account_alias.trim(),
    category: values.category?.trim() ? values.category.trim() : null,
    description: values.description?.trim() ? values.description.trim() : null,
    memo: values.memo?.trim() ? values.memo.trim() : null,
  };
}

export function hasDuplicateSuspicion(row: FinanceImportRow): boolean {
  return row.status === "likely_duplicate" || row.status === "possible_duplicate";
}

/** 画面の絞り込み。登録・除外が済んだ行は「完了」へ。 */
export type RowFilter = "review" | "new" | "needs_review" | "done" | "all";

export const ROW_FILTERS: ReadonlyArray<{ id: RowFilter; label: string }> = [
  { id: "review", label: "重複の確認" },
  { id: "new", label: "新規" },
  { id: "needs_review", label: "要修正" },
  { id: "done", label: "完了" },
  { id: "all", label: "すべて" },
];

export function matchesFilter(row: FinanceImportRow, filter: RowFilter): boolean {
  switch (filter) {
    case "review": return hasDuplicateSuspicion(row);
    case "new": return row.status === "new";
    case "needs_review": return row.status === "needs_review";
    case "done": return row.status === "registered" || row.status === "excluded" || row.status === "already_registered";
    default: return true;
  }
}

/** サーバーの安定コードを、画面に出す短い文にする。コードが未知のときだけコードを添える。 */
const ERROR_LABELS: Record<string, string> = {
  owner_action_required: "本人の操作として実行できませんでした。ログイン状態を確認してください",
  same_origin_json_required: "この画面からの操作として受け付けられませんでした",
  invalid_base64: "ファイルを読み取れませんでした",
  statement_size_invalid: "ファイルが空か、大きすぎます（5MBまで）",
  statement_header_invalid: "対応していない形式のCSVです",
  statement_header_mismatch: "列の見出しが対応する形式と一致しません",
  statement_column_map_invalid: "列の対応づけが正しくありません",
  statement_file_name_invalid: "ファイル名を確認してください",
  import_batch_not_found: "取込が見つかりません。一覧を更新してください",
  import_row_not_found: "行が見つかりません。一覧を更新してください",
  import_row_already_registered: "この行はすでに登録済みです。一覧を更新してください",
  import_row_not_registered: "先にこの行を登録してください",
  import_row_transfer_not_registrable: "振替の行は登録できません",
  import_row_values_invalid: "入力内容を確認してください（日付・金額・口座・収入か支出か）",
  import_selection_invalid: "選択内容を確認してください",
  duplicate_confirmation_required: "重複の疑いがある行は、別物として登録するかどうかを選んでください",
  confirmation_digest_mismatch: "内容が変わりました。もう一度確認してください",
  idempotency_key_reused: "別の内容で同じ操作が使われました。もう一度確認から始めてください",
  import_registration_conflict: "別の操作と重なりました。一覧を更新してください",
  receipt_candidate_not_found: "レシートが見つかりません",
  receipt_not_matched: "このレシートは明細の金額・日付と合いません",
  receipt_already_linked: "このレシートはすでに結び付いています",
  receipt_not_linked: "このレシートは結び付いていません",
  receipt_evidence_invalid: "レシートの画像情報を確認できません",
  entry_not_found: "明細が見つかりません。一覧を更新してください",
  entry_superseded: "この明細はすでに訂正されています。一覧を更新してください",
  entry_source_missing: "明細の出典を確認できません",
  correction_no_change: "変更された項目がありません",
  correction_values_invalid: "入力内容を確認してください",
  decision_reason_required: "理由を入力してください",
  finance_conflict: "別の操作と重なりました。一覧を更新してください",
  finance_validation: "入力内容を確認してください",
};

export function financeErrorText(error: unknown): string {
  const code = error instanceof Error ? error.message : "";
  if (ERROR_LABELS[code]) return ERROR_LABELS[code];
  if (/^[a-z][a-z0-9_]+$/.test(code)) return `操作を完了できませんでした（${code}）`;
  return code || "操作を完了できませんでした";
}
