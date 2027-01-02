/**
 * Client for the CrowdWorks 受注後フロー (fulfillment) API.
 *
 * The Operations surface reads why the pre-start check is blocking and records
 * the facts only a human can confirm (customer materials received, identity
 * documents prepared, the contractual delivery deadline).  Requests go through
 * the authenticated same-origin proxy; DTOs come from the generated OpenAPI
 * types, never from hand-written copies.
 */

import type { components } from "@/lib/api-types.personal";
import { withBasePath } from "@/lib/base-path";

type Schemas = components["schemas"];

export type CrowdWorksFulfillmentStatus = Schemas["FulfillmentStatus"];
export type CrowdWorksFulfillmentConditions = Schemas["FulfillmentConditions"];
export type CrowdWorksFulfillmentBlocking = Schemas["FulfillmentBlocking"];
export type CrowdWorksFulfillmentConfirmationInput = Schemas["FulfillmentConfirmationRequest"];
export type CrowdWorksFulfillmentConfirmationResult = Schemas["FulfillmentConfirmationResult"];

/** Limits enforced by FulfillmentConfirmationRequest (and clean_received_materials). */
export const FULFILLMENT_MAX_RECEIVED_MATERIALS = 20;
export const FULFILLMENT_MAX_MATERIAL_CHARS = 200;
export const FULFILLMENT_MAX_NOTE_CHARS = 2000;

export class CrowdWorksFulfillmentError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, options: { status: number; code?: string }) {
    super(message);
    this.name = "CrowdWorksFulfillmentError";
    this.status = options.status;
    this.code = options.code;
  }
}

const OPPORTUNITIES_PATH = "/api/python-proxy/marketplace/crowdworks/opportunities";

function endpoint(opportunityId: string, suffix: "fulfillment" | "fulfillment-confirmation"): string {
  return withBasePath(`${OPPORTUNITIES_PATH}/${encodeURIComponent(opportunityId)}/${suffix}`);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return undefined;
  }
}

/** Machine-readable reason codes the server returns as `detail`. */
const ERROR_MESSAGES: Record<string, string> = {
  fulfillment_not_active: "この案件は受注済みの状態ではないため、確認を記録できません。",
  delivery_deadline_invalid: "納期を解釈できませんでした。日付（YYYY-MM-DD）で入力してください。",
  opportunity_not_found: "案件が見つかりません。",
};

function failure(action: string, response: Response, body: unknown): CrowdWorksFulfillmentError {
  const detail = isRecord(body) ? body.detail : undefined;
  const code = typeof detail === "string" && /^[a-z0-9_]+$/u.test(detail) ? detail : undefined;
  let message: string;
  if (code && ERROR_MESSAGES[code]) message = ERROR_MESSAGES[code];
  else if (response.status === 401) message = "ログイン状態を確認してください。";
  else if (response.status === 422) message = "入力内容を受け付けられませんでした。件数・文字数の上限を確認してください。";
  else message = `${action}（HTTP ${response.status}）`;
  return new CrowdWorksFulfillmentError(message, { status: response.status, code });
}

async function send(action: string, url: string, init: RequestInit): Promise<{ response: Response; body: unknown }> {
  let response: Response;
  try {
    response = await fetch(url, { ...init, cache: "no-store", credentials: "include" });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new CrowdWorksFulfillmentError(`${action}（通信に失敗しました）`, { status: 0 });
  }
  return { response, body: await readJson(response) };
}

/**
 * Current fulfillment state of an opportunity.  Returns `null` when the server
 * has no such opportunity (404): the caller shows nothing instead of an empty
 * "all clear".  Any other failure throws.
 */
export async function getCrowdWorksFulfillment(
  opportunityId: string,
  signal?: AbortSignal,
): Promise<CrowdWorksFulfillmentStatus | null> {
  const { response, body } = await send("受注後の状態を取得できませんでした", endpoint(opportunityId, "fulfillment"), { method: "GET", signal });
  if (response.status === 404) return null;
  if (!response.ok) throw failure("受注後の状態を取得できませんでした", response, body);
  if (!isRecord(body) || body.success !== true || !isRecord(body.result) || typeof body.result.opportunity_id !== "string") {
    throw new CrowdWorksFulfillmentError("受注後の状態を取得できませんでした（応答の形式が不正です）", { status: response.status });
  }
  return body.result as CrowdWorksFulfillmentStatus;
}

/** Record the human confirmations and, when the premises are met, resume the stopped Job. */
export async function confirmCrowdWorksFulfillment(
  opportunityId: string,
  input: CrowdWorksFulfillmentConfirmationInput,
  signal?: AbortSignal,
): Promise<CrowdWorksFulfillmentConfirmationResult> {
  const { response, body } = await send("確認を記録できませんでした", endpoint(opportunityId, "fulfillment-confirmation"), {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
    signal,
  });
  if (!response.ok) throw failure("確認を記録できませんでした", response, body);
  if (!isRecord(body) || body.success !== true || !isRecord(body.result)) {
    throw new CrowdWorksFulfillmentError("確認を記録できませんでした（応答の形式が不正です）", { status: response.status });
  }
  return body.result as CrowdWorksFulfillmentConfirmationResult;
}
