import { createSignal } from 'solid-js';
import { render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { api, ApiError, invalidateRequests, json } from '../../platform';
import * as copyFeedback from '../../shell/copyFeedback';
import { History, createHistory, field } from './settingHistory';
import { createAutosave } from './autosave';

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  invalidateRequests();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function editor(write: () => Promise<void>, key = 'notifications') {
  let save!: ReturnType<typeof createAutosave>;
  const page = render(() => {
    save = createAutosave(write, key);
    return <div />;
  });
  return { save, unmount: page.unmount };
}

const offline = new ApiError(503, '一時停止中');

test('移動時に未送信の編集を保存し、一時停止中でも同じセッションで再試行する', async () => {
  const write = vi.fn().mockRejectedValueOnce(offline).mockResolvedValue(undefined);
  const first = editor(write);
  first.save.change();
  first.unmount();
  expect(write).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(100);
  editor(vi.fn()); // 開き直しただけでは再試行を取り消さない
  await vi.advanceTimersByTimeAsync(1600);
  expect(write).toHaveBeenCalledTimes(2);
  expect(first.save.pending()).toBe(false);
});

test('新しい画面で編集した項目だけ、以前の画面の再試行を取り消す', async () => {
  const old = vi.fn().mockRejectedValue(offline);
  const other = vi.fn().mockRejectedValueOnce(offline).mockResolvedValue(undefined);
  const first = editor(old);
  const memory = editor(other, 'memory');
  first.save.change(true);
  memory.save.change(true);
  await vi.advanceTimersByTimeAsync(10);
  first.unmount();
  memory.unmount();
  const next = vi.fn().mockResolvedValue(undefined);
  editor(next).save.change(true);
  await vi.advanceTimersByTimeAsync(15_000);
  expect(old).toHaveBeenCalledTimes(1);
  expect(first.save.pending()).toBe(false);
  expect(other).toHaveBeenCalledTimes(2);
  expect(next).toHaveBeenCalledTimes(1);
});

test('別画面で同じ設定を変更した場合、先行する書き込みを待って最新値を送る', async () => {
  let finish!: () => void;
  const old = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
  const first = editor(old);
  first.save.change(true);
  await Promise.resolve();
  first.save.change();
  first.unmount();
  const write = vi.fn().mockResolvedValue(undefined);
  const next = editor(write);
  next.save.change(true);
  await vi.advanceTimersByTimeAsync(500);
  expect(write).not.toHaveBeenCalled();
  finish();
  expect(await next.save.flush()).toBe(true);
  expect(write).toHaveBeenCalledTimes(1);
  expect(old).toHaveBeenCalledTimes(1);
});

test('書き込み中に編集後すぐ離れても古い値の入力エラーで新しい編集を失わない', async () => {
  let fail!: (reason: ApiError) => void;
  const write = vi.fn().mockImplementationOnce(() => new Promise<void>((_, reject) => { fail = reject; }))
    .mockResolvedValue(undefined);
  const first = editor(write);
  first.save.change(true);
  await Promise.resolve();
  first.save.change();
  first.unmount();
  fail(new ApiError(400, '入力エラー'));
  await vi.advanceTimersByTimeAsync(10);
  expect(write).toHaveBeenCalledTimes(2);
  expect(first.save.pending()).toBe(false);
});

test('セッション切替後に古い画面の再試行や保留した入力を送信しない', async () => {
  const write = vi.fn().mockRejectedValue(offline);
  const first = editor(write);
  first.save.change(true);
  await vi.advanceTimersByTimeAsync(10);
  first.unmount();
  const queued = vi.fn();
  editor(queued, 'memory').save.change();
  invalidateRequests();
  const next = vi.fn().mockResolvedValue(undefined);
  editor(next).save.change(true);
  await vi.advanceTimersByTimeAsync(15_000);
  expect(write).toHaveBeenCalledTimes(1);
  expect(first.save.pending()).toBe(false);
  expect(queued).not.toHaveBeenCalled();
  expect(next).toHaveBeenCalledTimes(1);
});

test('再試行上限で保留と予告を解消し、手動で保存し直せる', async () => {
  const write = vi.fn().mockRejectedValue(offline);
  const { save } = editor(write);
  save.change(true);
  await vi.advanceTimersByTimeAsync(15_000);
  flush();
  expect(write).toHaveBeenCalledTimes(4);
  expect(save.pending()).toBe(false);
  expect(save.error()).not.toContain('自動で再試行');
  expect(save.state()).toBe('!');
  write.mockResolvedValue(undefined);
  save.retry();
  await save.flush();
  flush();
  expect(save.error()).toBe('');
  expect(save.state()).toBe('✓');
});

test('IME変換中にページを離れても未確定の入力を破棄せず送信する', async () => {
  const write = vi.fn().mockResolvedValue(undefined);
  const first = editor(write, 'ime-test');
  first.save.onCompositionStart();
  first.save.change();
  expect(write).not.toHaveBeenCalled();
  first.unmount();
  await vi.advanceTimersByTimeAsync(10);
  expect(write).toHaveBeenCalledTimes(1);
  expect(first.save.pending()).toBe(false);
});

test('409競合時は conflict と blocked を示し、再読み込み前の誤上書きを防ぐ', async () => {
  const write = vi.fn().mockRejectedValueOnce(new ApiError(409, 'conflict'));
  const { save } = editor(write, 'conflict-test');
  save.change(true);
  await vi.advanceTimersByTimeAsync(10);
  flush();
  expect(save.conflict()).toBe(true);
  expect(save.blocked()).toBe(true);
  expect(save.pending()).toBe(false);
  expect(await save.flush()).toBe(false);
  save.retry();
  expect(write).toHaveBeenCalledTimes(1);
  save.reset();
  flush();
  expect(save.conflict()).toBe(false);
  expect(save.blocked()).toBe(false);
});

test('pagehide 時に保留中の編集を keepalive 付きで即送信する', async () => {
  const fetchMock = vi.fn<typeof fetch>(async () => Response.json({ ok: true }));
  vi.stubGlobal('fetch', fetchMock);
  const { save } = editor(async () => {
    await api('/api/users/me/settings', json('PATCH', { theme: 'dark' }));
  }, 'keepalive-test');
  save.change();
  expect(fetchMock).not.toHaveBeenCalled();

  window.dispatchEvent(new Event('pagehide'));
  await vi.advanceTimersByTimeAsync(10);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0]?.[1]?.keepalive).toBe(true);
});

