import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../../platform';
import Screen from '../index';
import { saveMode } from '../mode';
import type { ToolContext } from '../tools';
import { createBranchDialog } from './Branches';
import { exportConversation, regenerateReply } from './chatActions';

const session = { id: 's1', title: '物語', character_name: 'hime' };
const user = { id: 'm1', session_id: 's1', role: 'user', content: 'こんばんは', client_message_id: 'cm-1',
  metadata: { generation_profile: 'chat', attachments: [{ name: 'a.txt', path: 'x/a.txt' }] } };
const signal = () => new AbortController().signal;
const calls = (caller: ReturnType<typeof vi.fn>) => caller.mock.calls.map(([url, init]) =>
  [String(url).replace(/^.*\/api\/conversations/, ''), (init as RequestInit | undefined)?.method ?? 'GET',
    (init as RequestInit | undefined)?.body ? JSON.parse(String((init as RequestInit).body)) : undefined]);

function backend(dispatch: () => Response) {
  const caller = vi.fn(async (url: string) => {
    if (url.endsWith('/regenerate')) return Response.json({ success: true, message: user, replaced_message_id: 'm2' });
    if (url.endsWith('/dispatch')) return dispatch();
    if (url.endsWith('/switch-branch')) return Response.json({ success: true, messages: [] });
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  return caller;
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); localStorage.removeItem('aoitalk.chat.mode.u1'); });

test('再生成は退避した利用者発言を保存し直さずに送る', async () => {
  const caller = backend(() => Response.json({ success: true, queued: true, agent_run_id: 'r2' }));
  const refresh = vi.fn(async () => {});
  await expect(regenerateReply(session, true, refresh, signal())).resolves.toMatchObject({ agent_run_id: 'r2' });
  expect(calls(caller)).toEqual([
    ['/s1/regenerate', 'POST', undefined],
    ['/s1/dispatch', 'POST', {
      message: 'こんばんは', client_message_id: 'cm-1', skip_user_persistence: true, persisted_user_message_id: 'm1',
      generation_profile: 'chat', attachments: [{ name: 'a.txt', path: 'x/a.txt' }],
      attachment_context: '[添付ファイル: a.txt] x/a.txt',
    }],
  ]);
  expect(refresh).toHaveBeenCalledOnce();
});

test.each([
  ['拒否', () => Response.json({ detail: '重複しています。' }, { status: 409 })],
  ['応答が始まらない', () => Response.json({ success: true, queued: false, ai: { state: 'skipped', reason: '停止中' } }, { status: 202 })],
])('送信が%sときは退避した応答を表示に戻す', async (_, dispatch) => {
  const caller = backend(dispatch);
  await expect(regenerateReply(session, true, async () => {}, signal())).rejects.toThrow('元の応答を表示に戻しました');
  expect(calls(caller).at(-1)).toEqual(['/s1/messages/m2/switch-branch', 'POST', { target_message_id: 'm2' }]);
});

test('送信結果が不明なときは勝手に戻さない', async () => {
  const caller = backend(() => Response.json({ detail: 'boom' }, { status: 500 }));
  await expect(regenerateReply(session, true, async () => {}, signal())).rejects.toThrow('送信結果を確認できません');
  expect(calls(caller).some(([url]) => String(url).endsWith('/switch-branch'))).toBe(false);
});

test('書き出しはサーバーのファイル名で保存する', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { headers: {
    'content-disposition': `attachment; filename="__.vellium-chat.json"; filename*=UTF-8''%E7%89%A9%E8%AA%9E.vellium-chat.json` } })));
  Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} });
  const saved: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { saved.push(this.download); });
  await exportConversation('s1', signal());
  expect(saved).toEqual(['物語.vellium-chat.json']);
});

const branch = (id: string, name: string, parent: string | null = null) =>
  ({ id, chatId: 's1', name, parentMessageId: parent, createdAt: '' });

function branchDialog(here = 's1') {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'PATCH') return Response.json(branch('s2', (JSON.parse(String(init.body)) as { name: string }).name, 'm1'));
    if (init?.method === 'DELETE') return Response.json({ ok: true, activeBranchId: 's1', branches: [branch('s1', '物語')] });
    if (url.endsWith('/branches')) return Response.json([branch('s1', '物語'), branch('s2', '別の道', 'm1')]);
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  const host = { id: () => here, session: () => ({ ...session, id: here }), setSession: vi.fn(),
    openSession: vi.fn(), refreshHistory: vi.fn() };
  return { caller, host, dialog: createBranchDialog(host as unknown as ToolContext) };
}
const settle = async () => { await new Promise(resolve => setTimeout(resolve, 20)); flush(); };

