import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeAll, expect, test, vi } from 'vitest';

import App from './App';
import type { Entry } from './workspace';

const entry: Entry = {
  id: 'a-1', title: '休日', body: '日曜は休み', version: 2,
  status: 'active', source: 'manual', updated_at: '2026-12-13T10:00:00Z',
};
const reply = (data: unknown, status = 200) => Response.json(data, { status });
const page = (...items: Entry[]) => reply({ items, has_more: false });
const item = (name: string) => screen.getByRole('button', { name });
// Keep the initial Vite transform outside Testing Library's DOM polling timeout.
beforeAll(async () => { await Promise.all([import('./shell/Shell'), import('./features/memories')]); });
const title = (name: string) => screen.findByRole('heading', { name }, {timeout:5000});
const openEditor = () => fireEvent.click(item('記憶を訂正'));
const textarea = () => screen.getByRole('textbox', { name: '記憶の内容' });

function setup(signedIn = true) {
  const caller = vi.fn<typeof fetch>();
  history.replaceState(null, '', '/#/memories');
  vi.stubGlobal('fetch', (input: string, init: RequestInit) => {
    if (input === '/api/v2/session' && signedIn) {
      return Promise.resolve(reply({ authenticated:true, user:{ id:'actor', username:'test', role:'user', auth_source:'local' } }));
    }
    if (input === '/api/health') return Promise.resolve(reply({status:'ok'}));
    if (input === '/api/capabilities') return Promise.resolve(reply({ profile:'personal', features:{} }));
    if (input === '/api/users/me/settings') return Promise.resolve(reply({ onboarding_guide:{completed:true} }));
    if (input === '/api/auth/login') signedIn = true;
    if (input === '/api/notifications?unread_only=true') return Promise.resolve(reply([]));
    if (input === '/api/conversations?limit=1') return Promise.resolve(reply({conversations:[]}));
    return caller(input, init);
  });
  return caller;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

test('記憶の訂正は元の版を送信し、新IDの項目を再取得する', async () => {
  const caller = setup()
    .mockResolvedValueOnce(page(entry))
    .mockResolvedValueOnce(reply({ id: 'new', version: 3 }))
    .mockResolvedValueOnce(page({ ...entry, id: 'other' },
      { ...entry, id: 'new', title: '更新後', body: '土曜は休み', version: 3 }));
  render(() => <App />);
  await title('休日');
  // Measure the correction itself separately from a cold route import and jsdom startup.
  const { artifact } = await captureArtifact(async () => {
    openEditor();
    flush();
    const editor = textarea();
    expect(editor).toHaveValue('日曜は休み');
    fireEvent.input(editor, { target: { value: '土曜は休み' } });
    flush();
    fireEvent.click(item('訂正を保存'));
    await title('更新後');
    expect(screen.getByText('記憶を訂正しました。')).toBeInTheDocument();
  }, { scenario: 'workspace-correction' });
  expectNoDiagnostics(artifact);
  expect(caller).toHaveBeenNthCalledWith(2, '/api/v2/workspace/memories/a-1',
    expect.objectContaining({
      method: 'PATCH',
      body: JSON.stringify({ content: '土曜は休み', version: 2 }),
    }));
  const headers = new Headers(caller.mock.calls[1]?.[1]?.headers);
  expect(headers.get('x-aoitalk-client')).toEqual('workspace');
  expect(headers.get('content-type')).toEqual('application/json');
  expect(caller).toHaveBeenCalledTimes(3);
});

test('古い検索の応答は切替先に表示しない。版のない項目は編集できない', async () => {
  const stale = Promise.withResolvers<Response>();
  const caller = setup()
    .mockResolvedValueOnce(page({ ...entry, version: null }))
    .mockReturnValueOnce(stale.promise)
    .mockResolvedValueOnce(page({ ...entry, id: 'updated', version: null, title: '見積り' }));
  render(() => <App />);
  await title('休日');
  expect(screen.queryByText('記憶を訂正')).not.toBeInTheDocument();
  fireEvent.input(screen.getByRole('searchbox'), {target: {value: '東京 & 大阪'}});
  fireEvent.click(item('検索'));
  flush();
  fireEvent.click(item('検索を解除'));
  await title('見積り');
  expect(caller.mock.calls[1]?.[0]).toContain('q=%E6%9D%B1%E4%BA%AC+%26+%E5%A4%A7%E9%98%AA');
  expect(caller.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  stale.resolve(page(entry));
  await stale.promise;
  flush();
  expect(screen.queryByText('記憶を訂正')).not.toBeInTheDocument();
  expect(screen.queryByText('休日')).not.toBeInTheDocument();
});

test('競合した訂正はドラフトと選択を維持。破棄の確認を拒否できる', async () => {
  const caller = setup().mockResolvedValueOnce(page(entry))
    .mockResolvedValueOnce(reply({}, 409));
  vi.spyOn(window, 'confirm').mockReturnValue(false);
  render(() => <App />);
  await title('休日');
  openEditor();
  flush();
  fireEvent.input(textarea(), { target: { value: '金曜は休み' } });
  flush();
  fireEvent.click(item('訂正を保存'));
  expect(await screen.findByRole('alert')).toHaveTextContent('別の編集');
  fireEvent.click(within(screen.getByRole('navigation',{name:'ワークスペース'})).getByRole('link',{name:'Docs'}));
  flush();
  expect(textarea()).toHaveValue('金曜は休み');
  expect(caller).toHaveBeenCalledTimes(2);
});

test('未認証時はログイン後に再取得。再試行・空状態・全端末ログアウトの確認', async () => {
  vi.stubGlobal('BroadcastChannel',undefined);
  vi.stubGlobal('crypto',{getRandomValues:crypto.getRandomValues.bind(crypto)});
  const caller = setup(false)
    .mockResolvedValueOnce(reply({}, 401))
    .mockResolvedValueOnce(reply({ authenticated: true }))
    .mockResolvedValueOnce(reply({ error: { message: '取得に失敗' } }, 503))
    .mockResolvedValueOnce(page())
    .mockResolvedValueOnce(reply({ authenticated: false, global_revocation: true }));
  render(() => <App />);
  await title('ログイン');
  fireEvent.input(screen.getByLabelText('ユーザー名'), { target: {value: 'test'} });
  fireEvent.input(screen.getByLabelText('パスワード'), { target: {value: 'secret'} });
  fireEvent.click(item('ログイン'));
  expect(await screen.findByRole('alert')).toHaveTextContent('取得に失敗');
  fireEvent.click(item('再試行'));
  await screen.findByText('表示できる項目がありません。');
  const loginEvent = localStorage.getItem('aoitalk-workspace-session');
  expect(loginEvent).toBeTruthy();
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  fireEvent.click(item('アカウント'));flush();
  fireEvent.click(screen.getByRole('menuitem',{name:'ログアウト'}));flush();
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('すべての端末'));
  expect(caller).toHaveBeenCalledTimes(4);
  fireEvent.click(item('アカウント'));flush();
  fireEvent.click(screen.getByRole('menuitem',{name:'ログアウト'}));flush();
  await title('ログイン');
  expect(localStorage.getItem('aoitalk-workspace-session')).not.toBe(loginEvent);
  expect(caller.mock.calls.map(call => call[0])).toEqual([
    '/api/v2/session', '/api/auth/login',
    '/api/v2/workspace/memories?limit=50', '/api/v2/workspace/memories?limit=50',
    '/api/auth/logout',
  ]);
});

test.each(['local', 'active_directory'])('%s で認証が失敗しても自動で再送・方式切替しない', async source => {
  const caller = setup(false).mockResolvedValueOnce(reply({}, 401)).mockResolvedValueOnce(reply({}, 401));
  render(() => <App />);
  await title('ログイン');
  const selector = screen.getByLabelText('認証方式');
  const animate = vi.fn();
  const reduce = source === 'active_directory';
  vi.stubGlobal('matchMedia', () => ({matches:reduce}));
  selector.closest('form')!.animate = animate;
  expect(selector).toHaveValue('local');
  if (source !== 'local') fireEvent.change(selector, { target: { value: source } });
  fireEvent.input(screen.getByLabelText('ユーザー名'), { target: {value: 'test'} });
  fireEvent.input(screen.getByLabelText('パスワード'), { target: {value: 'secret'} });
  fireEvent.click(item('ログイン'));
  expect(await screen.findByRole('alert')).toHaveTextContent('認証方式');
  expect(caller).toHaveBeenCalledTimes(2);
  expect(caller).toHaveBeenLastCalledWith('/api/auth/login', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ username: 'test', password: 'secret', credential_source: source }),
  }));
  expect(selector).toHaveValue(source);
  expect(animate).toHaveBeenCalledTimes(reduce ? 0 : 1);
});

