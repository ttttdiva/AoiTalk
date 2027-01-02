import { mockUploadRequests } from '../../mockUploadRequests';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { Route, ScreenProps } from '../../platform';
import { dated, ResidentScreen } from './DeskTab';
import { createFake } from '../work/fake';
import { createWork } from '../work/store';
import { Beside } from '../work/overview/Beside';
import { activeAttempt, decision } from '../apps/review/ActionReview';
import { awaitingDesk, brief, mergeMessages, posting, type ResidentMessage, type Schema } from './domain';
import { Sequence } from './resident';
import { sourceUrl } from '../apps/opportunities/business';
import { nextRun } from '../settings/assignees/settingsAutomation';
import Screen from './index';

const user = { id: 'owner', username: 'u', display_name: '利用者', role: 'admin', auth_source: 'local' };
const proposal = { id: 'a', owner_user_id: 'owner', version: 3, action_version: 2, payload_hash: 'a'.repeat(64), artifact_hashes: ['b'.repeat(64)],
  action_type: 'engagement.submit_application', execution_mode: 'manual', payload: { message: '応募します' }, status: 'proposed', title: '記事作成',
  deadline_passed: false } satisfies Schema['ActionResponse'];

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  onopen?: () => void;
  onmessage?: (ev: { data: string }) => void;
  onclose?: (ev: { code: number }) => void;
  readyState = 1;
  constructor(readonly url: string) { FakeSocket.all.push(this); }
  emit(data: object) { this.onmessage?.({ data: JSON.stringify(data) }); flush(); }
  close() { this.onclose?.({ code: 1000 }); }
}

type Handler = (path: string, init: RequestInit) => Response | undefined;
function mount(handler: Handler = () => undefined, opening: Route = { section: 'operations' }, autonomous = true, viewer = user, extra: Partial<ScreenProps> = {}) {
  vi.stubGlobal('WebSocket', FakeSocket);
  const fetcher = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input), path = url.split('?')[0]!;
    const value = handler(url, init ?? {});
    if (value) return value;
    if (path === '/api/aoidots/thread') return Response.json({ session_id: 'resident', messages: [] });
    if (path === '/api/automations') return Response.json({ automations: [] });
    if (path === '/api/operations/actions') return Response.json([]);
    if (path === '/api/operations/actions/a') return Response.json(proposal);
    return Response.json({ detail: '想定外の操作' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetcher);
  const [route, setRoute] = createSignal<Route>(opening);
  const props: ScreenProps = {
    get route() { return route(); },
    user: viewer, online: true, registerGuard: () => () => {},
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: autonomous } } as unknown as NonNullable<ScreenProps['capabilities']>,
    navigate(section, id, sub) { setRoute({ section, ...(id && { id }), ...(sub && { sub }) }); },
  };
  const view = render(() => opening.section === 'desk' ? <Beside screen={{ ...props, ...extra }}>{view => <ResidentScreen {...props} {...extra} view={view} />}</Beside> : <Screen {...props} {...extra} />);
  return { unmount: view.unmount, fetcher, route, posts: () => fetcher.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url)) };
}
const click = (name: string | RegExp) => { fireEvent.click(screen.getByRole('button', { name })); flush(); };
const type = (element: HTMLElement, value: string) => { fireEvent.input(element, { target: { value } }); flush(); };
const composer = () => screen.findByLabelText('AoiDotsへのメッセージ');

beforeEach(() => localStorage.clear());
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); FakeSocket.all = []; });

test('AoiDotsの返答にも履歴と配信のリアクションを表示し、同じAPIで付け外しする', async () => {
  const writes: unknown[] = [];
  const mine = { id: 'owner', name: '利用者' };
  mount((url, init) => {
    if (url.startsWith('/api/aoidots/thread')) return Response.json({ session_id: 'resident',
      messages: [{ id: 'a1', role: 'assistant', content: '準備できました',
        metadata: { reactions: [{ emoji: '🎉', users: [mine] }] } }] });
    if (url === '/api/conversations/resident/messages/a1/reactions' && init.method === 'PUT') {
      const change = JSON.parse(String(init.body));
      writes.push(change);
      return Response.json({ reactions: change.on ? [{ emoji: change.emoji, users: [mine] }] : [] });
    }
  });
  const chip = await screen.findByRole('button', { name: '🎉 1人、利用者' });
  expect(chip).toHaveAttribute('aria-pressed', 'true');
  const post = chip.closest('article')!;
  fireEvent.click(chip); flush();
  await waitFor(() => expect(writes[0]).toEqual({ emoji: '🎉', on: false }));
  expect(chip).not.toBeInTheDocument();
  post.focus(); flush();
  click('👍 でリアクション');
  await screen.findByTitle('利用者');
  expect(writes[1]).toEqual({ emoji: '👍', on: true });
  FakeSocket.all[0]!.emit({ type: 'message_reactions', data: { session_id: 'resident', message_id: 'a1',
    reactions: [{ emoji: '👍', users: [mine, { id: 'other', name: '春' }] }] } });
  expect(within(post).getByTitle('利用者、春')).toHaveTextContent('2');
});

