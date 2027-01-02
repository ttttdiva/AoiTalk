import { api, ApiError, sessionSignal } from './platform';
import { stableId } from './stableId';

const CHUNK = 32 * 1024 ** 2;

type Options = {
  signal?: AbortSignal;
  relative?: string;
  destination?: { root_id: string } | { album: 'true' } | { folder: string };
  progress?: (bytes: number, percent: number) => void;
};

async function sendChunks(file: File, url: string, headers: Record<string,string>, signal: AbortSignal,
  report: (bytes: number) => void) {
  let offset = 0;
  let retries = 0;
  while (offset < file.size) {
    signal.throwIfAborted();
    const start = offset;
    const body = file.slice(start, start + CHUNK);
    try {
      const reply = await api<{ received: number }>(url + 'offset=' + start + '&total=' + file.size, {
        method: 'PUT', headers: { ...headers, 'Content-Type': 'application/octet-stream' }, body, signal, timeoutMs: 0,
        onUploadProgress: loaded => report(start + loaded),
      });
      if (reply?.received !== start + body.size) throw new ApiError(409, '受信位置を確認できません。');
      offset = reply.received;
      retries = 0;
    } catch (error) {
      signal.throwIfAborted();
      if (!(error instanceof ApiError) || retries >= 3) throw error;
      // A lost reply can mean the entire chunk (or only a prefix) reached disk.
      if (error.status === 409 && error.received !== undefined && error.received >= 0 && error.received <= file.size) {
        offset = error.received;
      } else if (error.status === 0 || error.status === 408 || error.status >= 500) {
        await new Promise(resolve => setTimeout(resolve, 250 * 2 ** retries));
      } else throw error;
      retries++;
    }
    report(offset);
  }
}

/** Only PUT is replayable. A lost POST reply may already have published the file. */
export async function sendFile<T>(path: string, file: File, options: Options = {}) {
  const account = sessionSignal();
  const signal = options.signal ? AbortSignal.any([account, options.signal]) : account;
  signal.throwIfAborted();
  const form = new FormData();
  if (options.relative) form.set('relative_path', options.relative);
  const report = (bytes: number) => {
    const sent = Math.min(bytes, file.size * 0.99);
    options.progress?.(sent, file.size ? Math.floor(sent * 100 / file.size) : 0);
  };
  report(0);
  const id = file.size > CHUNK ? stableId() : undefined;
  const { destination } = options;
  const headers: Record<string,string> = {};
  let query = '';
  if (destination && 'folder' in destination) {
    headers['X-AoiTalk-Upload-Folder'] = encodeURIComponent(destination.folder);
  } else if (destination) query = '?' + new URLSearchParams(destination);
  const url = '/api/uploads/' + id + query;
  try {
    if (id) {
      await sendChunks(file, url + (query ? '&' : '?'), headers, signal, report);
      form.set('upload_id', id);
      form.set('name', file.name);
      if (file.type) form.set('content_type', file.type);
    } else {
      form.set('file', file);
    }
    signal.throwIfAborted();
    const result = await api<T & { success?: boolean; error?: string }>(path, {
      method: 'POST', body: form, signal,
      ...(file.size && { timeoutMs: 0 }),
      ...(!id && file.size && options.progress && {
        onUploadProgress: (loaded, total) => { if (total > 0) report(loaded / total * file.size); },
      }),
    });
    if (result?.success === false) throw new ApiError(409, result.error || '操作を完了できませんでした。');
    options.progress?.(file.size, 100);
    return result;
  } catch (error) {
    if (id && !account.aborted) void api(url, { method: 'DELETE', headers, signal: account }).catch(() => {});
    throw error;
  }
}
