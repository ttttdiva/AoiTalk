import { createEffect, createMemo, createSignal } from 'solid-js';
import { api, ApiError, apiUrl, externalFiles, json, request, type RequestOptions, type Route, type WorkspaceUser } from '../../platform';

// Use only server identifiers in URLs. Never turn a mounted root into a host path.
export type Source =
  | { kind: 'user'; id: string }
  | { kind: 'workspace'; id: string }
  | { kind: 'remote'; id: string; profile: string }
  | { kind: 'storage'; id: string }
  | { kind: 'root'; id: 'workspace' }
  | { kind: 'host'; id: 'computer' };
export interface Location { source: Source; path: string; file?: string }
export type Entry = {
  name: string; path: string; directory: boolean; size?: number;
  count?: number; modified?: string; preview?: string; snippet?: string;
  shortcut: boolean; recordTable?: string;
};
export type Access = {
  title: string; write: boolean; remove: boolean; space?: string; warning?: string;
};
export type Folder = { entries: Entry[]; parent: string | null; exit?: { path: string; kind: 'root' | 'host' }; truncated: boolean };
export type Root = {
  id: string; name: string; enabled: boolean; can_write: boolean; read_only: boolean;
  status: 'online' | 'offline' | 'checking' | 'disabled'; configuration_revision: string;
};
export type Project = { id: string; name: string; space_id?: string };
export type Search = { q: string; mode: 'name' | 'content'; regex: boolean };
export type Group = 'folder' | 'image' | 'video' | 'audio' | 'text' | 'archive' | 'file';

const safeId = /^[A-Za-z0-9_-]+$/;
const projectPattern = /^_projects\/project_([a-zA-Z0-9_-]+)(?:\/(.*))?$/;
const absolute = /^(?:[a-zA-Z]:\/|\/)/;
const numbers = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 1 });
const names = new Intl.Collator('ja', { numeric: true, sensitivity: 'base' });
const dateTime = new Intl.DateTimeFormat('ja-JP', { dateStyle: 'medium', timeStyle: 'short' });

export function size(value?: number | null) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '—';
  const unit = Math.min(4, Math.max(0, Math.floor(Math.log(Math.max(value, 1)) / Math.log(1024))));
  return `${numbers.format(value / 1024 ** unit)} ${['B', 'KB', 'MB', 'GB', 'TB'][unit]}`;
}

export function when(value?: string | null) {
  const time = Date.parse(value ?? '');
  return Number.isFinite(time) ? dateTime.format(time) : '—';
}

export function group(entry: Pick<Entry, 'name' | 'directory'>): Group {
  if (entry.directory) return 'folder';
  if (/\.(?:png|apng|avif|gif|jpe?g|webp|bmp|tiff?|heic)$/i.test(entry.name)) return 'image';
  if (/\.(?:mp4|m4v|webm|mov|mkv|ogv)$/i.test(entry.name)) return 'video';
  if (/\.(?:mp3|opus|m4a|wav|flac|ogg|aac)$/i.test(entry.name)) return 'audio';
  if (/\.(?:zip|7z|rar|tar|gz|bz2|xz)$/i.test(entry.name)) return 'archive';
  if (/\.(?:md|mdx|markdown|txt|log|toml|jsonl?|xml|csv|tsv|yaml|yml|py|rs|[cm]?js|jsx|ts|tsx|css|kt|html?|svg|ini|sql|sh|bat|ps1)$/i.test(entry.name)) return 'text';
  return 'file';
}

export type Order = 'name' | 'modified' | 'size';
export function orderEntries(entries: Entry[], order: Order, descending: boolean) {
  return entries.toSorted((a, b) => {
    if (a.directory !== b.directory) return a.directory ? -1 : 1;
    const delta = order === 'size' ? (a.size ?? -1) - (b.size ?? -1)
      : order === 'modified' ? (Date.parse(a.modified ?? '') || 0) - (Date.parse(b.modified ?? '') || 0)
      : names.compare(a.name, b.name);
    return (descending ? -delta : delta) || names.compare(a.name, b.name);
  });
}

function invalid(): never {
  throw new ApiError(400, '保存先とパスを確認してください。', 'invalid_path');
}