test('窓口への相談は、同じ文の送り直しで受付番号を使い回し、他の会話の途中経過を混ぜない', async () => {
  const bodies: Record<string, string>[] = [];
  const { posts } = mount((url, init) => {
    if (url !== '/api/aoidots/messages') return undefined;
    const body = JSON.parse(String(init.body));
    bodies.push(body);
    return bodies.length === 1 ? Response.json({ detail: '通信失敗' }, { status: 503 }) :
      Response.json({ accepted: true, session_id: body.session_id, user_message: { id: 'm', role: 'user', content: body.content, client_message_id: body.client_message_id } }, { status: 202 });
  });
  const input = await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  type(input, '今どこまで進んだ？');
  fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
  expect(bodies).toHaveLength(0);
  click('送信');
  await screen.findByText('通信失敗');
  expect(input).toHaveValue('今どこまで進んだ？');
  click('送信');
  await screen.findByText('考えています');
  expect(input).toHaveValue('');
  expect(bodies[0]).toEqual(bodies[1]);
  expect(posts()).toHaveLength(2);
  const socket = FakeSocket.all[0]!, chunk = { type: 'aoidots.stream', message_id: 'a1', session_id: 'resident', delta: '書き' };
  socket.emit({ ...chunk, session_id: 'not-mine' });
  expect(screen.queryByText('書き')).toBeNull();
  socket.emit(chunk);
  expect(screen.getByText('書き')).toBeInTheDocument();
  socket.emit({ type: 'aoidots.message', session_id: 'resident', message: { id: 'a1', role: 'assistant', content: 'これです。', reply_to_client_message_id: bodies[0]?.client_message_id } });
  expect(screen.queryByText('書き')).toBeNull();
  expect(screen.getByText('これです。')).toBeInTheDocument();
  expect(screen.queryByText('考えています')).toBeNull();
});

test('今日のタスクから新しい仕事を頼み、そのチャットを開く', async () => {
  const api = createFake().api;
  const start = vi.spyOn(api, 'start');
  const work = createWork(user.id, api);
  const { route, fetcher } = mount(url => {
    if (url.startsWith('/api/task-occurrences')) return Response.json([]);
    if (url.startsWith('/api/tasks')) return Response.json([{ id: 't1', title: '資料の整理', project_id: 'p', status: 'todo', priority: 'high', start_at: null, end_at: new Date().toISOString(), all_day: true }]);
    return undefined;
  }, { section: 'desk' }, true, user, { work });
  await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  click('添付・仕事・その他');
  fireEvent.click(await screen.findByRole('button', { name: /資料の整理/ })); flush();
  const field = await composer();
  type(field, '見出しもそろえる');
  fireEvent.keyDown(field, { key: 'Enter' });
  fireEvent.keyDown(field, { key: 'Enter' });
  await waitFor(() => expect(route().section).toBe('work'));
  expect(start).toHaveBeenCalledTimes(1);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ task_id: 't1', text: '見出しもそろえる' }));
  expect(route().id).toBe((await start.mock.results[0]!.value).id);
  expect(fetcher.mock.calls.some(([url]) => String(url).startsWith('/api/aoidots/kanban'))).toBe(false);
  work.dispose();
});

