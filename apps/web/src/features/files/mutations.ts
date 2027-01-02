import { sendFile } from '../../upload';
import { ApiError, json, request } from '../../platform';
import {
  checkedApi, endpoint, join, mutate, parent, read, receiveDownload, rootProjectPath, saveBlob, scopedPath, segment, wirePath,
  type Entry, type Location, type Source,
} from './locations';

export interface Upload {
  file: File;
  relative?: string;
}

export async function uploadFile(location: Location, upload: Upload, signal: AbortSignal, overwrite: boolean,
  progress: (count: number) => void = () => {}) {
  // An image inserted into a project file opened from the workspace
  // root uploads through the project API, like its save does.
  const project = location.source.kind === 'root' ? rootProjectPath(location.path) : undefined;
  if (project) {
    location = { source: { kind: 'workspace', id: project.id }, path: project.path };
  }
  const { source, path } = location;
  if (source.kind === 'remote') throw new ApiError(403, 'リモートは読み取り専用です。');
  // A directory exposed as a File may report zero bytes but fail on read.
  if (!upload.file.size) {
    try { await upload.file.arrayBuffer(); }
    catch { throw new ApiError(400, 'ファイルを読み取れません。'); }
  }
  let relative: string | undefined;
  const filename = segment(upload.file.name);
  let folder = path;
  if (upload.relative) {
    const parts = upload.relative.split('/').map(segment);
    if (parts.pop() !== filename) throw new ApiError(400, 'ファイル名が一致しません。');
    if (source.kind === 'workspace') folder = join(folder, parts.join('/'));
    else relative = upload.relative;
  }
  const params = overwrite ? { overwrite: 'true' } : undefined;
  const result = await sendFile<Created>(endpoint(source, 'upload', folder, params), upload.file, {
    signal, progress, ...(relative && { relative }),
    ...(source.kind === 'storage' && { destination: { root_id: source.id } }),
    ...(source.kind === 'host' && { destination: { folder } }),
  });
  if (!result || (result.size_bytes !== undefined && result.size_bytes !== upload.file.size)) {
    throw new ApiError(502, '転送したサイズを確認できません。');
  }
  return result;
}

export async function uploadPhoto(album: string, file: File, signal: AbortSignal,
  progress: (count: number) => void = () => {}) {
  if (file.type && !file.type.startsWith('image/') && file.type !== 'video/mp4') {
    throw new ApiError(415, '画像またはMP4動画を選んでください。');
  }
  return sendFile<{ duplicate: boolean }>(`/api/docs/nodes/${encodeURIComponent(album)}/album-media`, file, {
    signal, progress, destination: { album: 'true' },
  });
}

type Created = { name?: string; path: string; size_bytes?: number; modified_at?: string };

export async function mkdir({ source, path }: Location, name: string, signal: AbortSignal) {
  if (source.kind === 'storage') return mutate<Created>(source, 'directories', { path: join(path, segment(name)) }, signal);
  return mutate<Created>(source, 'mkdir', { name: segment(name), path: wirePath(source, path) }, signal);
}

export async function createText({ source, path }: Location, name: string, signal: AbortSignal) {
  if (source.kind === 'storage') {
    return checkedApi<Created>(endpoint(source, 'text'), {
      ...json('PUT', { path: join(path, segment(name)), content: '', etag: null }), signal,
    });
  }
  // The old save endpoint creates OR replaces. A new file must use no-replace publication.
  return uploadFile({ source, path }, { file: new File([], segment(name), { type: 'text/plain' }) }, signal, false);
}

export type TextFile = {
  content: string; modified_at?: string; encoding?: string; converted?: boolean; editable?: boolean; etag?: string; truncated?: boolean;
};

export async function readText(source: Source, entry: Entry, signal: AbortSignal) {
  const data = await read<TextFile>(source, endpoint(source, source.kind === 'storage' ? 'text' : 'content', entry.path), signal);
  if (typeof data.content !== 'string') throw new ApiError(502, '本文を読み取れません。');
  return data;
}

export function canEditText(source: Source, file?: TextFile) {
  if (!file || source.kind === 'remote' || file.converted || file.truncated || !file.etag) return false;
  return source.kind === 'storage' || (file.editable === true && /^[a-f0-9]{64}$/.test(file.etag));
}

