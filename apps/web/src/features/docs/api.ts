import { api, ApiError, json, message } from '../../platform';
import { renderable, type Attachment, type Branch, type Doc, type EditNode, type FieldValue,
  type Match, type MoveNode, type NewNode, type Properties, type Revision, type TagChange } from './model';

export const root = '';
const base = '/api/docs';

export function idPart(id: string): string {
  if (!/^[a-zA-Z0-9_-]+$/.test(id)) throw new ApiError(400, 'ページの識別子を確認してください。');
  return id;
}

function nodeUrl(id: string) {
  return base + '/nodes/' + idPart(id);
}

function malformed(): never {
  throw new ApiError(502, '応答を確認できません。', 'invalid_response');
}

export function describe(reason: unknown): string {
  if (reason instanceof ApiError) {
    if (reason.status === 409) return '別の編集があるか、操作の条件が変わりました。';
    if (reason.status === 403 || reason.status === 404) return 'アクセス権がないか、指定したページが見つかりません。';
  }
  return message(reason);
}

export async function browse(id: string, cursor: string | null, signal: AbortSignal): Promise<Branch> {
  const query = new URLSearchParams({ limit: '80', include_attachments: '1' });
  if (id) query.set('parent_id', idPart(id));
  if (cursor) query.set('cursor', cursor);
  const page = await api<Branch>(base + '/browse?' + query, { signal });
  if (!Array.isArray(page?.nodes) || !Array.isArray(page.has_children_ids) ||
      !Array.isArray(page.ancestors) || (page.next_cursor != null && typeof page.next_cursor !== 'string') ||
      (cursor && page.next_cursor === cursor)) malformed();
  if (id ? page.parent?.id !== id || !renderable(page.parent) : page.parent !== null) malformed();
  const ids = new Set<string>();
  const nodes = page.nodes.filter((node) => {
    if (!renderable(node)) return false;
    if (node.id === id || ids.has(node.id) || (id && node.parent_id !== id)) malformed();
    ids.add(node.id);
    return true;
  });
  let attachments: Record<string, Attachment[]> | undefined;
  if (page.attachments != null) {
    if (typeof page.attachments !== 'object' || Array.isArray(page.attachments)) malformed();
    attachments = {};
    for (const [nodeId, items] of Object.entries(page.attachments)) {
      if (!Array.isArray(items)) malformed();
      attachments[nodeId] = items.filter((item) => item?.id && item.node_id === nodeId);
    }
  }
  return { ...page, nodes, ...(attachments !== undefined ? { attachments } : {}) };
}

export async function search(text: string, tag: string, project: string | null, limit: number, signal: AbortSignal) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (text) query.set('q', text);
  if (tag) query.set('tag', tag);
  if (project) query.set('project', project);
  const value = await api<{ results: Match[] }>(base + '/search?' + query, { signal });
  if (!Array.isArray(value?.results)) malformed();
  return value.results.filter((item) => item.id && item.title?.trim());
}

export async function properties(id: string, signal: AbortSignal): Promise<Properties> {
  const data = await api<Properties>(nodeUrl(id), { signal });
  if (data?.node?.id !== id || !renderable(data.node) ||
      ![data.fields, data.field_values, data.supertags, data.supertag_fields, data.edges].every(Array.isArray)) malformed();
  return data;
}

export async function history(id: string, signal: AbortSignal) {
  const data = await api<{ revisions: Revision[] }>(nodeUrl(id) + '/revisions?limit=30', { signal });
  return Array.isArray(data?.revisions) ? data.revisions : malformed();
}

export async function attachments(id: string, signal: AbortSignal) {
  const data = await api<{ attachments: Attachment[] }>(nodeUrl(id) + '/attachments', { signal });
  return Array.isArray(data?.attachments) ? data.attachments : malformed();
}

// One request for every visible outline row (plus the page node itself).
// The server returns only nodes the actor can read.
export async function attachmentsForNodes(ids: string[], signal: AbortSignal): Promise<Map<string, Attachment[]>> {
  const wanted = [...new Set(ids.filter(Boolean))];
  const result = new Map<string, Attachment[]>();
  for (let at = 0; at < wanted.length; at += 500) {
    const chunk = wanted.slice(at, at + 500);
    const data = await api<{ attachments: Record<string, Attachment[]> }>(
      base + '/attachments/for-nodes', { ...json('POST', { node_ids: chunk }), signal });
    if (!data?.attachments || typeof data.attachments !== 'object' || Array.isArray(data.attachments)) malformed();
    for (const [nodeId, items] of Object.entries(data.attachments)) {
      if (!Array.isArray(items)) malformed();
      result.set(nodeId, items.filter(item => item?.id && item.node_id === nodeId));
    }
  }
  return result;
}

export async function attachUpload(nodeId: string, uploadId: string, signal: AbortSignal): Promise<Attachment> {
  const data = await api<{ attachment: Attachment }>(nodeUrl(nodeId) + '/attachments',
    { ...json('POST', { upload_id: uploadId }), signal });
  if (!data?.attachment?.id || data.attachment.node_id !== nodeId) malformed();
  return data.attachment;
}