test('異常な応答を空と誤認せず、再試行後は矢印キーで読み進める', async () => {
  setup().mockResolvedValueOnce(reply({items:[null],has_more:false}))
    .mockResolvedValueOnce(page(entry, { ...entry, id: 'b', title: '勤務時間' }));
  render(() => <App />);
  expect(await screen.findByRole('alert')).toHaveTextContent('一覧の形式');
  fireEvent.click(item('再試行'));
  await title('休日');
  fireEvent.keyDown(screen.getByRole('button', { name: /休日/ }), { key: 'ArrowDown' });
  await title('勤務時間');
  await waitFor(() => expect(screen.getByRole('button', {name: /勤務時間/})).toHaveFocus());
});

test.each([200,503])('全端末の失効を確認できない場合は再取得せずログインに警告を残す (%i)', async status => {
  const caller = setup().mockResolvedValueOnce(page(entry)).mockResolvedValueOnce(
    reply({authenticated:false,global_revocation:false}, status));
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  render(() => <App />);
  await title('休日');
  fireEvent.click(item('アカウント'));flush();
  fireEvent.click(screen.getByRole('menuitem',{name:'ログアウト'}));flush();
  await title('ログイン');
  expect(screen.getByRole('alert')).toHaveTextContent('全端末のログアウトを確認できません');
  expect(screen.queryByText('休日')).not.toBeInTheDocument();
  expect(caller).toHaveBeenCalledTimes(2);
});

test('別タブのセッション変更で表示中の記憶と下書きを破棄する', async () => {
  vi.stubGlobal('BroadcastChannel', undefined);
  setup().mockResolvedValueOnce(page(entry));
  render(() => <App />);
  await title('休日');
  openEditor();
  flush();
  fireEvent.input(textarea(), { target: { value: '未保存の記憶' } });
  window.dispatchEvent(new StorageEvent('storage', { key: 'aoitalk-workspace-session' }));
  await title('ログイン');
  expect(screen.queryByText('休日')).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue('未保存の記憶')).not.toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('認証状態が変わりました');
});

test('訂正の応答待ちに認証が変わっても新しいセッションで再取得しない', async () => {
  vi.stubGlobal('BroadcastChannel', undefined);
  const receipt = Promise.withResolvers<Response>();
  const caller = setup().mockResolvedValueOnce(page(entry)).mockReturnValueOnce(receipt.promise);
  render(() => <App />);
  await title('休日');
  openEditor();
  flush();
  fireEvent.input(textarea(), { target: { value: '送信済みの訂正' } });
  flush();
  fireEvent.click(item('訂正を保存'));
  await screen.findByText('保存中…');
  window.dispatchEvent(new StorageEvent('storage', { key: 'aoitalk-workspace-session' }));
  await title('ログイン');
  const response = reply({ id: 'new', version: 3 });
  receipt.resolve(response);
  await receipt.promise;
  flush();
  expect(response.bodyUsed).toBe(false);
  expect(caller).toHaveBeenCalledTimes(2);
  expect(screen.getByRole('alert')).toHaveTextContent('認証状態が変わりました');
});

test('初回パスワード変更時に機能を先読みせず、成功後に認証を再確認', async () => {
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'u',password_reset_required:true}}))
    .mockResolvedValueOnce(reply({success:true,session_version:2}))
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'u',username:'user',role:'user',auth_source:'local'}}))
    .mockResolvedValueOnce(reply({profile:'personal',features:{}}))
    .mockResolvedValueOnce(reply({status:'ok'}))
    .mockResolvedValueOnce(reply({onboarding_guide:{version:1,completed:true}}));
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/at/#/change-password');
  render(() => <App />);
  await title('初回パスワードの設定');
  expect(caller).toHaveBeenCalledTimes(1);
  for (const field of ['新しいパスワード','新しいパスワードの確認']) {
    fireEvent.input(screen.getByLabelText(field),{target:{value:'test-password'}});
  }
  fireEvent.click(item('パスワードを更新'));
  await title('アカウント');
  // 認証が確定した後は最初の設定画面だけを読み込み、管理者向けAPIは呼ばない。
  const paths=caller.mock.calls.map(call=>call[0]);
  expect(paths.some(path=>String(path).startsWith('/at/api/users?'))).toBe(false);
  expect(paths.slice(0,6)).toEqual([
    '/at/api/v2/session','/at/api/auth/change-password','/at/api/v2/session',
    '/at/api/capabilities','/at/api/health','/at/api/users/me/settings',
  ]);
  expect(JSON.parse(String(caller.mock.calls[1]?.[1]?.body))).toEqual({new_password:'test-password'});
  expect(location.hash).toEqual('#/settings');
});

test('再設定リンクのトークンをアドレスから消去し、単独の再設定APIにだけ送る',async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(reply({success:true}));
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/at/#/reset-password?token=sample%2Bvalue');
  render(() => <App />);
  await title('パスワードの再設定');
  expect(location.hash).toBe('');
  expect(caller).not.toHaveBeenCalled();
  for (const field of ['新しいパスワード','新しいパスワードの確認']) {
    fireEvent.input(screen.getByLabelText(field),{target:{value:'test-password'}});
  }
  fireEvent.click(item('パスワードを更新'));
  await title('ログイン');
  expect(caller).toHaveBeenCalledTimes(1);
  expect(caller.mock.calls[0]?.[0]).toEqual('/at/api/auth/reset-password');
  expect(JSON.parse(String(caller.mock.calls[0]?.[1]?.body))).toEqual({token:'sample+value',password:'test-password'});
});

test('ログイン中の所有者と機能取得時のユーザーが異なる場合は本文を読み込まない',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'a'}}))
    .mockResolvedValueOnce(reply({profile:'personal',features:{},user:{id:'b'}}));
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/#/memories');
  render(() => <App />);
  await title('ログイン');
  expect(caller).toHaveBeenCalledTimes(2);
  expect(screen.queryByText('個人の記憶')).not.toBeInTheDocument();
});

test('Enterpriseでは個人機能を開かず、未認証機能をバックグラウンド取得しない',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'a'}}))
    .mockResolvedValueOnce(reply({profile:'enterprise',features:{},user:{id:'a'}}))
    .mockResolvedValueOnce(reply({onboarding_guide:{version:1,skipped:true}}));
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/#/personal/finance');
  render(() => <App />);
  await screen.findByRole('main',{name:'今日'});
  expect(location.hash).toBe('#/today');
  fireEvent.click(item('アカウント'));flush();
  expect(screen.queryByRole('menuitem',{name:'ヘルプ'})).toBeNull();
  const menu=within(screen.getByRole('menu',{name:'アカウント操作'}));
  for (const name of ['ユーザー情報','個人台帳','家計簿','職歴','個人Agent']) {
    expect(menu.queryByRole('menuitem',{name})).toBeNull();
  }
  expect(caller.mock.calls.filter(call=>String(call[0]).includes('/api/personal'))).toHaveLength(0);
});

