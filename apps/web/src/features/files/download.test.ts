import { afterEach, expect, test, vi } from 'vitest';
import { downloadBatch } from './mutations';
import { download } from './locations';

const source = { kind: 'user', id: 'ann' } as const;
const items = ['あ.txt', 'b & c.txt'].map(name => ({ name, path: name, directory: false, shortcut: false }));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('複数選択は保存先を尋ねず認可付きの一括POSTから一度だけダウンロードする', async () => {
  const picker = vi.fn();
  vi.stubGlobal('showSaveFilePicker', picker);
  const ranges: string[] = [];
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    if (init.method === 'POST') return Response.json({ ticket: 't1', filename: 'Files.zip', size: 2 });
    if (init.method === 'DELETE') return new Response(null, { status: 204 });
    ranges.push(new Headers(init.headers).get('Range')!);
    if (ranges.length === 1) throw new TypeError('network cut');
    return new Response('PK', { status: 206, headers: { 'Content-Type': 'application/zip', 'Content-Length': '2' } });
  });
  vi.stubGlobal('fetch', fetch);
  const revoke = vi.fn();
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:archive';
    static override revokeObjectURL = revoke;
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.isConnected).toBe(true);
    expect(this.href).toBe('blob:archive');
    expect(this.download).toBe('Files.zip');
  });
  vi.useFakeTimers();
  const progress = vi.fn();
  const done = downloadBatch(source, items, new AbortController().signal, progress);
  await vi.advanceTimersByTimeAsync(1000);
  await done;
  expect(progress).toHaveBeenLastCalledWith(2, 2);
  expect(picker).not.toHaveBeenCalled();
  expect(fetch.mock.calls[0]?.[0]).toMatch(/\/api\/explorer\/download$/);
  expect(fetch.mock.calls[0]?.[1]).toMatchObject({
    method: 'POST', credentials: 'same-origin',
    body: JSON.stringify({ paths: items.map(item => '_users/user_ann/' + item.name), prepare_only: true }),
  });
  expect(ranges).toEqual(['bytes=0-1', 'bytes=0-1']);
  expect(click).toHaveBeenCalledOnce();
  expect(document.querySelector('a[download]')).toBeNull();
  vi.advanceTimersByTime(30000);
  expect(revoke).toHaveBeenCalledWith('blob:archive');
});

test('権限拒否や空の応答をZIPとして保存しない', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({}, { status: 403 }))
    .mockResolvedValueOnce(new Response(null)));
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click');
  for (const status of [403, 502]) {
    await expect(downloadBatch(source, items, new AbortController().signal)).rejects.toMatchObject({ status });
  }
  expect(click).not.toHaveBeenCalled();
});

test('単体はチケット経由で受信バイトを測りながら保存する', async () => {
  const fetch = vi.fn(async (url: string) => url === '/api/explorer/media-ticket'
    ? Response.json({ ticket: 'opaque' })
    : new Response('hello', { headers: { 'Content-Type': 'text/plain', 'Content-Length': '5' } }));
  vi.stubGlobal('fetch', fetch);
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:file';
    static override revokeObjectURL = () => {};
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.href).toBe('blob:file');
    expect(this.download).toBe('a.txt');
  });
  const progress = vi.fn();
  await download(source, { name: 'a.txt', path: 'a.txt', directory: false, shortcut: false, size: 5 },
    new AbortController().signal, progress);
  expect(fetch.mock.calls[1]?.[0]).toBe('/api/explorer/download?ticket=opaque&prepare_only=true');
  expect(progress).toHaveBeenLastCalledWith(5, 5);
  expect(click).toHaveBeenCalledOnce();
  expect(document.querySelector('a[download]')).toBeNull();
});
