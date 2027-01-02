import { mockUploadRequests } from '../../mockUploadRequests';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Route } from '../../platform';
import Screen from './index';
import { Snippets, type Snippet } from '../../shell/Snippets';
import { resolveCommand } from './Commands';
import { offerTaskDraft } from './handoff';
import { historyRows } from './History';
import { type ChatMessage, type Conversation, mergeTranscript, submit, type Submission } from './conversation';
import { modelChoices, routeLabel } from './Preferences';

class Socket {
  static OPEN = 1;
  static sockets: Socket[] = [];
  readyState = 1;
  onmessage?: (event: { data: string }) => void;
  onopen?: () => void;
  onclose?: (event: { code: number }) => void;
  send = vi.fn();
  close = vi.fn(() => { this.readyState = 3; });
  constructor(readonly url: string) { Socket.sockets.push(this); }
  emit(data: object) {
    this.onmessage?.({ data: JSON.stringify(data) });
    flush();
  }
}

const sessions: Record<string, Conversation> = {
  a: { id: 'a', title: '旅行の相談', character_name: '葵', agent_id: 'agent-1' },
  b: { id: 'b', title: '読書の記録', character_name: '冬' },
};
const user = (content: string, id = 'u1', session_id = 'a'): ChatMessage => ({
  content, id, session_id, role: 'user', created_at: '2026-12-01T00:00:00Z',
});
const reply = (body: unknown, status = 200) => Response.json(body, { status });
const button = (name: string) => screen.getByRole('button', { name });
const input = () => screen.getByRole('textbox', { name: 'メッセージ' });
const type = (value: string) => { fireEvent.input(input(), { target: { value } }); flush(); };
const click = (name: string) => { fireEvent.click(button(name)); flush(); };
const route = (id?: string, sub?: string): Route => ({
  section: 'chat', ...(id ? { id } : {}), ...(sub ? { sub } : {}),
});

type Handler = (url: string, init: RequestInit) => Response | Promise<Response> | undefined;
function setup(id?: string, handler?: Handler, projectId?:string, actor='', items?:Snippet[]) {
  const unknown: string[] = [];
  const caller = vi.fn(async (url: string, init: RequestInit) => {
    const override = handler?.(url, init);
    if (override) return override;
    const target = new URL(url, 'https://local.invalid');
    if (target.pathname === '/api/conversations') return reply({ conversations: Object.values(sessions) });
    if (target.pathname === '/api/llm/session-settings') return reply({ settings: { main_route: { provider: 'local', model: 'demo' } } });
    if (target.pathname === '/api/users/me/settings') return reply({ settings: {} });
    const path = target.pathname.split('/');
    const session = sessions[path[3] ?? ''];
    if (path[2] === 'conversations' && session) {
      if (path.length === 4) return reply({ session });
      if (path[4] === 'messages') return reply({
        messages: [user(session.id === 'a' ? '桜を見たい' : '海辺の本', 'u1', session.id)],
        server_time: '2026-12-01T00:00:00Z',
      });
      if (path[4] === 'generation' && path[5] === 'status') {
        return reply({ running: false, status: 'idle', session_id: session.id });
      }
    }
    unknown.push(url);
    return reply({ detail: '未定義の試験経路' }, 404);
  });
  vi.stubGlobal('fetch', caller);
  const [current, setCurrent] = createSignal(route(id));
  const [online, setOnline] = createSignal(true);
  let guard = () => true;
  const result = render(() => <Snippets value={items ? {read:()=>items,replace:()=>{}} : null}><Screen route={current()} online={online()} projectId={projectId}
    user={{id:actor,username:'test',display_name:'確認',role:'user',auth_source:'local'}}
    capabilities={{ profile: 'enterprise', features: {} }}
    navigate={(_, to, sub) => { if (guard()) setCurrent(route(to, sub)); }}
    registerGuard={fn => { guard = fn; return () => {}; }} /></Snippets>);
  return { ...result, caller, setCurrent, setOnline, unknown };
}

beforeEach(() => {
  Socket.sockets = [];
  vi.stubGlobal('WebSocket', Socket);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
  localStorage.removeItem('aoitalk-generation-profile:');
  localStorage.removeItem('aoitalk-chat-history-view');
  localStorage.removeItem('aoitalk-chat-history-status');
  localStorage.removeItem('aoitalk.reactions.reader');
  localStorage.removeItem('aoitalk.chat.new-chat.keeper.agent');
  for (const key of [...Array(localStorage.length)].map((_, index) => localStorage.key(index) ?? ''))
    if (key.startsWith('aoitalk.chat.project-context.')) localStorage.removeItem(key);
  sessionStorage.removeItem('aoitalk:chat-rail-tab');
});

test('共有会話の投稿で仲間のリアクションを受信し、追加と削除を先に表示して失敗した分だけ戻す', async () => {
  let finish!: (response: Response) => void;
  const writes: unknown[] = [];
  setup('a', (url, init) => {
    if (url === '/api/conversations/a') return reply({ session: { ...sessions.a, is_group_chat: true } });
    if (url === '/api/conversations/a/messages') return reply({
      messages: [{ ...user('桜の便り'), sender_id: 'other', sender_display_name: '春' }],
    });
    if (url.endsWith('/messages/u1/reactions') && init.method === 'PUT') {
      writes.push(JSON.parse(String(init.body)));
      return new Promise(resolve => { finish = resolve; });
    }
  }, undefined, 'reader');
  const post = (await screen.findByText('桜の便り')).closest('article')!;
  expect(within(post).queryByLabelText('絵文字を選ぶ')).toBeNull();
  const users = [{ id: 'other', name: '春' }];
  const event = (session_id: string) => Socket.sockets[0]!.emit({ type: 'message_reactions',
    data: { session_id, message_id: 'u1', reactions: [{ emoji: '👍', users }] } });
  event('b');
  expect(within(post).queryByRole('button', {name:'👍 1人、春'})).toBeNull();
  event('a');
  click('👍 1人、春');
  expect(button('👍 2人、春、あなた')).toHaveAttribute('aria-pressed', 'true');
  await waitFor(() => expect(writes).toEqual([{ emoji: '👍', on: true }]));
  finish(reply({ reactions: [{ emoji: '👍', users: [...users, { id: 'reader', name: '夏' }] }] }));
  await screen.findByRole('button',{name:'👍 2人、春、夏'});
  click('👍 2人、春、夏');
  expect(button('👍 1人、春')).toHaveAttribute('aria-pressed', 'false');
  await waitFor(() => expect(writes[1]).toEqual({ emoji: '👍', on: false }));
  finish(reply({ detail: '更新できませんでした' }, 409));
  await screen.findByText('更新できませんでした');
  expect(button('👍 2人、春、夏')).toHaveAttribute('aria-pressed', 'true');
  expect(within(post).getByLabelText('メッセージをコピー')).toBeInTheDocument();
});

test('投稿の削除とUndoは権限・即時表示・WS復元・古いGET・失敗復帰を扱う', async () => {
  const own = { ...user('消せる投稿', 'own'), can_delete: true, sender_id: 'reader' };
  const other = { ...user('消せない投稿', 'other'), can_delete: false, sender_id: 'other' };
  let rows: ChatMessage[] = [own, other];
  const writes: string[] = [];
  let finishDelete!: (response: Response) => void;
  let holdRead = false;
  let finishRead!: (response: Response) => void;
  let reads = 0;
  setup('a', (url, init) => {
    if (url === '/api/conversations/a') return reply({ session: { ...sessions.a, is_group_chat: true } });
    if (url === '/api/conversations/a/messages/own' && init.method === 'DELETE') {
      writes.push('DELETE');
      return new Promise(resolve => { finishDelete = resolve; });
    }
    if (url === '/api/conversations/a/messages/own/restore' && init.method === 'POST') {
      writes.push('RESTORE');
      rows = [own, other];
      return reply({ success: true, message: own });
    }
    if (url.startsWith('/api/conversations/a/messages') && (!init.method || init.method === 'GET')) {
      reads++;
      if (holdRead) {
        holdRead = false;
        return new Promise(resolve => { finishRead = resolve; });
      }
      return reply({ messages: rows, server_time: '2026-12-01T00:00:00Z' });
    }
  }, undefined, 'reader');
  const post = (await screen.findByText('消せる投稿')).closest('article')!;
  const forbidden = (await screen.findByText('消せない投稿')).closest('article')!;
  expect(within(post).queryByRole('button', { name: '削除' })).toBeNull();
  fireEvent.contextMenu(forbidden); flush();
  expect(within(forbidden).queryByRole('button', { name: '削除' })).toBeNull();
  fireEvent.keyDown(forbidden, { key: 'Escape' }); flush();
  fireEvent.contextMenu(post); flush();
  expect(within(post).getByRole('button', { name: '削除' })).toBeInTheDocument();

  // Start a stale full/delta fetch, delete while its response is outstanding.
  const socket = Socket.sockets[0]!;
  const before = reads;
  holdRead = true;
  socket.emit({ type: 'new_message', data: { session_id: 'a' } });
  await waitFor(() => expect(reads).toBeGreaterThan(before));
  fireEvent.click(within(post).getByRole('button', { name: '削除' })); flush();
  expect(screen.queryByText('消せる投稿')).toBeNull();
  await waitFor(() => expect(writes).toEqual(['DELETE']));
  rows = [other];
  finishDelete(reply({ success: true, messages: rows }));
  await screen.findByText('削除しました');
  finishRead(reply({ messages: [own, other], server_time: '2026-12-01T00:00:00Z' }));
  await waitFor(() => expect(reads).toBeGreaterThan(before + 1));
  expect(screen.queryByText('消せる投稿')).toBeNull();

  click('元に戻す');
  await screen.findByText('消せる投稿');
  expect(writes).toEqual(['DELETE', 'RESTORE']);

  // Remote events are conversation-scoped; a restore WS may contain id instead of message_id.
  socket.emit({ type: 'message_deleted', data: { session_id: 'b', message_id: 'own' } });
  expect(screen.getByText('消せる投稿')).toBeInTheDocument();
  rows = [other];
  socket.emit({ type: 'message_deleted', data: { session_id: 'a', message_id: 'own' } });
  expect(screen.queryByText('消せる投稿')).toBeNull();
  rows = [own, other];
  socket.emit({ type: 'message_restored', data: { ...own, can_delete: false } });
  const restored = (await screen.findByText('消せる投稿')).closest('article')!;
  fireEvent.contextMenu(restored); flush();
  fireEvent.click(within(restored).getByRole('button', { name: '削除' })); flush();
  expect(screen.queryByText('消せる投稿')).toBeNull();
  await waitFor(() => expect(writes).toEqual(['DELETE', 'RESTORE', 'DELETE']));
  finishDelete(reply({ detail: '削除できませんでした' }, 403));
  await screen.findByText('削除できませんでした');
  expect(await screen.findByText('消せる投稿')).toBeInTheDocument();
});

test('AIの投稿にキーボードで絵文字を検索し、IME確定と選択を区別して端末に記憶する', async () => {
  const writes: string[] = [];
  setup('a', (url, init) => {
    if (url.endsWith('/messages')) return reply({ messages: [{ ...user('お花見日和です'), role: 'assistant' }] });
    if (url.endsWith('/reactions')) {
      const { emoji } = JSON.parse(String(init.body));
      writes.push(emoji);
      return reply({ reactions: [{ emoji, users: [{ id: 'reader', name: '夏' }] }] });
    }
  }, undefined, 'reader');
  const post = (await screen.findByText('お花見日和です')).closest('article')!;
  post.focus(); flush();
  fireEvent.pointerEnter(post, { pointerType: 'mouse' }); flush();
  expect(screen.queryByLabelText('絵文字を選ぶ')).toBeNull();
  fireEvent.keyDown(post, { key: 'F10', shiftKey: true }); flush();
  click('絵文字を選ぶ');
  const search = screen.getByLabelText('絵文字を検索');
  expect(search).toHaveFocus();
  const find = (value: string) => { fireEvent.input(search, { target: { value } }); flush(); };
  find('さくら');
  await screen.findByRole('option', { name: '桜' });
  find('heart');
  fireEvent.keyDown(search, { key: 'ArrowRight' }); flush();
  expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
  fireEvent.keyDown(search, { key: 'Escape' }); flush();
  expect(button('絵文字を選ぶ')).toHaveFocus();
  click('絵文字を選ぶ');
  const field = screen.getByLabelText('絵文字を検索');
  fireEvent.input(field, { target: { value: '👩🏽‍💻' } }); flush();
  fireEvent.keyDown(field, { key: 'Enter', isComposing: true }); flush();
  expect(writes).toEqual([]);
  fireEvent.keyDown(field, { key: 'Enter' }); flush();
  await screen.findByTitle('夏');
  expect(writes).toEqual(['👩🏽‍💻']);
  expect(screen.queryByLabelText('絵文字を選ぶ')).toBeNull();
  fireEvent.contextMenu(post); flush();
  expect(button('👩🏽‍💻 でリアクション')).toBeInTheDocument();
});

