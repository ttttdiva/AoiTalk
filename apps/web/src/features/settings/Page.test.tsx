import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route, ScreenProps } from '../../platform';
import Settings from './index';
import { visiblePages } from './sections';

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function mount(profile = 'personal', role = 'admin', id = 'account') {
  const [route, setRoute] = createSignal<Route>({ section: 'settings', id });
  const guards = new Set<Parameters<ScreenProps['registerGuard']>[0]>();
  const navigate = vi.fn((section: string, key?: string, sub?: string) =>
    setRoute({ section, id: key ?? '', ...(sub ? { sub } : {}) }),
  );
  const props: ScreenProps = {
    get route() { return route(); },
    online: true,
    navigate,
    user: { id: 'u', role, username: 'test', display_name: 'テスト', auth_source: 'local' },
    capabilities: { profile, features: { entertainment: true, tts_output: true, autonomous_agent_runtime: true, remote_server_view: true } },
    registerGuard: guard => { guards.add(guard); return () => guards.delete(guard); },
  };
  const requests = vi.fn<typeof fetch>(async (path, init) => {
    if (path === '/api/users/me/notification-preferences') {
      return Response.json(init?.body ? JSON.parse(String(init.body)) : {
        task_notifications_default_enabled: true,
        task_notification_minutes_before: 15,
      });
    }
    if (path === '/api/memories/settings') return Response.json({ success: true, settings: { user_auto_enabled: true } });
    return Response.json({ detail: 'テスト用取得失敗' }, { status: 503 });
  });
  vi.stubGlobal('fetch', requests);
  const page = render(() => <Settings {...props} />);
  flush();
  return { page, requests, props, setRoute, guards, navigate };
}