test('常設サイドバーの通知はアカウントの上に配置され、全画面遷移せずポップアップで開く', async () => {
  const caller = vi.fn<typeof fetch>().mockImplementation(async input => {
    const path = String(input);
    if (path === '/api/v2/session') return reply({ authenticated: true, user: { id: 'actor', username: 'test', role: 'user', auth_source: 'local' } });
    if (path === '/api/health') return reply({ status: 'ok' });
    if (path === '/api/capabilities') return reply({ profile: 'personal', features: {} });
    if (path === '/api/users/me/settings') return reply({ onboarding_guide: { version: 1, current_step: 3, completed: true, skipped: false } });
    if (path.startsWith('/api/notifications')) return reply([]);
    return page(entry);
  });
  vi.stubGlobal('fetch', caller);
  history.replaceState(null, '', '/#/memories');
  render(() => <App />);
  await title('休日');

  const nav = screen.getByRole('navigation', { name: 'ワークスペース' });
  expect(nav.querySelector('a[data-page="notifications"]')).toBeNull();
  expect(nav.querySelector('a[data-page="settings"]')).not.toBeNull();

  const notifBtn = item('Alerts');
  const accountBtn = item('アカウント');
  expect(notifBtn.closest('footer')).not.toBeNull();
  expect(notifBtn.closest('footer')).toBe(accountBtn.closest('footer'));
  expect(notifBtn.compareDocumentPosition(accountBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

  const beforeHref = location.href;
  fireEvent.click(notifBtn);
  flush();
  const popup = screen.getByRole('dialog', { name: '通知' });
  expect(popup).toHaveAttribute('aria-modal', 'false');
  expect(location.href).toBe(beforeHref);
  await waitFor(() => expect(caller.mock.calls.some(call => String(call[0]).startsWith('/api/notifications'))).toBe(true));

  // 別画面へ遷移すると通知ポップアップは閉じる
  fireEvent.click(within(nav).getByRole('link', { name: 'Settings' }));
  flush();
  expect(notifBtn).toHaveAttribute('aria-expanded', 'false');
});

test('旧セッションの出典や版違いの情報を表示しない',async()=>{
  setup().mockResolvedValueOnce(page(entry)).mockResolvedValueOnce(reply({
    success:true,memory:{id:entry.id,user_id:'other',scope_type:'user',scope_id:'other',
      status:'active',version:3,source_ref:'非公開の参照元'},
  }));
  render(() => <App />);
  await title('休日');
  fireEvent.click(item('出典を確認'));
  expect(await screen.findByRole('alert')).toHaveTextContent('一覧を更新');
  expect(screen.queryByText('非公開の参照元')).not.toBeInTheDocument();
});

test('他タブで外部接続を無効にすると一覧と保留中の通信を破棄する',async()=>{
  const work = Promise.withResolvers<Response>();
  const caller = vi.fn<typeof fetch>().mockImplementation(async url => {
    const path = String(url);
    if (path === '/api/v2/session') return reply({authenticated:true,user:{id:'actor',role:'user',auth_source:'local'}});
    if (path === '/api/capabilities') return reply({profile:'personal',features:{remote_server_view:true}});
    if (path === '/api/users/me/settings') return reply({settings:{remote_server_connection_enabled:true}});
    if (path === '/api/health') return reply({status:'ok'});
    if (path.startsWith('/api/remote-servers/')) return work.promise;
    throw new Error('想定外の経路');
  });
  vi.stubGlobal('fetch',caller);
  history.replaceState({files:{owner:'actor',id:'remote://office/project',sub:'remote'}},'','/filer');
  render(() => <App />);
  const remoteSignal = () => caller.mock.calls.find(([url])=>String(url).startsWith('/api/remote-servers/'))?.[1]?.signal;
  await waitFor(() => expect(remoteSignal()).toBeDefined());
  const signal = remoteSignal();
  window.dispatchEvent(new StorageEvent('storage',{key:'aoitalk-workspace-disable-remote'}));
  await screen.findByText('外部サーバーへの接続が許可されていません。');
  expect(signal?.aborted).toBe(true);
  work.resolve(reply({data:{files:[{path:'古い一覧',name:'古い一覧'}],directories:[]}}));
  await work.promise;
  flush();
  expect(screen.queryByText('古い一覧')).toBeNull();
});

test('Enterpriseでは誤った機能許可を受けても自律処理の画面や検索先を開かない',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'a',role:'admin'}}))
    .mockResolvedValueOnce(reply({profile:'enterprise',features:{autonomous_agent_runtime:true,remote_server_view:true},user:{id:'a'}}))
    .mockResolvedValueOnce(reply({onboarding_guide:{version:1,skipped:true}}))
    .mockImplementation(async()=>page());
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/#/operations');
  render(() => <App />);
  await screen.findByRole('main',{name:'今日'});
  expect(location.hash).toBe('#/today');
  expect(screen.queryByRole('link',{name:'AoiDots'})).not.toBeInTheDocument();
  fireEvent.click(item('Search'));
  const input = await screen.findByLabelText('横断検索のキーワード');
  fireEvent.input(input,{target:{value:'議事録'}});
  flush();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'検索'}));
  await screen.findByText('表示できる検索結果がありません。');
  expect(caller.mock.calls.some(([url]) => /jobs|aoidots|personal|agents/.test(String(url)))).toBe(false);
});

test('Ctrl+Kの分野は遷移せず検索フィルターとして選択・解除できる',async()=>{
  const caller = setup().mockImplementation(async()=>page());
  history.replaceState(null,'','/#/tasks');
  render(() => <App />);
  fireEvent.click(await screen.findByRole('button',{name:'Search'}));
  const dialog = await screen.findByRole('dialog',{name:'検索と移動'});
  const input = within(dialog).getByLabelText('横断検索のキーワード');
  expect(within(dialog).queryByRole('button',{name:'カレンダー'})).toBeNull();
  const memories = within(dialog).getByRole('button',{name:'個人の記憶に絞り込む'});
  fireEvent.click(memories);
  flush();
  expect(memories).toHaveAttribute('aria-pressed','true');
  expect(dialog).toBeInTheDocument();
  expect(location.hash).toBe('#/tasks');
  fireEvent.input(input,{target:{value:'議事録'}});
  flush();
  fireEvent.click(within(dialog).getByRole('button',{name:'検索'}));
  await within(dialog).findByText('表示できる検索結果がありません。');
  const searches = () => caller.mock.calls.map(([url]) => String(url))
    .filter(url => url.includes('/api/v2/workspace/') && url.includes('q='));
  expect(searches()).toHaveLength(1);
  expect(searches()[0]).toContain('/api/v2/workspace/memories?limit=20&q=');
  fireEvent.click(memories);
  flush();
  expect(memories).toHaveAttribute('aria-pressed','false');
  await waitFor(() => expect(searches().some(url => url.includes('/workspace/tasks?'))).toBe(true));
  expect(searches().some(url => url.includes('/workspace/cards?'))).toBe(false);
  expect(location.hash).toBe('#/tasks');
});

test('個人版の自律実行を明示的に切ったときは手動業務へのリンクだけを保つ',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(reply({authenticated:true,user:{id:'owner',role:'admin'}}))
    .mockResolvedValueOnce(reply({profile:'personal',features:{autonomous_agent_runtime:false},user:{id:'owner'}}))
    .mockResolvedValueOnce(reply({onboarding_guide:{version:1,completed:true}}))
    .mockImplementation(async()=>page());
  vi.stubGlobal('fetch',caller);
  history.replaceState(null,'','/#/memories');
  render(() => <App />);
  fireEvent.click(await screen.findByRole('link',{name:'Apps'}));
  flush();
  expect(screen.queryByRole('link',{name:'AoiDots'})).toBeNull();
  expect(await screen.findByRole('button',{name:'SNS'},{timeout:5000})).toBeEnabled();
  expect(item('自動化')).toBeEnabled();
  expect(screen.queryByRole('link',{name:'エージェント'})).toBeNull();
  fireEvent.click(item('Search'));
  const input = await screen.findByLabelText('横断検索のキーワード');
  fireEvent.input(input,{target:{value:'報告'}});
  flush();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'検索'}));
  await screen.findByText('表示できる検索結果がありません。');
  expect(caller.mock.calls.some(([url]) => /jobs|aoidots|agents/.test(String(url)))).toBe(false);
});