export async function saveText(source: Source, entry: Entry, base: TextFile, content: string, signal: AbortSignal) {
  if (!canEditText(source, base)) throw new ApiError(403, 'このファイルは読み取り専用です。');
  // A project file opened from the workspace root saves through the
  // project API; the generic explorer writer rejects project paths.
  const project = source.kind === 'root' ? rootProjectPath(entry.path) : undefined;
  if (project && project.path) {
    source = { kind: 'workspace', id: project.id };
    entry = { ...entry, path: project.path };
  }
  const action = source.kind === 'storage' ? 'text' : source.kind === 'workspace' ? 'content' : 'save';
  const path = source.kind === 'storage' ? entry.path : wirePath(source, entry.path);
  try {
    return await checkedApi<{etag?:string}>(endpoint(source, action), {
      ...json('PUT', { path, content, etag: base.etag }), signal,
    });
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) {
      throw new ApiError(409, '別の変更があります。');
    }
    throw reason;
  }
}

export type Undo = { label: string; redo?: (signal: AbortSignal) => Promise<Undo | undefined>; apply: (signal: AbortSignal) => Promise<unknown> };

export async function rename(source: Source, path: string, name: string, signal: AbortSignal) {
  if (source.kind === 'storage') return mutate(source, 'move', { source: path, destination: join(parent(path), segment(name)) }, signal);
  return mutate(source, 'rename', { path: wirePath(source, path), new_name: segment(name) }, signal);
}

export async function transfer(source: Source, item: Entry, folder: string, copy: boolean,
  overwrite: boolean, signal: AbortSignal): Promise<Undo | undefined> {
  if (!copy && folder === parent(item.path)) throw new ApiError(409, '現在と別のフォルダを選んでください。');
  if (item.directory && (folder === item.path || folder.startsWith(item.path + '/'))) {
    throw new ApiError(409, '自分自身や配下のフォルダには移動・コピーできません。');
  }
  if (source.kind === 'storage') {
    if (copy) throw new ApiError(400, 'このストレージはコピーに対応していません。');
    const destination = join(folder, item.name);
    await mutate(source, 'move', { source: item.path, destination }, signal);
    return {
      label: item.name + ' の移動',
      redo: next => transfer(source, item, folder, false, false, next),
      apply: next => mutate(source, 'move', { source: destination, destination: item.path }, next),
    };
  }
  const result = await mutate<{ new_path: string; undoable?: boolean; overwrote_existing?: boolean }>(
    source, copy ? 'copy' : 'move', {
      src: wirePath(source, item.path), dest: wirePath(source, folder), ...(overwrite && { overwrite: true }),
    }, signal);
  if (!copy && result.new_path && !result.overwrote_existing && result.undoable !== false && !overwrite) {
    return {
      label: item.name + ' の移動',
      redo: next => transfer(source, item, folder, false, false, next),
      apply: next => mutate(source, 'move', { src: wirePath(source, scopedPath(source, result.new_path)),
        dest: wirePath(source, parent(item.path)) }, next),
    };
  }
}

export async function remove(source: Source, item: Entry, signal: AbortSignal): Promise<Undo | undefined> {
  if (source.kind === 'storage') {
    const result = await mutate<{ trash_id: string }>(source, 'trash', { path: item.path }, signal);
    if (result.trash_id) return {
      label: item.name + ' の削除',
      apply: next => checkedApi(endpoint(source, `trash/${encodeURIComponent(result.trash_id)}/restore`),
        { method: 'POST', signal: next }),
    };
    return;
  }
  const result = await checkedApi<{ trash?: { token: string } | null }>(endpoint(source, 'delete', item.path),
    { method: 'DELETE', signal });
  const token = result.trash?.token;
  if (token) return { label: item.name + ' の削除', apply: next => mutate(source, 'restore', { token }, next) };
}

export async function archive({ source, path }: Location, entries: Entry[], extract: boolean, signal: AbortSignal) {
  return mutate(source, extract ? 'extract' : 'archive', {
    paths: entries.map(item => wirePath(source, item.path)), dest: wirePath(source, path),
  }, signal);
}

// The server builds the ZIP and keeps it under a ticket; the page fetches
// it in ranges so a cut response is retried smaller instead of failing the
// whole download. Progress is measured from the received bytes.
export async function downloadBatch(source: Source, items: Entry[], signal: AbortSignal,
  progress: (received: number, total: number) => void = () => {}) {
  const base = endpoint(source, 'download');
  const response = await request(base, {
    ...json('POST', { paths: items.map(item => wirePath(source, item.path)), prepare_only: true }),
    timeoutMs: 0, signal,
  });
  const { blob: archive, filename } = await receiveDownload(base, response, signal, progress).catch(reason => {
    signal.throwIfAborted();
    if (reason instanceof ApiError) throw reason;
    throw new ApiError(502, 'ダウンロードが中断されました。');
  });
  signal.throwIfAborted();
  if (!archive.size || archive.type.startsWith('application/json') || archive.type.startsWith('text/')) {
    throw new ApiError(502, 'ZIPファイルを取得できませんでした。');
  }
  saveBlob(archive, filename || 'Files.zip');
}