test('左サイドバーの1項目=1ページで表示し、選んだページのセクションだけをマウントする', async () => {
  const { page, requests, props, navigate } = mount();
  const mountedSections = () => page.container.querySelectorAll('section[id^=settings-]');
  // 初期表示は「アカウント」の1セクションのみマウント（見出しはh2が1つだけで二重にならない）
  expect(mountedSections()).toHaveLength(1);
  expect(page.container.querySelector('#settings-account')).not.toBeNull();
  expect(page.container.querySelector('#settings-notifications')).toBeNull();
  expect(page.container.querySelector('#settings-voice')).toBeNull();
  expect(page.container.querySelectorAll('main h2')).toHaveLength(1);
  expect(page.container.querySelectorAll('#settings-account h3')).toHaveLength(0);

  // サイドバーにはページのみ並び、専用ページ（モデルラボ・ログイン履歴等）は並ばない
  const toc = within(page.container.querySelector('aside')!);
  const expectedPages = visiblePages(props);
  expect(toc.getAllByRole('link')).toHaveLength(expectedPages.length);
  expect(toc.queryByRole('link', { name: 'モデルラボ' })).toBeNull();
  expect(toc.queryByRole('link', { name: 'ログイン履歴' })).toBeNull();
  expect(toc.getByRole('link', { name: '音声' })).toBeInTheDocument();
  expect(toc.getByRole('link', { name: '提供元' })).toBeInTheDocument();
  expect(toc.getByRole('link', { name: '使用量' })).toBeInTheDocument();
  expect(toc.getByRole('link', { name: 'アカウント' })).toHaveAttribute('aria-current', 'page');

  // 「通知」ページへ切り替えると通知のみがマウントされる（1セクションのため見出しは1つ）
  fireEvent.click(toc.getByRole('link', { name: '通知' })); flush();
  expect(navigate).toHaveBeenCalledWith('settings', 'notifications');
  expect(page.container.querySelector('#settings-notifications')).not.toBeNull();
  expect(page.container.querySelector('#settings-account')).toBeNull();
  expect(page.container.querySelectorAll('main h2')).toHaveLength(1);
  expect(page.container.querySelectorAll('#settings-notifications h3')).toHaveLength(0);
  await waitFor(() => expect(screen.getByLabelText('開始の何分前')).toHaveValue(15));

  // 「クリップと資料」ページは2セクションを束ね、アイコン＋題名と各セクションの小見出し(h3)が出る
  fireEvent.click(toc.getByRole('link', { name: 'クリップと資料' })); flush();
  expect(page.container.querySelector('#settings-clip-ingest')).not.toBeNull();
  expect(page.container.querySelector('#settings-knowledge-sources')).not.toBeNull();
  expect(page.container.querySelectorAll('main h2')).toHaveLength(1);
  expect(page.container.querySelector('main h2 svg')).not.toBeNull();
  expect(page.container.querySelector('main h2')?.parentElement?.querySelector('p')).toBeNull();
  expect(page.container.querySelectorAll('section[id^=settings-] > header > h3')).toHaveLength(2);

  // 「モデル」ページは見出しが「モデル」だけで、同じ題名の区分は読み上げ用の名前だけを残す
  fireEvent.click(toc.getByRole('link', { name: 'モデル' })); flush();
  expect(page.container.querySelector('main h2')?.textContent).toBe('モデル');
  expect(page.container.querySelector('#settings-routes > header')?.childElementCount).toBe(1);
  expect(page.container.querySelector('#settings-routes > header > h3 svg')).toBeNull();
  expect(screen.getByRole('region', { name: 'モデル' })).toHaveAttribute('id', 'settings-routes');
  expect(page.container.querySelector('#settings-decision > header > h3')?.textContent).toBe('判定モデル');
  expect(page.container.querySelector('#settings-media > header > h3')?.textContent).toBe('読み取り');

  // 外部送信の方針は「提供元」ではなく「機密保護」にある
  fireEvent.click(toc.getByRole('link', { name: '提供元' })); flush();
  expect(page.container.querySelector('main h2')?.textContent).toBe('提供元');
  expect(page.container.querySelectorAll('section[id^=settings-]')).toHaveLength(1);
  fireEvent.click(toc.getByRole('link', { name: '機密保護' })); flush();
  expect(Array.from(page.container.querySelectorAll('section[id^=settings-] > header > h3'), h => h.textContent)).toEqual(['クラウド送信', '外部送信']);
  fireEvent.click(toc.getByRole('link', { name: '使用量' })); flush();
  expect(page.container.querySelector('main h2')?.textContent).toBe('使用量');

  // 「連携アカウント」ページはページ見出しと最初の区分見出しが重複しない
  fireEvent.click(toc.getByRole('link', { name: '連携アカウント' })); flush();
  expect(page.container.querySelector('main h2')?.textContent).toBe('連携アカウント');
  expect(page.container.querySelector('main h2 svg')).not.toBeNull();
  expect(page.container.querySelector('#settings-connections > header > h3')?.textContent).toBe('外部サービス連携');
  // 個人版ではスキル提案が見えないため、「記憶」には memory のみマウントされる
  fireEvent.click(toc.getByRole('link', { name: '記憶' })); flush();
  expect(page.container.querySelector('#settings-memory')).not.toBeNull();
  expect(page.container.querySelector('#settings-skills')).toBeNull();

  // 「管理と記録」から専用ページを開くと、親の「管理と記録」を選択中に保ち、戻るボタンで親に戻る
  // 要約取得が失敗しても入口は必ず使え、重い一覧APIは呼ばない
  fireEvent.click(toc.getByRole('link', { name: '管理と記録' })); flush();
  await screen.findByLabelText('モデルラボを開く');
  expect(
    requests.mock.calls.some(([url]) =>
      /^\/api\/(model-lab\/runs|auth\/login-history\?limit=100|users\?limit=50|feedback\?include_resolved=false$)/.test(
        String(url),
      ),
    ),
  ).toBe(false);
  fireEvent.click(await screen.findByLabelText('ログイン履歴を開く')); flush();
  expect(toc.getByRole('link', { name: '管理と記録' })).toHaveAttribute('aria-current', 'page');
  expect(page.container.querySelector('#settings-history')).not.toBeNull();
  expect(page.container.querySelectorAll('main h2')).toHaveLength(1);
  expect(page.container.querySelectorAll('#settings-history h3')).toHaveLength(0);
  const backBtn = screen.getByRole('button', { name: '管理と記録に戻る' });
  expect(backBtn).toBeVisible();
  fireEvent.click(backBtn); flush();
  expect(page.container.querySelector('#settings-tools')).not.toBeNull();
});