export function segment(value: string) {
  if (!value || value !== value.trim() || /[\\/:*?"<>|\p{Cc}]/u.test(value) ||
      value.endsWith('.') || /^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)/i.test(value)) invalid();
  return value;
}

export function join(folder: string, name: string) {
  return folder ? `${folder.replace(/\/$/, '')}/${name}` : name;
}

export function parent(path: string) {
  const end = path.lastIndexOf('/');
  return end <= 0 ? (end === 0 ? '/' : '') : end === 2 && path[1] === ':' ? path.slice(0, 3) : path.slice(0, end);
}

function checked(path: string, host: boolean) {
  if (path.includes('\0') || path.includes('\\') || path.split('/').some(part => part === '..' || part === '.')) invalid();
  if (host ? path !== '__drives__' && !absolute.test(path) : absolute.test(path) || path.includes(':')) invalid();
  return path;
}

export function sourceRoot(source: Source) {
  switch (source.kind) {
    case 'user': return `_users/user_${source.id}`;
    case 'workspace': return `_projects/project_${source.id}`;
    case 'remote': return `remote://${source.profile}/${source.id}`;
    case 'storage': return `storage://${source.id}`;
    case 'root': case 'host': return '';
  }
}

export function address(source: Source, path: string) {
  const root = sourceRoot(source);
  return path ? join(root, checked(path, source.kind === 'host')) : root;
}

const systemRoots = new Map<string, Promise<string | undefined>>();
// The real folder behind a source. It is stable, so one lookup serves every copy.
export function systemRoot(source: Source): Promise<string | undefined> {
  if (source.kind === 'host' || source.kind === 'remote') return Promise.resolve(undefined);
  const key = source.kind + ':' + (source.kind === 'root' ? '' : source.id);
  let known = systemRoots.get(key);
  if (!known) {
    known = checkedApi<{ root?: string }>(query('/api/explorer/system-root', {
      kind: source.kind, ...(source.kind !== 'root' && { id: source.id }),
    })).then(reply => typeof reply.root === 'string' && reply.root ? reply.root : undefined)
      .catch(() => { systemRoots.delete(key); return undefined; });
    systemRoots.set(key, known);
  }
  return known;
}

// The full path on the server's file system, as Windows or the shell shows it.
export async function systemPath(source: Source, path: string) {
  const native = (value: string) => /^[A-Za-z]:|^\/\/|^\\\\/.test(value) ? value.replaceAll('/', '\\') : value;
  if (source.kind === 'host') return native(address(source, path));
  if (source.kind === 'remote') return address(source, path);
  const root = await systemRoot(source);
  if (!root) throw new ApiError(502, '実際のパスを取得できません。');
  const base = root.replace(/[\\/]+$/, '');
  return native(path ? base + '/' + path : root.replaceAll('\\', '/')).replace(/^([A-Za-z]:)$/, '$1\\');
}

export function scopedPath(source: Source, value: string) {
  const root = sourceRoot(source);
  const path = value.replaceAll('\\', '/');
  if (root && (path === root || path.startsWith(root + '/'))) {
    return checked(path.slice(root.length + 1), false);
  }
  if (source.kind !== 'host' && source.kind !== 'root' && /^(?:_projects|_users)(?:\/|$)/i.test(path)) invalid();
  return checked(path, source.kind === 'host');
}

