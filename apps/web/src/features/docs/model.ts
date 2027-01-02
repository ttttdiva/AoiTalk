import type { components } from '../../openapi';

type Schema = components['schemas'];
export type NewNode = Schema['NodeCreateBody'];
export type EditNode = Schema['NodePatchBody'];
export type MoveNode = Schema['NodeMoveBody'];
export type TagChange = Schema['SupertagAddBody'];

export interface Crumb {
  id: string;
  title: string;
  system_key?: string | null;
}

export interface Doc extends Crumb {
  docs_library_id: string;
  parent_id: string | null;
  project_id: string | null;
  node_type: string;
  query_json?: import('./searchConditions').Query | null;
  description?: string;
  updated_at: string;
  archived_at?: string | null;
  read_only?: boolean;
  permission?: 'read' | 'write' | 'owner';
  sort_order?: number;
  aliases?: string[];
  day_date?: string | null;
  root_page_id?: string | null;
  body_json?: Record<string, unknown>;
  is_explicit_blank?: boolean;
  display_props?: Record<string, unknown>;
  lifecycle?: {
    state?: string;
    kind?: string;
    canonical?: boolean;
    resolved?: boolean;
    pointer_valid?: boolean;
    actions?: Record<string, boolean>;
    [key: string]: unknown;
  };
}

export interface Tag {
  id: string;
  name: string;
  system_key?: string | null;
  config_json?: Record<string, unknown> | null;
  pinned_field_ids?: string[];
}
export interface Branch {
  parent: Doc | null;
  nodes: Doc[];
  ancestors: Crumb[];
  has_children_ids: string[];
  next_cursor: string | null;
  can_create_root?: boolean;
  supertags?: Tag[];
  attachments?: Record<string, Attachment[]>;
}
export interface Match { id: string; title: string; parent_title?: string | null; tags?: string[] }
export interface Revision { id: string; created_at: string; action: string; title?: string; content?: string }
export interface Field {
  id: string;
  name: string;
  supertag_id?: string | null;
  system_key?: string | null;
  required?: boolean;
  field_type: string;
  options_json?: { values?: string[] };
  sort_order?: number;
}
export interface FieldValue {
  field_id: string;
  node_id: string;
  value_text?: string | null;
  value_number?: number | null;
  value_datetime?: string | null;
  target_node_id?: string | null;
  value_json?: unknown;
  updated_at?: string | null;
}
export interface Properties {
  node: Doc;
  fields: Field[];
  field_values: FieldValue[];
  supertags: Tag[];
  supertag_fields: { supertag_id?: string | null; field_id: string; required: boolean; sort_order?: number | null }[];
  edges: { source_node_id: string; target_node_id: string; relation_type: string }[];
}
export interface Attachment {
  id: string;
  node_id: string;
  mime_type?: string;
  file_name: string;
  size_bytes: number;
  media_kind: string;
  sort_order?: number | null;
  width?: number | null;
  height?: number | null;
  caption?: string | null;
  alt_text?: string | null;
}

export type Kind = 'paragraph' | 'heading_1' | 'heading_2' | 'heading_3' | 'quote' | 'markdown' | 'code' | 'blank';

export function typedBlock(node: Doc): 'markdown' | 'code' | null {
  const body = node.body_json;
  const kind = body?.block_type;
  return body?.format === 'doc_block' && (kind === 'markdown' || kind === 'code') ? kind : null;
}

export function explicitBlank(node: Doc): boolean {
  const body = node.body_json;
  return node.title === '' && node.node_type === 'node' && node.is_explicit_blank === true &&
    body?.format === 'doc_block' && body.block_type === 'paragraph' && body.blank === true;
}

export function renderable(node: Doc): boolean {
  return !!node && typeof node.id === 'string' && !!node.id && !node.archived_at &&
    typeof node.title === 'string' && (!!node.title.trim() || explicitBlank(node));
}

export function projectWithoutVisibleChildren(node: Doc, page: Branch): boolean {
  return page.parent?.system_key === 'project_information_root' && !!node.project_id &&
    node.system_key === `project_information:${node.project_id}` && !page.has_children_ids.includes(node.id);
}

export function isProjectList(node: Doc, parent?: Crumb | null): boolean {
  return parent?.system_key === 'home' && node.node_type === 'search' &&
    (node.title === '案件一覧' || node.title === 'プロジェクト一覧');
}

// Display-only aliases. Never rename an arbitrary project, title or reference.
export function label(node: Crumb, parent?: Crumb | null): string {
  if (node.system_key === 'project_information_root') return 'プロジェクト';
  if ('node_type' in node && isProjectList(node as Doc, parent)) return 'プロジェクト一覧';
  return node.title;
}

function managed(node: Crumb): boolean {
  const key = node.system_key?.trim() ?? '';
  return key === 'aoitalk_guide' || key.startsWith('aoitalk_guide:') ||
    key.startsWith('project_mail') || key.startsWith('project_inbox:') ||
    key.startsWith('project_inbox_item:') || key.startsWith('workspace_file_reference:');
}

export type Action = 'attachment' | 'query' | 'title' | 'move' | 'archive' | 'delete' | 'child' | 'tag' | 'field';