test('法人版の「記憶」ではスキル提案も見えるため2セクションをマウントする', () => {
  const { page } = mount('enterprise', 'user', 'memory');
  const toc = within(page.container.querySelector('aside')!);
  expect(toc.getByRole('link', { name: '記憶' })).toHaveAttribute('aria-current', 'page');
  expect(page.container.querySelector('#settings-memory')).not.toBeNull();
  expect(page.container.querySelector('#settings-skills')).not.toBeNull();
});

test('以前のページ名で検索しても、候補には今のページ名を出す', () => {
  const { page } = mount('personal', 'user', 'account');
  const search = within(page.container.querySelector('aside')!).getByLabelText('設定項目を検索');
  fireEvent.input(search, { target: { value: 'AIの記憶' } }); flush();
  const results = () => page.container.querySelector('#setting-search-results')?.textContent;
  expect(results()).toContain('自動記憶');
  expect(results()).not.toContain('AIの記憶');
  fireEvent.input(search, { target: { value: '利用枠と料金' } }); flush();
  expect(results()).toContain('使用量');
});

test('AoiDotsで検索すると設定候補にAoiDotsと表示する', () => {
  const { page } = mount();
  const search = within(page.container.querySelector('aside')!).getByLabelText('設定項目を検索');
  fireEvent.input(search, { target: { value: 'AoiDots' } }); flush();
  expect(page.container.querySelector('#setting-search-results')?.textContent).toContain('AoiDots');
});

test('AoiDotsは設定から開き、通常の設定に戻れる', async () => {
  const { page, requests, navigate } = mount();
  const toc = within(page.container.querySelector('aside')!);
  fireEvent.click(toc.getByRole('link', { name: 'AoiDots' })); flush();
  expect(navigate).toHaveBeenCalledWith('settings', 'assignees');
  await screen.findByRole('heading', { name: 'AoiDots' });
  await waitFor(() => expect(requests.mock.calls.some(([url]) => url === '/api/aoidots/kanban')).toBe(true));
  expect(requests.mock.calls.some(([url]) => String(url).includes('/api/operations/actions'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: /設定に戻る/ })); flush();
  expect(page.container.querySelector('#settings-account')).not.toBeNull();
});

test('Enterprise一般利用者の権限外は不明なURLと同じ通知にし、見出しと取得を除外する', async () => {
  const { page, requests, setRoute } = mount('enterprise', 'user', 'users');
  const missing = '該当する設定が見つかりません。';
  expect(screen.getByText(missing)).toBeVisible();
  setRoute({ section: 'settings', id: 'unknown' }); flush();
  expect(screen.getByText(missing)).toBeVisible();
  for (const key of ['users', 'history', 'model-lab', 'feedback', 'cli', 'pet', 'connections', 'voice', 'drama', 'voicedesign', 'runtime', 'mcp', 'remote', 'assignees']) {
    expect(page.container.querySelector('#settings-' + key)).toBeNull();
  }
  expect(requests.mock.calls.some(([url]) => /^\/api\/(users\?|auth\/login-history|model-lab|feedback|cli-sessions|pets|runtime|mcp|remote-servers)/.test(String(url)))).toBe(false);
});

test('設定変更後に移動しても警告ポップアップや移動ブロックを一切出さず裏で保存する', async () => {
  const { page, guards, requests } = mount('enterprise', 'user', 'notifications');
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const input = await screen.findByLabelText('開始の何分前');
  fireEvent.input(input, { target: { value: '23' } }); flush();

  // registerGuard は移動を一切止めない
  expect([...guards].every(guard => guard(undefined, { section: 'chat' }))).toBe(true);
  expect(confirm).not.toHaveBeenCalled();

  // アンマウント（画面移動）しても警告せず裏でPATCHを完了させる
  page.unmount();
  await waitFor(() => expect(requests.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1));
  expect(confirm).not.toHaveBeenCalled();
});