test('メモ帳の自動保存中に追記してすぐ閉じても最後の本文を順番に保存する',async()=>{
  const pending=Promise.withResolvers<Response>();
  const caller=setup().mockResolvedValueOnce(page(entry))
    .mockResolvedValueOnce(reply({success:true,content:'原稿'}))
    .mockReturnValueOnce(pending.promise).mockResolvedValueOnce(reply({success:true}));
  render(()=> <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',altKey:true});
  const field=await screen.findByDisplayValue('原稿');
  const writes=()=>caller.mock.calls.filter(([,options])=>options?.method==='PUT')
    .map(([,options])=>JSON.parse(String(options?.body)).content);
  fireEvent.input(field,{target:{value:'一行目'}});
  await waitFor(()=>expect(writes()).toEqual(['一行目']),{timeout:3000});
  fireEvent.input(field,{target:{value:'一行目\n二行目'}});
  fireEvent.keyDown(field,{key:'s',ctrlKey:true});
  fireEvent.keyDown(field,{key:'Escape'});
  expect(writes()).toEqual(['一行目']);
  pending.resolve(reply({success:true}));
  await waitFor(()=>expect(field).not.toBeInTheDocument());
  expect(writes()).toEqual(['一行目','一行目\n二行目']);
});

test('メモ帳は読み込み完了前からフォーカスされ、IME入力は既存本文の後ろに保存される',async()=>{
  const pending=Promise.withResolvers<Response>();
  const caller=setup().mockResolvedValueOnce(page(entry))
    .mockReturnValueOnce(pending.promise).mockResolvedValueOnce(reply({success:true}));
  render(()=> <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',altKey:true});
  const field=await screen.findByLabelText('メモの内容');
  await waitFor(()=>expect(field).toHaveFocus());
  expect(field).not.toBeDisabled();
  fireEvent.compositionStart(field);
  fireEvent.input(field,{target:{value:'先に入力'}});
  pending.resolve(reply({success:true,content:'以前のメモ'}));
  await new Promise(resolve=>setTimeout(resolve,0));
  expect(field).toHaveValue('先に入力');
  fireEvent.compositionEnd(field);
  await waitFor(()=>expect(field).toHaveValue('以前のメモ\n先に入力'));
  expect(field).toHaveFocus();
  await waitFor(()=>expect(caller.mock.calls.filter(([,options])=>options?.method==='PUT')
    .map(([,options])=>JSON.parse(String(options?.body)).content)).toEqual(['以前のメモ\n先に入力']));
});

test('メモ帳は読み込み前に入力してすぐ閉じても合流して保存してから閉じる',async()=>{
  const pending=Promise.withResolvers<Response>();
  const caller=setup().mockResolvedValueOnce(page(entry))
    .mockReturnValueOnce(pending.promise).mockResolvedValueOnce(reply({success:true}));
  render(()=> <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',altKey:true});
  const field=await screen.findByLabelText('メモの内容');
  await waitFor(()=>expect(field).toHaveFocus());
  fireEvent.input(field,{target:{value:'閉じる前の入力'}});
  fireEvent.keyDown(field,{key:'Escape'});
  expect(field).toBeInTheDocument();
  pending.resolve(reply({success:true,content:'以前のメモ'}));
  await waitFor(()=>expect(field).not.toBeInTheDocument());
  expect(caller.mock.calls.filter(([,options])=>options?.method==='PUT')
    .map(([,options])=>JSON.parse(String(options?.body)).content)).toEqual(['以前のメモ\n閉じる前の入力']);
});

test('メモ帳は本人の原稿を読み、保存に失敗しても閉じず編集を保つ', async () => {
  const caller = setup().mockResolvedValueOnce(page(entry))
    .mockResolvedValueOnce(reply({success:true,content:'以前のメモ'}))
    .mockResolvedValueOnce(reply({},503)).mockResolvedValueOnce(reply({success:true}));
  render(() => <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',altKey:true});
  const field = await screen.findByDisplayValue('以前のメモ');
  fireEvent.input(field,{target:{value:'書き直した内容'}});
  fireEvent.keyDown(field,{key:'Escape'});
  await screen.findByText(/入力内容を残しています/);
  expect(field).toHaveValue('書き直した内容');
  fireEvent.keyDown(field,{key:'Escape'});
  await waitFor(() => expect(field).not.toBeInTheDocument());
  expect(caller.mock.calls.filter(([,options]) => options?.method === 'PUT').map(([url,options]) =>
    [url,JSON.parse(String(options?.body)).content])).toEqual(Array(2).fill(['/api/explorer/memo','書き直した内容']));
  expect(location.hash).toBe('#/memories');
});

test('ヘッダーの作成・メモ帳ボタンを省いてもAlt+Tとサイドバーの検索を使える', async () => {
  setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[{id:'mine',name:'対象案件',owner_id:'actor'}]});
    if (url === '/api/spaces') return reply({spaces:[]});
    if (String(url).includes('/assignee-candidates')) return reply({members:[]});
    if (url === '/api/time-entries/active') return reply(null);
    return reply([]);
  });
  history.replaceState(null,'','/tasks#/tasks//mine');
  render(() => <App/>);
  await screen.findByRole('button',{name:'Search'});
  expect(screen.queryByRole('button',{name:/^(タスク作成|メモ帳)$/})).toBeNull();
  expect(item('Search').closest('aside')).not.toBeNull();
  expect(screen.queryByRole('button',{name:'横断検索を開く'})).toBeNull();
  await screen.findByText('対象案件');
  fireEvent.keyDown(window,{key:'t',altKey:true});flush();
  const editor=await waitFor(()=>{
    const dialog=screen.getByRole('dialog',{name:'タスクを作成'});
    const project=within(dialog).getByLabelText('プロジェクト');
    expect(project.tagName).toBe('SPAN');
    expect(project).toHaveTextContent('対象案件');
    return dialog;
  },{timeout:5000});
  fireEvent.click(within(editor).getByRole('button',{name:'キャンセル'}));
  flush();
  expect(location.hash).toBe('#/tasks//mine');
});

test('別画面からのタスク作成とクリップ取り込みは作業画面を移動しない', async () => {
  const caller = setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[
      {id:'denied',name:'閲覧のみ',owner_id:'else'},
      {id:'mine',name:'自分の案件',owner_id:'actor'},
    ]});
    if (String(url).includes('/assignee-candidates')) return reply({members:[]});
    if (String(url).endsWith('/tags')) return reply([]);
    return page(entry);
  });
  render(() => <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(screen.getByRole('searchbox'),{key:'t'});
  fireEvent.keyDown(window,{key:'t',altKey:true,isComposing:true});
  expect(caller).toHaveBeenCalledTimes(1);
  fireEvent.keyDown(window,{key:'t',altKey:true});
  await screen.findByText('自分の案件');
  const editor = screen.getByRole('dialog',{name:'タスクを作成'});
  expect(within(editor).queryByText('閲覧のみ')).toBeNull();
  fireEvent.click(within(editor).getByRole('button',{name:'キャンセル'}));
  flush();
  fireEvent.keyDown(window,{key:'i',ctrlKey:true,altKey:true});
  await screen.findByRole('dialog',{name:'クリップ取り込み'},{timeout:5000});
  expect(location.hash).toBe('#/memories');
  expect(caller.mock.calls.some(([,options]) => options?.method === 'POST')).toBe(false);
});