export async function deleteAttachment(item: Attachment, signal: AbortSignal): Promise<void> {
  const reply = await api<{ success: boolean; id: string; node_id: string }>(
    base + '/attachments/' + idPart(item.id) + '?node_id=' + idPart(item.node_id),
    { method: 'DELETE', signal });
  if (reply?.success !== true || reply.id !== item.id || reply.node_id !== item.node_id) malformed();
}

export async function today(signal: AbortSignal, date?:string) {
  const { node } = await api<{ node: Doc }>(base + '/today' + (date ? '?date=' + encodeURIComponent(date) : ''), { signal });
  return renderable(node) ? node : malformed();
}

export type Change =
  | { kind: 'create'; data: NewNode }
  | { kind: 'edit'; node: Doc; data: EditNode }
  | { kind: 'move'; node: Doc; data: MoveNode }
  | { kind: 'delete'; node: Doc }
  | { kind: 'aliases'; node: Doc; aliases: string[] }
  | { kind: 'add'; node: Doc; data: TagChange }
  | { kind: 'remove'; node: Doc; tagId: string }
  | { kind: 'field'; node: Doc; fieldId: string; value: unknown; before: FieldValue | undefined };

// Compare the version displayed when editing began, inside the write transaction.
function fieldWrite(change: Extract<Change, { kind: 'field' }>) {
  const before = change.before;
  const version = before ? before.updated_at : 'absent';
  if (typeof version !== 'string' || !version.trim() || (before &&
      (version.trim() === 'absent' || before.node_id !== change.node.id || before.field_id !== change.fieldId))) {
    throw new ApiError(409, '属性の更新日時を再取得してください。');
  }
  const init = json('PUT', { value: change.value });
  const headers = new Headers(init.headers);
  headers.set('X-AoiTalk-Expected-Updated-At', version);
  return { ...init, headers };
}

export async function saveNode(change: Extract<Change,{kind:'edit' | 'move'}>, signal: AbortSignal) {
  const id = change.node.id;
  const path = nodeUrl(id);
  if (!change.node.updated_at) throw new ApiError(409, '更新日時を再取得してください。');
  const suffix = change.kind === 'edit' ? '' : '/' + change.kind;
  const init = json(change.kind === 'edit' ? 'PATCH' : 'POST', change.data);
  const headers = new Headers(init.headers);
  headers.set('X-AoiTalk-Expected-Updated-At', change.node.updated_at);
  const result = await api<{ node: Doc }>(path + suffix, { ...init, headers, signal });
  if (result?.node?.id !== id || (change.kind === 'move' && result.node.parent_id !== change.data.new_parent_id)) malformed();
  return result.node;
}

export async function deleteNode(node: Doc, signal: AbortSignal): Promise<string> {
  const id = node.id;
  if (!node.updated_at) throw new ApiError(409, '更新日時を再取得してください。');
  const headers = new Headers();
  headers.set('X-AoiTalk-Expected-Updated-At', node.updated_at);
  const result = await api<Record<string, unknown> | null | undefined>(nodeUrl(id), {
    method: 'DELETE',
    headers,
    signal,
  });
  if (result && typeof result === 'object') {
    if (result.ok === false || result.deleted === false || result.success === false) malformed();
    if (typeof result.id === 'string' && result.id !== id) malformed();
    if (result.node && typeof result.node === 'object' && (result.node as { id?: unknown }).id !== id) malformed();
    if (Array.isArray(result.deleted_node_ids) && !result.deleted_node_ids.includes(id)) malformed();
    if (Array.isArray(result.deleted_ids) && !result.deleted_ids.includes(id)) malformed();
  }
  return id;
}

export async function save(change: Change, signal: AbortSignal): Promise<string> {
  if (change.kind === 'create') {
    const result = await api<{ node: Doc }>(base + '/nodes', { ...json('POST', change.data), signal });
    if (!renderable(result?.node) || result.node.id !== change.data.id) malformed();
    return result.node.id;
  }
  if (change.kind === 'delete') {
    return deleteNode(change.node, signal);
  }
  const id = change.node.id;
  const path = nodeUrl(id);
  if (change.kind === 'aliases') {
    if (!change.node.updated_at) throw new ApiError(409,'ページの版を取得してください。');
    const result = await api<{node:Doc}>(path + '/presentation', {
      ...json('POST',{expected_updated_at:change.node.updated_at,aliases:change.aliases}),signal,
    });
    if (result?.node?.id !== id || !Array.isArray(result.node.aliases) ||
        JSON.stringify(result.node.aliases) !== JSON.stringify(change.aliases)) malformed();
    return id;
  }
  if (change.kind === 'add' || change.kind === 'remove' || change.kind === 'field') {
    const [url, init] = change.kind === 'field'
      ? [path + '/fields/' + idPart(change.fieldId), fieldWrite(change)] as const
      : change.kind === 'add'
        ? [path + '/supertags', json('POST', change.data)] as const
        : [path + '/supertags/' + idPart(change.tagId), { method: 'DELETE' }] as const;
    const result = await api<{ ok: boolean }>(url, { ...init, signal });
    if (result?.ok !== true) malformed();
    return id;
  }

  return (await saveNode(change, signal)).id;
}
