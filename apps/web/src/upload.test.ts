import { afterEach, expect, test, vi } from 'vitest';
import { draftFilesError, upload } from './features/chat/conversation';
import { uploadFile } from './features/files/mutations';
import { mockUploadRequests } from './mockUploadRequests';
import { sendFile } from './upload';

const chunk = 32 * 1024 ** 2;

function largeFile(size: number) {
  const file = new File([], '記録.mp4', { type: 'video/mp4' });
  Object.defineProperty(file, 'size', {value:size});
  vi.spyOn(file,'slice').mockImplementation((start = 0, end = size) =>
    Object.defineProperty(new Blob(), 'size', {value: Math.min(size, end) - start}));
  return file;
}

function setup() {
  mockUploadRequests();
  const call = vi.fn<typeof fetch>();
  vi.stubGlobal('fetch', call);
  return call;
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('分割送信の境界値はmultipart 1回で送り、ファイル名と相対パスを保つ', async () => {
  const call = setup().mockResolvedValueOnce(Response.json({}));
  const file = largeFile(chunk);
  await sendFile('/api/explorer/upload', file, { relative: '資料/' + file.name });
  expect(call).toHaveBeenCalledExactlyOnceWith('/api/explorer/upload', expect.objectContaining({method:'POST'}));
  const body = call.mock.calls[0]?.[1]?.body as FormData;
  expect(body.get('file')).toBe(file);
  expect(body.get('relative_path')).toBe('資料/' + file.name);
  expect(file.slice).not.toHaveBeenCalled();
});

test('分割送信は切断後に同じ位置から再送し、409の受信位置に合わせて最後まで送る', async () => {
  const file = largeFile(2 * chunk + 16);
  expect(draftFilesError([file,file])).toBe('');
  const call = setup().mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(Response.json({received:128}, {status:409}))
    .mockResolvedValueOnce(Response.json({received:chunk + 128}))
    .mockResolvedValueOnce(Response.json({received:file.size}, {status:409}))
    .mockResolvedValueOnce(Response.json({path:'記録.mp4'}));
  const progress = vi.fn();
  const saved = await upload(file, 'p', new AbortController().signal, progress);
  expect(saved.path).toBe('_projects/project_p/記録.mp4');
  const body = call.mock.calls[4]?.[1]?.body as FormData;
  const id = body.get('upload_id');
  expect(id).toMatch(/^[0-9a-f-]{36}$/);
  expect(body.get('file')).toBeNull();
  expect(body.get('name')).toBe(file.name);
  expect(body.get('content_type')).toBe(file.type);
  expect(call.mock.calls[4]?.[0]).toBe('/api/projects/p/files/upload');
  for (const [i, offset] of [0,0,128,chunk + 128].entries()) {
    const [url, init] = call.mock.calls[i]!;
    expect(url).toBe(`/api/uploads/${id}?offset=${offset}&total=${file.size}`);
    expect(init?.method).toBe('PUT');
    expect(init?.body).toHaveProperty('size', Math.min(file.size - offset,chunk));
    expect(new Headers(init?.headers).get('Content-Type')).toBe('application/octet-stream');
  }
  expect(progress).toHaveBeenCalledWith(50);
  expect(progress).toHaveBeenLastCalledWith(100);
});

test('分割送信の途中で中断すると同じ保存先の一時ファイルだけを取り消す', async () => {
  const abort = new AbortController();
  const call = setup().mockImplementationOnce(async () => {
    abort.abort();
    return Response.json({received:chunk});
  }).mockResolvedValueOnce(new Response(null, {status:204}));
  await expect(sendFile('/api/docs/nodes/a/album-media',largeFile(chunk+1),{
    signal:abort.signal,destination:{album:'true'},
  })).rejects.toMatchObject({name:'AbortError'});
  const first = String(call.mock.calls[0]?.[0]);
  expect(first).toContain('?album=true&');
  expect(call).toHaveBeenCalledTimes(2);
  expect(call.mock.calls[1]?.[0]).toBe(first.split('&')[0]);
  expect(call.mock.calls[1]?.[1]?.method).toBe('DELETE');
});

test('分割送信の確定が失敗してもPOSTを繰り返さない', async () => {
  const call = setup().mockResolvedValueOnce(Response.json({received:chunk}))
    .mockResolvedValueOnce(Response.json({received:chunk+1}))
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(new Response(null, {status:204}));
  await expect(sendFile('/api/user/attachments', largeFile(chunk+1))).rejects.toMatchObject({status:0});
  expect(call.mock.calls.map(([,init]) => init?.method)).toEqual(['PUT','PUT','POST','DELETE']);
});


test('ホストのドライブへの転送と取消では保存先をURLに含めない', async () => {
  const call = setup().mockResolvedValueOnce(Response.json({}, {status:403}))
    .mockResolvedValueOnce(new Response(null, {status:204}));
  const path = 'E:/資料/新着';
  await expect(uploadFile({source:{kind:'host',id:'computer'},path}, {file:largeFile(chunk+1)},
    new AbortController().signal, false)).rejects.toMatchObject({status:403});
  expect(call.mock.calls.map(([,init]) => init?.method)).toEqual(['PUT','DELETE']);
  for (const [url,init] of call.mock.calls) {
    expect(String(url)).not.toContain(encodeURIComponent(path));
    expect(new Headers(init?.headers).get('X-AoiTalk-Upload-Folder')).toBe(encodeURIComponent(path));
  }
});