test('Alt+Shift+数字は参加中のスペースだけを数え、選択したプロジェクトをタブに引き継ぐ', async () => {
  setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[
      {id:'hidden',space_id:'outside',name:'管理用',is_participating:false},
      {id:'first',space_id:'own',name:'一件目',is_participating:true},
      {id:'second',space_id:'own',name:'二件目',is_participating:true},
    ]});
    if (url === '/api/spaces') return reply({spaces:[{id:'outside',name:'他部署'},{id:'own',name:'部内'}]});
    return page(entry);
  });
  render(() => <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'!',code:'Digit1',altKey:true,shiftKey:true});
  // The space shortcut keeps the entire space selected until a project is chosen.
  await waitFor(() => expect(screen.getByRole('link',{name:'Task'})).toHaveAttribute('href','/tasks#/tasks//space%3Aown'));
  fireEvent.keyDown(window,{key:'P',altKey:true,shiftKey:true});
  const second = await screen.findByRole('option',{name:/^二件目/});
  expect(screen.queryByText('管理用')).toBeNull();
  fireEvent.click(second);
  flush();
  expect(location.hash).toBe('#/memories');
  fireEvent.click(screen.getByRole('link',{name:'Task'}));flush();
  expect(screen.getByRole('link',{name:'カレンダー'})).toHaveAttribute('href','/calendar#/calendar//second');
});

test('プロジェクト画面ではスペースの切替で盤面へ、プロジェクトの選択で詳細へ移り、上部の表示も揃う', async () => {
  setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[
      {id:'one',space_id:'a',name:'一件目'},{id:'two',space_id:'b',name:'二件目'},{id:'three',space_id:'b',name:'三件目'},
    ].map(row => ({...row,owner_id:'other',is_completed:false}))});
    if (url === '/api/spaces') return reply({spaces:[{id:'a',name:'部内'},{id:'b',name:'部外'}]});
    if (String(url).startsWith('/api/project-board')) return reply({generated_at:'2026-04-02T09:00:00',spaces:[],projects:[],conflicts:[]});
    return page(entry);
  });
  location.hash = '#/projects/three';
  render(() => <App/>);
  await screen.findByRole('heading',{name:'三件目'});
  const project=()=>screen.getByRole('button',{name:'プロジェクト',description:'三件目'});
  await waitFor(()=>expect(project()).toHaveAttribute('title','部外 / 三件目'),{timeout:3000});
  expect(screen.getByRole('link',{name:'プロジェクト'})).toHaveAttribute('href','/projects#/projects/three');
  fireEvent.keyDown(window,{key:'!',code:'Digit1',altKey:true,shiftKey:true});
  await waitFor(() => expect(location.hash).toBe('#/projects//space%3Aa'));
  expect(await screen.findByRole('region',{name:'部内'})).toHaveTextContent('一件目');
  fireEvent.keyDown(window,{key:'"',code:'Digit2',altKey:true,shiftKey:true});
  await waitFor(() => expect(location.hash).toBe('#/projects//space%3Ab'));
  fireEvent.keyDown(window,{key:'P',altKey:true,shiftKey:true});
  fireEvent.click(await screen.findByRole('option',{name:/^二件目/}));flush();
  await waitFor(() => expect(location.hash).toBe('#/projects/two'));
  for (const [hash,space,label] of [['#/projects','すべてのスペース','すべてのプロジェクト'],
    ['#/projects//space%3Aa','部内','すべてのプロジェクト'],['#/projects/three','部外','三件目']]) {
    history.replaceState(null,'',hash);
    window.dispatchEvent(new PopStateEvent('popstate'));flush();
    expect(screen.getByRole('button',{name:'スペース',description:space!})).toBeVisible();
    expect(screen.getByRole('button',{name:'プロジェクト',description:label!})).toBeVisible();
  }
  expect(project()).toHaveAttribute('title','部外 / 三件目');
});

test('今日の予定は繰返し発生分と親を二重表示せず、計測停止先を本人に限定する', async () => {
  const task = {id:'t',project_id:'p',title:'原稿',project_name:'執筆',status:'todo',priority:'high',running:true};
  const caller = setup().mockImplementation(async url => {
    if (url === '/api/tasks?projection=today') return reply([task]);
    if (String(url).startsWith('/api/task-occurrences?')) return reply([{task_id:'t',id:'o',title:'今日の原稿',status:'todo'}]);
    if (url === '/api/time-entries/active') return reply({id:'timer',user_id:'actor',ended_at:null});
    if (url === '/api/time-entries/stop') return reply({id:'timer'});
    return page(entry);
  });
  render(() => <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'H',ctrlKey:true,shiftKey:true});
  await screen.findByText('今日の原稿');
  expect(screen.queryByText('原稿')).toBeNull();
  expect(screen.getByRole('main',{name:'今日'})).toHaveTextContent('今日の原稿');
  expect(screen.getByRole('link',{name:'Today'})).toHaveAttribute('aria-current','page');
  fireEvent.click(item('Search'));flush();
  fireEvent.keyDown(screen.getByRole('searchbox'),{key:'s'});
  fireEvent.click(within(screen.getByRole('dialog',{name:'検索と移動'})).getByRole('button',{name:'閉じる'}));flush();
  fireEvent.keyDown(window,{key:'s',repeat:true});
  expect(caller.mock.calls.some(([url]) => String(url).includes('time-entries'))).toBe(false);
  fireEvent.keyDown(window,{key:'s'});
  await waitFor(() => expect(caller).toHaveBeenCalledWith('/api/time-entries/stop',
    expect.objectContaining({method:'POST',body:JSON.stringify({time_entry_id:'timer'})})));
});

test('Ctrl+Pは最近のDocsと別名を検索し、入力途中の古い結果を開かない', async () => {
  const caller = setup().mockImplementation(async url => {
    if (String(url).startsWith('/api/docs/pages?')) {
      const q = new URL(String(url),location.origin).searchParams.get('q');
      return reply({pages:[{id:'n1',title:q ? '検索した文書' : '最近の文書',matched_alias:q,breadcrumb:['設計']}]});
    }
    return page(entry);
  });
  render(() => <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',ctrlKey:true});
  await screen.findByText('最近の文書');
  const input = screen.getByRole('combobox',{name:'Docsページを検索'});
  fireEvent.input(input,{target:{value:'別名'}});
  flush();
  fireEvent.keyDown(input,{key:'Enter'});
  expect(location.hash).toBe('#/memories');
  await screen.findByText('検索した文書');
  fireEvent.keyDown(input,{key:'p',ctrlKey:true});
  flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(caller.mock.calls.filter(([path]) => String(path).startsWith('/api/docs/pages?'))).toHaveLength(2);
});

test('旧版の選択を現在の参加案件とスペースの両方に照合し、Filesの移動先に反映する', async () => {
  localStorage.setItem('selectedSpaceId','local:space1');
  localStorage.setItem('selectedProjectId','local:work');
  setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[{id:'work',name:'受入案件',space_id:'space1',is_participating:true}]});
    if (url === '/api/spaces') return reply({spaces:[{id:'space1',name:'部内'}]});
    return page(entry);
  });
  render(() => <App/>);
  await screen.findByRole('button',{name:'プロジェクト',description:'受入案件'});
  expect(screen.getByRole('link',{name:'Files'})).toHaveAttribute('href','/filer');
  expect(location.hash).toBe('#/memories');
});

test('保存された案件が非参加になっていれば表示やChatのコンテキストに使わない', async () => {
  localStorage.setItem('aoitalk-selected-project:actor',JSON.stringify(['space1','revoked']));
  const caller=setup().mockImplementation(async url => {
    if (url === '/api/projects') return reply({projects:[{id:'revoked',name:'権限失効',space_id:'space1',is_participating:false}]});
    return page(entry);
  });
  render(() => <App/>);
  await screen.findAllByText('休日');
  expect(caller.mock.calls.some(([url]) => url === '/api/projects')).toBe(true);
  expect(caller.mock.calls.some(([url]) => url === '/api/spaces')).toBe(false);
  expect(screen.queryByText('権限失効')).toBeNull();
  expect(screen.getByRole('link',{name:'Files'})).toHaveAttribute('href','/filer');
});