test('画面を離れた後に再試行不能なエラーになった場合は1回だけ通知し、保留を残さない', async () => {
  const feedback = vi.spyOn(copyFeedback, 'showFeedback').mockImplementation(() => ({ dismiss: () => {}, update: () => {} }));
  const write = vi.fn().mockRejectedValue(new ApiError(400, '値が不正です'));
  const first = editor(write, 'leave-fail');
  first.save.change();
  first.unmount();
  await vi.advanceTimersByTimeAsync(10);
  expect(write).toHaveBeenCalledTimes(1);
  expect(first.save.pending()).toBe(false);
  expect(feedback).toHaveBeenCalledTimes(1);
  expect(feedback.mock.calls[0]?.[0]).toContain('設定を保存できませんでした');
  expect(feedback.mock.calls[0]?.[1]).toEqual({ alert: true });
});

test('先行する保存が送信中でも、新しい値が残ったまま pagehide したら keepalive 付きで即送信する', async () => {
  const pending = Promise.withResolvers<Response>();
  const fetchMock = vi.fn<typeof fetch>()
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(Response.json({ ok: true }));
  vi.stubGlobal('fetch', fetchMock);
  let value = '50';
  let save!: ReturnType<typeof createAutosave>;
  render(() => {
    save = createAutosave(async () => {
      await api('/api/users/me/notification-preferences', json('PATCH', { value }));
    }, { key: 'inflight-hide', fingerprint: () => value, initial: '15' });
    return <div />;
  });
  save.change(true);
  await Promise.resolve();
  expect(fetchMock).toHaveBeenCalledTimes(1);

  value = '51';
  save.change();
  window.dispatchEvent(new Event('pagehide'));
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(fetchMock.mock.calls[1]?.[1]?.keepalive).toBe(true);
  expect(JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body))).toEqual({ value: '51' });
  pending.resolve(Response.json({ ok: true }));
  await vi.advanceTimersByTimeAsync(10);
});

test('IME変換中・失敗後の再試行待ちでも pagehide 時に keepalive 付きで同期送信する', async () => {
  const fetchMock = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ ok: true }))
    .mockResolvedValueOnce(Response.json({ detail: '一時障害' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  vi.stubGlobal('fetch', fetchMock);

  const ime = editor(async () => {
    await api('/api/users/me/settings', json('PATCH', { text: '変換中' }));
  }, 'ime-hide');
  ime.save.onCompositionStart();
  ime.save.change();
  window.dispatchEvent(new Event('pagehide'));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0]?.[1]?.keepalive).toBe(true);
  ime.unmount();

  const retry = editor(async () => {
    await api('/api/users/me/settings', json('PATCH', { text: '再試行' }));
  }, 'retry-hide');
  retry.save.change(true);
  await vi.advanceTimersByTimeAsync(10);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  window.dispatchEvent(new Event('pagehide'));
  expect(fetchMock).toHaveBeenCalledTimes(3);
  expect(fetchMock.mock.calls[2]?.[1]?.keepalive).toBe(true);
  retry.unmount();
});