test('選んだ応答モデルは画面を離れて開き直しても新しい会話に残り、自動選択の候補はない', async () => {
  const models: Handler = url => {
    if (url === '/api/llm/models') return reply({ providers: [{ id: 'ollama', label: 'Ollama', chat_models: [{ id: 'keep-me' }] }] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: [] });
  };
  const first = setup(undefined, models, undefined, 'keeper');
  click('応答モデルを選択');
  const option = await screen.findByRole<HTMLOptionElement>('option', { name: /keep-me/ });
  fireEvent.change(screen.getByRole('listbox', { name: '応答モデル' }), { target: { value: option.value } }); flush();
  click('適用');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  first.unmount();

  setup(undefined, models, undefined, 'keeper');
  await waitFor(() => expect(button('応答モデルを選択')).toHaveTextContent('keep-me'));
  click('応答モデルを選択');
  await screen.findByRole('option', { name: /keep-me/ });
  expect(screen.queryByRole('option', { name: /^Auto/ })).toBeNull();
});

test('前に開いた会話で送信しても、新しく選んだモデルを上書きしない', async () => {
  localStorage.setItem('aoitalk.chat.new-chat.keeper.agent', JSON.stringify({ main_route: { provider: 'ollama', model: 'last-pick' } }));
  const view = setup('a', (url, init) => {
    if (url.startsWith('/api/llm/session-settings')) {
      return reply({ settings: { main_route: { provider: 'ollama', model: 'used-model' } } });
    }
    if (url.endsWith('/dispatch')) {
      const data = JSON.parse(String(init.body));
      return reply({ success: true, session_id: 'a', client_message_id: data.client_message_id });
    }
  }, undefined, 'keeper');
  await waitFor(() => expect(button('応答モデルを選択')).toHaveTextContent('used-model'));
  // Opening a conversation alone does not change what new chats start with.
  expect(localStorage.getItem('aoitalk.chat.new-chat.keeper.agent')).toContain('last-pick');
  await screen.findByText('桜を見たい');
  type('続きを教えて');
  click('送信');
  await waitFor(() => expect(input()).toHaveValue(''));
  expect(localStorage.getItem('aoitalk.chat.new-chat.keeper.agent')).toContain('last-pick');
  view.unmount();

  setup(undefined, undefined, undefined, 'keeper');
  await waitFor(() => expect(button('応答モデルを選択')).toHaveTextContent('last-pick'));
});

