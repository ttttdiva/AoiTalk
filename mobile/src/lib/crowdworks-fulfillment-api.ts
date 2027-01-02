/**
 * CrowdWorks 受注案件の開始前確認（人にしか確認できない前提の記録）のモバイル API。
 *
 * 受注案件の一覧・開始前確認の読取は live read のみ（オフライン読取・永続化なし）。
 * 確認の記録は直接の POST で、汎用 sync outbox へは追加しない。不確実な POST は自動再送せず、
 * 利用者の再操作に任せる（同じ内容の再記録は安全）。wire 型は生成型を使い、手書き複製しない。
 */

import type { components } from "../types/api-types.gen";
import { fetchApiAtServerFingerprint, isApiHttpError } from "./api-client";

type Schemas = components["schemas"];
export type FulfillmentStatus = Schemas["FulfillmentStatus"];
export type FulfillmentConditions = Schemas["FulfillmentConditions"];
export type FulfillmentDeadline = Schemas["FulfillmentDeadline"];
export type FulfillmentBlocking = Schemas["FulfillmentBlocking"];
export type FulfillmentConfirmation = Schemas["FulfillmentConfirmation"];
export type FulfillmentConfirmationRequest = Schemas["FulfillmentConfirmationRequest"];
export type FulfillmentConfirmationResult = Schemas["FulfillmentConfirmationResult"];
export type OpportunityListItem = Schemas["OpportunityResponse"];

export const OPPORTUNITY_PAGE_SIZE = 50;
const OPPORTUNITIES_PATH = "/api/operations/opportunities";
const FULFILLMENT_BASE = "/api/marketplace/crowdworks/opportunities";
const fulfillmentPath = (opportunityId: string) => `${FULFILLMENT_BASE}/${encodeURIComponent(opportunityId)}/fulfillment`;

/** 空文字・非文字列を除いた表示用の文字列（一覧の追加項目は unknown で届く）。 */
export function textOf(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

export const crowdworksFulfillmentApi = {
  async setArchived(server: string, opportunityId: string, archived: boolean): Promise<void> {
    await fetchApiAtServerFingerprint(server, `${OPPORTUNITIES_PATH}/${encodeURIComponent(opportunityId)}/${archived ? "archive" : "restore"}`, { method: "POST" });
  },
  /** 受注済み（contract_accepted）の案件。取得失敗は例外で、空配列と区別する。 */
  async listAccepted(server: string, page: number, signal?: AbortSignal, archived = false): Promise<OpportunityListItem[]> {
    const query = new URLSearchParams({ status: archived ? "archived" : "contract_accepted", limit: String(OPPORTUNITY_PAGE_SIZE) });
    if (page > 0) query.set("offset", String(page * OPPORTUNITY_PAGE_SIZE));
    const rows = await fetchApiAtServerFingerprint<OpportunityListItem[]>(server, `${OPPORTUNITIES_PATH}?${query}`, { method: "GET", signal });
    if (!Array.isArray(rows)) throw new Error("opportunities response is not a list");
    return rows;
  },
  async get(server: string, opportunityId: string, signal?: AbortSignal): Promise<FulfillmentStatus> {
    const envelope = await fetchApiAtServerFingerprint<Schemas["FulfillmentStatusEnvelope"]>(server, fulfillmentPath(opportunityId), { method: "GET", signal });
    if (!envelope?.success || !envelope.result) throw new Error("fulfillment response is not successful");
    return envelope.result;
  },
  async confirm(server: string, opportunityId: string, body: FulfillmentConfirmationRequest): Promise<FulfillmentConfirmationResult> {
    const envelope = await fetchApiAtServerFingerprint<Schemas["FulfillmentConfirmationEnvelope"]>(server, `${fulfillmentPath(opportunityId)}-confirmation`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!envelope?.success || !envelope.result) throw new Error("fulfillment confirmation was not recorded");
    return envelope.result;
  },
};

/** サーバーが返す機械可読の理由コード（HTTPException の detail）。読めなければ null。 */
export function apiErrorCode(error: unknown): string | null {
  if (!isApiHttpError(error)) return null;
  try {
    const detail = (JSON.parse(error.responseBody) as { detail?: unknown })?.detail;
    return typeof detail === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(detail) ? detail : null;
  } catch {
    return null;
  }
}

/** 確認記録の失敗を、入力を保持したまま利用者が次の操作を決められる文言にする。 */
export function confirmationErrorMessage(error: unknown): string {
  if (isApiHttpError(error)) {
    const code = apiErrorCode(error);
    if (error.status === 409 && code === "fulfillment_not_active") {
      return "この案件は受注済みの状態ではないため、確認を記録できません。再読み込みして最新の状態を確認してください。入力は保持しています。";
    }
    if (error.status === 400 && code === "delivery_deadline_invalid") {
      return "納期を解釈できません。YYYY-MM-DD（例 2026-12-01）の形式で入力してください。入力は保持しています。";
    }
    if (error.status === 404) return "案件が見つかりません。再読み込みして確認してください。入力は保持しています。";
    if (error.status === 401) return "ログイン状態を確認してから、もう一度記録してください。入力は保持しています。";
    if (error.status === 403) return "この案件の確認を記録する権限がありません。アカウントと接続先を確認してください。入力は保持しています。";
    if (error.status === 400 || error.status === 422) {
      return `入力内容を受け付けられませんでした${code ? `（${code}）` : ""}。受領済み素材は最大20件・各200文字、メモは2000文字までです。入力は保持しています。`;
    }
    return "確認を記録できませんでした。サーバーの応答を確認して、もう一度記録してください。入力は保持しています。";
  }
  return "通信結果を確認できません。記録されたかは再読み込みで確認できます。入力は保持しています。同じ内容を再度記録しても安全です。";
}
