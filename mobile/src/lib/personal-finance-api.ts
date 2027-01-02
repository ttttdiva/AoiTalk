/**
 * 個人財務（家計・明細取込・重複確認・レシート結び付け・訂正・出典追跡）の FastAPI 呼び出し。
 *
 * 契約型は OpenAPI から生成された `../types/api-types.gen` を参照し、
 * 認証は通常の対話的 access JWT を付与する `fetchApi` を使用する。
 */

import * as Crypto from "expo-crypto";
import { fetchApi } from "./api-client";
import type { components } from "../types/api-types.gen";

export type FinanceEntry = components["schemas"]["FinanceEntryOut"];
export type FinanceEntryPage = components["schemas"]["FinanceEntryPage"];
export type FinanceEntryCreate = components["schemas"]["FinanceEntryCreate"];
export type FinanceEntryPreviewRequest = components["schemas"]["FinanceEntryPreviewRequest"];
export type FinanceEntryPreviewResponse = components["schemas"]["FinanceEntryPreviewResponse"];
export type FinanceEntryWriteResponse = components["schemas"]["FinanceEntryWriteResponse"];
export type FinanceImportBatch = components["schemas"]["FinanceImportBatchOut"];
export type FinanceImportBatchSummary = components["schemas"]["FinanceImportBatchSummary"];
export type FinanceImportBatchPage = components["schemas"]["FinanceImportBatchPage"];
export type FinanceImportCreate = components["schemas"]["FinanceImportCreate"];
export type FinanceImportRow = components["schemas"]["FinanceImportRowOut"];
export type FinanceImportRowPage = components["schemas"]["FinanceImportRowPage"];
export type FinanceImportCandidate = components["schemas"]["FinanceImportCandidateOut"];
export type FinanceImportPreview = components["schemas"]["FinanceImportPreview"];
export type FinanceImportRegister = components["schemas"]["FinanceImportRegister"];
export type FinanceImportSelection = components["schemas"]["FinanceImportSelection"];
export type FinanceImportRegisterPreview = components["schemas"]["FinanceImportRegisterPreviewOut"];
export type FinanceImportRegisterResult = components["schemas"]["FinanceImportRegisterOut"];
export type FinanceImportExclude = components["schemas"]["FinanceImportExclude"];
export type FinanceImportExcludeOut = components["schemas"]["FinanceImportExcludeOut"];
export type FinanceReceiptLinkRequest = components["schemas"]["FinanceReceiptLinkRequest"];
export type FinanceReceiptLinkConfirm = components["schemas"]["FinanceReceiptLinkConfirm"];
export type FinanceReceiptLinkPreview = components["schemas"]["FinanceReceiptLinkPreviewOut"];
export type FinanceReceiptLinkOut = components["schemas"]["FinanceReceiptLinkOut"];
export type FinanceSourceTextOut = components["schemas"]["FinanceSourceTextOut"];
export type FinanceEntryCorrectionValues = components["schemas"]["FinanceEntryCorrectionValues"];
export type FinanceEntryCorrectionPreview = components["schemas"]["FinanceEntryCorrectionPreviewOut"];
export type FinanceEntryCorrectionConfirm = components["schemas"]["FinanceEntryCorrectionConfirm"];
export type FinanceEntryCorrectionOut = components["schemas"]["FinanceEntryCorrectionOut"];
export type FinanceEntrySource = components["schemas"]["FinanceEntrySourceOut"];
export type FinanceEntrySourcePage = components["schemas"]["FinanceEntrySourcePage"];

const BASE = "/api/personal-finance";

export function newFinanceIdempotencyKey(): string {
  try {
    if (typeof Crypto.randomUUID === "function") {
      return `mob-${Crypto.randomUUID()}`;
    }
  } catch {
    // Fallback below for test environments without native crypto.
  }
  const rand = Math.random().toString(16).slice(2, 10);
  return `mob-${Date.now().toString(16)}-${rand}`;
}