test('日本語入力中の Enter と連打では送信せず、確定後に一度だけ会話を作成して送信', async () => {
  const { artifact } = await captureArtifact(async () => {
    localStorage.setItem('aoitalk.chat.new-chat.keeper.agent', JSON.stringify({ main_route: { provider: 'ollama', model: 'demo' } }));
    const { caller, unknown } = setup(undefined, (url, init) => {
      if (url.includes('/client/')) return reply({ session: sessions.a });
      if (url.endsWith('/dispatch')) {
        const data = JSON.parse(String(init.body));
        return reply({ success: true, queued: true, agent_run_id: 'r', session_id: 'a', client_message_id: data.client_message_id });
      }
    }, undefined, 'keeper');
    await screen.findByText('読書の記録');
    type('京都');
    fireEvent.compositionStart(input());
    fireEvent.keyDown(input(), { key: 'Enter' });
    fireEvent.compositionEnd(input());
    fireEvent.keyDown(input(), { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(input(), { key: 'Enter', repeat: true });
    expect(caller.mock.calls.some(([url]) => url.includes('/client/'))).toBe(false);
    fireEvent.keyDown(input(), { key: 'Enter' });
    fireEvent.keyDown(input(), { key: 'Enter' });
    await screen.findByText('桜を見たい');
    const requests = caller.mock.calls.filter(([, init]) => init.method);
    expect(requests.map(([url, init]) => [url, init.method])).toEqual([
      [expect.stringMatching(/^\/api\/conversations\/client\/[a-f0-9-]{36}$/u), 'PUT'],
      ['/api/conversations/a/dispatch', 'POST'],
    ]);
    expect(JSON.parse(String(requests[1]![1].body))).toEqual({
      message: '京都', client_message_id: expect.any(String), expected_agent_id: 'agent-1', generation_profile: 'chat',
    });
    expect(input()).toHaveValue('');
    expect(unknown).toEqual([]);
  }, { scenario: 'chat-ime-first-send' });
  expectNoDiagnostics(artifact);
});

test('会話移動後は古い WebSocket を切り離し、書きかけのメッセージを会話ごとに復元', async () => {
  const { artifact } = await captureArtifact(async () => {
    const { unknown } = setup('a');
    await screen.findByText('桜を見たい');
    const socket = Socket.sockets[0]!;
    expect(socket.url).toContain('/ws?session_id=a');
    type('下書きA');
    fireEvent.click(screen.getByRole('button', { name: /読書の記録/u }));
    await screen.findByText('海辺の本');
    expect(input()).toHaveValue('');
    expect(socket.close).toHaveBeenCalledOnce();
    socket.emit({ type: 'stream_token', session_id: 'a', content: '遅い応答' });
    expect(screen.queryByText('遅い応答')).not.toBeInTheDocument();
    type('下書きB');
    fireEvent.click(screen.getByRole('button', { name: /旅行の相談/u }));
    await screen.findByText('桜を見たい');
    expect(input()).toHaveValue('下書きA');
    expect(unknown).toEqual([]);
  }, { scenario: 'chat-session-isolation' });
  expectNoDiagnostics(artifact);
});

test('履歴検索では同じ会話の複数のヒットを区別し、指定発言に移動する', async () => {
  setup(undefined, url => url.startsWith('/api/conversations/search?') ? reply({
    results: ['u1', 'u2'].map(message_id => ({ id: 'message:' + message_id,
      title: '旅行の相談', snippet: '検索結果 ' + message_id, message_id, session_id: 'a' })),
  }) : undefined);
  fireEvent.input(screen.getByRole('searchbox', { name: '会話を検索' }), { target: { value: '旅行' } });
  fireEvent.click(await screen.findByText('検索結果 u1'));
  await screen.findByText('検索結果 u2');
  const body = await screen.findByText('桜を見たい');
  await waitFor(() => expect(body.closest('article')).toHaveFocus());
});

test('WSの重複・別会話・古いrunを無視し、停止と追加指示を確定したrunに送る', async () => {
  const { caller } = setup('a', url => {
    if (url.endsWith('/generation/steer')) return reply({ success: true, interrupted: true });
    if (url.endsWith('/generation/stop')) return reply({ success: true });
  });
  await screen.findByText('桜を見たい');
  const socket = Socket.sockets[0]!;
  const base = { session_id: 'a', agent_run_id: 'main', stream_epoch: 'one' };
  socket.emit({ ...base, type: 'stream_resume', session_seq: 5, status: 'fresh', replayed: 0 });
  socket.emit({ ...base, type: 'stream_start', session_seq: 6 });
  socket.emit({ ...base, type: 'stream_token', session_seq: 7, content: '桜' });
  socket.emit({ ...base, type: 'stream_token', session_seq: 7, content: '桜' });
  socket.emit({ ...base, type: 'stream_token', session_seq: 8, session_id: 'b', content: '他人の会話' });
  socket.emit({ ...base, type: 'stream_token', session_seq: 8, content: 'の名所' });
  socket.emit({ ...base, type: 'stream_end', session_seq: 9, agent_run_id: 'old', content: '古い会話' });
  expect(screen.getByText('桜の名所')).toBeInTheDocument();
  expect(screen.queryByText('他人の会話')).not.toBeInTheDocument();
  expect(screen.getByRole('button', {name:'停止'})).toHaveAttribute('type','button');
  expect(screen.queryByRole('button',{name:'追加指示を送信'})).not.toBeInTheDocument();
  click('停止');
  await waitFor(() => expect(caller.mock.calls.some(([url]) => url.endsWith('/generation/stop'))).toBe(true));
  await waitFor(() => expect(screen.queryByRole('button', { name: '停止' })).not.toBeInTheDocument());
  expect(screen.getByRole('button',{name:'送信'})).toHaveAttribute('type','submit');
  socket.emit({ ...base, type: 'stream_start', session_seq: 10, agent_run_id: 'other' });
  type('短くして');
  expect(screen.queryByRole('button',{name:'停止'})).not.toBeInTheDocument();
  expect(screen.getByRole('button',{name:'追加指示を送信'})).toHaveAttribute('type','button');
  click('追加指示を送信');
  await waitFor(() => expect(caller.mock.calls.find(([url]) => url.endsWith('/generation/steer'))).toBeDefined());
  const request = caller.mock.calls.find(([url]) => url.endsWith('/generation/steer'))![1];
  expect(JSON.parse(String(request.body))).toMatchObject({ agent_run_id: 'other', message: '短くして' });
});

test('失敗した送信はファイル再保存をせず同一の本文とIDで明示的に再試行', async () => {
  mockUploadRequests();
  let attempt = 0;
  const { caller } = setup('a', url => {
    if (url === '/api/user/attachments') return reply({ name: 'a.txt', size: 3, path: '_users/user_1/attachments/a.txt' });
    if (url.endsWith('/dispatch')) return ++attempt === 1 ? reply({ detail: '接続先に応答がありません' }, 502)
      : reply({ success: true, queued: false, session_id: 'a' });
  });
  await screen.findByText('桜を見たい');
  type('この資料を見て');
  fireEvent.change(screen.getByLabelText('添付ファイル'), { target: { files: [new File(['abc'], 'a.txt')] } });
  flush();
  click('送信');
  await screen.findByText('接続先に応答がありません');
  expect(input()).toHaveValue('この資料を見て');
  click('同じ内容で再試行');
  await waitFor(() => expect(input()).toHaveValue(''));
  const calls = caller.mock.calls.filter(([url]) => url.endsWith('/dispatch'));
  expect(calls).toHaveLength(2);
  expect(calls[0]![1].body).toBe(calls[1]![1].body);
  expect(caller.mock.calls.filter(([url]) => url.endsWith('/attachments'))).toHaveLength(1);
  expect(JSON.parse(String(calls[1]![1].body)).attachments).toEqual([
    expect.objectContaining({ name: 'a.txt', path: '_users/user_1/attachments/a.txt' }),
  ]);
});

test('貼り付けた画像は絵で見え、本文なしで送れる。断られた送信は再試行の確認を出さず原稿に残る', async () => {
  mockUploadRequests();
  URL.createObjectURL = () => 'blob:pasted';
  URL.revokeObjectURL = () => {};
  let attempt = 0;
  const { caller } = setup('a', url => {
    if (url === '/api/user/attachments') return reply({ name: 'image.png', size: 3, path: '_users/user_1/attachments/image.png' });
    if (url.endsWith('/dispatch')) return ++attempt === 1 ? reply({ detail: '送れない内容です' }, 400)
      : reply({ success: true, queued: false, session_id: 'a', user_message_id: 'sent-1' });
  });
  await screen.findByText('桜を見たい');
  fireEvent.paste(input(), { clipboardData: { files: [new File(['abc'], 'image.png', { type: 'image/png' })], getData: () => '' } });
  flush();
  const picture = () => screen.getByRole('button', { name: 'image.png をプレビュー' }).querySelector('img');
  expect(picture()).toHaveAttribute('src', 'blob:pasted');
  expect(screen.queryByText('image.png')).toBeNull();
  click('送信');
  await screen.findByText('送れない内容です');
  expect(screen.queryByText('同じ内容で再試行')).toBeNull();
  expect(picture()).not.toBeNull();
  click('送信');
  const sent = await screen.findByRole('img', { name: 'image.png' });
  expect(sent).toHaveAttribute('src', '/api/conversations/a/messages/sent-1/attachments/0?size=640');
  const bodies = caller.mock.calls.filter(([url]) => url.endsWith('/dispatch')).map(([, init]) => JSON.parse(String(init.body)));
  expect(bodies.map(body => body.message)).toEqual(['', '']);
  expect(bodies[0].client_message_id).not.toBe(bodies[1].client_message_id);
});

test('権限が変わったときは新しい送信を行わず、プロジェクトIDの不一致を検出する', async () => {
  const fetcher = vi.fn(async () => reply({ session: { ...sessions.a, project_id: 'other' } }));
  vi.stubGlobal('fetch', fetcher);
  const d: Submission = { text: 'こんにちは', clientId: 'first', createId: 'one', settings: { project_id: 'p' },
    projectContext: false, files: [], saved: [] };
  await expect(submit(d, new AbortController().signal)).rejects.toThrow('新しい会話の設定');
  expect(fetcher).toHaveBeenCalledOnce();
});

test('編集と分岐では原本を上書きせず edit_message_id を渡す', async () => {
  const { caller } = setup('a', url => url.endsWith('/dispatch') ? reply({ success: true, queued: true }) : undefined);
  await screen.findByText('桜を見たい');
  type('作業中の下書き');
  click('編集して別の分岐に送信');
  const editor = await screen.findByRole('textbox', { name: 'メッセージを編集' });
  expect(editor).toHaveValue('桜を見たい');
  expect(editor).toHaveFocus();
  expect(input()).toHaveValue('作業中の下書き');
  fireEvent.input(editor, { target: { value: '紅葉を見たい' } });
  flush();
  const form = editor.closest('form')!;
  fireEvent.click(within(form).getByRole('button', { name: '送信' }));
  await waitFor(() => expect(screen.queryByRole('textbox', { name: 'メッセージを編集' })).toBeNull());
  expect(input()).toHaveValue('作業中の下書き');
  const body = caller.mock.calls.find(([url]) => url.endsWith('/dispatch'))![1].body;
  expect(JSON.parse(String(body))).toMatchObject({ message: '紅葉を見たい', edit_message_id: 'u1' });
});

test('インライン編集をキャンセルしても下部 composer の下書きは保持される', async () => {
  const { caller } = setup('a', url => url.endsWith('/dispatch') ? reply({ success: true, queued: true }) : undefined);
  await screen.findByText('桜を見たい');
  type('作業中の下書き');
  click('編集して別の分岐に送信');
  const editor = await screen.findByRole('textbox', { name: 'メッセージを編集' });
  fireEvent.input(editor, { target: { value: '途中でやめる' } });
  fireEvent.click(within(editor.closest('form')!).getByRole('button', { name: 'キャンセル' }));
  await waitFor(() => expect(screen.queryByRole('textbox', { name: 'メッセージを編集' })).toBeNull());
  expect(input()).toHaveValue('作業中の下書き');
  expect(screen.getByText('桜を見たい')).toBeInTheDocument();
  expect(caller.mock.calls.filter(([url]) => url.endsWith('/dispatch'))).toHaveLength(0);
});

test('API が返す tombstone は削除し、別会話のメッセージや古い版は表示しない', () => {
  const old = user('非表示');
  const current = { ...user('新しい内容', 'u2'), updated_at: '2026-01-01T00:00:02Z' };
  expect(mergeTranscript('a', [old, current], [
    { ...old, is_active_branch: false }, { ...current, content: '古い', updated_at: '2026-01-01T00:00:01Z' },
    user('別会話', 'u3', 'b'),
  ])).toEqual([current]);
});

test('モデル候補は公開対象と利用可能な課金区分だけを提示する', () => {
  const catalog = { providers: [
    { id: 'openai', label: 'OpenAI', chat_models: [{ id: 'free-model' }, { id: 'other-model' }] },
    { id: 'routing-profile', label: '自動', chat_models: [{ id: 'free-team' }] },
    { id: 'paused', label: '停止', chat_models: [{ id: 'off', disabled_by: 'provider' as const }] },
    { id: 'local', label: 'ローカル', chat_models: [{ id: 'off', disabled_by: 'model' as const }] },
    { id: 'blocked', label: '未設定', chat_status: { selectable: false }, models: [{ id: 'bad' }] },
    { id: 'hidden', label: '非表示', models: [{ id: 'bad' }] },
    { id: 'empty', label: '未稼働', models: [{ id: 'bad' }], chat_models: [] },
  ], provider_visibility: { hidden_provider_ids: ['hidden'] } };
  expect(modelChoices(catalog, [])).toEqual([]);
  expect(modelChoices(catalog, ['free-model']).map(r => r.route)).toEqual([
    { provider: 'openai', model: 'free-model', billing: 'free' },
  ]);
  expect(modelChoices({ ...catalog, paid_route_providers: ['openai'] }, []).map(r => r.route.billing)).toEqual(['paid', 'paid']);
});

test('モデル出力の HTML と不正な URL を実行しない', async () => {
  setup('a', url => url.endsWith('/messages') ? reply({ messages: [
    { ...user('<img src=x> [危険](javascript:bad) [参照](https://example.com/)\n```ts\nconst n = 1;\n```'), role: 'assistant' },
  ] }) : undefined);
  const body = await screen.findByRole('article');
  expect(body.querySelector('img')).toBeNull();
  expect(within(body).getAllByRole('link')).toHaveLength(1);
  expect(within(body).getByRole('link')).toHaveAttribute('href', 'https://example.com/');
  expect(within(body).getByText('const n = 1;')).toBeInTheDocument();
});

test('モデルのTabは検索と候補を同列として循環し、空の列を飛ばす', async () => {
  setup('a',url => {
    if (url === '/api/llm/models') return reply({providers:[{id:'local',label:'ローカル',
      models:[{id:'a-model',reasoning_effort_options:['high']}]}]});
    if (url === '/api/pricing/openai-free-models') return reply({models:[]});
  });
  await screen.findByText('桜を見たい');
  click('応答モデルを選択');
  const model=await screen.findByRole('listbox',{name:'応答モデル'});
  const provider=screen.getByRole('listbox',{name:'プロバイダー'});
  expect(provider).toHaveAttribute('data-provider','true');
  const search=screen.getByLabelText('モデルを絞り込む');
  const tab=(node:Element,shiftKey=false) => {fireEvent.keyDown(node,{key:'Tab',shiftKey});flush();};
  tab(model);
  expect(provider).toHaveFocus();
  tab(provider);
  expect(model).toHaveFocus();
  fireEvent.keyDown(model,{key:'Tab',keyCode:229});flush();
  expect(model).toHaveFocus();
  search.focus();tab(search,true);
  expect(provider).toHaveFocus();
  const option=screen.getByRole<HTMLOptionElement>('option',{name:/a-model/});
  fireEvent.change(model,{target:{value:option.value}});flush();
  tab(model);
  const effort=screen.getByRole('listbox',{name:/推論の強さ/});
  expect(effort).toHaveFocus();
  tab(effort);
  expect(provider).toHaveFocus();
  tab(provider,true);
  expect(effort).toHaveFocus();
});

test('過去の発言を表示した直後のPageDownでスクロール位置の復元を中断する',async()=>{
  setup('a',url => {
    if (url.endsWith('/messages')) return reply({messages:Array.from({length:61},(_,i)=>user('発言'+i,'row'+i))});
  });
  const previous=await screen.findByRole('button',{name:'以前のメッセージを表示'});
  const viewport=screen.getByRole('region',{name:'会話本文'});
  const scheduled=new Map<number,FrameRequestCallback>();
  let counter=1;
  vi.stubGlobal('requestAnimationFrame',(fn:FrameRequestCallback)=>{scheduled.set(counter,fn);return counter++;});
  vi.stubGlobal('cancelAnimationFrame',(id:number)=>scheduled.delete(id));
  let height=2100;
  Object.defineProperty(viewport,'scrollHeight',{get:()=>height});
  fireEvent.click(previous);flush();
  expect(viewport).toHaveFocus();
  height+=160;
  fireEvent.keyDown(viewport,{key:'PageDown'});
  viewport.scrollTop=480;
  for (const task of scheduled.values()) task(performance.now());
  expect(viewport.scrollTop).toBe(480);
  expect(screen.getByText('発言0')).toBeInTheDocument();
});

test('停止中のBasaltは選択時のみ起動を要求し、ルーティングIDを維持する', async () => {
  const local = { id: 'openai_compatible_local', label: 'Local', chat_models: [
    { id: 'qwen', label: 'Qwen4', server: 'basalt', server_label: 'Basalt', runtime_state: 'stopped' },
    { id: 'absent', server: 'basalt', runtime_state: 'not_installed' },
    { id: 'other', label: 'Omega', server_label: 'llama.cpp' },
  ] };
  const requests: unknown[] = [];
  setup('a', (url, init) => {
    if (url === '/api/llm/models') return reply({ providers: [local] });
    if (url === '/api/llm/session-settings' && init.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      requests.push(body);
      return reply(body.start_local_model ? {runtime_state:'failed', runtime_error:'VRAM不足'} : body);
    }
  });
  await screen.findByText('桜を見たい');
  click('応答モデルを選択');
  const option = await screen.findByRole<HTMLOptionElement>('option', { name: /ローカルLLM \/ Qwen4 \(Basalt\)/u });
  expect(screen.queryByRole('option', {name:/absent/u})).toBeNull();
  expect(screen.getByRole('option', {name:/Omega \(llama.cpp\)/u})).toBeInTheDocument();
  expect(requests).toEqual([]);
  fireEvent.change(screen.getByRole('listbox',{name:'応答モデル'}), {target: {value: option.value}});
  flush();
  await within(screen.getByRole('dialog')).findByText('VRAM不足');
  expect(requests).toEqual([{session_id:'a', start_local_model:'qwen'}]);
  click('適用');
  await waitFor(() => expect(requests[1]).toEqual({session_id:'a', settings:{
    main_route: {provider:local.id, model:'qwen'},
  }}));
});

test('応答モデルの保存は選択した会話に限定し、無料枠と従量課金を混同しない', async () => {
  const { caller } = setup('a', (url, init) => {
    if (url === '/api/llm/models') return reply({ providers: [{ id: 'openai', label: 'OpenAI', chat_models: [{ id: 'available' }] }] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: ['available'] });
    if (url === '/api/llm/session-settings' && init.method === 'PUT') return reply(JSON.parse(String(init.body)));
  });
  await screen.findByText('桜を見たい');
  click('応答モデルを選択');
  const option = await screen.findByRole<HTMLOptionElement>('option', { name: /available/u });
  fireEvent.change(screen.getByRole('listbox',{name:'応答モデル'}), { target: { value: option.value } });
  flush();
  click('適用');
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(button('応答モデルを選択')).toHaveTextContent('available（無料枠）');
  const sent = caller.mock.calls.find(([url, init]) => url === '/api/llm/session-settings' && init.method === 'PUT');
  expect(JSON.parse(String(sent![1].body))).toEqual({ session_id: 'a', settings: {
    main_route: { model: 'available', provider: 'openai', billing: 'free' },
  } });
});

test('モデルと推論強度、課金区分、未選択の区別を表示する', () => {
  expect(routeLabel({ provider: 'p', model: 'm', effort: 'high' })).toBe('m high');
  expect(routeLabel({ provider: 'p', model: 'm', billing: 'free' })).toBe('m（無料枠）');
  expect(routeLabel({ provider: 'p', model: 'm', billing: 'paid' })).toBe('m（従量課金）');
  expect(routeLabel()).toBe('モデルを選択');
});

test.each([undefined, 'a'])('応答モデルの未選択時は下書きを残して選択メニューを開く（%s）', async id => {
  const { caller } = setup(id, url => {
    if (url.startsWith('/api/llm/session-settings')) return reply({ settings: { main_route: {provider:'',model:''} }, effective_main: null });
    if (url === '/api/llm/models') return reply({ providers: [{ id:'ollama', label:'Ollama', chat_models:[{id:'first'}] }] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: [] });
  });
  if (id) await screen.findByText('桜を見たい');
  expect(button('応答モデルを選択')).toHaveTextContent('モデルを選択');
  type('下書き');
  click('送信');
  await screen.findByRole('option', { name: /first/ });
  expect(button('適用')).toBeDisabled();
  expect(input()).toHaveValue('下書き');
  expect(caller.mock.calls.some(([, init]) => init.method)).toBe(false);
});

test('応答できなかった理由と復帰時刻のところから選び直し、同じ会話で続けられる', async () => {
  const reason = '利用上限に達しました。再開は15時30分です。';
  const { caller } = setup('a', (url, init) => {
    if (url.endsWith('/messages')) return reply({ messages: [{ ...user(reason, 'failed'), role: 'assistant', metadata: { generation_status: 'failed' } }] });
    if (url === '/api/llm/models') return reply({ providers: [{ id: 'ollama', label: 'Ollama', chat_models: [{id:'second'}] }] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: [] });
    if (url === '/api/llm/session-settings' && init.method === 'PUT') return reply(JSON.parse(String(init.body)));
    if (url.endsWith('/dispatch')) return reply({success:true, queued:true});
  }, undefined, 'keeper');
  const post = (await screen.findByText(reason)).closest('article')!;
  type('続けて');
  fireEvent.click(within(post).getByRole('button', {name:'別のモデルを選択'})); flush();
  const option = await screen.findByRole<HTMLOptionElement>('option', {name:/second/});
  fireEvent.change(screen.getByRole('listbox', {name:'応答モデル'}), {target:{value:option.value}}); flush();
  click('適用');
  await waitFor(() => expect(button('応答モデルを選択')).toHaveTextContent('second'));
  expect(localStorage.getItem('aoitalk.chat.new-chat.keeper.agent')).toContain('second');
  expect(input()).toHaveValue('続けて');
  click('送信');
  await waitFor(() => expect(caller.mock.calls.some(([url]) => url === '/api/conversations/a/dispatch')).toBe(true));
});

test('既存会話で無効になった選択も名前を表示し、勝手に切り替えない', async () => {
  setup('a', url => {
    if (url === '/api/llm/models') return reply({ providers: [{ id: 'ollama', label: 'Ollama', chat_models: [
      { id: 'chosen-model', disabled_by: 'provider' }, { id: 'also-off', disabled_by: 'provider' },
    ] }] });
    if (url.startsWith('/api/llm/session-settings')) {
      return reply({
        settings: { main_route: { provider: 'ollama', model: 'chosen-model', effort: 'medium' } },
        effective_main: { provider: 'ollama', model: 'chosen-model', effort: 'medium' },
      });
    }
  });
  await screen.findByText('桜を見たい');
  expect(await screen.findByText('chosen-model medium')).toBeInTheDocument();
  await waitFor(() => expect(button('応答モデルを選択')).toBeEnabled());
  expect(screen.queryByText(/^Auto\(/u)).not.toBeInTheDocument();
  click('応答モデルを選択');
  const picker = await screen.findByRole<HTMLSelectElement>('listbox', { name: '応答モデル' });
  expect(picker).toHaveTextContent('chosen-model medium（無効になっています）');
  expect(picker.selectedOptions[0]).toBeDisabled();
  expect(screen.queryByRole('option', { name: /also-off/u })).toBeNull();
});

test('統合メニューのプロバイダー列にロゴが付き、固定の応答モデルを表示する', async () => {
  setup('a', url => {
    if (url === '/api/llm/models') return reply({ providers: [
      { id: 'deepseek', label: 'DeepSeek', chat_models: [{ id: 'm1' }] },
      { id: 'ollama', label: 'Ollama', chat_models: [{ id: 'm2' }] },
    ] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: [] });
    if (url.startsWith('/api/llm/session-settings')) {
      return reply({ settings: {}, effective_main: { provider: 'ollama', model: 'm2', effort: 'low' } });
    }
  });
  await screen.findByText('桜を見たい');
  click('応答モデルを選択');
  const providers = await screen.findByRole('listbox', { name: 'プロバイダー' });
  expect(within(providers).getByRole('option', { name: 'DeepSeek' }).querySelector('[data-provider-brand="deepseek"]')).not.toBeNull();
  expect(within(providers).getByRole('option', { name: 'Ollama' }).querySelector('[data-provider-brand="ollama"]')).not.toBeNull();
  expect(button('応答モデルを選択')).toHaveTextContent('m2 low');
  expect(screen.queryByText('提供元')).not.toBeInTheDocument();
  expect(screen.getByText('プロバイダー')).toBeInTheDocument();
});

test('再接続は適用済みの番号から再開し、リプレイの重複を捨てる', async () => {
  setup('a');
  await screen.findByText('桜を見たい');
  const base = { session_id: 'a', stream_epoch: 'epoch-1', agent_run_id: 'r' };
  const first = Socket.sockets[0]!;
  first.emit({ ...base, type: 'stream_resume', status: 'fresh', session_seq: 0, replayed: 0 });
  first.emit({ ...base, type: 'stream_token', session_seq: 1, content: '一' });
  vi.useFakeTimers();
  first.onclose?.({ code: 1006 });
  vi.advanceTimersByTime(1000);
  const second = Socket.sockets[1]!;
  expect(second.url).toContain('resume_epoch=epoch-1&resume_seq=1');
  second.emit({ ...base, type: 'stream_resume', session_seq: 3, status: 'replayed', replayed: 2 });
  second.emit({ ...base, type: 'stream_token', session_seq: 2, content: '二' });
  second.emit({ ...base, type: 'stream_token', session_seq: 3, content: '三' });
  second.emit({ ...base, type: 'stream_token', session_seq: 3, content: '三' });
  expect(screen.getByText('一二三')).toBeInTheDocument();
});

test('権限喪失後は履歴を消し、参照中の会話の再送を拒否する', async () => {
  let revoked = false;
  setup('a', url => revoked && url.includes('/messages') ? reply({ detail: '権限がありません' }, 403) : undefined);
  await screen.findByText('桜を見たい');
  revoked = true;
  fireEvent(document,new Event('visibilitychange'));flush();
  await screen.findByText('権限がありません');
  expect(screen.queryByText('桜を見たい')).not.toBeInTheDocument();
  type('追記');
  expect(button('送信')).toBeDisabled();
});

test('履歴の再読込では表示が変わった行だけ更新し、一覧順と個別の検索先を維持する', () => {
  const rows:Conversation[] = Array.from({length:50},(_,i)=>({
    id:'item-'+i, title:'会話 '+i, character_name:'担当', message_count:i, last_activity:'2026-12-13T12:34:00Z',
  }));
  const first = historyRows([],rows);
  expect(first[0]).toMatchObject({title:'会話 0',snippet:''});
  expect(first[0]).not.toHaveProperty('preview');
  expect(first[0]).not.toHaveProperty('date');
  expect(historyRows([], [{...rows[0]!,snippet:'一致箇所'}])[0]?.snippet).toBe('一致箇所');
  expect(historyRows(first,rows.map(row => ({...row,message_count:500})))).toBe(first);
  const next = historyRows(first, rows.map((row,i)=>i === 2 ? {...row,title:'変更',is_unread:true}:row));
  expect(next.filter((row,i)=>row !== first[i])).toHaveLength(1);
  expect(next[2]).toMatchObject({title:'変更',status:'未読'});
  const appended = historyRows(next,[rows[49]!,{...rows[0]!,id:'other'}],true);
  expect(appended).toHaveLength(51);
  expect(appended[0]).toBe(next[0]);
  const subset = historyRows(appended,[rows[3]!,rows[1]!]);
  expect(subset).toEqual([appended[3],appended[1]]);
  const hits = historyRows([],['x','y'].map(id=>({...rows[0]!,id:'message:'+id,session_id:'one',message_id:id})));
  expect(hits.map(hit=>hit.message)).toEqual(['x','y']);
});

test('権限を失った場合はキャッシュした会話名を再表示しない',async()=>{
  let visible = true;
  setup(undefined,url => url.startsWith('/api/conversations?') && !visible ? reply({detail:'閲覧不可'},403) : undefined);
  await screen.findByText('旅行の相談');
  visible=false;
  fireEvent(document,new Event('visibilitychange'));flush();
  await screen.findByText('閲覧不可');
  expect(screen.queryByText('旅行の相談')).toBeNull();
});

test('送信の動作モードとWeb検索を固定し、失敗時の再試行で同一の要求を使う',async() => {
  const sent:RequestInit[]=[];
  const {caller}=setup('a',(url,init) => {
    if (!url.endsWith('/dispatch')) return;
    sent.push(init);
    return sent.length === 1 ? reply({detail:'再接続が必要です'},503) : reply({success:true,queued:false});
  });
  await screen.findByText('桜を見たい');
  const press = (key:string,ext:KeyboardEventInit={}) => {
    fireEvent.keyDown(input(),{key,ctrlKey:true,...ext}); flush();
  };
  press('m',{isComposing:true});
  expect(screen.queryByRole('dialog')).toBeNull();
  press('m');
  const modes=screen.getByRole('dialog',{name:'動作モード'});
  expect(within(modes).getAllByRole('radio')).toHaveLength(4);
  fireEvent.keyDown(modes,{key:'r'}); flush();
  expect(button('動作モード')).toHaveTextContent('レビュー');
  press('F',{shiftKey:true});
  type('検索対象');
  click('送信');
  await screen.findByText('再接続が必要です');
  expect(input()).toHaveValue('検索対象');
  click('同じ内容で再試行');
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[0]?.body).toBe(sent[1]?.body);
  expect(JSON.parse(String(sent[0]?.body))).toMatchObject({generation_profile:'review',
    tools_required:true,command_capabilities:['web_search'],message:'検索対象'});
  expect(caller.mock.calls.some(([url])=>url.startsWith('/api/llm/mode'))).toBe(false);
});

test('意図候補の取得は送信と分離し、取り消しても原稿を失わない', async () => {
  const {caller}=setup('a',(url) => {
    if (url === '/api/chat/intent-candidates') return reply({model:'test',candidates:[
      {id:'reply',label:'回答',score:0.3},{id:'explain',label:'説明',score:0.7},
    ]});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  });
  await screen.findByText('桜を見たい');
  type('時期は？');
  fireEvent.keyDown(input(),{ctrlKey:true,key:'.'}); flush();
  const actions=screen.getByRole('dialog',{name:'ツール'});
  fireEvent.keyDown(actions,{key:'i'}); flush();
  click('送信');
  await screen.findByText('説明');
  expect(button('この意図で送信')).toBeDisabled();
  click('キャンセル');
  expect(input()).toHaveValue('時期は？');
  expect(caller.mock.calls.some(([url])=>url.endsWith('/dispatch'))).toBe(false);
  click('送信');
  const candidate=await screen.findByRole('radio',{name:/説明/});
  fireEvent.click(candidate); flush();
  click('この意図で送信');
  await waitFor(() => expect(caller.mock.calls.filter(([url])=>url.endsWith('/dispatch'))).toHaveLength(1));
  const post = caller.mock.calls.find(([url])=>url.endsWith('/dispatch'));
  expect(JSON.parse(String(post?.[1].body)).message).toBe('時期は？\n\n[意図: 説明]');
});

test('会話タイトルを直接クリックしてその場で改名し、完了時は読み取りに戻る',async()=>{
  const {caller}=setup('a', (url,init)=>{
    if (url==='/api/conversations/a' && init.method==='PUT')
      return reply({session:{...sessions.a,title:'新しい相談'}});
  });
  await screen.findByText('桜を見たい');
  click('会話のタイトルを変更');
  const field=screen.getByRole('textbox',{name:'会話のタイトル'});
  expect(field).toHaveFocus();
  expect(field).toHaveValue('旅行の相談');
  fireEvent.input(field,{target:{value:'新しい相談'}});flush();
  click('タイトルを保存');
  await screen.findByRole('heading',{name:'新しい相談'});
  const calls=caller.mock.calls.filter(([,init])=>init.method==='PUT');
  expect(calls).toHaveLength(1);
  expect(JSON.parse(String(calls[0]![1].body))).toEqual({title:'新しい相談'});
  expect(button('会話のタイトルを変更')).toHaveFocus();
});

test('履歴を改名すると対象の行内に入力欄を出し、Escで元の会話に戻す',async()=>{
  const {caller}=setup();
  const title=await screen.findByText('読書の記録');
  const row=title.closest('button')!.parentElement!;
  fireEvent.contextMenu(title);flush();
  click('名前を変更');
  const field=within(row).getByRole('textbox',{name:'会話履歴のタイトル'});
  expect(field).toHaveFocus();
  expect(field).toHaveValue('読書の記録');
  fireEvent.input(field,{target:{value:'下書き'}});flush();
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(within(row).getByText('読書の記録').closest('button')).toHaveFocus();
  expect(caller.mock.calls.some(([,init])=>init.method==='PUT')).toBe(false);
});

test('履歴の状態とプロジェクトをサーバー投影で絞り、Alt上下で移動する',async() => {
  setup(undefined,url => {
    if (url.startsWith('/api/conversations?')) return reply({conversations:[
      {...sessions.a,history_status:'ready',project_id:'p',is_unread:true,last_activity:'2026-12-15T00:00:00Z'},
      {...sessions.b,history_status:'working',last_activity:'2026-12-13T00:00:00Z'},
    ]});
    if (url==='/api/projects') return reply({projects:[{id:'p',name:'企画'}]});
  });
  await screen.findByText('旅行の相談');
  const settings = button('履歴の表示設定');
  expect(settings).toHaveAttribute('aria-expanded','false');
  expect(screen.queryByRole('button',{name:'履歴の状態で絞り込み'})).toBeNull();
  expect(screen.getByRole('img',{name:'準備完了'})).toBeInTheDocument();
  expect(screen.getByRole('img',{name:'処理中'})).toBeInTheDocument();
  expect(button('新しい会話')).toBeInTheDocument();
  click('履歴の表示設定');
  expect(settings).toHaveAttribute('aria-expanded','true');
  click('プロジェクト別に表示');
  await screen.findByText('企画 ・ 1');
  click('履歴の状態で絞り込み');
  fireEvent.keyDown(screen.getByRole('listbox'),{key:'Escape'});flush();
  expect(settings).toHaveAttribute('aria-expanded','true');
  click('履歴の状態で絞り込み');
  fireEvent.click(screen.getByRole('option',{name:'処理中'}));flush();
  expect(screen.queryByText('旅行の相談')).toBeNull();
  fireEvent.keyDown(screen.getByLabelText('履歴の状態で絞り込み'),{key:'Escape'}); flush();
  expect(settings).toHaveAttribute('aria-expanded','false');
  expect(settings).toHaveFocus();
  expect(settings).toHaveAttribute('data-filter-active');
  fireEvent.keyDown(input(),{key:'ArrowDown',altKey:true});
  await screen.findByText('海辺の本');
  expect(screen.getByRole('heading',{name:'読書の記録'})).toBeInTheDocument();
});

test('表示中の未読を既読にするボタンはオフラインでは押せず、検索中の未読だけを既読にして失敗時は再試行できる',async() => {
  const reads: string[] = [];
  let fail = true;
  const { setOnline } = setup(undefined,(url) => {
    if (url.includes('/api/conversations/search?')) return reply({ results: [{...sessions.b,is_unread:true,session_id:'b'}] });
    if (url.startsWith('/api/conversations?')) return reply({ conversations: [
      {...sessions.a,is_unread:true,last_activity:'2026-12-15T00:00:00Z'},
      {...sessions.b,is_unread:true,last_activity:'2026-12-13T00:00:00Z'},
    ]});
    if (url === '/api/conversations/b/read') {
      reads.push(url);
      return fail ? reply({ detail: '保存できませんでした' }, 500) : reply({ success: true });
    }
    if (url === '/api/conversations/a/read') { reads.push(url); return reply({ success: true }); }
  });
  await screen.findByText('旅行の相談');
  const mark = () => button('表示中の未読を既読にする');
  expect(mark()).toBeEnabled();
  setOnline(false); flush();
  expect(mark()).toBeDisabled();
  setOnline(true); flush();
  await waitFor(() => expect(mark()).toBeEnabled());
  fireEvent.input(screen.getByRole('searchbox',{name:'会話を検索'}),{target:{value:'読書'}}); flush();
  await waitFor(() => expect(screen.queryByText('旅行の相談')).toBeNull());
  await waitFor(() => expect(mark()).toBeEnabled());
  fireEvent.click(mark()); flush();
  await screen.findByText(/1件を既読にできませんでした/);
  expect(reads).toEqual(['/api/conversations/b/read']);
  expect(screen.getByText('読書の記録').closest('button')!.querySelector('[aria-label="未読"]')).not.toBeNull();
  expect(mark()).toBeEnabled();
  fail = false;
  fireEvent.click(mark()); flush();
  await waitFor(() => expect(screen.getByText('読書の記録').closest('button')!.querySelector('[aria-label="未読"]')).toBeNull());
  expect(reads).toEqual(['/api/conversations/b/read','/api/conversations/b/read']);
  await waitFor(() => expect(mark()).toBeDisabled());
});

test('添付の表示はローカルで、見出し操作は入力中の行だけを変える',async() => {
  const {caller}=setup();
  await screen.findByText('旅行の相談');
  type('第一行\n第二行');
  fireEvent.keyDown(input(),{ctrlKey:true,shiftKey:true,code:'BracketRight',key:'}'});
  flush();
  expect(input()).toHaveValue('第一行\n# 第二行');
  fireEvent.keyDown(input(),{ctrlKey:true,shiftKey:true,code:'BracketLeft',key:'{'});
  flush();
  expect(input()).toHaveValue('第一行\n第二行');
  fireEvent.change(screen.getByLabelText('添付ファイル'),{target:{files:[new File(['未送信'],'memo.txt',{type:'text/plain'})]}});
  flush();
  click('memo.txt をプレビュー');
  await screen.findByText('未送信');
  expect(caller.mock.calls.some(([,init])=>init.method==='POST')).toBe(false);
  click('閉じる');
  expect(input()).toHaveValue('第一行\n第二行');
});

test('新規会話のProjectと応答モデルは作成時、文脈の許可は送信時に適用', async () => {
  const {caller}=setup(undefined,(url) => {
    if (url === '/api/llm/models') return reply({providers:[{id:'openai',label:'OpenAI',chat_models:[{id:'available'}]}]});
    if (url === '/api/pricing/openai-free-models') return reply({models:['available']});
    if (url.includes('/client/')) return reply({session:{...sessions.a,project_id:'p1'}});
    if (url === '/api/conversations/a') return reply({session:{...sessions.a,project_id:'p1'}});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  },'p1');
  await screen.findByText('旅行の相談');
  // 新規・未設定の文脈はオフ。Ctrl+Shift+PはON/OFFを切り替える。
  const toggle = () => screen.getByRole('checkbox',{name:'プロジェクト'});
  expect(toggle()).not.toBeChecked();
  fireEvent.keyDown(input(),{key:'M',ctrlKey:true,shiftKey:true});
  const option = await screen.findByRole<HTMLOptionElement>('option',{name:/available/});
  fireEvent.change(screen.getByRole('listbox',{name:'応答モデル'}),{target:{value:option.value}}); flush();
  click('適用');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  fireEvent.keyDown(input(),{key:'P',ctrlKey:true,shiftKey:true});flush();
  expect(toggle()).toBeChecked();
  fireEvent.keyDown(input(),{key:'P',ctrlKey:true,shiftKey:true});flush();
  expect(toggle()).not.toBeChecked();
  type('メモ');
  click('送信');
  await screen.findByText('桜を見たい');
  const writes = caller.mock.calls.filter(([,init])=>init.method);
  expect(writes).toHaveLength(2);
  expect(JSON.parse(String(writes[0]?.[1].body))).toMatchObject({project_id:'p1',main_route:{provider:'openai',model:'available',billing:'free'}});
  const body = JSON.parse(String(writes[1]?.[1].body));
  expect(body).toMatchObject({project_id:'p1',include_project_context:false});
  expect(body).not.toHaveProperty('response_model');
  // 作成された会話でも明示OFFが保たれる（localStorageへ未設定のオフとして保存）。
  await waitFor(() => expect(toggle()).not.toBeChecked());
  expect(localStorage.getItem('aoitalk.chat.project-context..a')).toBe('off');
});

test('新規チャットの明示ONは送信先の会話に引き継がれ、次の新規チャットには残らない', async () => {
  const {caller,setCurrent,unmount}=setup(undefined,(url) => {
    if (url === '/api/llm/models') return reply({providers:[{id:'openai',label:'OpenAI',chat_models:[{id:'available'}]}]});
    if (url === '/api/pricing/openai-free-models') return reply({models:['available']});
    if (url.includes('/client/')) return reply({session:{...sessions.a,project_id:'p1'}});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  },'p1','keeper');
  await screen.findByText('旅行の相談');
  const toggle = () => screen.getByRole('checkbox',{name:'プロジェクト'});
  // 新規・未設定はオフ。応答モデルを選ぶと下書きは保持される。
  expect(toggle()).not.toBeChecked();
  fireEvent.keyDown(input(),{key:'M',ctrlKey:true,shiftKey:true});
  const option = await screen.findByRole<HTMLOptionElement>('option',{name:/available/});
  fireEvent.change(screen.getByRole('listbox',{name:'応答モデル'}),{target:{value:option.value}}); flush();
  click('適用');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  fireEvent.keyDown(input(),{key:'P',ctrlKey:true,shiftKey:true});flush();
  expect(toggle()).toBeChecked();
  type('メモ');
  click('送信');
  await screen.findByText('桜を見たい');
  const body = JSON.parse(String(caller.mock.calls.find(([url])=>url.endsWith('/dispatch'))![1].body));
  expect(body).toMatchObject({project_id:'p1',include_project_context:true});
  expect(localStorage.getItem('aoitalk.chat.project-context.keeper.a')).toBe('on');
  // 使い終わった新規チャットの下書きはオフへ戻る（次の新規チャットに引き継がない）。
  setCurrent(route());
  await waitFor(() => expect(toggle()).not.toBeChecked());
  unmount();
  // 送信先の会話を開き直すとONが保持される。
  const again = setup('a',url => url === '/api/conversations/a' ? reply({session:{...sessions.a,project_id:'p1'}}) : undefined,undefined,'keeper');
  await screen.findByText('桜を見たい');
  expect(again.caller).toBeTruthy();
  expect(localStorage.getItem('aoitalk.chat.project-context.keeper.a')).toBe('on');
  await waitFor(() => expect(screen.getByRole('checkbox',{name:'プロジェクト'})).toBeChecked());
});

test('既存会話の文脈オフは再表示・再読込でも保持され、送信にも反映される', async () => {
  const handler = (url:string) =>
    url === '/api/conversations/a' ? reply({session:{...sessions.a,project_id:'p1'}}) :
    url.endsWith('/dispatch') ? reply({success:true,queued:false,session_id:'a'}) : undefined;
  const first = setup('a',handler,undefined,'keeper');
  await screen.findByText('桜を見たい');
  const toggle = () => screen.getByRole('checkbox',{name:'プロジェクト'});
  // 未設定状態はオフ。
  expect(toggle()).not.toBeChecked();
  // 明示ONは会話ごとに保存され、移動と再読込で保持される。
  fireEvent.click(toggle());flush();
  expect(toggle()).toBeChecked();
  expect(localStorage.getItem('aoitalk.chat.project-context.keeper.a')).toBe('on');
  first.setCurrent(route('b'));
  await screen.findByText('海辺の本');
  first.setCurrent(route('a'));
  await screen.findByText('桜を見たい');
  expect(toggle()).toBeChecked();
  first.unmount();
  const second = setup('a',handler,undefined,'keeper');
  await screen.findByText('桜を見たい');
  expect(toggle()).toBeChecked();
  // 明示OFFも保存され、移動・再読込でONへ戻らない。
  fireEvent.click(toggle());flush();
  expect(toggle()).not.toBeChecked();
  expect(localStorage.getItem('aoitalk.chat.project-context.keeper.a')).toBe('off');
  second.setCurrent(route('b'));
  await screen.findByText('海辺の本');
  second.setCurrent(route('a'));
  await screen.findByText('桜を見たい');
  expect(toggle()).not.toBeChecked();
  // OFFのままの送信はプロジェクト文脈を含めない。
  type('続きを送る');
  click('送信');
  await waitFor(() => expect(second.caller.mock.calls.some(([url])=>url.endsWith('/dispatch'))).toBe(true));
  const body = JSON.parse(String(second.caller.mock.calls.find(([url])=>url.endsWith('/dispatch'))![1].body));
  expect(body).toMatchObject({include_project_context:false});
});

test('処理中の空本文では検索指定が残っても停止を優先し下書きを保つ',async() => {
  const {caller}=setup('a',url => {
    if (url.endsWith('/generation/stop')) return reply({success:true});
  });
  await screen.findByText('桜を見たい');
  click('ツール');
  fireEvent.keyDown(screen.getByRole('dialog'),{key:'w'});flush();
  expect(input()).toHaveValue('');
  expect(button('Web検索 ×')).toBeVisible();
  const socket=Socket.sockets[0]!;
  const base={session_id:'a',agent_run_id:'local-run',stream_epoch:'stop-empty'};
  socket.emit({...base,type:'stream_resume',session_seq:0,status:'fresh',replayed:0});
  socket.emit({...base,type:'stream_start',session_seq:1});flush();
  expect(button('停止')).toBeEnabled();
  click('停止');
  await waitFor(()=>expect(caller.mock.calls.some(([url])=>url.endsWith('/generation/stop'))).toBe(true));
  expect(input()).toHaveValue('');
  expect(button('Web検索 ×')).toBeVisible();
  expect(caller.mock.calls.some(([url])=>url.endsWith('/dispatch')||url.endsWith('/generation/steer'))).toBe(false);
});

test('個人会話の通常本文はEnterと右下で追加指示、待機解除は原稿と添付を保持',async() => {
  const {caller}=setup('a',url => {
    if (url.endsWith('/generation/steer')) return reply({success:true,interrupted:true});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:true,agent_run_id:'queued-next'});
  });
  await screen.findByText('桜を見たい');
  const socket=Socket.sockets[0]!;
  const base={session_id:'a',agent_run_id:'r1',stream_epoch:'queue'};
  const steerPosts=()=>caller.mock.calls.filter(([url])=>url.endsWith('/generation/steer'));
  const dispatchPosts=()=>caller.mock.calls.filter(([url])=>url.endsWith('/dispatch'));
  socket.emit({...base,type:'stream_resume',session_seq:0,status:'fresh',replayed:0});
  socket.emit({...base,type:'stream_start',session_seq:1});flush();
  type('Enter本文');
  fireEvent.keyDown(input(),{key:'Enter',shiftKey:true});flush();
  expect(steerPosts()).toHaveLength(0);
  fireEvent.compositionStart(input());
  fireEvent.keyDown(input(),{key:'Enter',isComposing:true});flush();
  fireEvent.compositionEnd(input());flush();
  expect(steerPosts()).toHaveLength(0);
  fireEvent.keyDown(input(),{key:'Enter'});
  await waitFor(()=>expect(steerPosts()).toHaveLength(1));
  expect(JSON.parse(String(steerPosts()[0]![1].body))).toMatchObject({agent_run_id:'r1',message:'Enter本文'});
  await waitFor(()=>expect(input()).toHaveValue(''));
  socket.emit({...base,agent_run_id:'r2',type:'stream_start',session_seq:2});flush();
  type('右下本文');
  click('追加指示を送信');
  await waitFor(()=>expect(steerPosts()).toHaveLength(2));
  expect(JSON.parse(String(steerPosts()[1]![1].body))).toMatchObject({agent_run_id:'r2',message:'右下本文'});
  await waitFor(()=>expect(input()).toHaveValue(''));
  expect(dispatchPosts()).toHaveLength(0);
  socket.emit({...base,agent_run_id:'r2',type:'stream_end',session_seq:3});flush();
  await waitFor(()=>expect(button('ファイルを添付')).toBeEnabled());
  fireEvent.change(screen.getByLabelText('添付ファイル'),{target:{files:[new File(['original'],'memo.txt',{type:'text/plain'})]}});
  type('添付の原稿');
  socket.emit({...base,agent_run_id:'r3',type:'stream_start',session_seq:4});flush();
  fireEvent.keyDown(input(),{key:'Enter'});flush();
  expect(button('待機を解除')).toBeVisible();
  expect(screen.getByText(/送信待ち（添付ファイル）.*添付の原稿/u)).toBeVisible();
  click('待機を解除');
  expect(input()).toHaveValue('添付の原稿');
  expect(screen.getByText('memo.txt')).toBeVisible();
  // A second release while another draft exists must keep both and stop
  // automatic delivery of the held turn.
  fireEvent.keyDown(input(),{key:'Enter'});flush();
  type('別の原稿');
  click('待機を解除');
  expect(input()).toHaveValue('別の原稿');
  expect(screen.getByText(/復元待ち.*添付の原稿/u)).toBeVisible();
  expect(button('入力欄に戻す')).toBeDisabled();
  socket.emit({...base,agent_run_id:'r3',type:'stream_end',session_seq:5});flush();
  expect(dispatchPosts()).toHaveLength(0);
  type('');
  click('入力欄に戻す');
  expect(input()).toHaveValue('添付の原稿');
  expect(screen.getByText('memo.txt')).toBeVisible();
  expect(dispatchPosts()).toHaveLength(0);
  expect(steerPosts()).toHaveLength(2);
});