test('添付メニューは矢印とEscで操作でき、新しい会話には前の途中経過を持ち込まない', async () => {
  const { posts } = mount(url => url === '/api/aoidots/reset' ? Response.json({ session_id: 'second' }) : undefined, { section: 'desk' });
  const input = await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  const first = FakeSocket.all[0]!;
  const stream = { type: 'aoidots.stream', message_id: 'a1', session_id: 'resident', delta: '前の返事' };
  first.emit(stream);
  expect(screen.getByText('前の返事')).toBeVisible();
  const more = screen.getByRole('button', { name: '添付・仕事・その他' });
  fireEvent.click(more); flush();
  const file = await screen.findByRole('button', { name: 'ファイルを添付' });
  expect(file).toHaveFocus();
  fireEvent.keyDown(file, { key: 'ArrowDown' }); flush();
  expect(screen.getByRole('button', { name: '新しい会話' })).toHaveFocus();
  fireEvent.keyDown(document, { key: 'Escape' }); flush();
  expect(more).toHaveFocus();
  type(input, '前の下書き');
  click('添付・仕事・その他');
  click('新しい会話');
  click('始める');
  await waitFor(() => expect(FakeSocket.all).toHaveLength(2));
  expect(posts()).toEqual(['/api/aoidots/reset']);
  expect(input).toHaveValue('');
  first.emit(stream);
  expect(screen.queryByText('前の返事')).toBeNull();
});

test('引き出しで書いた相談は全画面へ引き継ぎ、別の利用者には渡さない', async () => {
  const work = createWork(user.id, createFake().api);
  const drawer = mount(undefined, { section: 'operations' }, true, user, { work, dotsDrawer: 'open' });
  type(await composer(), '見積もりについて');
  drawer.unmount();
  const full = mount(undefined, { section: 'desk' }, true, user, { work });
  expect(await composer()).toHaveValue('見積もりについて');
  full.unmount();
  work.dispose();
  const viewer = { ...user, id: 'other' };
  const other = createWork(viewer.id, createFake().api);
  mount(undefined, { section: 'desk' }, true, viewer, { work: other });
  expect(await composer()).toHaveValue('');
  other.dispose();
});

test('窓口の確認だけを表示して版付きで答え、別画面で返事があれば閉じる', async () => {
  const api = createFake().api;
  const answer = vi.spyOn(api, 'answer');
  const work = createWork(user.id, api);
  const { fetcher } = mount(undefined, { section: 'operations' }, true, user, { work, dotsDrawer: 'open' });
  await composer();
  const [ask, other] = await api.asks();
  work.apply({ type: 'chat.ask', ask: other! });
  work.apply({ type: 'chat.ask', ask: { ...ask!, place: 'desk' } });
  flush();
  expect(screen.queryByText(other!.question)).toBeNull();
  await screen.findByText(ask!.question);
  click(/980円/);
  await waitFor(() => expect(screen.queryByText(ask!.question)).toBeNull());
  expect(answer).toHaveBeenCalledWith(ask!.id, { choice: '0', version: ask!.version, text: '' });
  work.apply({ type: 'chat.ask', ask: { ...other!, place: 'desk' } });
  flush();
  expect(screen.getByText(other!.question)).toBeVisible();
  work.apply({ type: 'chat.ask', ask: { ...other!, place: 'desk', version: 2, state: 'answered' } });
  flush();
  expect(screen.queryByText(other!.question)).toBeNull();
  expect(fetcher.mock.calls.some(([url]) => String(url).startsWith('/api/aoidots/kanban'))).toBe(false);
  work.dispose();
});

test('AoiDotsを開く前の画面へ戻れる', async () => {
  const leaveDots = vi.fn();
  mount(undefined, { section: 'desk' }, true, user, { leaveDots });
  await composer();
  click('元の画面に戻る');
  expect(leaveDots).toHaveBeenCalledTimes(1);
});

test.each([1008, 4401, 4403])('接続の権限が切れたら、チャットへのリンクと会話を画面から消す %s', async code => {
  let denied = false;
  mount(url => denied ? Response.json({ detail: '期限切れ' }, { status: 403 }) :
    url.startsWith('/api/aoidots/thread') ? Response.json({ session_id: 'resident', messages: [{
      id: 'a', role: 'assistant', content: '整理する', cards: [{ type: 'chat', id: 'c1', title: '読書の記録' }],
    }] }) : undefined, { section: 'desk' });
  await screen.findByText('整理する');
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  denied = true;
  FakeSocket.all[0]!.onclose!({ code });
  flush();
  await screen.findByText('AoiDotsとの会話を取得できません。');
  expect(screen.queryByText('整理する')).toBeNull();
  expect(screen.queryAllByText('読書の記録')).toHaveLength(0);
});