test('検索で折りたたみ内の設定を選ぶと、対象の折りたたみを開いた状態で移動する', async () => {
  const { page } = mount('personal', 'admin', 'account');
  const details = page.container.querySelector('#settings-account details') as HTMLDetailsElement;
  expect(details).not.toBeNull();
  expect(details.open).toBe(false);

  const search = within(page.container.querySelector('aside')!).getByLabelText('設定項目を検索');
  fireEvent.input(search, { target: { value: '認証方式' } }); flush();
  fireEvent.keyDown(search, { key: 'Enter' }); flush();
  await waitFor(() => expect(details.open).toBe(true));
});

test('設定の見出しに再読み込みだけのメニューを置かない', async () => {
  mount('enterprise', 'admin', 'users');
  const form = within(document.getElementById('settings-users')!);
  await form.findByLabelText('ユーザー名');
  expect(form.queryByRole('button', { name: 'ユーザー管理の操作' })).toBeNull();
});

test('アカウント主表示に生の内部値を出さず、詳細は折りたたみに収める', () => {
  const { page } = mount('personal', 'admin', 'account');
  const account = within(document.getElementById('settings-account')!);
  expect(account.queryByText('personal')).toBeNull();
  expect(account.getByText('アカウントの詳細')).toBeVisible();
  const displayRow = page.container.querySelector('#settings-account [data-setting="表示名"]')!;
  expect(displayRow.textContent).toContain('テスト');
  expect(displayRow.textContent).not.toContain('管理者');
  const details = page.container.querySelector('#settings-account details') as HTMLDetailsElement;
  expect(details.open).toBe(false);
  expect(account.getByText('個人版')).toBeInTheDocument();
  expect(account.getByText('ローカル認証')).toBeInTheDocument();
});

test('タスク開始前の通知は項目名と分数を表示する', async () => {
  mount('personal', 'user', 'notifications');
  const input = await screen.findByLabelText('開始の何分前');
  expect(screen.getByText('タスク開始前の通知')).toBeVisible();
  expect(input).toHaveValue(15);
  fireEvent.input(input, { target: { value: '0' } }); flush();
  expect(input).toHaveValue(0);
  fireEvent.input(input, { target: { value: '30' } }); flush();
  expect(input).toHaveValue(30);
});

test('管理と記録の入口は軽いAPIから直近の要約を表示し、失敗や権限外の項目を壊さない', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/model-lab/active') return Response.json({ run: null });
    if (url === '/api/model-performance') return Response.json({ models: [{ model: 'm1' }, { model: 'm2' }], retention: { max_samples_per_model: 20 } });
    if (url === '/api/llm/models') {
      return Response.json({
        providers: [{ id: 'openai_compatible_local', label: 'Local', models: [{ id: 'a', installed: true }, { id: 'b', installed: false }] }],
      });
    }
    if (url === '/api/settings?section=models') return Response.json({ settings: { job_team: { model_lifecycle: { rows: [{ id: 'r1' }] } } } });
    if (url === '/api/users?limit=1&offset=0&include_inactive=false') return Response.json({ users: [], total_count: 7 });
    if (url === '/api/feedback?include_resolved=false&limit=1') return Response.json({ feedback: [{ id: 'f1' }], count: 1 });
    if (url === '/api/auth/login-history?limit=1&action=login&success=true') {
      return Response.json({ logs: [{ created_at: '2026-12-20T01:23:00Z' }], total_count: 1 });
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const props: ScreenProps = {
    route: { section: 'settings', id: 'tools' },
    online: true,
    navigate: vi.fn(),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'admin', username: 'admin', display_name: '管理者', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: true } },
  };
  render(() => <Settings {...props} />);
  flush();
  expect(await screen.findByText('実測記録 2モデル')).toBeVisible();
  expect(await screen.findByText('導入済みモデル 1件')).toBeVisible();
  expect(await screen.findByText('採用記録 1件')).toBeVisible();
  expect(await screen.findByText('利用者 7人')).toBeVisible();
  expect(await screen.findByText('未解決あり')).toBeVisible();
  expect(await screen.findByText(/^最終ログイン /)).toBeVisible();
  expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/model-lab/runs')).toBe(false);
});