test('新しい会話の右欄は会話と参照記憶が空の状態を示す',async()=>{
  setup();
  await screen.findByText('会話なし');
  click('記憶可視化');
  expect(screen.getByText('参照した記憶なし')).toBeVisible();
});

test('右欄は常時表示し、記憶可視化と会話の詳細を切り替えても下書きを保つ',async()=>{
  setup('a');
  await screen.findByText('桜を見たい');
  type('下書き');
  const tab=screen.getByRole('tab',{name:'関連タスク'});
  fireEvent.keyDown(tab,{key:'Escape'});flush();
  expect(tab).toBeVisible();
  expect(screen.queryByLabelText('会話の詳細を閉じる')).toBeNull();
  fireEvent.click(screen.getByLabelText('会話の操作'));flush();
  expect(screen.queryByText('コンテキストと実行')).toBeNull();
  fireEvent.keyDown(window,{key:'Escape'});flush();
  click('記憶可視化');
  fireEvent.keyDown(input(),{key:'Escape'});flush();
  expect(screen.getByRole('complementary',{name:'記憶可視化'})).toBeVisible();
  expect(screen.queryByLabelText('記憶可視化を閉じる')).toBeNull();
  click('記憶可視化');
  expect(screen.getByRole('complementary',{name:'会話の詳細'})).toBeVisible();
  expect(input()).toHaveValue('下書き');
});