test('応募は版と添付を固定して一度だけ承認し、食い違ったら読み直すまで止める', async () => {
  const calls: unknown[] = [];
  mount((url, init) => {
    if (url.startsWith('/api/operations/actions?')) return Response.json([proposal]);
    if (!url.endsWith('/approve')) return undefined;
    calls.push(JSON.parse(String(init.body)));
    return Response.json({ detail: '他の版' }, { status: 409 });
  }, { section: 'operations', id: 'confirm', sub: 'act~a' }, false);
  await screen.findByText('応募します');
  click(/この内容で承認/);
  await screen.findByText(/送り直さず/);
  expect(calls).toEqual([{ expected_version: 3, action_version: 2, payload_hash: 'a'.repeat(64), artifact_hashes: ['b'.repeat(64)], reason: null }]);
  expect(screen.queryByRole('button', { name: /手動送信の開始を記録/ })).toBeNull();
});

test('読むだけのリンクでは承認を出さず、読み取り以外を送らない', async () => {
  const { fetcher } = mount(undefined, { section: 'operations', id: 'confirm', sub: 'read~a' }, false);
  await screen.findByText('応募します');
  expect(screen.queryByRole('button', { name: /承認/ })).toBeNull();
  expect(fetcher.mock.calls.every(([, init]) => !init?.method)).toBe(true);
});

test('手動だけの環境では窓口とカンバンを読み込まない', async () => {
  const { fetcher } = mount(undefined, { section: 'operations', id: 'confirm' }, false);
  await screen.findByRole('heading', { name: '確認' });
  expect(screen.queryByRole('button', { name: 'チャット' })).toBeNull();
  await waitFor(() => expect(fetcher).toHaveBeenCalled());
  expect(fetcher.mock.calls.some(([url]) => /aoidots|\/jobs|automations/.test(String(url)))).toBe(false);
});

test('公式の連携と照合できない提案は承認できず、実行中が1つの時だけ結果を入れられる', () => {
  expect(() => decision({ ...proposal, execution_mode: 'provider' }, true, '')).toThrow();
  expect(() => decision({ ...proposal, payload_hash: null }, true, '')).toThrow();
  const attempt = { id: 'one', action_id: 'a', action_version: 2, status: 'running', execution_mode: 'manual' };
  expect(activeAttempt({ ...proposal, attempts: [attempt] })).toEqual(attempt);
  expect(activeAttempt({ ...proposal, attempts: [attempt, { ...attempt, id: 'two' }] })).toBeUndefined();
  expect(activeAttempt({ ...proposal, attempts: [{ ...attempt, action_version: 1 }] })).toBeUndefined();
  expect(sourceUrl('https://a:private@example.invalid/')).toBeUndefined();
  expect(sourceUrl('javascript:void(0)')).toBeUndefined();
  expect(sourceUrl('https://example.invalid/x')).toBe('https://example.invalid/x');
});

test('一覧の説明は最初の文だけを使い、識別番号と記号を除く', () => {
  expect(brief('Task d46046a4-196d-4f81-8062-c9e6ba187edb「極小TTS」の**段階0**を完了しました。\n---\n詳細')).toBe('「極小TTS」の段階0を完了しました。');
  expect(brief('---\n## 結果\n本文')).toBe('結果');
  expect(brief(null)).toBe('');
});

test('募集文はページの案内を除き、仕事の詳細だけを読みやすく出す', () => {
  expect(posting('オススメの仕事 マイページ 仕事の詳細 記事を書く仕事です。 ■内容 ・執筆 ・調査 クライアント情報 フォローする')).toBe('記事を書く仕事です。\n\n■内容\n・執筆\n・調査');
  expect(posting('顧客台帳を整える仕事です')).toBe('顧客台帳を整える仕事です');
});