test('同じ内容の重複送信（blur + 移動・再通知）を抑止し、違う内容は失わない', async () => {
  const pending = Promise.withResolvers<void>();
  const sent: string[] = [];
  let value = '15';
  let save!: ReturnType<typeof createAutosave>;
  const page = render(() => {
    save = createAutosave(async () => {
      const current = value;
      sent.push(current);
      if (sent.length === 1) await pending.promise;
    }, { key: 'dedup', fingerprint: () => value, initial: '15' });
    return <div />;
  });

  value = '20';
  save.change();
  save.onBlur();
  expect(sent).toEqual(['20']);
  // 同じ内容で再度 change / onBlur / onCompositionEnd が起きても重複送信しない
  save.onCompositionEnd();
  save.onBlur();
  // 違う内容へ変更してから離脱すれば必ず送る
  value = '25';
  save.change();
  page.unmount();
  pending.resolve();
  await vi.advanceTimersByTimeAsync(10);
  expect(sent).toEqual(['20', '25']);
});

test('pagehide 後に送信済み keepalive 通信の画面側 Promise が切断されても visibilitychange で重複再送しない', async () => {
  const pending = Promise.withResolvers<Response>();
  const fetchMock = vi.fn<typeof fetch>()
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValue(Response.json({ ok: true }));
  vi.stubGlobal('fetch', fetchMock);
  const { save } = editor(async () => {
    await api('/api/memories/settings', json('PATCH', { user_auto_enabled: false }));
  }, 'reload-dedup');

  save.change(true);
  await Promise.resolve();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0]?.[1]?.keepalive).toBe(true);

  window.dispatchEvent(new Event('pagehide'));
  pending.reject(new TypeError('Failed to fetch'));
  await vi.advanceTimersByTimeAsync(10);
  Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
  await vi.advanceTimersByTimeAsync(10);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test('値を変えた同じ処理の中で即時保存しても、変えた後の値を読む', async () => {
  const sent: string[] = [];
  let save!: ReturnType<typeof createAutosave>;
  let set!: (next: string) => void;
  render(() => {
    const [value, setValue] = createSignal('前');
    set = setValue;
    save = createAutosave(async () => { sent.push(value()); });
    return <div />;
  });
  set('後');
  save.change(true);
  await vi.advanceTimersByTimeAsync(10);
  expect(sent).toEqual(['後']);
});

test('設定全体で保存順に取り消し・やり直し、入力中の履歴と新しい編集を保護する', async () => {
  const sent: string[] = [];
  function Controls() {
    const [a, changeA] = createSignal(false);
    const [b, changeB] = createSignal(false);
    const first = createAutosave(async () => { sent.push('a' + a()); }, 'a', field('自動記憶', a, changeA));
    const second = createAutosave(async () => { sent.push('b' + b()); }, 'b', field('通知', b, changeB));
    return <>
      <button onClick={() => { changeA(!a()); first.change(true); }}>A</button>
      <button onClick={() => { changeB(!b()); second.change(); }}>B</button>
      <input /><textarea /><div contenteditable="true" />
    </>;
  }
  const view = render(() => <History value={createHistory(() => true)}><Controls /></History>);
  const settle = async () => { flush(); await vi.advanceTimersByTimeAsync(1); flush(); };
  const press = (shiftKey = false, target: EventTarget = window) =>
    target.dispatchEvent(new KeyboardEvent('keydown', { key: 'z', ctrlKey: true, shiftKey, bubbles: true, cancelable: true }));
  view.getByText('A').click();
  await settle();
  expect(document.body.textContent).toContain('自動記憶をオンに変えました');
  for (const input of view.container.querySelectorAll('input,textarea,[contenteditable]')) expect(press(false, input)).toBe(true);
  view.getByText('B').click();
  await settle();
  expect(press()).toBe(false);
  await settle();
  press();
  await settle();
  press(true);
  await settle();
  expect(sent).toEqual(['atrue', 'btrue', 'bfalse', 'afalse', 'atrue']);
  view.getByText('A').click();
  await settle();
  press(true);
  await settle();
  expect(sent.at(-1)).toBe('afalse');
  screen.getByText('元に戻す').click();
  await settle();
  expect(sent.at(-1)).toBe('atrue');
  view.unmount();
  expect(press()).toBe(true);
});