test('疑問符は現在の権限で検索できるキー一覧を表示する', async()=>{
  const calls=setup().mockResolvedValueOnce(page(entry));
  render(()=> <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(screen.getByRole('searchbox'),{key:'?',shiftKey:true});
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.keyDown(window,{key:'?',shiftKey:true});
  const help=within(await screen.findByRole('dialog',{name:'ショートカット一覧'}));
  expect(help.getByText('Alt+5')).toBeVisible();
  expect(help.queryByText('Alt+Shift+R')).toBeNull();
  fireEvent.input(help.getByRole('searchbox'),{target:{value:'フォルダをブックマーク'}});
  flush();
  expect(help.getByText('Ctrl+D')).toBeVisible();
  expect(help.queryByText('Alt+5')).toBeNull();
  fireEvent.click(help.getByRole('button',{name:'閉じる'}));
  expect(calls.mock.calls.some(([,init])=>init?.method==='PATCH')).toBe(false);
});

test('メモ帳の見出し操作はIME確定中に変更せず、Ctrl+Sで変更後の本文を送る',async()=>{
  const calls=setup().mockResolvedValueOnce(page(entry)).mockResolvedValueOnce(reply({success:true,content:'題名'}))
    .mockResolvedValueOnce(reply({success:true}));
  render(()=> <App/>);
  await screen.findAllByText('休日');
  fireEvent.keyDown(window,{key:'p',altKey:true});
  const memo=await screen.findByDisplayValue('題名');
  const option={ctrlKey:true,shiftKey:true,code:'BracketRight',key:'}'};
  fireEvent.keyDown(memo,{...option,isComposing:true});
  expect(memo).toHaveValue('題名');
  fireEvent.keyDown(memo,option);
  expect(memo).toHaveValue('# 題名');
  fireEvent.keyDown(memo,{key:'s',ctrlKey:true});
  await waitFor(()=>expect(calls).toHaveBeenCalledWith('/api/explorer/memo',
    expect.objectContaining({method:'PUT',body:JSON.stringify({content:'# 題名'})})));
});

test('スペース番号は取得を待つ間にもダイアログを開かず最後に押した番号を選び、旧スペースごとの案件を復元する',async()=>{
  localStorage.setItem('lastProjectIdBySpace',JSON.stringify({'local:s3':'local:past'}));
  const pending=Promise.withResolvers<Response>();
  const caller=setup().mockImplementation(async url=>{
    if(url==='/api/projects')return pending.promise;
    if(url==='/api/spaces')return reply({spaces:['s1','s2','s3'].map(id=>({id,name:id,color:id==='s3'?'#1479A8':'#FF6600'}))});
    return page(entry);
  });
  render(()=><App/>);
  await screen.findAllByText('休日');
  for(const n of [1,3]){
    fireEvent.keyDown(window,{key:String(n),code:'Digit'+n,altKey:true,shiftKey:true});flush();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('listbox',{name:'スペースの候補'})).toBeNull();
  }
  pending.resolve(reply({projects:[
    ...['s1','s2','s3'].map(id=>({id:'p'+id,space_id:id,name:'案件'+id,color:'#102030'})),
    {id:'past',space_id:'s3',name:'前回の案件',metadata:{color:'#BC3412'}},
  ]}));
  await waitFor(()=>expect(screen.getByRole('link',{name:'Task'})).toHaveAttribute('href','/tasks#/tasks//space%3As3'));
  expect(JSON.parse(localStorage.getItem('aoitalk-selected-project:actor')!)).toEqual(['s3','past']);
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.keyDown(window,{key:'P',altKey:true,shiftKey:true});flush();
  const menu=await screen.findByRole('listbox',{name:'プロジェクトの候補'});
  const swatch=(name:RegExp)=>screen.getByRole('option',{name}).querySelector('span');
  expect(swatch(/^案件s3/)).toHaveStyle({color:'#102030'});
  expect(swatch(/^前回の案件/)).toHaveStyle({color:'#BC3412'});
  const projectIcon=swatch(/^前回の案件/)?.querySelector('path')?.getAttribute('d');
  expect(projectIcon).toBeTruthy();
  expect(within(menu).queryByText('案件s1')).toBeNull();
  const search=screen.getByRole('combobox',{name:'プロジェクトを検索'});
  fireEvent.input(search,{target:{value:'Ｓ３　前回'}});flush();
  expect(within(menu).getByRole('option',{name:/^前回の案件/})).toBeVisible();
  expect(within(menu).queryByRole('option',{name:/^案件s3/})).toBeNull();
  expect(caller.mock.calls.filter(([url])=>String(url)==='/api/projects')).toHaveLength(1);
  fireEvent.keyDown(search,{key:'Escape'});flush();
  expect(menu).not.toBeInTheDocument();
  expect(item('プロジェクト')).toHaveFocus();
  fireEvent.keyDown(window,{key:'S',altKey:true,shiftKey:true});flush();
  expect(swatch(/^s1/)).toHaveStyle({color:'#FF6600'});
  expect(swatch(/^s3/)).toHaveStyle({color:'#1479A8'});
  expect(swatch(/^s3/)?.querySelector('path')?.getAttribute('d')).not.toBe(projectIcon);
  expect(screen.getByRole('option',{name:/^s3/})).toHaveAttribute('aria-selected','true');
});


test('折りたたみ中にもテーマを切り替え、再表示時に保存した選択を反映する',async()=>{
  setup().mockImplementation(async()=>page(entry));
  localStorage.setItem('aoitalk-theme','light');
  const first=render(()=><App/>);
  await title('休日');
  const rail=screen.getByRole('navigation',{name:'ワークスペース'}).closest('aside')!;
  expect(rail.closest('[data-compact]')).toHaveAttribute('data-compact','yes');
  fireEvent.click(item('アカウント'));flush();
  fireEvent.click(within(rail).getByRole('button',{name:'ダークテーマに切り替え'}));flush();
  expect(document.documentElement.dataset.theme).toBe('dark');
  expect(localStorage.getItem('aoitalk-theme')).toBe('dark');
  first.unmount();
  render(()=><App/>);
  await title('休日');
  fireEvent.click(item('アカウント'));flush();
  fireEvent.click(item('ライトテーマに切り替え'));flush();
  expect(document.documentElement.dataset.theme).toBe('light');
  expect(localStorage.getItem('aoitalk-theme')).toBe('light');
});

test('タスクからプロジェクト・レポートを選択でき、権限外の業務は表示しない',async()=>{
  setup().mockImplementation(async()=>page(entry));
  render(()=><App/>);
  await title('休日');
  const rail=within(screen.getByRole('navigation',{name:'ワークスペース'}));
  expect(rail.queryByRole('button',{name:'その他のツール'})).toBeNull();
  expect(rail.queryByRole('link',{name:'エージェント'})).toBeNull();
  expect(rail.getByRole('link',{name:/^Today/})).toHaveAttribute('aria-keyshortcuts','Control+h Control+Shift+h');
  const files=rail.getByRole('link',{name:'Files'});
  const apps=rail.getByRole('link',{name:'Apps'});
  expect(apps).toHaveAttribute('href','/apps');
  expect(apps).toHaveAttribute('aria-keyshortcuts','Alt+7');
  files.focus();
  fireEvent.keyDown(files,{key:'ArrowDown'});
  expect(apps).toHaveFocus();
  fireEvent.keyDown(apps,{key:'ArrowUp'});
  expect(files).toHaveFocus();
  fireEvent.keyDown(window,{key:'2',altKey:true});flush();
  const tabs=within(screen.getByRole('navigation',{name:'タスクの切り替え'}));
  expect(tabs.getByRole('link',{name:'プロジェクト'})).toHaveAttribute('href','/projects');
  expect(tabs.getByRole('link',{name:'レポート'})).toHaveAttribute('href','/reports');
  fireEvent.click(apps);flush();
  expect(apps).toHaveAttribute('aria-current','page');
});