test('返事が届くまで待ち、受信の抜けを見つける', () => {
  const original: ResidentMessage = { id: 'm', role: 'user', content: '相談', kind: 'message', client_message_id: 'req' };
  const reply: ResidentMessage = { id: 'a', role: 'assistant', content: '確認中', kind: 'message', reply_to_client_message_id: 'req' };
  const all = mergeMessages([original], [{ ...original, id: 'stored' }]);
  expect(all).toHaveLength(1);
  expect(awaitingDesk(all)).toBe(1);
  expect(awaitingDesk([...all, reply])).toBe(0);
  const at = Date.parse('2026-12-23T04:00:00Z');
  expect(awaitingDesk([{ ...original, created_at: '2026-12-23T03:30:00Z' }], at)).toBe(1);
  expect(awaitingDesk([{ ...original, created_at: '2026-12-19T03:30:00Z' }], at)).toBe(0);
  const cursor = new Sequence();
  expect(cursor.accept({ type: 'stream_resume', status: 'fresh', stream_epoch: 'one', session_seq: 2 })).toBe('refresh');
  expect(cursor.accept({ stream_epoch: 'one', session_seq: 3 })).toBe('event');
  expect(cursor.accept({ stream_epoch: 'one', session_seq: 3 })).toBe('duplicate');
  expect(cursor.accept({ stream_epoch: 'one', session_seq: 6 })).toBe('gap');
});

test('日付の見出しは日が変わる所にだけ付き、発言は1件ずつ並ぶ', () => {
  const row = (id: string, day: number): ResidentMessage =>
    ({ id, role: 'assistant', kind: 'report', content: id, created_at: new Date(2026, 11, day, 9).toISOString() });
  const pieces = dated([row('a', 21), row('b', 21), row('c', 22)]);
  expect(pieces.map(piece => piece.entry.id)).toEqual(['a', 'b', 'c']);
  expect(pieces.map(piece => Boolean(piece.heading))).toEqual([true, false, true]);
});

test('窓口の報告は普通の発言として全部並び、実際に答えたモデル名と関連カードが付く', async () => {
  const at = (minute: number) => new Date(Date.now() - minute * 60000).toISOString();
  const work = createWork(user.id, createFake().api);
  await work.reload();
  const { route } = mount(path => path.startsWith('/api/aoidots/thread') ? Response.json({ session_id: 'resident', messages: [
    ...Array.from({ length: 5 }, (_, i) => ({ id: 'm' + i, role: 'assistant', kind: 'report', content: '報告' + i, created_at: at(90 - i) })),
    { id: 'last', role: 'assistant', kind: 'report', content: '取り込みが終わりました。', model: 'Sonnet 5.6 · high', created_at: at(10), cards: [
      { type: 'chat', id: 'clip', title: '取り込みのカード' },
      { type: 'task', id: 'task-1', title: '書類整理', status: 'in_progress', project_id: 'p1' },
      { type: 'doc', id: 'doc-1', title: '取り込み手順' }] }] }) : undefined, { section: 'desk' }, true, user, { work });
  await composer();
  expect(await screen.findByText('取り込みが終わりました。')).toBeTruthy();
  for (let i = 0; i < 5; i++) expect(screen.getByText('報告' + i)).toBeTruthy();
  expect(screen.queryByText(/件の報告|件完了|離席中/)).toBeNull();
  expect(screen.getByText('Sonnet 5.6 · high')).toBeTruthy();
  expect(screen.getByRole('button', { name: /クリップ取り込み.*完了/ })).toBeTruthy();
  work.apply({ type: 'chat.changed', chat: { ...work.chats().find(row => row.id === 'clip')!, status: 'running', line: '確認を進めています' } });
  flush();
  click(/クリップ取り込み.*進行中.*確認を進めています/);
  expect(route()).toMatchObject({ section: 'work', id: 'clip' });
  work.dispose();
  expect(screen.getByRole('button', { name: /取り込み手順/ })).toBeTruthy();
  click(/書類整理/);
  expect(route()).toMatchObject({ section: 'tasks', id: 'task-1', sub: 'p1' });
});

test('タスクから始めた指示は全文を出さず、タスクのカードにする。長い依頼は途中までにする', async () => {
  const at = (minute: number) => new Date(Date.now() - minute * 60000).toISOString();
  const { route } = mount(path => path.startsWith('/api/aoidots/thread') ? Response.json({ session_id: 'resident', messages: [
    { id: 'long', role: 'user', kind: 'message', content: '長い依頼\n'.repeat(40), created_at: at(300) },
    { id: 'task', role: 'user', kind: 'task_dispatch', content: 'Task ID: t-9\n請求書の整理\n\n内部の指示文', created_at: at(200),
      cards: [{ type: 'task', id: 't-9', title: '請求書の整理', status: 'open' }] }] }) : undefined);
  await composer();
  expect(await screen.findByRole('button', { name: /請求書の整理/ })).toBeTruthy();
  expect(screen.queryByText(/内部の指示文/)).toBeNull();
  const fold = screen.getByText(/^長い依頼/).closest('[data-fold]');
  expect(fold).toBeTruthy();
  click('全文を表示');
  expect(fold).not.toHaveAttribute('data-fold');
  click(/請求書の整理/);
  expect(route()).toMatchObject({ section: 'tasks', id: 't-9' });
});

