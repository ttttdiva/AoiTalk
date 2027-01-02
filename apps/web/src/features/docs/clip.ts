import type { components } from '../../openapi';
import { api, ApiError, basePath, json } from '../../platform';
import { idPart } from './api';

const jobs = '/api/docs/ingest/jobs';
export type ClipInput = components['schemas']['DocsIngestBody'];
export const statuses = { queued: '受付済み', running: '処理中', succeeded: '完了', failed: '失敗' };
export interface Ticket {
  key: string;
  digest: string;
  uploads: string[];
  target: string | null;
  project: string | null;
}

export interface Job {
  id: string;
  status: keyof typeof statuses;
  key: string;
  created: string;
  destination: string;
  title: string;
  error: string;
  /** Where the server sent each original, when it routed them beyond Docs. Read by the optional ledger module. */
  routed: unknown[];
}

function invalid(): never {
  throw new ApiError(502, '受付結果を確認できません。');
}

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : invalid();
}

export function jobFrom(value: unknown, actor: string, ticket?: Ticket, jobId?: string): Job {
  const data = object(value);
  if (!actor || data.actor_user_id !== actor || typeof data.job_id !== 'string' || !data.job_id ||
      (jobId && data.job_id !== jobId) || typeof data.status !== 'string' || !Object.hasOwn(statuses, data.status)) invalid();
  if (ticket && (ticket.key !== data.idempotency_key || ticket.digest !== data.source_sha256 ||
      (data.target_node_id ?? null) !== ticket.target || (data.project_id ?? null) !== ticket.project ||
      JSON.stringify(data.upload_ids ?? []) !== JSON.stringify(ticket.uploads))) invalid();
  const result = object(data.result ?? data.result_json ?? {});
  const detail = object(data.error ?? data.error_json ?? {});
  const destination = typeof result.open_node_id === 'string' ? result.open_node_id : '';
  const routed = (result.intake as { records?: unknown } | null | undefined)?.records;
  if (data.status === 'succeeded' && !destination && (!Array.isArray(routed) || !routed.length)) invalid();
  return {
    id: idPart(data.job_id), status: data.status as Job['status'],
    key: typeof data.idempotency_key === 'string' ? data.idempotency_key : '',
    created: typeof data.created_at === 'string' ? data.created_at : '',
    destination: destination && result.open_node_available !== false ? idPart(destination) : '',
    title: typeof result.open_node_title === 'string' ? result.open_node_title : '',
    error: typeof detail.message === 'string' ? detail.message : '',
    routed: Array.isArray(routed) ? routed : [],
  };
}

// A screen with its own submissions passes a scope so it never takes over the clip dialog's pending receipt.
export function ticketKey(actor: string, scope = '') {
  return 'aoitalk.clip.ack.v1:' + JSON.stringify([location.origin, basePath(), actor, ...(scope ? [scope] : [])]);
}

// Never persist draft text or file bytes in sessionStorage. Only the proof
// required to reconcile a response that may have been lost survives a reload.
export function rememberTicket(actor: string, ticket: Ticket | null, scope = '') {
  const key = ticketKey(actor, scope);
  if (ticket) sessionStorage.setItem(key, JSON.stringify(ticket));
  else sessionStorage.removeItem(key);
}

export function pendingTicket(actor: string, scope = ''): Ticket | null {
  const raw = sessionStorage.getItem(ticketKey(actor, scope));
  if (!raw) return null;
  const ticket = JSON.parse(raw) as Ticket;
  if (typeof ticket.key !== 'string' || !ticket.key || !/^[a-f0-9]{64}$/.test(ticket.digest) ||
      !Array.isArray(ticket.uploads) || !ticket.uploads.every((id) => typeof id === 'string')) invalid();
  return ticket;
}

export async function issueTicket(source: string, uploads: string[], target: string | null, project: string | null) {
  const text = new TextEncoder().encode(source.replace(/\r\n?/g, '\n'));
  const bytes = await crypto.subtle.digest('SHA-256', text);
  const digest = [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, '0')).join('');
  return { key: crypto.randomUUID(), digest, uploads, target, project };
}

export async function stage(files: File[], signal: AbortSignal): Promise<string[]> {
  if (!files.length) return [];
  const form = new FormData();
  for (const file of files) form.append('files', file);
  const data = await api<{ uploads: { upload_id: string }[] }>('/api/docs/ingest/uploads', {
    method: 'POST', body: form, signal, timeoutMs: 180_000,
  });
  if (!Array.isArray(data?.uploads) || data.uploads.length !== files.length ||
      data.uploads.some((entry) => typeof entry?.upload_id !== 'string' || !entry.upload_id)) {
    throw new ApiError(502, '添付の準備を確認できません。本文はまだ送信していません。');
  }
  return data.uploads.map((row) => row.upload_id);
}

export async function submitClip(actor: string, input: ClipInput, ticket: Ticket, signal: AbortSignal) {
  const init = json('POST', input);
  const headers = new Headers(init.headers);
  headers.set('Idempotency-Key', ticket.key);
  if (ticket.project) headers.set('X-Project-ID', ticket.project);
  return jobFrom(await api(jobs, { ...init, headers, signal }), actor, ticket);
}

export async function reconcile(actor: string, ticket: Ticket, signal: AbortSignal) {
  return jobFrom(await api(jobs + '/by-idempotency-key/' + idPart(ticket.key), { signal }), actor, ticket);
}

export async function clipHistory(actor: string, signal: AbortSignal) {
  const result = await api<{ jobs: unknown[] }>(jobs + '?limit=50', { signal });
  if (!Array.isArray(result?.jobs)) invalid();
  return result.jobs.map((entry) => jobFrom(entry, actor));
}

export async function clipProgress(actor: string, id: string, signal: AbortSignal) {
  return jobFrom(await api(jobs + '/' + idPart(id), { signal }), actor, undefined, id);
}
