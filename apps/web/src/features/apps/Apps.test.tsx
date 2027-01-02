import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Apps from './index';
import { stripLeadingCommitUuid } from './commitSubject';

afterEach(() => vi.unstubAllGlobals());

test('リポジトリ画面だけで作業状況を比較し、登録権限と固定リンクの撤去を確認する', async () => {
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/apps') return Response.json({ apps: [{ name: '業務集計', id: 'app', permission: 'runner', visibility: 'private' }] });
    if (url === '/api/apps/repositories/dashboard') return Response.json({
      counts: { states: { working: 2 } },
      repos: [{
        id: 'r1', name: '集計', kind: 'app', path: 'repo/one', status: { available: true, clean: false, files: [{}] },
        counts: { states: { working: 2 } }, items: [{ cards: [{ agent_name: '実装担当' }], external_work: [] }],
      }, {
        id: 'r2', name: '記録', kind: 'external', path: 'repo/two', status: { available: false }, counts: { states: {} }, items: [],
      }],
    });
    throw new Error('想定外の読み込み');
  });
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps', id: 'repositories' }} online registerGuard={() => () => {}} navigate={navigate}
    capabilities={{ profile: 'personal', features: {} }} />);
  await screen.findByText('実装担当');
  expect(screen.getByText('未取得')).toBeVisible();
  expect(screen.queryByRole('link')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(navigate).not.toHaveBeenCalled();
  expect(screen.queryByText('リポジトリを登録')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /作業中.*2/ })); flush();
  expect(screen.queryByText('記録')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /集計.*repo\/one/ })); flush();
  expect(navigate).toHaveBeenCalledWith('apps', 'repositories', 'r1');
});

test('管理者がリポジトリ画面の「既存のアプリを登録」から親フォルダを登録し、リポジトリ画面へ移る', async () => {
  const actions: unknown[] = [];
  const fetcher = vi.fn<typeof fetch>(async (path, init) => {
    if (init?.method === 'POST') {
      actions.push([path, JSON.parse(String(init.body))]);
      return Response.json({ id: 'r', name: 'QA', kind: 'parent' });
    }
    return Response.json(String(path) === '/api/apps' ? { apps: [] } : { repos: [], counts: { states: {} } });
  });
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps', id: 'repositories' }} online registerGuard={() => () => {}} navigate={navigate}
    user={{ id: 'me', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  expect(screen.getByRole('radio', { name: /このPCのフォルダ/ })).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(screen.getByLabelText('中にある複数のリポジトリをまとめて登録')); flush();
  fireEvent.input(screen.getByLabelText('親フォルダの絶対パス'), { target: { value: 'D:/Test/QA' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  await waitFor(() => {
    expect(actions).toEqual([['/api/apps/repositories', { kind: 'parent', path: 'D:/Test/QA' }]]);
  });
  await waitFor(() => {
    expect(navigate).toHaveBeenCalledWith('apps', 'repositories', 'r');
  });
});

test.each([[false, 'a'], [true, 'r']] as const)('管理権限のあるアプリ一覧の右クリックで A と R を区別する（保管済み %s）', async (archived, key) => {
  const app = { id: 'a', name: '帳票', permission: 'admin', visibility: 'private', archived_at: archived ? '2026-12-15' : null };
  const actions: unknown[] = [];
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
      if (init?.method === 'PATCH') {
        actions.push([url, JSON.parse(String(init.body))]);
        return Response.json({ app: { ...app, archived_at: archived ? null : '2026-12-15' } });
      }
      return Response.json(String(url) === '/api/apps' ? { apps: [app] } : { counts: { states: {} }, repos: [] });
    }));
    render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()}
      user={{ id: 'me', role: 'admin', username: 'qa', display_name: 'QA', auth_source: 'local' }} />);
    fireEvent.contextMenu(await screen.findByText('帳票')); flush();
    const command = await screen.findByRole('menuitem', { name: archived ? 'アーカイブ解除' : 'アーカイブ' });
    fireEvent.keyDown(command, { key, ctrlKey: true }); flush();
    expect(actions).toEqual([]);
    fireEvent.keyDown(command, { key }); flush();
    expect(actions).toEqual([['/api/apps/a', { archived: !archived }]]);
  } finally { confirm.mockRestore(); }
});

test('閲覧者にはアプリ一覧の管理操作を出さない', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => Response.json(url === '/api/apps' ?
    { apps: [{ name: '共有', id: 'a', permission: 'viewer', visibility: 'public' }] } : { counts: { states: {} }, repos: [] })));
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);
  fireEvent.contextMenu(await screen.findByText('共有')); flush();
  expect(screen.queryByRole('menu')).toBeNull();
  expect(screen.queryByText('アーカイブ')).toBeNull();
});