export function locationFromRoute(route: Route, user?: WorkspaceUser): Location {
  const path = route.id?.replaceAll('\\', '/') ?? '';
  if (route.sub === 'open') {
    if (!path || path.endsWith('/')) invalid();
    // Resolve only inside the authorized namespace. Opening a link never
    // upgrades a relative reference into access to a host path.
    const resolved = locationFromRoute({section:'files',id:path},user);
    if (!resolved.path || /^(?:_projects|_users|__drives__)(?:\/|$)/.test(resolved.path)) invalid();
    return {...resolved, path:parent(resolved.path), file:resolved.path};
  }
  if (route.sub === 'records') {
    const parts = path.split('/');
    if (parts.length !== 2 || !parts.every(value => safeId.test(value))) invalid();
    return {source:{kind:'workspace',id:parts[0]!},path:''};
  }
  const project = projectPattern.exec(path);
  const mounted = /^storage:\/\/([\w-]+)(?:\/(.*))?$/.exec(path);
  const remote = /^remote:\/\/([\w-]+)\/([\w-]+)(?:\/(.*))?$/.exec(path);
  if (project?.[1] && (!route.sub || route.sub === 'workspace')) {
    return { source: { kind: 'workspace', id: project[1] }, path: checked(project[2] ?? '', false) };
  }
  if (mounted?.[1] && route.sub === 'storage') {
    return { source: { kind: 'storage', id: mounted[1] }, path: checked(mounted[2] ?? '', false) };
  }
  if (remote?.[1] && remote[2] && route.sub === 'remote') {
    return { source: { kind: 'remote', profile: remote[1], id: remote[2] }, path: checked(remote[3] ?? '', false) };
  }
  if (route.sub === 'root' && user?.role === 'admin') {
    return { source: { kind: 'root', id: 'workspace' }, path: checked(path, false) };
  }
  if (route.sub === 'host' && user?.role === 'admin') {
    return { source: { kind: 'host', id: 'computer' }, path: checked(path || '__drives__', true) };
  }
  if (route.sub && route.sub !== 'user') invalid();
  if (!user || !safeId.test(user.id)) invalid();
  const source: Source = { kind: 'user', id: user.id };
  return { source, path: scopedPath(source, path) };
}

export function query(path: string, params: Record<string, string | string[] | undefined>) {
  const values = new URLSearchParams();
  for (const [key, item] of Object.entries(params)) {
    if (Array.isArray(item)) for (const value of item) values.append(key, value);
    else if (item !== undefined) values.set(key, item);
  }
  return values.size ? `${path}?${values}` : path;
}

export function endpoint(source: Source, kind: string, path?: string, extra?: Record<string, string>) {
  const args = path === undefined ? extra ?? {} : { path, ...extra };
  switch (source.kind) {
    case 'workspace': {
      const action = kind === 'list' || kind === 'delete' ? '' : '/' + (kind === 'mkdir' ? 'folders' : kind);
      return query(`/api/projects/${source.id}/files${action}`, args);
    }
    case 'storage':
      return query(`/api/storage/roots/${source.id}/${kind === 'list' ? 'files' : kind}`, args);
    case 'remote':
      if (!externalFiles) return invalid();
      return query(`${externalFiles.base}/${encodeURIComponent(source.profile)}/workspace/${kind === 'list' ? 'files' : kind}`,
        { project_id: source.id, ...args });
    default:
      if (path !== undefined) args.path = address(source, path);
      return query('/api/explorer/' + kind, args);
  }
}

// Keep the private parameters out of DOM attributes, even while a ticket is pending.
export type MediaRequest = { endpoint: string; params: string };

function downloadRequest(source: Source, path: string): MediaRequest {
  const [target, params] = endpoint(source, 'download', path).split('?');
  if (!target || !params) return invalid();
  return {endpoint:target, params};
}

export function mediaRequest(source: Source, entry: Entry, preview = false): MediaRequest | undefined {
  const path = preview && entry.directory ? entry.preview : entry.path;
  if (!path || entry.recordTable) return;
  if (source.kind === 'storage' || source.kind === 'remote') {
    return preview ? undefined : downloadRequest(source, path);
  }
  const variant = !preview ? 'serve' : group(entry) === 'video' ? 'video-thumbnail' : 'image-thumbnail';
  const prefix = source.kind === 'host' ? '/api/filer/' : '/api/explorer/';
  const params = new URLSearchParams({path: address(source, path)});
  if (variant === 'image-thumbnail') params.set('size', '320');
  return {endpoint:prefix + (variant === 'serve' && source.kind === 'host' ? 'file' : variant), params:params.toString()};
}

async function ticketPath(media: MediaRequest, signal: AbortSignal) {
  const {ticket} = await checkedApi<{ticket:string}>('/api/explorer/media-ticket', {...json('POST',media),signal});
  signal.throwIfAborted();
  if (!ticket || !safeId.test(ticket)) return invalid();
  return query(media.endpoint, {ticket});
}

export async function mediaUrl(request: MediaRequest, signal: AbortSignal) {
  return apiUrl(await ticketPath(request, signal));
}