test('会話のモデルは「自動」から選べて、選んだ会話にだけ指定する', async () => {
  const bodies: unknown[] = [];
  const models = [{ id: 'a|x|', label: '上位モデル · high' }, { id: 'b|y|', label: '次点モデル' }];
  mount((url, init) => {
    if (!url.startsWith('/api/aoidots/desk-model')) return undefined;
    if (init.method !== 'PUT') return Response.json({ session_id: 'resident', selected: null, models });
    bodies.push(JSON.parse(String(init.body)));
    return Response.json({ session_id: 'resident', selected: 'b|y|', models });
  });
  await composer();
  const picker = await screen.findByRole('button', { name: '会話のモデル：自動' });
  await waitFor(() => expect(picker).toBeEnabled());
  fireEvent.click(picker);
  flush();
  const list = await screen.findByRole('group', { name: '会話のモデル' });
  await waitFor(() => expect(within(list).getAllByRole('button').map(row => row.textContent)).toEqual(['自動いつもの順位', '上位モデル · high1位', '次点モデル2位']));
  fireEvent.click(within(list).getByRole('button', { name: /次点モデル/ }));
  await screen.findByRole('button', { name: '会話のモデル：次点モデル' });
  expect(bodies).toEqual([{ session_id: 'resident', model: 'b|y|' }]);
  expect(screen.queryByRole('group', { name: '会話のモデル' })).toBeNull();

  // 開き直すと選んだ行に移り、フォーカスが一覧の外にあっても Esc で閉じる。
  const chosen = screen.getByRole('button', { name: '会話のモデル：次点モデル' });
  fireEvent.click(chosen);
  flush();
  const again = await screen.findByRole('group', { name: '会話のモデル' });
  await waitFor(() => expect(document.activeElement).toBe(within(again).getByRole('button', { name: /次点モデル/ })));
  fireEvent.keyDown(document.body, { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('group', { name: '会話のモデル' })).toBeNull());
  expect(document.activeElement).toBe(chosen);
});

test('窓口から話しかけた報告では、待っている返事を片付けない', () => {
  const asked: ResidentMessage = { id: 'm', role: 'user', content: '相談', kind: 'message', client_message_id: 'req' };
  const reply: ResidentMessage = { id: 'a', role: 'assistant', content: '確認中', kind: 'message', reply_to_client_message_id: 'req' };
  const report: ResidentMessage = { id: 'r', role: 'assistant', content: '別のカードが終わりました', kind: 'report', reply_to_client_message_id: 'req' };
  expect(awaitingDesk([asked, reply, report])).toBe(0);
  expect(awaitingDesk([asked, report])).toBe(1);
  expect(awaitingDesk([{ ...asked, client_message_id: 'task-dispatch:x' }])).toBe(0);
});

test('予定を過ぎた自動化は、そのあと動いた記録がない時だけ超過と出す', () => {
  const now = Date.UTC(2026, 11, 22, 20, 0), row = (due: string | null, ran?: string) => ({ next_run_at: due, last_run: ran ? { created_at: ran } : null }) as Parameters<typeof nextRun>[0];
  expect(nextRun(row('2026-12-22T19:00:00Z', '2026-12-22T18:00:00Z'), now)).toBe('late');
  expect(nextRun(row('2026-12-22T19:00:00Z', '2026-12-22T19:30:00Z'), now)).toBe('unknown');
  expect(nextRun(row('2026-12-22T19:58:00Z'), now)).toBe('planned');
  expect(nextRun(row(null), now)).toBe('planned');
});

