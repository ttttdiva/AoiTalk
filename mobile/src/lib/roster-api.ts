import AsyncStorage from '@react-native-async-storage/async-storage';
import { fetchApi, fetchApiAtServerFingerprint, getConfiguredApiServerFingerprint, ApiHttpError } from './api-client';
import { getTokenAuthScope, getTokenSnapshot } from './auth';
import type { components } from '../types/api-types.gen';

export type Account = { id: string; handle: string; platform: string; display_name?: string; public_name?: string; revision: number; monitored?: number };
export type Evidence = { id: string; url: string | null; quote: string; source_date?: string | null };
export type Note = { id: string; text: string; state: string; evidence_id: string | null; author: string };
export type Detail = { account: Account; identity: { display_name: string }; notes: Note[]; evidence: Evidence[]; relations: { id: string; kind: string; state: string; target_id: string | null }[] };
export type NoteArgs = { operation_id: string; account_id: string; expected_revision: number; text: string; url: string | null; quote: string | null; state: string; source_date?: string | null; note_id?: string };
export type Pending = { server: string; auth: string; instance: string; args: NoteArgs };
const key = '@aoitalk/roster-pending-v1';
export async function scope() { const [server, token] = await Promise.all([getConfiguredApiServerFingerprint(), getTokenSnapshot()]); return { server, auth: getTokenAuthScope(token.token) }; }
export async function request<T>(action: string, args: Record<string, unknown> = {}, instance_id?: string, server?: string): Promise<T> {
  const payload: components["schemas"]["RosterRequest"] = { action, args, ...(instance_id ? { instance_id } : {}) };
  const body = JSON.stringify(payload);
  try {
    const res = server ? await fetchApiAtServerFingerprint<{ data: T }>(server, '/api/docs/event-monitor-roster', { method: 'POST', body }) : await fetchApi<{ data: T }>('/api/docs/event-monitor-roster', { method: 'POST', body });
    return res.data;
  } catch (error) {
    if (error instanceof ApiHttpError) {
      try { const detail = JSON.parse(error.responseBody).detail; if (detail?.message) { const e = new Error(detail.message) as Error & { code?: string }; e.code = detail.code; throw e; } } catch (parsed) { if (parsed instanceof Error && 'code' in parsed) throw parsed; }
    }
    throw error;
  }
}
export async function loadPending(): Promise<Pending | null> { const raw = await AsyncStorage.getItem(key); return raw ? JSON.parse(raw) as Pending : null; }
export async function savePending(value: Pending) { await AsyncStorage.setItem(key, JSON.stringify(value)); }
export async function clearPending() { await AsyncStorage.removeItem(key); }
export async function recoverPending(pending: Pending): Promise<'committed' | 'unknown'> {
  const current = await scope();
  if (current.server !== pending.server || current.auth !== pending.auth) throw new Error('未確定の操作は別のサーバーまたは利用者のものです。元の接続に戻してください。');
  const result = await request<{ state: string }>('operation_status', { operation_id: pending.args.operation_id }, pending.instance, pending.server);
  return result.state === 'committed' ? 'committed' : 'unknown';
}
export async function submitPending(pending: Pending) {
  const current = await scope();
  if (current.server !== pending.server || current.auth !== pending.auth) throw new Error('接続先または利用者が変わりました。元の接続に戻してください。');
  return request('upsert_note', pending.args, pending.instance, pending.server);
}

export function isDefinitiveNoteRejection(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code;
  return ['conflict', 'invalid_request', 'not_found', 'forbidden', 'disabled', 'guard_unsupported', 'instance_mismatch'].includes(String(code));
}
