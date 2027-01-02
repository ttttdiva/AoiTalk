/**
 * 受注案件の開始前確認の表示・入力まわりの純粋関数。
 *
 * 納期の status 別文言、素材の入力 1 行 1 件の解析、送信本文の組み立てを担う。
 * 文言と上限（20 件・各 200 文字・メモ 2000 文字）はサーバーの契約
 * （crowdworks_fulfillment_confirmation.py）と一致させる。
 */

import type {
  FulfillmentConfirmation,
  FulfillmentConfirmationRequest,
  FulfillmentDeadline,
} from "../../lib/crowdworks-fulfillment-api";

export const MAX_RECEIVED_MATERIALS = 20;
export const MAX_MATERIAL_CHARS = 200;
export const MAX_NOTE_CHARS = 2000;
export const MAX_DEADLINE_CHARS = 40;

export type FulfillmentForm = {
  materialsConfirmed: boolean;
  identityConfirmed: boolean;
  deadlineConfirmed: boolean;
  /** YYYY-MM-DD（ISO 日時も可）。空なら送らない。 */
  deadlineAt: string;
  /** 受領済み素材。1 行 1 件。 */
  receivedMaterials: string;
  note: string;
};

export const EMPTY_FORM: FulfillmentForm = {
  materialsConfirmed: false,
  identityConfirmed: false,
  deadlineConfirmed: false,
  deadlineAt: "",
  receivedMaterials: "",
  note: "",
};

/** 既に記録された確認を初期値にする。納期は日付が別項目のため空にする（確認済みの日付は条件欄に出る）。 */
export function formFromConfirmation(confirmation: FulfillmentConfirmation | null | undefined): FulfillmentForm {
  if (!confirmation) return { ...EMPTY_FORM };
  return {
    materialsConfirmed: confirmation.materials_confirmed === true,
    identityConfirmed: confirmation.identity_confirmed === true,
    deadlineConfirmed: confirmation.delivery_deadline_confirmed === true,
    deadlineAt: "",
    receivedMaterials: (confirmation.received_materials ?? []).join("\n"),
    note: confirmation.note ?? "",
  };
}

/** サーバーと同じ整形（空白の正規化・重複除去）で、1 行 1 件の入力を素材の配列にする。上限は検証側で見る。 */
export function parseReceivedMaterials(text: string): string[] {
  const result: string[] = [];
  for (const line of text.split(/\r?\n/)) {
    const value = line.split(/\s+/).filter(Boolean).join(" ");
    if (value && !result.includes(value)) result.push(value);
  }
  return result;
}

export type BuiltRequest =
  | { ok: true; request: FulfillmentConfirmationRequest }
  | { ok: false; message: string };

/** 入力が上限内なら送信本文を、超えているなら直し方を返す。納期の形式はサーバーが判定する。 */
export function buildConfirmationRequest(form: FulfillmentForm): BuiltRequest {
  const materials = parseReceivedMaterials(form.receivedMaterials);
  if (materials.length > MAX_RECEIVED_MATERIALS) {
    return { ok: false, message: `受領済み素材は最大${MAX_RECEIVED_MATERIALS}件までです（現在${materials.length}件）。` };
  }
  const longIndex = materials.findIndex(value => value.length > MAX_MATERIAL_CHARS);
  if (longIndex >= 0) {
    return { ok: false, message: `受領済み素材は1件${MAX_MATERIAL_CHARS}文字までです（${longIndex + 1}件目が${materials[longIndex].length}文字）。` };
  }
  if (form.note.length > MAX_NOTE_CHARS) {
    return { ok: false, message: `メモは${MAX_NOTE_CHARS}文字までです（現在${form.note.length}文字）。` };
  }
  const deadline = form.deadlineAt.trim();
  return {
    ok: true,
    request: {
      materials_confirmed: form.materialsConfirmed,
      identity_confirmed: form.identityConfirmed,
      delivery_deadline_confirmed: form.deadlineConfirmed,
      delivery_deadline_at: deadline || null,
      received_materials: materials,
      note: form.note.trim(),
      resume_job: true,
    },
  };
}

export function resumeNotice(resumed: boolean): string {
  return resumed ? "記録して続行しました" : "記録しました。まだ止まっている項目があります";
}

export const DEADLINE_SOURCE_LABELS: Record<string, string> = {
  listing_body: "案件詳細ページの記載",
  contract_page: "契約ページの記載",
  human: "人が入力",
};

export type DeadlineTone = "ok" | "alert";
export type DeadlineSummary = { tone: DeadlineTone; headline: string; detail?: string };

/** 日時の ISO 文字列を、分までの読みやすい表記にする（解釈できなければそのまま）。 */
export function formatDeadlineAt(value: string | null | undefined): string {
  const text = (value ?? "").trim();
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})?$/.exec(text);
  if (!match) return text;
  return `${match[1]} ${match[2]}${match[3] === "+09:00" ? "（JST）" : match[3] ? `（${match[3]}）` : ""}`;
}

/** 納期の status 別の見出しと補足。unconfirmed は人の対応が要る警告として目立たせる。 */
export function deadlineSummary(deadline: FulfillmentDeadline): DeadlineSummary {
  const at = formatDeadlineAt(deadline.delivery_deadline_at);
  switch (deadline.status) {
    case "ok":
      return { tone: "ok", headline: `契約上の納期: ${at}` };
    case "passed":
      return { tone: "alert", headline: `契約上の納期 ${at} を過ぎています`, detail: "納期の日付を確認し、必要なら正しい納期を入力してください。" };
    case "invalid":
      return { tone: "alert", headline: "納期の記録を解釈できません", detail: "正しい納期を YYYY-MM-DD の形式で入力してください。" };
    case "unconfirmed":
      return {
        tone: "alert",
        headline: "契約上の納期が日付で確認できていません",
        detail: "人が納期を入力するか、納期の定めが無いことを確認するまで制作は始まりません。",
      };
    case "confirmed_none":
      return { tone: "ok", headline: "納期の定めが無いことを人が確認済みです" };
    default:
      return { tone: "alert", headline: `納期の状態: ${deadline.status}` };
  }
}

export const AI_USAGE_LABELS: Record<string, string> = {
  allowed: "許可されている",
  forbidden: "禁止（AIで制作できません）",
  unknown: "案件本文に記載なし（禁止の記載は無い）",
};

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "待機中",
  pending: "待機中",
  running: "実行中",
  waiting_human: "人の回答待ち",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "中止",
};
export const jobStatusLabel = (status: string | null | undefined): string =>
  status ? (JOB_STATUS_LABELS[status] ?? status) : "未起動";