test('独立Appsはアプリだけを読み、一覧行をすっきり保ったまま権限と選択操作を区別する', async () => {
  const fetcher = vi.fn(async () => Response.json({ apps: [
    { name: '申請', id: 'app', permission: 'admin', visibility: 'private' },
    { name: '手順書', id: 'docs', permission: 'viewer', visibility: 'public' },
  ] }));
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps', id: 'library' }} online registerGuard={() => () => {}} navigate={navigate}
    capabilities={{ profile: 'personal', features: {} }} />);
  await screen.findByText(/権限.*閲覧/);
  expect(screen.queryByText(/権限.*管理/)).toBeNull();
  expect(screen.queryByRole('button', { name: 'ZIPをダウンロード' })).toBeNull();
  expect(screen.queryByRole('link')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  const row = screen.getByText('申請');
  fireEvent.click(row, { ctrlKey: true }); flush();
  fireEvent.pointerDown(row, { clientX: 12, clientY: 10 });
  fireEvent.click(row, { detail: 1, clientX: 120, clientY: 10 }); flush();
  expect(navigate).not.toHaveBeenCalled();
  fireEvent.click(row); flush();
  expect(navigate).toHaveBeenCalledWith('apps', 'app', undefined);
});

test('プロジェクトに関連するアプリだけを表示し、配布版がない場合も見出しからZIPと設定を使える', async () => {
  const app = { id: 'a', name: '集計', permission: 'runner', visibility: 'private', related_project_ids: ['p'], releases: [] };
  const fetcher = vi.fn(async (path: string) => {
    if (path === '/api/projects') return Response.json({ projects: [{ id: 'p', name: '開発' }] });
    if (path === '/api/apps?project_id=p') return Response.json({ apps: [app, { ...app, id: 'b', name: '別件', related_project_ids: [] }] });
    if (path === '/api/apps/a?project_id=p') return Response.json({ app });
    throw Error(path);
  });
  vi.stubGlobal('fetch', fetcher);
  render(() => <Apps route={{ section: 'apps', id: 'a', sub: 'p' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);
  await screen.findByText(/まだ配布版がありません/);
  expect(screen.queryByText('別件')).toBeNull();
  expect(screen.getByRole('button', { name: '開発に戻る' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'ZIPをダウンロード' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'その他の操作' })); flush();
  expect(await screen.findByRole('menuitem', { name: 'ダウンロード設定' })).toBeVisible();
});

test('apps/new の直リンクで「新しいアプリ」ダイアログが開いた一覧を表示する', async () => {
  const fetcher = vi.fn<typeof fetch>(async (url) => {
    if (url === '/api/apps') return Response.json({ apps: [] });
    if (url === '/api/projects') return Response.json({ projects: [{ id: 'p1', name: '営業支援' }] });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps', id: 'new' }} online registerGuard={() => () => {}} navigate={navigate}
    user={{ id: 'u1', username: 'member', display_name: 'Member', auth_source: 'local', role: 'user' }} />);

  expect(await screen.findByRole('heading', { name: '新しいアプリ' })).toBeVisible();
  expect(screen.getByLabelText('アプリ一覧')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'キャンセル' })); flush();
  expect(navigate).toHaveBeenCalledWith('apps', 'library', undefined);
});

test('アプリ詳細で名前・説明・公開設定をインライン自動保存できる', async () => {
  let current = {
    id: 'a1', name: '旧アプリ名', description: '旧説明', permission: 'admin',
    visibility: 'private', archived_at: null, releases: [],
  };
  const patches: unknown[] = [];
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/apps') return Response.json({ apps: [current] });
    if (url === '/api/apps/a1' && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body));
      patches.push(body);
      current = { ...current, ...body };
      return Response.json({ app: current });
    }
    if (url === '/api/apps/a1') return Response.json({ app: current });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcher);
  render(() => <Apps route={{ section: 'apps', id: 'a1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'me', role: 'admin', username: 'qa', display_name: 'QA', auth_source: 'local' }} />);

  const nameInput = await screen.findByLabelText('アプリ名');
  fireEvent.focus(nameInput);
  fireEvent.input(nameInput, { target: { value: '新アプリ名' } });
  fireEvent.blur(nameInput); flush();

  await waitFor(() => {
    expect(patches).toContainEqual({ name: '新アプリ名' });
  });

  const descInput = screen.getByLabelText('アプリの説明');
  fireEvent.focus(descInput);
  fireEvent.input(descInput, { target: { value: '新しい説明文' } });
  fireEvent.blur(descInput); flush();

  await waitFor(() => {
    expect(patches).toContainEqual({ description: '新しい説明文' });
  });

  // 公開設定を Choice から変更
  fireEvent.click(screen.getByRole('button', { name: /公開設定/ })); flush();
  fireEvent.click(await screen.findByRole('option', { name: '公開' })); flush();

  await waitFor(() => {
    expect(patches).toContainEqual({ visibility: 'public' });
  });
});

test('配布タブから新しい版の配布と有効化ができ、閲覧者には管理操作を出さない', async () => {
  const posts: unknown[] = [];
  const app = {
    id: 'a1', name: '配布テスト', description: '説明', permission: 'admin', visibility: 'private',
    releases: [{ id: 'rel-1', version: '0.1.0', status: 'published', created_at: '2026-12-26T00:00:00Z' }],
  };
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/apps') return Response.json({ apps: [app] });
    if (url === '/api/apps/a1') return Response.json({ app });
    if (url === '/api/apps/repositories') return Response.json([]);
    if (url === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (url === '/api/apps/a1/files') return Response.json({ files: [] });
    if (url === '/api/apps/a1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    if (url === '/api/apps/a1/releases' && init?.method === 'POST') {
      posts.push([url, JSON.parse(String(init.body))]);
      return Response.json({ release: { id: 'rel-2', version: '0.2.0', status: 'published' } });
    }
    if (url === '/api/apps/a1/releases/rel-1/activate' && init?.method === 'POST') {
      posts.push([url, {}]);
      return Response.json({ release: { id: 'rel-1', version: '0.1.0', status: 'active' } });
    }
    if (String(url).includes('/runtime')) return Response.json({ app_id: 'a1', actions: [], latest_runs: [] });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcher);
  render(() => <Apps route={{ section: 'apps', id: 'a1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'me', role: 'admin', username: 'qa', display_name: 'QA', auth_source: 'local' }} />);

  fireEvent.click(await screen.findByRole('tab', { name: /配布/ })); flush();
  expect(await screen.findByText('0.1.0')).toBeVisible();

  // 有効化
  fireEvent.click(screen.getByRole('button', { name: 'この版を使う' })); flush();
  await waitFor(() => {
    expect(posts).toContainEqual(['/api/apps/a1/releases/rel-1/activate', {}]);
  });
  expect(await screen.findByText('実行に使用中')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'この版を使う' })).toBeNull();

  // 新しい版を配布
  fireEvent.click(screen.getByRole('button', { name: '新しい版を配布' })); flush();
  fireEvent.input(screen.getByLabelText('バージョン'), { target: { value: '0.2.0' } }); flush();
  fireEvent.input(screen.getByLabelText(/変更内容/), { target: { value: '初回改善' } }); flush();
  const submitButtons = screen.getAllByRole('button', { name: '新しい版を配布' });
  fireEvent.click(submitButtons[submitButtons.length - 1]!); flush();

  await waitFor(() => {
    expect(posts).toContainEqual(['/api/apps/a1/releases', { version: '0.2.0', changelog: '初回改善' }]);
  });
});

test('閲覧者にはアプリ詳細のインライン編集や新しい版の配布を表示しない', async () => {
  const app = {
    id: 'v1', name: '閲覧専用アプリ', description: '閲覧のみ', permission: 'viewer', visibility: 'public',
    releases: [],
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/apps') return Response.json({ apps: [app] });
    if (url === '/api/apps/v1') return Response.json({ app });
    throw new Error('unexpected ' + url);
  }));
  render(() => <Apps route={{ section: 'apps', id: 'v1' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);

  expect(await screen.findByRole('heading', { name: '閲覧専用アプリ' })).toBeVisible();
  expect(screen.queryByLabelText('アプリ名')).toBeNull();
  expect(screen.queryByLabelText('アプリの説明')).toBeNull();
  fireEvent.click(screen.getByRole('tab', { name: /配布/ })); flush();
  expect(screen.queryByRole('button', { name: '新しい版を配布' })).toBeNull();
});

test('アプリ一覧は releases が undefined の時に未配布を出さず、空配列とありの時だけ表示する', async () => {
  const fetcher = vi.fn(async () => Response.json({
    apps: [
      { id: 'a-undef', name: '一覧のみアプリ', permission: 'admin', visibility: 'private' },
      { id: 'a-empty', name: '空配布アプリ', permission: 'admin', visibility: 'private', releases: [] },
      {
        id: 'a-rel',
        name: '配布済みアプリ',
        permission: 'admin',
        visibility: 'private',
        releases: [{ id: 'r1', version: '1.2.3', status: 'published' }],
      },
    ],
  }));
  vi.stubGlobal('fetch', fetcher);
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);

  const undefBtn = (await screen.findByText('一覧のみアプリ')).closest('button')!;
  const emptyBtn = screen.getByText('空配布アプリ').closest('button')!;
  const relBtn = screen.getByText('配布済みアプリ').closest('button')!;

  expect(undefBtn.textContent).not.toContain('未配布');
  expect(undefBtn.textContent).not.toContain('1.2.3');
  expect(emptyBtn.textContent).toContain('未配布');
  expect(relBtn.textContent).toContain('1.2.3');
  // 一覧のために詳細を取りに行かない
  expect(fetcher).toHaveBeenCalledTimes(1);
});

test('配布タブは実行に使用中の版に印を付け、有効化で印が移り、runtime取得失敗時は印なしで一覧を出す', async () => {
  const app = {
    id: 'a2',
    name: '複数版アプリ',
    description: '説明',
    permission: 'admin',
    visibility: 'private',
    releases: [
      { id: 'rel-2', version: '0.2.0', status: 'published', created_at: '2026-12-27T00:00:00Z' },
      { id: 'rel-1', version: '0.1.0', status: 'published', created_at: '2026-12-26T00:00:00Z' },
    ],
  };
  let activeId = 'rel-1';
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/apps') return Response.json({ apps: [app] });
    if (url === '/api/apps/a2') return Response.json({ app });
    if (url === '/api/apps/a2/runtime') {
      const rel = app.releases.find((r) => r.id === activeId);
      return Response.json({
        app_id: 'a2',
        release: rel ? { id: rel.id, version: rel.version, status: rel.status } : null,
        activation: rel ? { release_id: rel.id, scope_type: 'app' } : null,
        actions: [],
        latest_runs: [],
      });
    }
    if (url === '/api/apps/a2/releases/rel-2/activate' && init?.method === 'POST') {
      activeId = 'rel-2';
      return Response.json({
        app_id: 'a2',
        release: { id: 'rel-2', version: '0.2.0', status: 'published' },
        activation: { release_id: 'rel-2', scope_type: 'app' },
        actions: [],
        latest_runs: [],
      });
    }
    if (url === '/api/apps/repositories') return Response.json([]);
    if (url === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (url === '/api/apps/a2/files') return Response.json({ files: [] });
    if (url === '/api/apps/a2/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcher);
  const { unmount } = render(() => <Apps route={{ section: 'apps', id: 'a2' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'me', role: 'admin', username: 'qa', display_name: 'QA', auth_source: 'local' }} />);

  fireEvent.click(await screen.findByRole('tab', { name: /配布/ })); flush();
  await screen.findByText('実行に使用中');

  const row020 = screen.getByText('0.2.0').closest('li')!;
  const row010 = screen.getByText('0.1.0').closest('li')!;
  expect(row010.textContent).toContain('実行に使用中');
  expect(row010.querySelector('button')).toBeNull();
  expect(row020.textContent).not.toContain('実行に使用中');
  expect(row020.querySelector('button')?.textContent).toBe('この版を使う');
  // 全行が published の時は「公開済み」を出さない
  expect(screen.queryByText('公開済み')).toBeNull();

  // 0.2.0 を有効化すると印が直後に移る
  fireEvent.click(row020.querySelector('button')!); flush();
  await waitFor(() => {
    expect(screen.getByText('0.2.0').closest('li')!.textContent).toContain('実行に使用中');
    expect(screen.getByText('0.1.0').closest('li')!.textContent).not.toContain('実行に使用中');
  });
  expect(screen.getByText('0.2.0').closest('li')!.querySelector('button')).toBeNull();
  expect(screen.getByText('0.1.0').closest('li')!.querySelector('button')?.textContent).toBe('この版を使う');
  unmount();

  // runtime が取れない時は印なしで一覧だけ出す（エラーも出さない）
  const fetcherErr = vi.fn<typeof fetch>(async (url) => {
    if (url === '/api/apps') return Response.json({ apps: [app] });
    if (url === '/api/apps/a2') return Response.json({ app });
    if (url === '/api/apps/a2/runtime') return new Response(JSON.stringify({ detail: 'not found' }), { status: 404 });
    if (url === '/api/apps/repositories') return Response.json([]);
    if (url === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (url === '/api/apps/a2/files') return Response.json({ files: [] });
    if (url === '/api/apps/a2/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcherErr);
  render(() => <Apps route={{ section: 'apps', id: 'a2' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'me', role: 'admin', username: 'qa', display_name: 'QA', auth_source: 'local' }} />);
  fireEvent.click(await screen.findByRole('tab', { name: /配布/ })); flush();
  expect(await screen.findByText('0.2.0')).toBeVisible();
  expect(screen.getByText('0.1.0')).toBeVisible();
  expect(screen.queryByText('実行に使用中')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('先頭の [UUID] を外し、UUID以外の [ ] は残してリポジトリ一覧・詳細・変更履歴で使う', async () => {
  expect(stripLeadingCommitUuid('[b1e51639-9ba4-43c7-8abc-1234567890ab] ボタン配置を修正')).toBe('ボタン配置を修正');
  expect(stripLeadingCommitUuid('[feat] 新機能を追加')).toBe('[feat] 新機能を追加');
  expect(stripLeadingCommitUuid('[12345] 番号つき変更')).toBe('[12345] 番号つき変更');

  const rawMsg = '[b1e51639-9ba4-43c7-8abc-1234567890ab] 画面の崩れを修正';
  const keepMsg = '[UI] レイアウト調整';
  const fetcher = vi.fn<typeof fetch>(async (url) => {
    if (url === '/api/apps/repositories/dashboard') {
      return Response.json({
        counts: { states: {} },
        repos: [{
          id: 'r1',
          name: '検証リポ',
          kind: 'app',
          path: 'repo/check',
          latest_commit: { sha: 'abc1234567', subject: rawMsg, date: '2026-12-27T00:00:00Z' },
          status: { available: true, clean: true, branch: 'main', files: [] },
          counts: { states: {} },
          items: [],
        }],
      });
    }
    if (url === '/api/apps/repositories/r1/work-items') {
      return Response.json({
        id: 'r1',
        name: '検証リポ',
        kind: 'app',
        path: 'repo/check',
        latest_commit: { sha: 'abc1234567', subject: rawMsg, date: '2026-12-27T00:00:00Z' },
        status: { available: true, clean: true, branch: 'main', files: [] },
        items: [],
      });
    }
    if (String(url).includes('/git/history')) {
      return Response.json({
        history: [
          { revision: 'abc1234567', message: rawMsg, author: 'qa', date: '2026-12-27T00:00:00Z' },
          { revision: 'def7654321', message: keepMsg, author: 'qa', date: '2026-12-26T00:00:00Z' },
        ],
      });
    }
    if (url === '/api/apps/a1') {
      return Response.json({
        app: { id: 'a1', name: '履歴アプリ', permission: 'admin', visibility: 'private', releases: [] },
      });
    }
    if (url === '/api/apps') {
      return Response.json({ apps: [{ id: 'a1', name: '履歴アプリ', permission: 'admin', visibility: 'private' }] });
    }
    if (url === '/api/apps/a1/git/status') {
      return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    }
    if (url === '/api/apps/a1/files') return Response.json({ files: [] });
    if (url === '/api/apps/repositories') return Response.json([]);
    if (url === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    throw new Error('unexpected ' + String(url));
  });
  vi.stubGlobal('fetch', fetcher);

  // 1. リポジトリ一覧
  const { unmount: unmountList } = render(() => <Apps route={{ section: 'apps', id: 'repositories' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);
  const listEl = await screen.findByText(/画面の崩れを修正/);
  expect(listEl.getAttribute('title')).toBe(rawMsg);
  expect(screen.queryByText(/b1e51639-9ba4-43c7/)).toBeNull();
  unmountList();

  // 2. リポジトリ詳細
  const { unmount: unmountDetail } = render(() => <Apps route={{ section: 'apps', id: 'repositories', sub: 'r1' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);
  const detailEl = await screen.findByText(/画面の崩れを修正/);
  expect(detailEl.getAttribute('title')).toBe(rawMsg);
  expect(screen.queryByText(/b1e51639-9ba4-43c7/)).toBeNull();
  unmountDetail();

  // 3. アプリ詳細の変更履歴
  render(() => <Apps route={{ section: 'apps', id: 'a1' }} online registerGuard={() => () => {}} navigate={vi.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: '変更履歴' })); flush();
  const histEl = await screen.findByText('画面の崩れを修正');
  expect(histEl.getAttribute('title')).toBe(rawMsg);
  expect(screen.getByText(keepMsg)).toBeVisible();
});