test('分岐の名前は空白をまとめて保存し、Escape で取り消す', async () => {
  const { caller, host, dialog } = branchDialog();
  await dialog.load(signal());
  render(() => dialog.body());
  fireEvent.click(screen.getByRole('button', { name: '別の道の名前を変更' }));
  flush();
  fireEvent.keyDown(screen.getByRole('textbox', { name: '分岐名' }), { key: 'Escape' });
  flush();
  expect(screen.queryByRole('textbox', { name: '分岐名' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '別の道の名前を変更' }));
  flush();
  const field = screen.getByRole('textbox', { name: '分岐名' });
  fireEvent.input(field, { target: { value: '  月の   道 ' } });
  flush();
  fireEvent.keyDown(field, { key: 'Enter' });
  await settle();
  expect(calls(caller).at(-1)).toEqual(['/s1/branches/s2', 'PATCH', { name: '月の 道' }]);
  expect(screen.getByRole('button', { name: '月の 道を開く' })).toBeInTheDocument();
  expect(host.refreshHistory).toHaveBeenCalled();
});

test('分岐の削除は確認し、表示中の分岐を消したら残りを開く', async () => {
  const { caller, host, dialog } = branchDialog('s2');
  await dialog.load(signal());
  render(() => dialog.body());
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  fireEvent.click(screen.getByRole('button', { name: '別の道を削除' }));
  expect(calls(caller).some(([, method]) => method === 'DELETE')).toBe(false);
  confirm.mockReturnValue(true);
  fireEvent.click(screen.getByRole('button', { name: '別の道を削除' }));
  await settle();
  expect(confirm).toHaveBeenLastCalledWith('分岐「別の道」とそのメッセージを削除しますか？');
  expect(host.openSession).toHaveBeenCalledWith('s1');
  expect(screen.getByRole('button', { name: '物語を削除' })).toBeDisabled();
});

function screenFor(characterName: string, mode: 'agent' | 'character') {
  saveMode('u1', mode);
  const rows = [{ ...user, metadata: {} }, { id: 'm0', session_id: 's1', role: 'assistant', content: '前の返事', metadata: {} },
    { id: 'm2', session_id: 's1', role: 'assistant', content: 'こんばんは。', metadata: {} }]
    .map((row, index) => ({ ...row, created_at: `2026-12-01T00:00:0${index}Z` }));
  const caller = vi.fn(async (url: string) => {
    const path = new URL(url, 'https://local.invalid').pathname;
    if (path === '/api/conversations') return Response.json({ conversations: [] });
    if (path === '/api/characters') return Response.json({ character_options: [
      { slug: 'aoi', name: '葵', character_type: 'assistant' }, { slug: 'hime', name: 'ヒメ', character_type: 'roleplay' }], current: 'aoi' });
    if (path === '/api/conversations/s1') return Response.json({ session: { ...session, character_name: characterName } });
    if (path.endsWith('/messages')) return Response.json({ messages: rows, server_time: '2026-12-01T00:00:09Z' });
    if (path.endsWith('/generation/status')) return Response.json({ running: false, status: 'idle', session_id: 's1' });
    if (path.endsWith('/scene-state')) return Response.json({ mood: 'calm', pacing: 'slow', intensity: 0.5, variables: {} });
    if (path === '/api/model-roles') return Response.json({ version: 1, billing_classes: {}, roles: {} });
    return Response.json({});
  });
  vi.stubGlobal('fetch', caller);
  const sockets: { onmessage?: (event: { data: string }) => void }[] = [];
  vi.stubGlobal('WebSocket', class {
    onmessage?: (event: { data: string }) => void;
    constructor() { sockets.push(this); }
    close() {} send() {}
  });
  const current: Route = { section: 'chat', id: 's1' };
  render(() => <Screen route={current} online
    user={{ id: 'u1', username: 'test', display_name: '確認', role: 'user', auth_source: 'local' }}
    capabilities={{ profile: 'personal', features: {} }} navigate={() => {}} registerGuard={() => () => {}} />);
  const connect = () => {
    sockets.at(-1)?.onmessage?.({ data: JSON.stringify({ type: 'stream_resume', session_id: 's1', stream_epoch: 'e', session_seq: 0, status: 'reset' }) });
    flush();
  };
  return { caller, connect };
}

if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') {
  test('キャラクターの会話は末尾の応答だけに再生成を出し、場面状態を読む', async () => {
    const { caller, connect } = screenFor('hime', 'character');
    await screen.findByText('こんばんは。');
    connect();
    await waitFor(() => expect(screen.getAllByRole('button', { name: '再生成' })).toHaveLength(1));
    const tail = screen.getByRole('button', { name: '再生成' }).closest('article')!;
    expect(tail.textContent).toContain('こんばんは。');
    await waitFor(() => expect(caller.mock.calls.some(([url]) => url.endsWith('/scene-state'))).toBe(true));
    for (const name of ['シーン状態', '分岐の管理', 'チャットを JSON に書き出す']) {
      expect(screen.getByText(name, { selector: 'button' })).toBeInTheDocument();
    }
  });

  test('エージェントの会話にはロールプレイの操作を出さない', async () => {
    const { caller, connect } = screenFor('aoi', 'agent');
    await screen.findByText('こんばんは。');
    connect();
    await screen.findByText('担当エージェント');
    expect(screen.queryByRole('button', { name: '再生成' })).not.toBeInTheDocument();
    for (const name of ['シーン状態', '分岐の管理', 'チャットを JSON に書き出す']) {
      expect(screen.queryByText(name)).not.toBeInTheDocument();
    }
    expect(caller.mock.calls.some(([url]) => url.endsWith('/scene-state'))).toBe(false);
  });
}