export function createMediaUrl(read: () => MediaRequest | undefined) {
  const [version, refresh] = createSignal(0);
  const request = createMemo(() => { version(); return read(); });
  const [result, setResult] = createSignal<{key:MediaRequest; url?:string}>();
  createEffect(request, key => {
    if (!key) return;
    const controller = new AbortController();
    void mediaUrl(key, controller.signal).then(url => setResult({key,url}), () => {
      if (!controller.signal.aborted) setResult({key});
    });
    return () => controller.abort();
  });
  const current = () => result()?.key === request() ? result() : undefined;
  return {
    url: () => current()?.url,
    failed: () => !!current() && !current()?.url,
    retry: () => refresh(value => value + 1),
  };
}

// Read the body as it arrives so progress is real received bytes, the
// same measured basis as upload progress.
export async function receiveBlob(response: Response, signal: AbortSignal,
  progress: (received: number, total: number) => void = () => {}) {
  const total = Number(response.headers.get('content-length')) || 0;
  if (!response.body) {
    const blob = await response.blob();
    progress(blob.size, total || blob.size);
    return blob;
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;
  for (;;) {
    signal.throwIfAborted();
    const { done, value } = await reader.read();
    if (done) break;
    if (value) {
      chunks.push(value);
      received += value.byteLength;
      progress(received, total);
    }
  }
  signal.throwIfAborted();
  return new Blob(chunks as BlobPart[], { type: response.headers.get('content-type') ?? '' });
}


// The route to the browser can cut one large response partway, so a prepared
// download is fetched in ranges and each failed range is retried smaller
// instead of losing the whole transfer. Servers without preparation answer
// with the payload itself and are received as before.
export async function receiveDownload(base: string, response: Response, signal: AbortSignal,
  progress: (received: number, total: number) => void = () => {}) {
  if (!(response.headers.get('content-type') ?? '').startsWith('application/json')) {
    return { blob: await receiveBlob(response, signal, progress), filename: undefined as string | undefined };
  }
  const prepared = await response.json().catch(() => ({})) as { ticket?: unknown; filename?: unknown; size?: unknown };
  if (typeof prepared.ticket !== 'string' || !safeId.test(prepared.ticket) ||
      typeof prepared.size !== 'number' || !Number.isInteger(prepared.size) || prepared.size < 0) {
    throw new ApiError(502, 'ダウンロードを取得できませんでした。');
  }
  const total = prepared.size;
  const url = base + '/' + encodeURIComponent(prepared.ticket);
  const parts: Blob[] = [];
  let offset = 0;
  let chunk = 2 * 1024 * 1024;
  let failures = 0;
  let type = '';
  try {
    while (offset < total) {
      signal.throwIfAborted();
      const end = Math.min(total, offset + chunk) - 1;
      try {
        const part = await request(url, {
          headers: { Range: `bytes=${offset}-${end}` }, timeoutMs: 0, signal,
        });
        const blob = await receiveBlob(part, signal,
          received => progress(offset + Math.min(received, end - offset + 1), total));
        if (blob.size !== end - offset + 1) throw new Error('short range');
        type = blob.type || type;
        parts.push(blob);
        offset += blob.size;
        failures = 0;
        chunk = Math.min(8 * 1024 * 1024, chunk * 2);
      } catch {
        signal.throwIfAborted();
        if (++failures > 16) {
          throw new ApiError(502, 'ダウンロードが中断されました。');
        }
        chunk = Math.max(256 * 1024, Math.floor(chunk / 2));
        await new Promise(resolve => setTimeout(resolve, Math.min(3000, 400 * failures)));
      }
    }
  } finally {
    void request(url, { method: 'DELETE', signal: AbortSignal.timeout(10000) }).catch(() => {});
  }
  progress(total, total);
  return {
    blob: new Blob(parts, { type }),
    filename: typeof prepared.filename === 'string' && prepared.filename ? prepared.filename : undefined,
  };
}

export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  try {
    link.download = filename;
    link.href = url;
    link.hidden = true;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
}

export async function download(source: Source, file: Entry, signal: AbortSignal,
  progress: (received: number, total: number) => void = () => {}) {
  const media = downloadRequest(source, file.path);
  const path = await ticketPath(media, signal);
  const response = await request(path + '&prepare_only=true', { signal, timeoutMs: 0 });
  const { blob } = await receiveDownload(media.endpoint, response, signal, progress).catch(reason => {
    signal.throwIfAborted();
    if (reason instanceof ApiError) throw reason;
    throw new ApiError(502, 'ダウンロードが中断されました。');
  });
  signal.throwIfAborted();
  saveBlob(blob, file.name);
}

export async function checkedApi<T>(path: string, init?: RequestOptions) {
  const result = await api<T & { success?: boolean; error?: string }>(path, init);
  if (result?.success === false) throw new ApiError(409, result.error || '操作を完了できませんでした。');
  return result;
}

// A container may accept children without itself being movable or deletable.
export function writableFolder(source: Source, path: string) {
  return source.kind !== 'root' || !/^(?:_users|_projects\/project_[^/]*|\.aoitalk)(?:\/|$)/i.test(path);
}

export function mutableEntry(source: Source, path: string) {
  return writableFolder(source, path) && (source.kind !== 'root' ||
    !!path && !/^_(?:projects|apps|docs|app_artifacts|app_instances)$/i.test(path));
}

// A project file reached through the workspace root still saves through
// the project API (quota and locking live there); the generic explorer
// writer rejects project paths. Return its project-relative location.
export function rootProjectPath(path: string): { id: string; path: string } | undefined {
  const match = /^_projects\/project_([^/]+)(?:\/(.*))?$/i.exec(path);
  return match?.[1] ? { id: match[1], path: match[2] ?? '' } : undefined;
}

// Whether the text editor may edit this entry. This is a permission, not
// the list's transient busy/online state: a download, a listing refresh
// or a momentary offline flip must not lock an open editor. The root
// view is special because its folder grant is read-only inside the
// managed namespaces, while the editor save routes are not: a project
// file saves through the project API and the owner's own user file
// through the generic writer. Another user's file stays read-only.
export function editorWritable(source: Source, path: string, actorId: string, grantWrite: boolean) {
  if (source.kind !== 'root') return grantWrite && mutableEntry(source, path);
  const parts = path.split('/').filter(Boolean);
  const [namespace, child] = parts;
  if (!namespace || namespace.toLowerCase() === '.aoitalk') return false;
  if (parts.length === 1) {
    return !['_projects', '_users', '_apps', '_docs', '_app_instances', '_app_artifacts']
      .includes(namespace.toLowerCase());
  }
  if (namespace.toLowerCase() === '_users') {
    return parts.length >= 3 && child === 'user_' + actorId;
  }
  if (namespace.toLowerCase() === '_projects' && child?.toLowerCase().startsWith('project_')) {
    return parts.length >= 3;
  }
  return true;
}

export async function access(source: Source, signal: AbortSignal, path = ''): Promise<Access> {
  if (source.kind === 'workspace') {
    const [project, result] = await Promise.all([
      checkedApi<Project>(`/api/projects/${source.id}`, { signal }),
      checkedApi<{ permissions: { read: boolean; write: boolean; delete: boolean } }>(
        `/api/projects/${source.id}/storage-path`, { signal }),
    ]);
    if (project.id !== source.id || result.permissions?.read !== true) throw new ApiError(403, 'プロジェクトへのアクセス権がありません。');
    return { title: project.name, write: result.permissions.write === true,
      remove: result.permissions.delete === true, ...(project.space_id && { space: project.space_id }) };
  }
  if (source.kind === 'storage') {
    const root = await checkedApi<Root>(endpoint(source, 'status'), { signal });
    if (root.id !== source.id || !root.enabled || root.status !== 'online') {
      throw new ApiError(503, 'ストレージは接続されていません。');
    }
    const write = root.can_write === true && !root.read_only;
    return { title: root.name, write, remove: write };
  }
  if (source.kind === 'root') {
    const write = writableFolder(source, path);
    return { title: 'ワークスペース', write, remove: write };
  }
  if (source.kind === 'remote') return { title: 'リモート', write: false, remove: false };
  return { title: source.kind === 'host' ? 'サーバー' : 'マイファイル', write: true, remove: true };
}

type WireEntry = {
  name: string; path: string; kind?: string; is_directory?: boolean; item_count?: number;
  modified_at?: string; size?: number; size_bytes?: number; preview_path?: string; is_shortcut?: boolean;
  virtual_kind?: string; record_table_id?: string; matches?: {text: string}[];
};
type Listing = {
  directories?: WireEntry[]; files?: WireEntry[]; entries?: WireEntry[]; results?: WireEntry[];
  can_go_up?: boolean; parent_path?: string | null; current_path?: string; path?: string; truncated?: boolean;
};

function row(source: Source, item: WireEntry, directory: boolean): Entry {
  const size = item.size_bytes ?? item.size;
  const path = scopedPath(source, item.path);
  return {
    name: item.name, path, directory, shortcut: !!item.is_shortcut,
    ...(typeof size === 'number' && { size }),
    ...(typeof item.item_count === 'number' && { count: item.item_count }),
    ...(item.modified_at && { modified: item.modified_at }),
    ...(item.preview_path && { preview: scopedPath(source, item.preview_path) }),
    ...(item.virtual_kind === 'record_table' && item.record_table_id && { recordTable: item.record_table_id }),
    ...(item.matches?.[0]?.text && { snippet: item.matches[0].text }),
  };
}

export async function read<T>(source: Source, url: string, signal: AbortSignal) {
  if (source.kind !== 'remote') return checkedApi<T>(url, { signal });
  const result = await checkedApi<{ data: T }>(url, { signal });
  return result.data;
}

export async function list(location: Location, signal: AbortSignal, search?: Search, shallow = false): Promise<Folder> {
  const { source, path } = location;
  let url = endpoint(source, 'list', path, shallow ? { details: '0' } : undefined);
  if (search?.q && source.kind !== 'storage') {
    const args = { q: search.q, limit: '200' };
    if (source.kind === 'remote') url = endpoint(source, 'search', path, args);
    else {
      url = query('/api/explorer/search', {
        ...args, mode: search.mode, root: address(source, path), regex: search.regex ? 'true' : undefined,
      });
    }
  }
  const raw = await read<Listing>(source, url, signal);
  if (search?.q && source.kind !== 'storage') {
    if (!Array.isArray(raw.results)) throw new ApiError(502, '検索結果を読み取れません。');
    return { entries: raw.results.map(item => row(source, item, item.kind === 'directory')),
      parent: path, truncated: !!raw.truncated };
  }
  const up = raw.parent_path;
  const hasParent = source.kind === 'storage' ? up != null : raw.can_go_up === true;
  // Containers above a scoped root are separate authorities. Follow only an
  // explicit server parent and require an administrator again at navigation.
  const exit = raw.can_go_up && !path && (
    source.kind === 'user' && up === '_users' || source.kind === 'workspace' && up === '_projects'
  ) ? { kind: 'root' as const, path: up! } :
    raw.can_go_up && source.kind === 'root' && !path && up && absolute.test(up)
      ? { kind: 'host' as const, path: checked(up, true) } : undefined;
  const parentPath = hasParent && up != null && (path || source.kind === 'host') ? scopedPath(source, up) : null;
  if (source.kind === 'storage' && raw.entries) {
    return { entries: raw.entries.map(item => row(source, item, item.is_directory === true)),
      parent: parentPath, truncated: !!raw.truncated };
  }
  if (!Array.isArray(raw.directories) || !Array.isArray(raw.files)) throw new ApiError(502, 'フォルダの内容を読み取れません。');
  // A directory shortcut may point outside this source. Do not promote it to admin access.
  const directories = raw.directories.filter(item => !item.is_shortcut || source.kind === 'host' || !absolute.test(item.path));
  return { entries: [...directories.map(item => row(source, item, true)), ...raw.files.map(item => row(source, item, false))],
    parent: parentPath, ...(exit && {exit}), truncated: !!raw.truncated || directories.length !== raw.directories.length };
}

export function mutate<T>(source: Source, action: string, body: unknown, signal: AbortSignal) {
  return checkedApi<T>(endpoint(source, action), { ...json('POST', body), signal });
}

export function wirePath(source: Source, path: string) {
  return source.kind === 'user' ? address(source, path) : checked(path, source.kind === 'host');
}