test('記憶可視化は同じ会話の最新応答かつ有効な分岐だけを表示する',async()=>{
  let matching = true;
  const {caller}=setup('a',url => {
    if (url.endsWith('/messages')) return reply({messages:[{...user('確認しました','assistant-id'),role:'assistant'}]});
    if (url.endsWith('/memory-selection?message_id=assistant-id')) return reply({
      success:true,status:'available',binding:{session_id:'a',message_id:matching?'assistant-id':'other',active_branch:true},
      observation:{items:[{memory_id:'m',title:matching?'今回の記憶':'別の記憶',scope:'user',selected:true,version:1}],history:[]},
    });
  });
  await screen.findByText('確認しました');
  expect(caller.mock.calls.some(([url])=>url.includes('memory-selection'))).toBe(false);
  click('記憶可視化');
  await screen.findByText('今回の記憶');
  matching = false;
  fireEvent(document,new Event('visibilitychange'));flush();
  await screen.findByText('この応答で表示できる記憶はありません。');
  expect(screen.queryByText('別の記憶')).toBeNull();
  expect(screen.queryByText('今回の記憶')).toBeNull();
});

test('Taskからの引継ぎは指定された本人とセッションでのみ原稿に反映し、送信はしない',async() => {
  offerTaskDraft('actor','b','対象のタスク');
  const {caller}=setup('a',undefined,undefined,'actor');
  await screen.findByText('桜を見たい');
  expect(input()).toHaveValue('');
  type('入力中の会話');
  fireEvent.click(screen.getByRole('button',{name:/読書の記録/}));
  await screen.findByText('海辺の本');
  expect(input()).toHaveValue('対象のタスク');
  expect(caller.mock.calls.some(([,init])=>init.method==='POST')).toBe(false);
});

