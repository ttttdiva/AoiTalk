import { afterEach, expect, test, vi } from 'vitest';
import { api, apiUrl, invalidateRequests, json, request, wsUrl } from './platform';

afterEach(() => {
  invalidateRequests();
  history.replaceState(null,'','/');
  vi.unstubAllGlobals();
});

test.each(['','/at'])('認証は %s 内に限定しHTTPSではWSSを使う', async prefix => {
  history.replaceState(null,'',prefix+'/#/chat');
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ok:true}));
  vi.stubGlobal('fetch',caller);
  expect(wsUrl('/ws?session_id=a')).toBe(location.origin.replace(/^http/,'ws')+prefix+'/ws?session_id=a');
  expect(await api('/api/config',json('POST',{}))).toEqual({ok:true});
  const [url, init] = caller.mock.calls[0]!;
  expect(url).toBe(prefix+'/api/config');
  expect(init?.mode).toBe('same-origin');
  expect(init?.credentials).toBe('same-origin');
  expect(init?.redirect).toBe('error');
  expect(new Headers(init?.headers).get('X-AoiTalk-Client')).toBe('workspace');
});

test('タスク保存エラーの理由とコードを保持する', async()=>{
  const detail = {code:'invalid_task',detail:'アーカイブ済みのタスクは移動できません。'};
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(Response.json({detail},{status:400})));
  await expect(api('/api/tasks/operations/id',json('PUT',{}))).rejects.toMatchObject({
    status:400,code:detail.code,message:detail.detail,
  });
});

test('外部URL・二重接頭辞・アプリ外のURLを受理しない', () => {
  for (const url of ['https://example.net/api/data','//example.net','/at/api/auth','/api/../separate','/api/%2e%2e/file','/api/x#bad']) {
    expect(() => apiUrl(url)).toThrow();
  }
});

test('認証境界を越える遅延受信を捨てる。リクエストは再送しない', async()=>{
  const response = Promise.withResolvers<Response>();
  const caller = vi.fn<typeof fetch>().mockReturnValueOnce(response.promise);
  vi.stubGlobal('fetch',caller);
  const previous = request('/api/settings');
  invalidateRequests();
  response.resolve(Response.json({secret:true}));
  await expect(previous).rejects.toMatchObject({name:'AbortError'});
  expect(caller).toHaveBeenCalledTimes(1);
});