export function utf8ToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let out = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i] ?? 0;
    const b1 = i + 1 < bytes.length ? bytes[i + 1] : 0;
    const b2 = i + 2 < bytes.length ? bytes[i + 2] : 0;
    const triple = (b0 << 16) | (b1 << 8) | b2;
    out += alphabet[(triple >> 18) & 0x3f];
    out += alphabet[(triple >> 12) & 0x3f];
    out += i + 1 < bytes.length ? alphabet[(triple >> 6) & 0x3f] : "=";
    out += i + 2 < bytes.length ? alphabet[triple & 0x3f] : "=";
  }
  return out;
}

function financeRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  return fetchApi<T>(`${BASE}${path}`, {
    ...options,
    headers: {
      ...(options.headers ?? {}),
      ...(options.body ? { "Content-Type": "application/json" } : {}),
    },
  });
}

export const personalFinanceApi = {
  entries: () => financeRequest<FinanceEntryPage>("/entries?limit=1000"),
  previewEntry: (body: FinanceEntryPreviewRequest) =>
    financeRequest<FinanceEntryPreviewResponse>("/entries/preview", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  createEntry: (body: FinanceEntryCreate) =>
    financeRequest<FinanceEntryWriteResponse>("/entries", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  imports: () => financeRequest<FinanceImportBatchPage>("/imports?limit=50"),
  createImport: (body: FinanceImportCreate) =>
    financeRequest<FinanceImportBatch>("/imports", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  importRows: (batchRef: string) =>
    financeRequest<FinanceImportRowPage>(`/imports/${encodeURIComponent(batchRef)}/rows?limit=500`),
  importRowSource: (batchRef: string, lineNo: number) =>
    financeRequest<FinanceSourceTextOut>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/source`,
    ),
  previewImportRegister: (batchRef: string, body: FinanceImportPreview) =>
    financeRequest<FinanceImportRegisterPreview>(
      `/imports/${encodeURIComponent(batchRef)}/register/preview`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  registerImport: (batchRef: string, body: FinanceImportRegister) =>
    financeRequest<FinanceImportRegisterResult>(
      `/imports/${encodeURIComponent(batchRef)}/register`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  excludeImportRow: (batchRef: string, lineNo: number, body: FinanceImportExclude) =>
    financeRequest<FinanceImportExcludeOut>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/exclude`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  previewReceiptLink: (batchRef: string, lineNo: number, body: FinanceReceiptLinkRequest) =>
    financeRequest<FinanceReceiptLinkPreview>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/receipt-link/preview`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  linkReceipt: (batchRef: string, lineNo: number, body: FinanceReceiptLinkConfirm) =>
    financeRequest<FinanceReceiptLinkOut>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/receipt-link`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  previewReceiptUnlink: (batchRef: string, lineNo: number, body: FinanceReceiptLinkRequest) =>
    financeRequest<FinanceReceiptLinkPreview>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/receipt-unlink/preview`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  unlinkReceipt: (batchRef: string, lineNo: number, body: FinanceReceiptLinkConfirm) =>
    financeRequest<FinanceReceiptLinkOut>(
      `/imports/${encodeURIComponent(batchRef)}/rows/${lineNo}/receipt-unlink`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  entrySources: (rowRef: string) =>
    financeRequest<FinanceEntrySourcePage>(`/entries/${encodeURIComponent(rowRef)}/sources`),
  previewCorrection: (rowRef: string, values: FinanceEntryCorrectionValues) =>
    financeRequest<FinanceEntryCorrectionPreview>(
      `/entries/${encodeURIComponent(rowRef)}/correction/preview`,
      { method: "POST", body: JSON.stringify({ row: values }) },
    ),
  correctEntry: (rowRef: string, body: FinanceEntryCorrectionConfirm) =>
    financeRequest<FinanceEntryCorrectionOut>(
      `/entries/${encodeURIComponent(rowRef)}/correction`,
      { method: "POST", body: JSON.stringify(body) },
    ),
};