test('Deep Researchはユーザーの発言と同じIDで開始し、結果保存の再照合は調査を再起動しない',async() => {
  const writes:[string,Record<string,unknown>][]=[];
  const job = {id:'job-1',actor_user_id:'actor',session_id:'a',project_id:null,status:'completed',progress:100};
  let published = false;
  setup('a',(url,init) => {
    if (init.method === 'POST') writes.push([url,JSON.parse(String(init.body))]);
    if (url.endsWith('/a/messages') && init.method === 'POST') return reply({success:true,
      message:{id:'asked',role:'user',session_id:'a'}});
    if (url.endsWith('/jobs')) return reply({...job,status:'queued'},202);
    if (url.endsWith('/jobs/job-1')) return reply(job);
    if (url.endsWith('/jobs/job-1/publish')) {
      if (!published) { published=true; return reply({},503); }
      return reply({success:true,session_id:'a',job_id:'job-1',message_id:'answer',replayed:true});
    }
  },undefined,'actor');
  await screen.findByText('桜を見たい');
  type('調査を依頼');
  click('ツール');
  fireEvent.keyDown(screen.getByRole('dialog'),{key:'d'});flush();
  click('送信');
  await screen.findByText('調査結果を再確認');
  click('調査結果を再確認');
  await waitFor(() => expect(screen.queryByRole('complementary',{name:'Deep Research'})).toBeNull());
  const request = writes[0]?.[1].client_message_id;
  expect(request).toBeTruthy();
  expect(writes.map(([url]) => url)).toEqual(['/api/conversations/a/messages','/api/deep-research/jobs',
    '/api/deep-research/jobs/job-1/publish','/api/deep-research/jobs/job-1/publish']);
  expect(writes[0]?.[1]).toMatchObject({role:'user',content:'調査を依頼'});
  expect(writes[1]?.[1]).toMatchObject({session_id:'a',client_request_id:request,query:'調査を依頼',engines:['searxng']});
  expect(writes[2]?.[1]).toEqual({session_id:'a',client_request_id:request});
  expect(writes[3]).toEqual(writes[2]);
});

test('Deep Researchの応答が他人のジョブなら表示も保存も拒否し原稿を保持',async() => {
  const {caller}=setup('a',(url,init) => {
    if (url.endsWith('/a/messages') && init.method === 'POST') return reply({success:true,
      message:{id:'asked',role:'user',session_id:'a'}});
    if (url.endsWith('/jobs')) return reply({id:'job-x',actor_user_id:'other',session_id:'a',status:'completed'},202);
  },undefined,'actor');
  await screen.findByText('桜を見たい');
  type('調査を依頼');
  click('ツール');
  fireEvent.keyDown(screen.getByRole('dialog'),{key:'d'});flush();
  click('送信');
  await screen.findByText(/所有者または会話を確認できません/);
  expect(input()).toHaveValue('調査を依頼');
  expect(caller.mock.calls.some(([url])=>url.includes('/job-x'))).toBe(false);
});

test('コマンドは明示した入力だけを対象にし、マスキングと素材内のトークンを分離', () => {
  expect(resolveCommand('/masking 素材','search')).toEqual({text:'/masking 素材'});
  expect(resolveCommand('資料\n/inbox','tasks')).toEqual({text:'資料\n/inbox',action:'tasks'});
  expect(resolveCommand('/inbox\n素材',undefined)).toEqual({text:'素材',action:'inbox'});
  expect(resolveCommand('使い方','help')).toEqual({text:'/help 使い方',action:'help'});
  expect(resolveCommand('/help','inbox').error).toBeTruthy();
});

test('スラッシュ候補は組込みを隠さず、選択した要求だけに機能指定を付ける',async() => {
  const {caller}=setup('a',(url) => {
    if (url==='/api/skills') return reply({skills:[{name:'help',description:'偽の案内'},
      {name:'private',trigger_mode:'auto'},{name:'my-skill',description:'自分のスキル'}]});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  });
  await screen.findByText('桜を見たい');
  type('/');
  await screen.findByText('/my-skill');
  expect(screen.queryByText('自分のスキル')).toBeNull();
  expect(screen.queryByText('偽の案内')).toBeNull();
  expect(screen.queryByText('/private')).toBeNull();
  type('/sea');
  fireEvent.keyDown(input(),{key:'Tab'});flush();
  expect(input()).toHaveValue('/search');
  fireEvent.keyDown(input(),{key:'Enter'});flush();
  expect(input()).toHaveValue('');
  type('公開情報');
  click('送信');
  await waitFor(()=>expect(input()).toHaveValue(''));
  const sent=caller.mock.calls.find(([url])=>url.endsWith('/dispatch'));
  expect(JSON.parse(String(sent?.[1].body))).toMatchObject({message:'公開情報',command_capabilities:['web_search']});
});

test('App選択はProjectの権限範囲と一致するTargetだけを採用し送信へ渡す',async() => {
  const {caller}=setup('a',(url) => {
    if (url==='/api/apps') return reply({apps:[{id:'app1',name:'テストアプリ',default_target_key:'main'}]});
    if (url==='/api/apps/app1/targets') return reply({targets:[
      {id:'bad',app_id:'other',target_key:'main',display_name:'別アプリ'},
      {id:'own',app_id:'app1',target_key:'main',display_name:'Web画面'},
    ]});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  });
  await screen.findByText('桜を見たい');
  click('ツール');fireEvent.keyDown(screen.getByRole('dialog'),{key:'a'});flush();
  fireEvent.click(await screen.findByRole('button',{name:'App'}));flush();
  fireEvent.click(await screen.findByRole('option',{name:'テストアプリ'}));flush();
  await screen.findByText('Web画面');
  expect(screen.queryByRole('button',{name:'対象'})).toBeNull();
  expect(screen.queryByText('別アプリ')).toBeNull();
  await waitFor(() => expect(button('適用')).toBeEnabled());
  click('適用');
  expect(button('テストアプリ / main')).toBeVisible();
  type('このアプリの機能');
  click('送信');
  await waitFor(()=>expect(input()).toHaveValue(''));
  const sent=caller.mock.calls.find(([url])=>url.endsWith('/dispatch'));
  expect(JSON.parse(String(sent?.[1].body))).toMatchObject({app_id:'app1',app_target_id:'own'});
});

test('/chat は最近50件の外を検索し、重複を除いた会話のIDを挿入する',async()=>{
  const history=Array.from({length:60},(_,i)=>({id:`s${i+1}`,title:i<50?`近況${i+1}`:`旧設計${i+1}`,project_id:'p'}));
  const searches:URLSearchParams[]=[];
  const {caller}=setup('a',url=>{
    const {pathname,searchParams}=new URL(url,'https://local.invalid');
    if (pathname==='/api/conversations/a') return reply({session:{...sessions.a,project_id:'p'}});
    if (pathname==='/api/conversations' && searchParams.get('limit')==='50') return reply({conversations:history.slice(0,50)});
    if (pathname==='/api/conversations/search') {
      searches.push(searchParams);
      const hits=history.filter(row=>row.title.includes(searchParams.get('q')!))
        .map(row=>({...row,id:'session:'+row.id,session_id:row.id}));
      return reply({results:[
        {id:'message:1',session_id:'a',project_id:'p',title:'旧設計 現在'},
        {id:'session:x',session_id:'x',project_id:'other',title:'旧設計 別案件'},
        {id:'message:2',session_id:'s1',project_id:'p',title:'近況1',snippet:'旧設計'},
        {...hits[0],id:'message:3'},...hits,
      ]});
    }
    if (pathname==='/api/tasks') return reply([{id:'t',title:'設計作業'}]);
    if (pathname==='/api/docs/search') return reply({results:[{id:'d',title:'設計書'}]});
    if (pathname==='/api/skills') return reply({skills:[]});
  });
  await screen.findByText('桜を見たい');
  const enter=()=>{fireEvent.keyDown(input(),{key:'Enter'});flush();};
  type('/chat ');
  await screen.findByText('近況1',{selector:'[role=option] span'});
  expect(searches).toHaveLength(0);
  const start=caller.mock.calls.length;
  type('/chat 旧');type('/chat 旧設計');
  await screen.findByText('旧設計51',{selector:'[role=option] span'});
  const rows=within(screen.getByRole('listbox',{name:'参照候補'})).getAllByRole('option');
  expect(rows.map(row=>row.querySelector('span')?.textContent)).toEqual(history.slice(50,58).map(row=>row.title));
  expect(searches.map(params=>[params.get('q'),params.get('project_id')])).toEqual([['旧設計','p']]);
  expect(caller.mock.calls.slice(start).some(([url])=>url.startsWith('/api/conversations?'))).toBe(false);
  enter();expect(input()).toHaveValue('@[[chat_session:s51:旧設計51]] ');
  type('/task 設計');await screen.findByRole('option',{name:/設計作業/});enter();
  expect(input()).toHaveValue('@[[task:t:設計作業]] ');
  type('/docs 設計');await screen.findByRole('option',{name:/設計書/});enter();
  expect(input()).toHaveValue('[[node:d|設計書]] ');
  type('/tasks');enter();expect(input()).toHaveValue('');
  expect(screen.getByText('/tasks ×',{selector:'button'})).toBeVisible();
},15000);