test('管理と記録の要約が取得できない時や0件の時は、空欄にせず短い文を出す', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/settings?section=models') return Response.json({ detail: 'error' }, { status: 503 });
    if (url === '/api/auth/login-history?limit=1&action=login&success=true') {
      return Response.json({ logs: [], total_count: 0 });
    }
    return Response.json({ detail: 'error' }, { status: 503 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const props: ScreenProps = {
    route: { section: 'settings', id: 'tools' },
    online: true,
    navigate: vi.fn(),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'admin', username: 'admin', display_name: '管理者', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: true } },
  };
  const { container } = render(() => <Settings {...props} />);
  flush();
  const lifecycleRow = container.querySelector('[data-setting="採用・評価の記録"]')!;
  const historyRow = container.querySelector('[data-setting="ログイン履歴"]')!;
  await waitFor(() => expect(lifecycleRow.textContent).toContain('取得できませんでした'));
  await waitFor(() => expect(historyRow.textContent).toContain('ログイン記録なし'));
});

test('Drama3音声サービスが停止していても「音声」でキャラクター・現在方式・使用モデルが見える', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/characters/manage') {
      return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    }
    if (url === '/api/characters/manage/c1') {
      return Response.json({
        success: true,
        character: {
          id: 'c1', name: '葵', slug: 'aoi',
          voice_engine: 'drama3_tts',
          voice_parameters: { drama3_model: 'drama3-q4_k' },
        },
      });
    }
    if (url === '/api/tts/drama3/health') {
      return Response.json({ status: 'unavailable', healthy: false }, { status: 503 });
    }
    return Response.json({ detail: 'not needed' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const props: ScreenProps = {
    route: { section: 'settings', id: 'voice' },
    online: true,
    navigate: vi.fn(),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'admin', username: 'test', display_name: 'テスト', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { entertainment: true, tts_output: true, autonomous_agent_runtime: true } },
  };
  render(() => <Settings {...props} />);
  flush();
  const voice = within(document.getElementById('settings-voice')!);
  await waitFor(() => expect(voice.getByLabelText('読み上げ方式')).toHaveValue('drama3_tts'));
  expect(voice.getByLabelText('使用モデル')).toHaveValue('drama3-q4_k');
  await waitFor(() => expect(voice.getByText('停止中')).toBeInTheDocument());
  expect(voice.getByRole('button', { name: 'Drama3 の音声サービスの起動を試す' })).toBeEnabled();
});

test('「音声」の使用モデル表示はv2の保存値をv2と出し、旧版の表示は変えない', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/characters/manage') {
      return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    }
    if (url === '/api/characters/manage/c1') {
      return Response.json({
        success: true,
        character: {
          id: 'c1', name: '葵', slug: 'aoi',
          voice_engine: 'drama3_tts',
          voice_parameters: { drama3_model: 'drama3-v2-q4_k' },
        },
      });
    }
    return Response.json({ detail: 'not needed' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const props: ScreenProps = {
    route: { section: 'settings', id: 'voice' },
    online: true,
    navigate: vi.fn(),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'admin', username: 'test', display_name: 'テスト', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { entertainment: true, tts_output: true, autonomous_agent_runtime: true } },
  };
  render(() => <Settings {...props} />);
  flush();
  const voice = within(document.getElementById('settings-voice')!);
  await waitFor(() => expect(voice.getByLabelText('使用モデル')).toHaveValue('drama3-v2-q4_k'));
  expect(voice.getByLabelText<HTMLSelectElement>('使用モデル').selectedOptions[0]).toHaveTextContent('v2');
});