test('アカウントは共通操作と本人の設定をまとめ、変換中は移動しない',async()=>{
  setup().mockImplementation(async()=>page(entry));
  render(()=><App/>);
  await title('休日');
  const rail=screen.getByRole('navigation',{name:'ワークスペース'});
  expect(rail.querySelector('[data-page="personal"],[data-page="memories"]')).toBeNull();
  fireEvent.click(item('アカウント'));flush();
  expect(screen.queryByRole('menuitem',{name:'ヘルプ'})).toBeNull();
  const menu=within(screen.getByRole('menu',{name:'アカウント操作'}));
  expect(menu.queryByRole('menuitem',{name:/スペース|プロジェクト/})).toBeNull();
  for (const name of ['すぐ書く','サーバーの状態','ショートカット一覧','ユーザー情報','アイコン画像を変更','ユーザー設定','ログアウト']) {
    expect(menu.getByRole('menuitem',{name})).toBeEnabled();
  }
  expect(screen.queryByRole('button',{name:'ログアウト'})).toBeNull();
  const info=menu.getByRole('menuitem',{name:'ユーザー情報'});
  fireEvent.keyDown(info,{key:'u',isComposing:true});flush();
  expect(location.hash).toBe('#/memories');
  fireEvent.keyDown(info,{key:'u'});flush();
  expect(location.pathname).toBe('/personal');
  expect(screen.queryByRole('menu',{name:'アカウント操作'})).toBeNull();
});

test('Alt+Shift+S/D は入力欄の伝播停止に先行し、物理キーを認識しリピートを無視する',async()=>{
  history.replaceState(null,'','/#/memories');
  vi.stubGlobal('fetch',async(path:string)=>{
    if(path==='/api/v2/session')return reply({authenticated:true,user:{id:'actor',username:'test',role:'user',auth_source:'local'}});
    if(path==='/api/capabilities')return reply({profile:'personal',features:{autonomous_agent_runtime:true}});
    if(path==='/api/users/me/settings')return reply({onboarding_guide:{completed:true}});
    if(path==='/api/projects')return reply({projects:[]});
    if(path==='/api/spaces')return reply({spaces:[]});
    return page(entry);
  });
  render(()=><App/>);
  await title('休日');
  const field=screen.getByRole('searchbox');
  const stop=vi.fn((event:Event)=>event.stopPropagation());
  field.addEventListener('keydown',stop);
  const chord=(code:string,extra:KeyboardEventInit={})=>{
    const target=document.querySelector('dialog[open],[data-combo-popup][data-open=yes] input') ?? field;
    if(target===field)field.focus();
    fireEvent.keyDown(target,{key:'Unidentified',code,altKey:true,shiftKey:true,...extra});
    flush();
  };
  for(const code of ['KeyS','KeyD']) {
    for(const extra of [{repeat:true},{ctrlKey:true},{metaKey:true}]) {
      chord(code,extra);
      expect(document.querySelector('[data-combo-popup][data-open=yes],dialog[open]')).toBeNull();
    }
  }
  for(const extra of [{isComposing:true},{keyCode:229}]) {
    chord('KeyS',extra);
    chord('',{key:'Process',...extra});
    expect(document.querySelector('[data-combo-popup][data-open=yes],dialog[open]')).toBeNull();
  }
  stop.mockClear();
  chord('KeyS');
  expect(screen.getByRole('listbox',{name:'スペースの候補'})).toBeVisible();
  chord('KeyS',{repeat:true});
  expect(screen.getByRole('listbox',{name:'スペースの候補'})).toBeVisible();
  chord('KeyD');
  expect(screen.queryByRole('listbox',{name:'スペースの候補'})).toBeNull();
  expect(screen.getByRole('dialog',{name:'AoiDots'})).toBeVisible();
  expect(location.hash).toBe('#/memories');
  chord('KeyD',{repeat:true});
  expect(screen.getByRole('dialog',{name:'AoiDots'})).toBeVisible();
  chord('KeyD');
  expect(screen.queryByRole('dialog',{name:'AoiDots'})).toBeNull();
  expect(location.hash).toBe('#/memories');
  expect(stop).not.toHaveBeenCalled();
});

function signedInWithDots(url = '/#/memories') {
  history.replaceState(null,'',url);
  vi.stubGlobal('fetch',async(path:string)=>{
    if(path==='/api/v2/session')return reply({authenticated:true,user:{id:'actor',username:'test',role:'user',auth_source:'local'}});
    if(path==='/api/capabilities')return reply({profile:'personal',features:{autonomous_agent_runtime:true}});
    if(path==='/api/users/me/settings')return reply({onboarding_guide:{completed:true}});
    if(path==='/api/projects')return reply({projects:[]});
    if(path==='/api/spaces')return reply({spaces:[]});
    if(path.startsWith('/api/aoidots/chats'))return reply({chats:[]});
    if(path==='/api/aoidots/asks')return reply([]);
    if(path.startsWith('/api/aoidots/thread'))return reply({session_id:'resident',messages:[]});
    if(path.startsWith('/api/operations/actions'))return reply([]);
    if(path==='/api/automations')return reply({automations:[]});
    if(path.startsWith('/api/chat/'))return reply({sessions:[],messages:[]});
    return page(entry);
  });
}

test('チャットの入力欄からAlt+Shift+DでAoiDots全画面へ移り、下書きを保って戻れる',async()=>{
  vi.spyOn(window,'confirm').mockReturnValue(true);
  signedInWithDots('/chat');
  render(()=><App/>);
  const field=await screen.findByRole('textbox',{name:'メッセージ'},{timeout:10000});
  field.focus();
  fireEvent.input(field,{target:{value:'下書き'}});
  flush();
  const chord={key:'D',code:'KeyD',altKey:true,shiftKey:true};
  fireEvent.keyDown(field,{...chord,key:'Process',isComposing:true,keyCode:229});
  flush();
  // 引き出しではなくAoiDots全画面へ遷移する。
  expect(location.href).toContain('#/desk');
  expect(screen.queryByRole('dialog',{name:'AoiDots'})).toBeNull();
  const composer=await screen.findByRole('textbox',{name:'AoiDotsへのメッセージ'},{timeout:5000});
  fireEvent.keyDown(composer,chord);
  flush();
  expect(location.pathname).toBe('/chat');
  expect(await screen.findByRole('textbox',{name:'メッセージ'},{timeout:5000})).toHaveValue('下書き');
  // サイドバーを開いた履歴があっても、Alt+Shift+Dは閉じるのではなく全画面へ行く。
  const rail=within(screen.getByRole('navigation',{name:'ワークスペース'}));
  fireEvent.click(rail.getByRole('button',{name:'AoiDots'}));
  flush();
  const drawer=screen.getByRole('dialog',{name:'AoiDots'});
  expect(drawer).toHaveAttribute('open');
  fireEvent.keyDown(await within(drawer).findByRole('textbox',{name:'AoiDotsへのメッセージ'},{timeout:5000}),chord);
  flush();
  expect(location.href).toContain('#/desk');
  expect(drawer).not.toHaveAttribute('open');
  fireEvent.keyDown(window,chord);
  flush();
  expect(location.pathname).toBe('/chat');
},20000);