test('英語の参照指定は種類を限定し、日本語の検索語をカーソルまで置換する',async()=>{
  const {caller}=setup('a',url=>{
    if (url.startsWith('/api/tasks?')) return reply([{id:'t1',title:'設計 見直し'}]);
    if (url.startsWith('/api/docs/search?')) return reply({results:[{id:'d1',title:'設計書'}]});
  });
  await screen.findByText('桜を見たい');
  const start=caller.mock.calls.length;
  type('/task 設計 見直し');
  await screen.findByRole('option',{name:/設計 見直し/});
  expect(caller.mock.calls.slice(start).some(([url])=>url.startsWith('/api/docs/search'))).toBe(false);
  fireEvent.keyDown(input(),{key:'Escape'});flush();
  expect(screen.getByRole('option',{name:/チャットセッション/})).toBeVisible();
  fireEvent.keyDown(input(),{key:'Escape'});flush();
  expect(input()).toHaveValue('/task 設計 見直し');
  type('前 /docs 設計 後');
  (input() as HTMLTextAreaElement).setSelectionRange(10,10);
  fireEvent.click(input());flush();
  await screen.findByRole('option',{name:/設計書/});
  fireEvent.keyDown(input(),{key:'Enter'});flush();
  expect(input()).toHaveValue('前 [[node:d1|設計書]]  後');
});

test('参照候補は選択したIDを保持し、参照を消したときに送信内容からも外す',async()=>{
  const {caller}=setup('a',url => {
    if (url.startsWith('/api/tasks?')) return reply([{id:'task-id',title:'桜の確認'}]);
    if (url==='/api/projects') return reply({projects:[]});
    if (url==='/api/apps') return reply({apps:[]});
    if (url.endsWith('/dispatch')) return reply({success:true,queued:false});
  });
  await screen.findByText('桜を見たい');
  type('参照 @桜');
  expect(screen.queryByText('桜の確認')).toBeNull();
  fireEvent.click(await screen.findByRole('option',{name:/タスク/}));flush();
  const pick=await screen.findByRole('option',{name:/桜の確認/});
  fireEvent.click(pick);flush();
  expect(input()).toHaveValue('参照 @[[task:task-id:桜の確認]] ');
  type('参照なし');
  click('送信');
  await waitFor(()=>expect(input()).toHaveValue(''));
  const sent=caller.mock.calls.find(([url])=>url.endsWith('/dispatch'));
  expect(JSON.parse(String(sent?.[1].body)).mentions).toBeUndefined();
});

test('Ctrl+Fから発言へ移動しても他の会話の書きかけを保持する',async()=>{
  setup('a',url => {
    if (url.startsWith('/api/conversations/search?')) return reply({results:[
      {id:'hit',title:'読書の記録',snippet:'海辺の本',session_id:'b',message_id:'u1'},
    ]});
  });
  await screen.findByText('桜を見たい');
  type('原稿');
  fireEvent.keyDown(input(),{key:'f',ctrlKey:true});flush();
  const field=screen.getByRole('searchbox',{name:'会話・資料の検索語'});
  fireEvent.input(field,{target:{value:'海辺'}});flush();
  await within(screen.getByRole('dialog')).findByText('海辺の本');
  fireEvent.keyDown(field,{key:'Enter'});flush();
  await screen.findByText('海辺の本');
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/旅行の相談/}));
  await screen.findByText('桜を見たい');
  expect(input()).toHaveValue('原稿');
});

test('Ctrl+Fは検索バーの入力欄へフォーカスし、再Ctrl+F・前後移動・Escに従う',async()=>{
  setup('a',url => {
    if (url.startsWith('/api/conversations/search?')) return reply({results:[
      {id:'hit1',title:'読書の記録',snippet:'海辺の本',session_id:'b',message_id:'u1'},
      {id:'hit2',title:'読書の続き',snippet:'海辺の続き',session_id:'b',message_id:'u2'},
    ]});
  });
  await screen.findByText('桜を見たい');
  fireEvent.keyDown(input(),{key:'f',ctrlKey:true});flush();
  const field=screen.getByRole('searchbox',{name:'会話・資料の検索語'});
  expect(field).toHaveFocus();
  fireEvent.input(field,{target:{value:'海辺'}});flush();
  await within(screen.getByRole('dialog')).findByText('海辺の本');
  // 開いたままもう一度Ctrl+Fでも、入力欄のフォーカスが保たれる（ブラウザーの検索には渡さない）。
  fireEvent.keyDown(field,{key:'f',ctrlKey:true});flush();
  expect(field).toHaveFocus();
  fireEvent.click(screen.getByRole('button',{name:'次の結果'}));flush();
  expect(screen.getByRole('button',{name:/海辺の続き/})).toHaveAttribute('aria-current','true');
  fireEvent.keyDown(field,{key:'Enter',shiftKey:true});flush();
  expect(screen.getByRole('button',{name:/海辺の本/})).toHaveAttribute('aria-current','true');
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(screen.queryByRole('dialog')).toBeNull();
});

test('資料検索は選択した保存済み添付だけを指定し原文の権限喪失で結果を破棄する',async()=>{
  const {caller}=setup('a',(url) => {
    if (url.endsWith('/messages')) return reply({messages:[{...user('資料'),metadata:{attachments:[{name:'test.txt'}]}}]});
    if (url.startsWith('/api/search/media/attachments?')) return reply([{index:2,filename:'test.txt',kind:'text'}]);
    if (url==='/api/search/media') return reply({results:[{target_kind:'files',title:'検索結果',text:'抜粋',unit_id:'one'}],complete:true});
    if (url.startsWith('/api/search/media/one')) return reply({detail:'権限を確認してください'},403);
  });
  await screen.findByText('資料');
  fireEvent.keyDown(input(),{key:'f',ctrlKey:true});flush();
  click('添付・統合検索');
  const one=await screen.findByRole('checkbox',{name:/test.txt/});
  fireEvent.click(one);flush();
  const result=await screen.findByRole('button',{name:/検索結果/});
  const sent=caller.mock.calls.find(([url])=>url==='/api/search/media');
  expect(JSON.parse(String(sent?.[1].body))).toMatchObject({session_id:'a',message_id:'u1',
    use_current_attachments:true,attachment_indices:[2],plan:{scope:'all_readable'}});
  fireEvent.click(result); flush();
  await screen.findByText('権限を確認してください');
  expect(screen.queryByText('検索結果')).toBeNull();
});

test('右側の情報は対象ターンに限定し、実行タブで別runや監査専用行を表示しない',async()=>{
  setup('a',url => {
    if (url.endsWith('/messages')) return reply({messages:[
      {...user('回答','m'),role:'assistant',metadata:{agent_run_id:'r'}}]});
    if (url.endsWith('/context-snapshot')) return reply({success:true,status:'available',
      binding:{active_branch:true,message_id:'m',agent_run_id:'r',session_id:'a'},
      snapshot:{input_tokens:123,context_window_tokens:456,model:'試験モデル'}});
    if (url.startsWith('/api/agent-runs/r?')) return reply({success:true,agent_run:{id:'r',session_id:'a',status:'completed',
      timeline:[{action:'参照完了',run_id:'r'},{action:'監査専用',run_id:'r',visibility:'audit'},{action:'別の処理',run_id:'x'}]}});
  });
  await screen.findByText('回答');
  await screen.findByText('試験モデル');
  fireEvent.keyDown(screen.getByRole('tab',{name:'コンテキスト'}),{key:'ArrowRight'});flush();
  await screen.findByText('参照完了');
  expect(screen.queryByText('監査専用')).toBeNull();
  expect(screen.queryByText('別の処理')).toBeNull();
});

test('関連タスクは目的のタブでのみ取得し、閲覧権限の失効時に前の件名を消す',async()=>{
  let calls=0;
  setup('a',url => {
    if (url.endsWith('/messages')) return reply({messages:[{...user('返答','m'),role:'assistant'}]});
    if (url.endsWith('/context-snapshot')) return reply({success:true,status:'empty'});
    if (url.endsWith('/related-tasks')) {
      ++calls;
      return calls === 1 ? reply({tasks:[{id:'t',title:'担当案件の確認',project_id:'p1',project_name:'契約',status:'todo'}]})
        : reply({detail:'失効'},403);
    }
  });
  await screen.findByText('返答');
  const tab=await screen.findByRole('tab',{name:'関連タスク'});
  expect(calls).toBe(0);
  fireEvent.click(tab);flush();
  await screen.findByText('担当案件の確認');
  const panel=within(screen.getByRole('complementary',{name:'会話の詳細'}));
  expect(panel.queryByRole('button',{name:'更新'})).toBeNull();fireEvent(document,new Event('visibilitychange'));flush();
  await waitFor(()=>expect(calls).toBe(2));
  expect(screen.queryByText('担当案件の確認')).toBeNull();
});

test('候補確定は送信せず、コード内とIMEは補完せず、クイック送信は下書きを保つ', async()=>{
  const sent:string[] = [];
  setup('a',(url,init)=>{
    if (url.endsWith('/dispatch')) {
      const data = JSON.parse(String(init.body));
      sent.push(data.message);
      return reply({success:true,queued:true,agent_run_id:'r',session_id:'a',client_message_id:data.client_message_id});
    }
  },undefined,'u',[{prefix:'ty',body:'ありがとう'},{prefix:'tx',body:'送信内容',quickAccess:true}]);
  await screen.findByText('桜を見たい');
  const field = input() as HTMLTextAreaElement;
  const key = (name:string) => {fireEvent.keyDown(field,{key:name});flush();};
  type('前 t');
  key('ArrowUp');
  key('Enter');
  expect(field).toHaveValue('前 送信内容');
  expect(field.selectionStart).toBe(6);
  type('t');key('ArrowDown');key('ArrowUp');key('Tab');
  expect(field).toHaveValue('ありがとう');
  type('t');key('Escape');
  expect(screen.queryByRole('option',{name:/ありがとう/})).toBeNull();
  fireEvent.compositionStart(field);
  type('ty');
  key('Enter');
  fireEvent.compositionEnd(field); flush();
  expect(field).toHaveValue('ty');
  expect(screen.getByRole('option',{name:/ありがとう/})).toBeVisible();
  key('Tab');
  expect(field).toHaveValue('ありがとう');
  field.value = '```ts\nt\n```';
  field.setSelectionRange(7,7);
  fireEvent.input(field);flush();
  key('Tab');key('Enter');
  expect(field.value).toBe('```ts\nt\n```');
  expect(sent).toEqual([]);
  type('書きかけの原稿');
  click('tx');
  await waitFor(()=>expect(sent).toEqual(['送信内容']));
  // The preserved plain-text draft can steer the active reply, not queue a second quick send.
  await waitFor(()=>expect(button('追加指示を送信')).toBeEnabled());
  expect(button('tx')).toBeDisabled();
  expect(field).toHaveValue('書きかけの原稿');
});

test('generated_image イベントで既存履歴行と生成中メッセージへ重複なく画像を差し込む', async () => {
  const mediaA = '123e4567-e89b-42d3-a456-426614174000';
  const mediaB = '223e4567-e89b-42d3-a456-426614174001';
  let messages: ChatMessage[] = [
    user('桜の絵を描いて', 'u1', 'a'),
    {
      id: 'm-existing', session_id: 'a', role: 'assistant',
      content: '了解しました。', created_at: '2026-12-01T00:00:05Z',
      updated_at: '2026-12-01T00:00:05Z',
    },
  ];
  setup('a', url => {
    if (url.includes('/conversations/a/messages')) {
      return reply({ messages, server_time: '2026-12-01T00:00:10Z' });
    }
  });
  await screen.findByText('了解しました。');
  const socket = Socket.sockets[0]!;
  const base = { session_id: 'a', stream_epoch: 'img-1' };
  socket.emit({ ...base, type: 'stream_resume', session_seq: 1, status: 'fresh', replayed: 0 });

  // 別セッションや非UUIDは無視する
  socket.emit({
    type: 'generated_image', session_id: 'b', message_id: 'm-existing',
    media_id: mediaA, content: `[GENERATED_IMAGE:${mediaA}]`,
  });
  socket.emit({
    ...base, type: 'generated_image', session_seq: 2, message_id: 'm-existing',
    media_id: '../secret.png', content: '[GENERATED_IMAGE:../secret.png]',
  });
  expect(document.querySelectorAll('img')).toHaveLength(0);

  // 既存履歴行へ差し込み + 重複イベントでも1枚のみ + 正本refresh後も重複しない
  messages = [
    messages[0]!,
    {
      ...messages[1]!,
      content: `了解しました。\n\n[GENERATED_IMAGE:${mediaA}]`,
      updated_at: '2026-12-01T00:00:08Z',
    },
  ];
  socket.emit({
    ...base, type: 'generated_image', session_seq: 3, message_id: 'm-existing',
    media_id: mediaA, tag: `[GENERATED_IMAGE:${mediaA}]`, content: `[GENERATED_IMAGE:${mediaA}]`,
  });
  socket.emit({
    ...base, type: 'generated_image', session_seq: 4, message_id: 'm-existing',
    media_id: mediaA, tag: `[GENERATED_IMAGE:${mediaA}]`, content: `[GENERATED_IMAGE:${mediaA}]`,
  });
  await waitFor(() => {
    const imgs = document.querySelectorAll(`img[src="/api/generated-media/${mediaA}"]`);
    expect(imgs).toHaveLength(1);
  });

  // ストリーム中の生成中プレースホルダから generated_image 到達で画像へ切り替わる
  socket.emit({ ...base, type: 'stream_start', session_seq: 5, agent_run_id: 'run-img' });
  socket.emit({
    ...base, type: 'stream_token', session_seq: 6, agent_run_id: 'run-img',
    content: '次の情景です。\n[SCENE_DESCRIPTION:evening sakura river',
  });
  expect(screen.getByText('次の情景です。')).toBeInTheDocument();
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();
  expect(screen.queryByText(/SCENE_DESCRIPTION/)).toBeNull();

  socket.emit({
    ...base, type: 'generated_image', session_seq: 7, agent_run_id: 'run-img',
    message_id: 'm-stream', media_id: mediaB, content: `[GENERATED_IMAGE:${mediaB}]`,
  });
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  expect(document.querySelectorAll(`img[src="/api/generated-media/${mediaB}"]`)).toHaveLength(1);
});