test('窓口入力で / コマンド（組み込み15件・/lean・スキル）の候補表示・選択・解除・送信ができ、IME変換中は誤送信しない', async () => {
  const sent: Array<{ content: string }> = [];
  mount((path, init) => {
    if (path.startsWith('/api/skills')) {
      return Response.json({ skills: [{ name: 'daily_brief', description: '日次まとめ', trigger_mode: 'manual' }] });
    }
    if (path === '/api/aoidots/messages' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      sent.push({ content: body.content });
      return Response.json({
        accepted: true,
        session_id: body.session_id,
        user_message: { id: 'u-' + sent.length, role: 'user', kind: 'message', content: body.content, client_message_id: body.client_message_id },
      });
    }
    return undefined;
  });
  const input = await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));

  type(input, '/');
  expect(await screen.findByRole('option', { name: /\/lean/ })).toBeTruthy();
  expect(screen.getByRole('option', { name: /\/help/ })).toBeTruthy();
  expect(screen.getByRole('option', { name: /\/search/ })).toBeTruthy();
  expect(screen.getByRole('option', { name: /\/masking/ })).toBeTruthy();
  expect(screen.getByRole('option', { name: /\/project/ })).toBeTruthy();
  expect(screen.getByRole('option', { name: /\/research/ })).toBeTruthy();
  expect(await screen.findByRole('option', { name: /\/daily_brief/ })).toBeTruthy();

  fireEvent.click(screen.getByRole('option', { name: /\/search/ }));
  flush();
  expect(await screen.findByRole('button', { name: '/search ×' })).toBeTruthy();
  type(input, '最新ニュース');
  fireEvent.compositionStart(input);
  fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
  expect(sent).toHaveLength(0);
  fireEvent.compositionEnd(input);
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]!.content).toBe('/search 最新ニュース');
  await waitFor(() => expect(input).toHaveValue(''));

  type(input, '/le');
  fireEvent.keyDown(input, { key: 'Enter' });
  flush();
  expect(input).toHaveValue('/lean ');

  type(input, '/project');
  fireEvent.click(await screen.findByRole('option', { name: /\/project/ }));
  flush();
  const projectChip = await screen.findByRole('button', { name: 'プロジェクト文脈 ×' });
  fireEvent.click(projectChip);
  flush();
  expect(screen.queryByRole('button', { name: 'プロジェクト文脈 ×' })).toBeNull();
});

test('窓口入力の文章途中で @ メンションを検索・挿入して canonical トークンで送信できる', async () => {
  const sent: Array<{ content: string }> = [];
  const taskId = '11111111-1111-4111-8111-111111111111';
  mount((path, init) => {
    if (path.startsWith('/api/tasks')) return Response.json([{ id: taskId, title: '仕様確認タスク' }]);
    if (path.startsWith('/api/projects')) return Response.json({ projects: [] });
    if (path.startsWith('/api/apps')) return Response.json({ apps: [] });
    if (path.startsWith('/api/conversations')) return Response.json({ conversations: [] });
    if (path.startsWith('/api/docs/search')) return Response.json({ results: [{ id: 'doc-1', title: '仕様書Docs' }] });
    if (path.startsWith('/api/explorer/search')) return Response.json({ results: [] });
    if (path === '/api/aoidots/messages' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      sent.push({ content: body.content });
      return Response.json({
        accepted: true,
        session_id: body.session_id,
        user_message: { id: 'm-1', role: 'user', kind: 'message', content: body.content, client_message_id: body.client_message_id },
      });
    }
    return undefined;
  });
  const input = await composer() as HTMLTextAreaElement;
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  input.value = '確認して @仕様';
  input.setSelectionRange(input.value.length, input.value.length);
  type(input, '確認して @仕様');

  const option = await screen.findByRole('option', { name: /仕様確認タスク/ }, { timeout: 2000 });
  expect(screen.getByRole('option', { name: /仕様書Docs/ })).toBeTruthy();
  fireEvent.click(option);
  flush();
  expect(input.value).toContain(`@[[task:${taskId}:仕様確認タスク]]`);

  input.value = input.value + '@仕様書';
  input.setSelectionRange(input.value.length, input.value.length);
  type(input, input.value);
  const docOption = await screen.findByRole('option', { name: /仕様書Docs/ }, { timeout: 2000 });
  fireEvent.click(docOption);
  flush();
  expect(input.value).toContain('[[node:doc-1|仕様書Docs]]');

  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]!.content).toContain(`@[[task:${taskId}:仕様確認タスク]]`);
  expect(sent[0]!.content).toContain('[[node:doc-1|仕様書Docs]]');
});