export function allowed(node: Doc, action: Action, ancestors: Crumb[] = []): boolean {
  if (node.permission !== 'owner' && node.permission !== 'write') return false;
  if (node.read_only === true || !renderable(node) || managed(node) || node.display_props?.system_managed === true ||
    ancestors.some(managed)) return false;
  const life = node.lifecycle;
  const key = node.system_key?.trim();
  if (key === 'home' || key === 'project_information_root' || node.node_type === 'system') return false;
  if (life?.['can_' + action] === false || life?.actions?.[action] === false ||
    (action === 'delete' && (life?.can_archive === false || life?.actions?.archive === false)) ||
    life?.resolved === false || life?.pointer_valid === false ||
    (life?.state && life.state !== 'active')) return false;
  if (key?.startsWith('project_information:') || life?.canonical || life?.kind === 'project_information') {
    return action === 'child' && !!node.project_id && life?.pointer_valid === true;
  }
  if (action === 'query') return node.node_type==='search' && !key && !!node.updated_at && !life?.canonical && life?.kind!=='project_information';
  if (action === 'title' && life?.can_rename === false) return false;
  if (action === 'title' && typedBlock(node) && typeof node.body_json?.content !== 'string') return false;
  if (action === 'child') return !explicitBlank(node) && node.node_type !== 'search';
  if (action === 'tag' || action === 'field') return !explicitBlank(node);
  return !!node.updated_at && node.node_type !== 'search' && node.node_type !== 'day';
}

export function destinationError(node: Doc, page: Branch): string {
  const target = page.parent;
  if (!target || !allowed(target, 'child', page.ancestors)) return 'このページには移動できません。';
  if (target.id === node.id || page.ancestors.some((item) => item.id === node.id)) {
    return '自分自身やその下のページには移動できません。';
  }
  if (target.id === node.parent_id) return '現在の親ページです。';
  if (!target.docs_library_id || node.docs_library_id !== target.docs_library_id ||
      node.project_id !== target.project_id) return '同じライブラリ・プロジェクト内で移動先を選んでください。';
  return '';
}

export function normalizeLines(text: string): string {
  return text.replace(/\r\n?/g, '\n');
}

export function titleError(title: string, original?: string): string {
  if (!title.trim()) return '空行を作る場合は形式で「空行」を選んでください。';
  if (/[\r\n]/.test(title)) return '見出しは1行で入力してください。';
  if (Array.from(title).length > 20_000) return '1行に保存できるのは20,000文字までです。';
  const marker=/^\s*(?:#{1,6}|[-*+])\s/;
  const prefix=title.match(marker)?.[0];
  if (prefix && original?.match(marker)?.[0] !== prefix) return '見出しや箇条書きの記号は本文の形式で指定してください。';
  if (title !== original && /\[\[(?!(?:node:|file:|(?:task|user):[a-zA-Z0-9_-]+\|[^\]\r\n]+]]))[^\]]+]]/.test(title)) return 'リンクには実在するページの参照を指定してください。';
  return '';
}

export interface Draft { kind: Kind; title: string; content: string; description: string }

export function draftFrom(node: Doc | null, revision?: Revision): Draft {
  const kind = node && typedBlock(node);
  return {
    kind: kind || (node?.body_json?.block_type === 'heading_2' ? 'heading_2' : 'paragraph'),
    title: revision?.title ?? node?.title ?? '',
    content: kind && typeof node.body_json?.content === 'string' ? revision?.content ?? node.body_json.content : '',
    description: node?.description ?? '',
  };
}

// Titles are search labels. Only typed blocks store editable multiline content.
// A metadata-only edit must never rewrite a legacy body or lose its provenance.
export function patchFor(node: Doc, draft: Draft): EditNode {
  const patch: EditNode = {};
  if (node.title !== draft.title) patch.title = draft.title;
  if ((node.description ?? '') !== draft.description) patch.description = normalizeLines(draft.description);
  if (typedBlock(node)) {
    const content = normalizeLines(draft.content);
    if (content !== node.body_json?.content || patch.title !== undefined) {
      patch.body_json = { ...node.body_json, label: draft.title, content };
    }
  } else if (explicitBlank(node) && draft.title) {
    const body = { ...node.body_json };
    delete body.blank;
    patch.body_json = body;
  }
  return patch;
}

export function newNode(id: string, parent: Doc | null, draft: Draft): NewNode {
  const blank = draft.kind === 'blank';
  const data: NewNode = {
    id,
    parent_id: parent?.id ?? null,
    project_id: parent?.project_id ?? null,
    node_type: 'node',
    title: blank ? '' : draft.title,
    ...(!blank && draft.description && {description: normalizeLines(draft.description)}),
  };
  if (parent) {
    const body: Record<string, unknown> = { format: 'doc_block', block_type: blank ? 'paragraph' : draft.kind };
    if (blank) body.blank = true;
    if (draft.kind === 'markdown' || draft.kind === 'code') {
      body.content = normalizeLines(draft.content);
      body.label = draft.title;
    }
    data.body_json = body;
  }
  return data;
}

export function fieldInput(value?: FieldValue): string {
  if (!value) return '';
  if (value.target_node_id) return value.target_node_id;
  if (value.value_number != null) return String(value.value_number);
  if (value.value_datetime) return value.value_datetime;
  if (value.value_json && typeof value.value_json === 'object' && 'value' in value.value_json &&
    typeof value.value_json.value === 'boolean') return String(value.value_json.value);
  return value.value_text ?? '';
}

export function formatTime(raw: string): string {
  if (!raw) return '';
  const date = new Date(/(?:Z|[+-]\d\d:\d\d)$/i.test(raw) ? raw : raw + 'Z');
  return Number.isNaN(date.valueOf()) ? raw : date.toLocaleString('ja-JP', {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}