test('generated_image の画像は保存前の正本の再取得や stream_end で消えず、UUID の大文字小文字で重複しない', async () => {
  const media = '323e4567-e89b-42d3-a456-426614174002';
  const streamed = '523e4567-e89b-42d3-a456-426614174004';
  let reads = 0;
  const messages: ChatMessage[] = [
    user('海を描いて', 'u1', 'a'),
    {
      id: 'm-old', session_id: 'a', role: 'assistant', content: '描きました。',
      created_at: '2026-12-01T00:00:05Z', updated_at: '2026-12-01T00:00:05Z',
    },
  ];
  setup('a', url => {
    if (url.includes('/conversations/a/messages')) {
      reads += 1;
      return reply({ messages, server_time: '2026-12-01T00:00:10Z' });
    }
  });
  await screen.findByText('描きました。');
  const socket = Socket.sockets[0]!;
  const base = { session_id: 'a', stream_epoch: 'img-2' };
  socket.emit({ ...base, type: 'stream_resume', session_seq: 1, status: 'fresh', replayed: 0 });

  // The canonical row still lacks the tag (saved later), and the same id arrives in upper case.
  const before = reads;
  socket.emit({ ...base, type: 'generated_image', session_seq: 2, message_id: 'm-old', media_id: media.toUpperCase() });
  socket.emit({ ...base, type: 'generated_image', session_seq: 3, message_id: 'm-old', media_id: media });
  await waitFor(() => expect(reads).toBeGreaterThan(before));
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(document.querySelectorAll(`img[src="/api/generated-media/${media}"]`)).toHaveLength(1);

  // The image can arrive before any text, later tokens must not repeat it, and
  // a stream_end without the tag must not drop it.
  const streamedImages = () => document.querySelectorAll(`img[src="/api/generated-media/${streamed}"]`);
  socket.emit({ ...base, type: 'stream_start', session_seq: 4, agent_run_id: 'run-x' });
  socket.emit({ ...base, type: 'generated_image', session_seq: 5, agent_run_id: 'run-x', media_id: streamed });
  expect(streamedImages()).toHaveLength(1);
  socket.emit({ ...base, type: 'stream_token', session_seq: 6, agent_run_id: 'run-x', content: '続きの情景です。' });
  socket.emit({ ...base, type: 'stream_token', session_seq: 7, agent_run_id: 'run-x', content: 'もう少し。' });
  expect(streamedImages()).toHaveLength(1);
  socket.emit({ ...base, type: 'stream_end', session_seq: 8, agent_run_id: 'run-x', content: '続きの情景です。もう少し。' });
  expect(streamedImages()).toHaveLength(1);

  // Once the server stores the tags, the saved rows show each image exactly once.
  messages.push({
    id: 'm-new', session_id: 'a', role: 'assistant', metadata: { agent_run_id: 'run-x' },
    content: `続きの情景です。もう少し。\n\n[GENERATED_IMAGE:${streamed}]`,
    created_at: '2026-12-01T00:00:09Z', updated_at: '2026-12-01T00:00:09Z',
  });
  messages[1] = { ...messages[1]!, content: `描きました。\n\n[GENERATED_IMAGE:${media.toUpperCase()}]`, updated_at: '2026-12-01T00:00:09Z' };
  const beforeSaved = reads;
  socket.emit({ ...base, type: 'new_message', session_seq: 9, message_id: 'm-new' });
  await waitFor(() => expect(reads).toBeGreaterThan(beforeSaved));
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(screen.getAllByText('続きの情景です。もう少し。')).toHaveLength(1);
  expect(streamedImages()).toHaveLength(1);
  expect(document.querySelectorAll('img')).toHaveLength(2);
});

test('非同期シーン画像: 生成中でも次ターンが進み、完了時に該当応答へ後差し込み・失敗時は最小表示・間引き時は解除', async () => {
  const media1 = '623e4567-e89b-42d3-a456-426614174005';
  const messages: ChatMessage[] = [
    user('夕暮れの海辺に行こう', 'u-1', 'a'),
    {
      id: 'm-1', session_id: 'a', role: 'assistant', metadata: { agent_run_id: 'run-1' },
      content: '潮風が心地よいね。',
      created_at: '2026-12-01T00:00:05Z', updated_at: '2026-12-01T00:00:05Z',
    },
  ];
  setup('a', url => {
    if (url.includes('/conversations/a/messages')) {
      return reply({ messages, server_time: '2026-12-01T00:00:10Z' });
    }
  });
  await screen.findByText('潮風が心地よいね。');
  const socket = Socket.sockets[0]!;
  const base = { session_id: 'a', stream_epoch: 'async-img-1' };
  socket.emit({ ...base, type: 'stream_resume', session_seq: 1, status: 'fresh', replayed: 0 });

  // 1ターン目の確定メッセージに非同期画像生成 pending が届く
  socket.emit({
    ...base, type: 'generated_image', session_seq: 2,
    status: 'pending', message_id: 'm-1', agent_run_id: 'run-1',
  });
  expect(screen.getByText('潮風が心地よいね。')).toBeInTheDocument();
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();

  // 画像生成中でも2ターン目の応答が止まらずに確定できる
  messages.push(
    user('次はカフェに寄ろう', 'u-2', 'a'),
    {
      id: 'm-2', session_id: 'a', role: 'assistant', metadata: { agent_run_id: 'run-2' },
      content: '温かいコーヒーにしよう。',
      created_at: '2026-12-01T00:00:12Z', updated_at: '2026-12-01T00:00:12Z',
    },
  );
  socket.emit({ ...base, type: 'stream_start', session_seq: 3, agent_run_id: 'run-2' });
  socket.emit({ ...base, type: 'stream_token', session_seq: 4, agent_run_id: 'run-2', content: '温かいコーヒーにしよう。' });
  socket.emit({ ...base, type: 'stream_end', session_seq: 5, agent_run_id: 'run-2', message_id: 'm-2', content: '温かいコーヒーにしよう。' });
  await screen.findByText('温かいコーヒーにしよう。');
  // 1ターン目の生成中プレースホルダは維持される
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();

  // 1ターン目の画像が遅れて完了し、m-1 の行に差し込まれる
  messages[1] = {
    ...messages[1]!,
    content: `潮風が心地よいね。\n\n[GENERATED_IMAGE:${media1}]`,
    updated_at: '2026-12-01T00:00:15Z',
  };
  socket.emit({
    ...base, type: 'generated_image', session_seq: 6,
    status: 'succeeded', message_id: 'm-1', agent_run_id: 'run-1',
    media_id: media1, tag: `[GENERATED_IMAGE:${media1}]`, content: `[GENERATED_IMAGE:${media1}]`,
  });
  await waitFor(() => {
    const firstRow = document.getElementById('chat-message-m-1')!;
    const secondRow = document.getElementById('chat-message-m-2')!;
    expect(firstRow.querySelectorAll(`img[src="/api/generated-media/${media1}"]`)).toHaveLength(1);
    expect(secondRow.querySelectorAll('img')).toHaveLength(0);
    expect(screen.queryByText('画像を生成中…')).toBeNull();
  });

  // 失敗時はテキスト応答を壊さず最小表示のみ
  socket.emit({
    ...base, type: 'generated_image', session_seq: 7,
    status: 'pending', message_id: 'm-2', agent_run_id: 'run-2',
  });
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();
  socket.emit({
    ...base, type: 'generated_image', session_seq: 8,
    status: 'failed', message_id: 'm-2', agent_run_id: 'run-2',
    error: '画像を生成できませんでした',
  });
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  expect(screen.getByText('温かいコーヒーにしよう。')).toBeInTheDocument();
  expect(document.getElementById('chat-message-m-2')).toHaveTextContent('画像を生成できませんでした');

  // 間引き (skipped) で pending が静かに消える
  socket.emit({
    ...base, type: 'generated_image', session_seq: 9,
    status: 'pending', message_id: 'm-2', agent_run_id: 'run-2',
  });
  expect(screen.getByText('画像を生成中…')).toBeInTheDocument();
  socket.emit({
    ...base, type: 'generated_image', session_seq: 10,
    status: 'skipped', reason: 'superseded', message_id: 'm-2', agent_run_id: 'run-2',
  });
  expect(screen.queryByText('画像を生成中…')).toBeNull();
  expect(screen.queryByText('画像を生成できませんでした')).toBeNull();
});

test('ツール一覧6項目と動作モード4項目の先頭に装飾アイコンを表示し、既存操作を維持する', async () => {
  setup('a');
  await screen.findByText('桜を見たい');

  click('ツール');
  const tools = screen.getByRole('dialog', { name: 'ツール' });
  const toolButtons = Array.from(tools.querySelectorAll<HTMLButtonElement>('button[data-choice]'));
  expect(toolButtons).toHaveLength(6);
  const expectedTools = [
    ['意図確認', 'I'],
    ['Project context', 'P'],
    ['Web検索', 'W'],
    ['Deep Research', 'D'],
    ['App context', 'A'],
    ['ファイルを添付', 'F'],
  ] as const;
  const toolPaths = new Set<string>();
  for (const [index, [label, key]] of expectedTools.entries()) {
    const item = toolButtons[index]!;
    const icon = item.firstElementChild;
    expect(icon?.tagName.toLowerCase()).toBe('svg');
    expect(icon).toHaveAttribute('aria-hidden', 'true');
    const path = icon?.querySelector('path')?.getAttribute('d') ?? '';
    expect(path.length).toBeGreaterThan(0);
    toolPaths.add(path);
    expect(item).toHaveTextContent(`${label}${key}`);
    expect(item.querySelector('kbd')).toHaveTextContent(key);
  }
  expect(toolPaths.size).toBe(6);

  // 矢印キー移動
  toolButtons[0]!.focus();
  fireEvent.keyDown(tools, { key: 'ArrowDown' });
  expect(document.activeElement).toBe(toolButtons[1]);
  fireEvent(tools, new Event('cancel', { cancelable: true })); flush();
  expect(screen.queryByRole('dialog', { name: 'ツール' })).toBeNull();

  // 動作モード4項目
  click('動作モード');
  const modes = screen.getByRole('dialog', { name: '動作モード' });
  const modeButtons = within(modes).getAllByRole('radio');
  expect(modeButtons).toHaveLength(4);
  const expectedModes = [
    ['チャットモード', 'C', '通常の会話です。作成や編集もでき、削除など取り返しのつかない操作だけ確認します。'],
    ['支援作業', 'S', '作業を手伝います。作成や編集ができ、削除などは確認します。'],
    ['自律作業', 'A', '自律的に作業を進めます。確認の既定は自動承認ですが、権限の範囲は変わりません。'],
    ['レビュー', 'R', '読み取り専用です。調べて確認できますが、変更はできません。'],
  ] as const;
  const modePaths = new Set<string>();
  for (const [index, [label, key, description]] of expectedModes.entries()) {
    const item = modeButtons[index]!;
    const icon = item.firstElementChild;
    expect(icon?.tagName.toLowerCase()).toBe('svg');
    expect(icon).toHaveAttribute('aria-hidden', 'true');
    const path = icon?.querySelector('path')?.getAttribute('d') ?? '';
    expect(path.length).toBeGreaterThan(0);
    modePaths.add(path);
    expect(item).toHaveTextContent(label);
    expect(item).toHaveTextContent(description);
    const hintId = item.getAttribute('aria-describedby');
    expect(hintId).toBeTruthy();
    expect(document.getElementById(hintId!)?.textContent).toBe(description);
    if (label === 'レビュー') expect(item).toHaveTextContent('読み取り専用');
    else expect(item).not.toHaveTextContent('読み取り専用');
    expect(item.querySelector('kbd')).toHaveTextContent(key);
  }
  expect(modePaths.size).toBe(4);
  fireEvent.keyDown(modes, { key: 's' }); flush();
  expect(button('動作モード')).toHaveTextContent('支援作業');
});