test('まとめて返事した時は reply_to_client_message_ids の全発言を返事済みにする', () => {
  const first: ResidentMessage = { id: 'u1', role: 'user', content: '京都で5つ', kind: 'message', client_message_id: 'cid-1' };
  const second: ResidentMessage = { id: 'u2', role: 'user', content: 'やっぱ奈良で3つ', kind: 'message', client_message_id: 'cid-2' };
  const merged: ResidentMessage = {
    id: 'a1',
    role: 'assistant',
    content: '奈良の3件です。',
    kind: 'message',
    reply_to_client_message_id: 'cid-1',
    reply_to_client_message_ids: ['cid-1', 'cid-2'],
  };
  expect(awaitingDesk([first, second])).toBe(2);
  expect(awaitingDesk([first, second, merged])).toBe(0);
});

test('返事を待っている間と流れている間に停止ボタンが出て、押すと停止APIを呼ぶ', async () => {
  const stopBodies: unknown[] = [];
  mount((url, init) => {
    if (url === '/api/aoidots/messages' && init.method === 'POST') {
      const body = JSON.parse(String(init.body));
      return Response.json({
        accepted: true,
        session_id: body.session_id,
        user_message: { id: 'u1', role: 'user', kind: 'message', content: body.content, client_message_id: body.client_message_id },
      }, { status: 202 });
    }
    if (url === '/api/aoidots/stop' && init.method === 'POST') {
      stopBodies.push(JSON.parse(String(init.body)));
      return Response.json({ stopped: true, session_id: 'resident' });
    }
    return undefined;
  });
  const input = await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  expect(screen.queryByRole('button', { name: '停止' })).toBeNull();

  type(input, '調べて');
  click('送信');
  await screen.findByText('考えています');
  expect(screen.getByRole('button', { name: '停止' })).toBeInTheDocument();

  const socket = FakeSocket.all[0]!;
  socket.emit({ type: 'aoidots.stream', message_id: 'a1', session_id: 'resident', delta: '調査中' });
  expect(screen.getByText('調査中')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '停止' })).toBeInTheDocument();

  click('停止');
  await waitFor(() => expect(stopBodies).toEqual([{ session_id: 'resident' }]));
});

test('添付は貼り付けで付いて外せ、保存した場所と一緒に送る。送り直しで二度保存しない', async () => {
  mockUploadRequests();
  const bodies: Record<string, unknown>[] = [], saved: string[] = [];
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} }));
  mount((url, init) => {
    if (url === '/api/user/attachments') {
      const file = (init.body as FormData).get('file') as File;
      saved.push(file.name);
      return Response.json({ name: file.name, path: '_users/user_1/attachments/' + file.name, size: file.size });
    }
    if (url !== '/api/aoidots/messages') return undefined;
    const body = JSON.parse(String(init.body));
    bodies.push(body);
    return bodies.length === 1 ? Response.json({ detail: '通信失敗' }, { status: 503 }) :
      Response.json({ accepted: true, session_id: body.session_id, user_message: { id: 'm', role: 'user', content: '', attachments: body.attachments, client_message_id: body.client_message_id } }, { status: 202 });
  });
  const input = await composer();
  await waitFor(() => expect(FakeSocket.all).toHaveLength(1));
  const paste = (files: File[], text = '') => { fireEvent.paste(input, { clipboardData: { files, getData: () => text } }); flush(); };
  paste([new File(['1'], 'a.png', { type: 'image/png' }), new File(['2'], 'b.csv', { type: 'text/csv' })]);
  click('b.csv の添付を外す');
  expect(screen.queryByText('b.csv')).toBeNull();
  click('送信');
  await screen.findByText('通信失敗');
  click('送信');
  await waitFor(() => expect(screen.queryByRole('button', { name: 'a.png の添付を外す' })).toBeNull());
  expect(saved).toEqual(['a.png']);
  expect(bodies[1]).toEqual(bodies[0]);
  expect(bodies[0]).toMatchObject({ content: '', attachments: [{ name: 'a.png', path: '_users/user_1/attachments/a.png' }] });
  expect(screen.getByRole('img', { name: 'a.png' })).toBeInTheDocument();
  paste([], 'あ'.repeat(100_001));
  expect(screen.getByText('貼り付けた文章.txt')).toBeInTheDocument();
  expect(input).toHaveValue('');
  FakeSocket.all[0]!.emit({ type: 'aoidots.doing', session_id: 'resident', doing: 'Webを検索中' });
  expect(screen.getByText('Webを検索中')).toBeInTheDocument();
});