test('カンバンの画面でもサイドバーの開閉履歴があってもAlt+Shift+DはAoiDots全画面へ行く',async()=>{
  signedInWithDots('/#/board');
  render(()=><App/>);
  await screen.findByRole('region',{name:'動いている'},{timeout:10000});
  const rail=within(screen.getByRole('navigation',{name:'ワークスペース'}));
  fireEvent.click(rail.getByRole('button',{name:'AoiDots'}));
  flush();
  const drawer=screen.getByRole('dialog',{name:'AoiDots'});
  expect(drawer).toHaveAttribute('open');
  fireEvent.click(within(drawer).getByRole('button',{name:'AoiDotsを閉じる'}));
  flush();
  expect(drawer).not.toHaveAttribute('open');
  const chord={key:'D',code:'KeyD',altKey:true,shiftKey:true};
  fireEvent.keyDown(window,chord);
  flush();
  expect(location.href).toContain('#/desk');
  expect(screen.queryByRole('dialog',{name:'AoiDots'})).toBeNull();
  expect(document.title).toBe('AoiDots · AoiTalk');
  fireEvent.keyDown(window,chord);
  flush();
  expect(location.href).toContain('#/board');
},20000);

test('メニュー内で伝播が止まる共通キーも動作し、横断検索からAoiDotsへ往復できる',async()=>{
  signedInWithDots();
  render(()=><App/>);
  await title('休日');
  fireEvent.click(item('アカウント'));flush();
  const menu=screen.getByRole('menu',{name:'アカウント操作'});
  menu.addEventListener('keydown',e=>e.stopPropagation());
  fireEvent.keyDown(menu,{key:'k',ctrlKey:true});
  const search=await screen.findByRole('searchbox',{name:'横断検索のキーワード'});
  search.focus();
  const chord={key:'D',code:'KeyD',altKey:true,shiftKey:true};
  fireEvent.keyDown(search,chord);flush();
  const drawer=screen.getByRole('dialog',{name:'AoiDots'});
  fireEvent.keyDown(drawer,chord);flush();
  expect(drawer).not.toHaveAttribute('open');
  expect(search).toHaveFocus();
});

test('AoiDotsの引き出しは元の画面を保ち、全画面からショートカットで元に戻れる',async()=>{
  signedInWithDots();
  render(()=><App/>);
  await title('休日');
  const rail=within(screen.getByRole('navigation',{name:'ワークスペース'}));
  expect(rail.queryByRole('link',{name:'AoiDots'})).toBeNull();
  const button=screen.getByRole('button',{name:'AoiDots'});
  expect(button).toHaveAttribute('aria-haspopup','dialog');
  expect(button).toHaveAttribute('aria-expanded','false');
  fireEvent.click(button);
  flush();
  const drawer=screen.getByRole('dialog',{name:'AoiDots'});
  expect(drawer).toBeVisible();
  expect(drawer).toHaveAttribute('data-layer','drawer');
  expect(button).toHaveAttribute('aria-expanded','true');
  expect(location.hash).toBe('#/memories');
  const composer=await within(drawer).findByRole('textbox',{name:'AoiDotsへのメッセージ'},{timeout:5000});
  await waitFor(()=>expect(composer).toHaveFocus());
  fireEvent.click(within(drawer).getByRole('button',{name:'AoiDotsを閉じる'}));
  flush();
  // スライドアウトできるように、閉じた後も同じパネルをDOMに残す。
  expect(drawer).toBeInTheDocument();
  expect(drawer).not.toHaveAttribute('open');
  expect(screen.queryByRole('dialog',{name:'AoiDots'})).toBeNull();
  expect(button).toHaveAttribute('aria-expanded','false');
  expect(location.hash).toBe('#/memories');
  // 閉じた状態ではCtrl+左右キーを奪わない
  expect(fireEvent.keyDown(window,{key:'ArrowRight',ctrlKey:true})).toBe(true);
  fireEvent.click(button);
  flush();
  const reopened=screen.getByRole('dialog',{name:'AoiDots'});
  expect(within(reopened).getByRole('textbox',{name:'AoiDotsへのメッセージ'})).toBe(composer);
  fireEvent.click(within(reopened).getByRole('button',{name:'AoiDotsを全画面で開く'}));
  flush();
  expect(screen.queryByRole('dialog',{name:'AoiDots'})).toBeNull();
  expect(location.href).toContain('#/desk');
  expect(document.title).toBe('AoiDots · AoiTalk');
  fireEvent.keyDown(window,{key:'D',code:'KeyD',altKey:true,shiftKey:true});
  flush();
  expect(location.pathname).toBe('/memories');
});

test('Alt+Shift+Rは入力欄や開いたダイアログがあっても確認なしで強制再起動を開始する',async()=>{
  history.replaceState(null,'','/#/memories');
  const posted=vi.fn();
  const confirm=vi.fn(()=>false);
  vi.stubGlobal('confirm',confirm);
  vi.stubGlobal('fetch',async(path:string,init?:RequestInit)=>{
    if(path==='/api/v2/session')return reply({authenticated:true,user:{id:'actor',username:'test',role:'admin',auth_source:'local'}});
    if(path==='/api/health')return reply({status:'ok',boot_id:'before'});
    if(path==='/api/admin/restart'&&init?.method==='POST'){posted();return reply({success:true});}
    if(path==='/api/capabilities')return reply({profile:'personal',features:{}});
    if(path==='/api/users/me/settings')return reply({onboarding_guide:{completed:true}});
    if(path==='/api/projects')return reply({projects:[]});
    if(path==='/api/spaces')return reply({spaces:[]});
    return page(entry);
  });
  render(()=><App/>);
  await title('休日');
  fireEvent.keyDown(window,{key:'?',shiftKey:true});
  const help=within(await screen.findByRole('dialog',{name:'ショートカット一覧'}));
  fireEvent.keyDown(help.getByRole('searchbox'),{key:'R',code:'KeyR',altKey:true,shiftKey:true});
  expect(await screen.findByRole('dialog',{name:'管理サーバーの再起動'})).toBeInTheDocument();
  await waitFor(()=>expect(posted).toHaveBeenCalledOnce());
  expect(confirm).not.toHaveBeenCalled();
});

test('定型文の初期取得が500なら0件扱いせず再試行でき、自動フォーカスで作業領域にスキップ枠を付けない',async()=>{
  let settingsCalls=0;
  history.replaceState(null,'','/#/settings/snippets');
  vi.stubGlobal('fetch',async(path:string)=>{
    if(path==='/api/v2/session')return reply({authenticated:true,user:{id:'actor',username:'test',role:'user',auth_source:'local'}});
    if(path==='/api/health')return reply({status:'ok'});
    if(path==='/api/capabilities')return reply({profile:'personal',features:{}});
    if(path==='/api/projects')return reply({projects:[]});
    if(path==='/api/spaces')return reply({spaces:[]});
    if(path==='/api/users/me/settings'){
      settingsCalls+=1;
      if(settingsCalls===1)return reply({detail:'障害発生'},500);
      return reply({onboarding_guide:{completed:true},settings:{snippets:[{prefix:'greet',body:'お世話になっております'}]}});
    }
    return reply({});
  });
  render(()=><App/>);
  const retry=await screen.findByRole('button',{name:'定型文を再試行'});
  expect(screen.getByRole('alert')).toHaveTextContent('定型文を取得できませんでした');
  expect(screen.queryByText('定型文はまだありません')).toBeNull();
  fireEvent.click(retry);
  await waitFor(()=>expect(screen.getAllByLabelText('呼び出し名')[0]).toHaveValue('greet'));
  expect(screen.getAllByLabelText('本文')[0]).toHaveValue('お世話になっております');

  // 通常ナビ移動の自動フォーカスでは data-skip-focus を付けず、「作業画面へ移動」では付ける
  const work=document.querySelector<HTMLElement>('[tabindex="-1"]')!;
  fireEvent.click(screen.getByRole('link',{name:'Settings'}));
  flush();
  expect(work.dataset.skipFocus).toBeUndefined();
  fireEvent.click(screen.getByRole('button',{name:'作業画面へ移動'}));
  flush();
  expect(work).toHaveFocus();
  expect(work.dataset.skipFocus).toBe('true');
  fireEvent.blur(work);
  expect(work.dataset.skipFocus).toBeUndefined();
});
