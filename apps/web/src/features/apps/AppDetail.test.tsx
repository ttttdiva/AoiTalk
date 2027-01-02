import { createWork } from '../work/store';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Apps from './index';
import { AppDetail } from './AppDetail';
import { RepositoryDetail } from './RepositoryDetail';
import type { App } from './AppPackage';

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function makeScreen(overrides: Partial<ScreenProps> = {}): ScreenProps {
  return {
    route: { section: 'apps', id: 'app-1' },
    online: true,
    work: createWork(),
    registerGuard: () => () => {},
    navigate: vi.fn(),
    user: { id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' },
    ...overrides,
  };
}

const baseApp: App = {
  id: 'app-1',
  name: 'FW申請',
  description: '申請を自動化するアプリ',
  permission: 'admin',
  visibility: 'private',
  archived_at: null,
  updated_at: '2026-12-27T10:00:00Z',
  owner_user_id: 'u1',
  related_project_ids: ['proj-1'],
  releases: [],
};

test('依頼送信で folder・project_id・自動担当・失敗再送の同一 client_message_id と本文変更後の新 client_message_id を検証する', async () => {
  const posted: Record<string, unknown>[] = [];
  let failOnce = true;
  let workReloads = 0;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/projects') return Response.json({ projects: [{ id: 'proj-1', name: 'FWD' }] });
    if (path === '/api/apps/repositories') {
      return Response.json([{
        id: 'repo-1', app_id: 'app-1', name: 'FW申請', path: 'D:/Work/apps/app-1', kind: 'app',
      }]);
    }
    if (path === '/api/apps/repositories/repo-1/work-items') {
      workReloads++;
      return Response.json({
        id: 'repo-1', name: 'FW申請', path: 'D:/Work/apps/app-1', kind: 'app', source: 'app', manual: false,
        push_after_merge: false, status: { available: true, clean: true, dirty: false, branch: 'main', revision: 'abc', files: [] },
        latest_commit: null, counts: { total: 0, states: {} }, items: [],
      });
    }
    if (path === '/api/aoidots/chats/choices') {
      return Response.json({ members: [{ id: 'codex', label: 'Codex CLI' }], models: [] });
    }
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    if (path === '/api/aoidots/chats' && init?.method === 'POST') {
      const payload = JSON.parse(String(init.body)) as Record<string, unknown>;
      posted.push(payload);
      if (failOnce) {
        failOnce = false;
        return Response.json({ detail: '一時的なエラー' }, { status: 503 });
      }
      return Response.json({ id: 'card-' + posted.length, title: payload.title, status: 'queued' }, { status: 201 });
    }
    throw new Error('unexpected ' + path);
  }));

  const guards: (() => boolean)[] = [];
  const navigate = vi.fn();
  const screenProps = makeScreen({
    navigate,
    registerGuard: fn => { guards.push(fn); return () => {}; },
  });

  render(() => <AppDetail app={baseApp} screen={screenProps} refresh={vi.fn()} changed={vi.fn()} />);

  // 所属プロジェクトは小さなリンクで projects 画面へ遷移する
  const projectBtn = await screen.findByRole('button', { name: 'FWD' });
  fireEvent.click(projectBtn); flush();
  expect(navigate).toHaveBeenCalledWith('projects', 'proj-1');

  // 管理権限のときは「権限 管理」を出さない
  expect(screen.queryByText(/権限.*管理/)).toBeNull();

  const textarea = await screen.findByLabelText('AoiDotsに頼む');
  await waitFor(() => expect(textarea).not.toBeDisabled());
  fireEvent.input(textarea, { target: { value: '一覧にCSV出力を付けて\nUTF-8で出力' } }); flush();

  // 入力途中でも移動時の確認ポップアップは出さず、下書きとして保持する
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
  expect(guards.every(g => g())).toBe(true);
  expect(confirmSpy).not.toHaveBeenCalled();
  confirmSpy.mockRestore();

  // 1回目送信（失敗）→ 2回目再送（同一 client_message_id、自動担当なので assignee なし）
  fireEvent.click(screen.getByRole('button', { name: 'チャットで頼む' })); flush();
  await screen.findByText('一時的なエラー');
  fireEvent.click(screen.getByRole('button', { name: 'チャットで頼む' })); flush();

  const openCardBtn = await screen.findByRole('button', { name: 'チャットを開く' });
  expect(posted).toHaveLength(2);
  expect(posted[0]!.client_message_id).toBeTruthy();
  expect(posted[1]!.client_message_id).toBe(posted[0]!.client_message_id);
  expect(posted[1]!.folder).toBe('D:/Work/apps/app-1');
  expect(posted[1]!.project_id).toBe('proj-1');
  expect(posted[1]!.assignee).toBeUndefined();
  expect(String(posted[1]!.title)).toContain('FW申請');
  expect(String(posted[1]!.title)).toContain('一覧にCSV出力を付けて');
  expect(String(posted[1]!.text)).toContain('app-1');
  expect(textarea).toHaveValue('');
  expect(workReloads).toBeGreaterThanOrEqual(2);

  // 「チャットを開く」を押すと work へ遷移（自動遷移はしていない）
  expect(navigate).not.toHaveBeenCalledWith('work', expect.anything());
  fireEvent.click(openCardBtn); flush();
  expect(navigate).toHaveBeenCalledWith('work', 'card-2');

  // 担当を選び、本文を変えて送信すると新しい client_message_id が発行され assignee も送られる
  fireEvent.change(screen.getByLabelText('担当'), { target: { value: 'codex' } }); flush();
  fireEvent.input(textarea, { target: { value: '別の依頼' } }); flush();
  fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true }); flush();

  await waitFor(() => expect(posted).toHaveLength(3));
  expect(posted[2]!.client_message_id).not.toBe(posted[1]!.client_message_id);
  expect(posted[2]!.assignee).toBe('codex');
});

test('フォルダ不明時は理由を1行で出し、folderなしで送信しない', async () => {
  const postSpy = vi.fn();
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    if (init?.method === 'POST') { postSpy(path); return Response.json({}); }
    return Response.json({});
  }));

  render(() => <AppDetail app={{ ...baseApp, related_project_ids: [] }} screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);

  expect(await screen.findByText(/作業フォルダを確認できないため、ここからは依頼できません/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'チャットで頼む' })).toBeDisabled();
  expect(postSpy).not.toHaveBeenCalled();
});

test('閲覧権限・アーカイブ済みでは依頼欄と取り込みを出さず、ソースと履歴の閲覧を残す', async () => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/apps/app-1/files') return Response.json({ files: [{ path: 'README.md', size_bytes: 12 }] });
    if (path === '/api/apps/app-1/files/content?path=README.md') return Response.json({ path: 'README.md', content: '# 概要テキスト' });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    if (path.startsWith('/api/apps/app-1/git/history')) {
      return Response.json({ history: [{ revision: '1111111aaaa', date: '2026-12-27T00:00:00Z', author: 'dev', message: '初回作成' }] });
    }
    return Response.json({});
  }));

  // 閲覧権限: 既定は実行タブ、権限表示あり、開発タブへ移っても依頼欄と取り込みは無いがソース・履歴は読める
  const viewerApp: App = { ...baseApp, permission: 'viewer', related_project_ids: [] };
  const first = render(() => <AppDetail app={viewerApp} screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(screen.getByRole('tab', { name: '実行' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByText(/権限.*閲覧/)).toBeVisible();

  fireEvent.click(screen.getByRole('tab', { name: '開発' })); flush();
  expect(await screen.findByText('概要テキスト')).toBeVisible();
  expect(screen.queryByLabelText('AoiDotsに頼む')).toBeNull();
  expect(screen.queryByRole('button', { name: 'ファイルを取り込む' })).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: '変更履歴' })); flush();
  expect(await screen.findByText('初回作成')).toBeVisible();
  first.unmount();

  // アーカイブ済み（admin でも依頼欄・取り込み・ZIPダウンロードは出さない）
  const archivedApp: App = { ...baseApp, archived_at: '2026-12-26T00:00:00Z', related_project_ids: [] };
  render(() => <AppDetail app={archivedApp} screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(await screen.findByText('アーカイブ済み')).toBeVisible();
  expect(screen.queryByLabelText('AoiDotsに頼む')).toBeNull();
  expect(screen.queryByRole('button', { name: 'ファイルを取り込む' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'ZIPをダウンロード' })).toBeNull();
  expect(await screen.findByText('概要テキスト')).toBeVisible();
});

test('ソースのファイル選択・行番号・バイナリ案内・固定配布版・変更履歴の差分・取り込み差分確認と適用を検証する', async () => {
  const applyCalls: unknown[] = [];
  const diffCalls: string[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') {
      return Response.json({
        files: [
          { path: 'README.md', filename: 'README.md', size_bytes: 20 },
          { path: 'src/main.py', filename: 'main.py', size_bytes: 42 },
          { path: 'assets/logo.png', filename: 'logo.png', size_bytes: 512 },
        ],
      });
    }
    if (path === '/api/apps/app-1/git/status') {
      return Response.json({ available: true, clean: false, dirty: true, branch: 'main', files: [{ code: ' M', path: 'src/main.py' }] });
    }
    if (path === '/api/apps/app-1/files/content?path=README.md') {
      return Response.json({ path: 'README.md', content: '# はじめに\n本文です' });
    }
    if (path === '/api/apps/app-1/files/content?path=src%2Fmain.py') {
      return Response.json({ path: 'src/main.py', content: 'def run():\n    return 42' });
    }
    if (path === '/api/apps/app-1/files/content?path=assets%2Flogo.png') {
      return Response.json({ detail: 'binary' }, { status: 415 });
    }
    if (path.startsWith('/api/apps/app-1/git/history')) {
      return Response.json({
        history: [
          { revision: 'rev2222222', date: '2026-12-27T12:00:00Z', author: 'alice', message: 'CSV機能を追加' },
          { revision: 'rev1111111', date: '2026-12-26T12:00:00Z', author: 'bob', message: '初期コミット' },
        ],
      });
    }
    if (path.startsWith('/api/apps/app-1/git/diff')) {
      diffCalls.push(path);
      return Response.json({ diff: '+export_csv()' });
    }
    if (path === '/api/apps/app-1/source-imports/preview' && init?.method === 'POST') {
      return Response.json({
        import_id: 'imp-1',
        base_revision: 'rev2222222',
        summary: { added: 1, modified: 1, unchanged: 1, rejected: 1 },
        files: [
          { path: 'src/csv.py', action: 'add', size_bytes: 12 },
          { path: 'src/main.py', action: 'modify', size_bytes: 42 },
          { path: 'README.md', action: 'unchanged', size_bytes: 20 },
        ],
        rejected: [{ path: '.env', reason: 'secret file' }],
      });
    }
    if (path === '/api/apps/app-1/source-imports/imp-1/apply' && init?.method === 'POST') {
      applyCalls.push(JSON.parse(String(init.body)));
      return Response.json({ success: true });
    }
    throw new Error('unexpected ' + path);
  }));

  render(() => <AppDetail app={{ ...baseApp, related_project_ids: [] }} screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);

  // 初期表示で README が選ばれ MessageBody 表示＋git status（ブランチ・未コミット件数）が出る
  expect(await screen.findByText('はじめに')).toBeVisible();
  expect(screen.getByText('main')).toBeVisible();
  expect(screen.getByText('未コミット 1件')).toBeVisible();

  // フォルダを展開してコードファイルを選ぶと等幅・行番号つきで表示
  fireEvent.click(screen.getByRole('button', { name: 'src' })); flush();
  fireEvent.click(screen.getByRole('button', { name: 'main.py' })); flush();
  expect(await screen.findByText('def run():')).toBeVisible();
  expect(screen.getByText('return 42')).toBeVisible();

  // バイナリ(415)を選ぶとダウンロード案内になる
  fireEvent.click(screen.getByRole('button', { name: 'assets' })); flush();
  fireEvent.click(screen.getByRole('button', { name: 'logo.png' })); flush();
  expect(await screen.findByText('この形式のファイルは画面で表示できません。')).toBeVisible();
  expect(screen.getByRole('link', { name: 'ファイルをダウンロード' })).toHaveAttribute('href', '/api/apps/app-1/files/download?path=assets%2Flogo.png');

  // 取り込みモーダル: ファイル選択 → 差分確認 → 適用
  fireEvent.click(screen.getByRole('button', { name: 'ファイルを取り込む' })); flush();
  const dialog = await screen.findByRole('dialog', { name: 'ファイルを取り込む' });
  const fileInput = within(dialog).getByLabelText('ファイル・ZIPを選択') as HTMLInputElement;
  const sample = new File(['print(1)'], 'csv.py', { type: 'text/plain' });
  fireEvent.change(fileInput, { target: { files: [sample] } }); flush();
  fireEvent.click(within(dialog).getByRole('button', { name: '差分を確認' })); flush();
  expect(await within(dialog).findByText(/追加 1件 ／ 更新 1件 ／ 変更なし 1件/)).toBeVisible();
  expect(within(dialog).getByText(/\+ src\/csv\.py[\s\S]*~ src\/main\.py/)).toBeVisible();
  expect(within(dialog).getByText('取り込めないファイル 1件（適用時は除外されます）')).toBeVisible();
  expect(within(dialog).getByText('.env: secret file')).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: '変更を適用' })); flush();
  await waitFor(() => expect(applyCalls).toEqual([{ expected_revision: 'rev2222222', delete_paths: [] }]));

  // 変更履歴へ切り替え、コミットを押すと rev_a / rev_b 付きで差分が開く
  fireEvent.click(screen.getByRole('button', { name: '変更履歴' })); flush();
  fireEvent.click(await screen.findByRole('button', { name: /CSV機能を追加/ })); flush();
  expect(await screen.findByText('+export_csv()')).toBeVisible();
  expect(diffCalls[0]).toContain('rev_a=rev1111111');
  expect(diffCalls[0]).toContain('rev_b=rev2222222');
});

test('タブの既定・page対応・矢印キー移動と見出しからのZIPダウンロードを確認する', async () => {
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps/app-1/files/archive' && init?.method === 'POST') {
      return Response.json({ ticket: 'tk1', filename: 'FW申請.zip', size: 2 });
    }
    if (path === '/api/apps/app-1/files/archive/tk1' && init?.method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
    if (path === '/api/apps/app-1/files/archive/tk1') {
      return new Response('PK', { status: 206, headers: { 'content-type': 'application/zip' } });
    }
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    return Response.json({});
  });
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:zip'), revokeObjectURL: vi.fn() }));
  const downloaded: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    downloaded.push(this.download);
  });

  // page='利用' → 実行タブ
  const runView = render(() => <AppDetail app={{ ...baseApp, related_project_ids: [] }} page="利用" screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(screen.getByRole('tab', { name: '実行' })).toHaveAttribute('aria-selected', 'true');
  // ArrowRight → 配布タブ、ArrowRight → 開発タブ
  const tablist = screen.getByRole('tablist', { name: 'アプリ詳細の表示' });
  fireEvent.keyDown(tablist, { key: 'ArrowRight' }); flush();
  expect(screen.getByRole('tab', { name: '配布' })).toHaveAttribute('aria-selected', 'true');
  fireEvent.keyDown(tablist, { key: 'ArrowRight' }); flush();
  expect(screen.getByRole('tab', { name: '開発' })).toHaveAttribute('aria-selected', 'true');

  // 見出しの「ZIPをダウンロード」ボタンから直接ダウンロードできる
  fireEvent.click(screen.getByRole('button', { name: 'ZIPをダウンロード' })); flush();
  await waitFor(() => expect(downloaded).toEqual(['FW申請.zip']));
  runView.unmount();

  // page='リリース' → 配布タブ、page='設定' → 開発タブ
  const distView = render(() => <AppDetail app={{ ...baseApp, related_project_ids: [] }} page="リリース" screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(screen.getByRole('tab', { name: '配布' })).toHaveAttribute('aria-selected', 'true');
  distView.unmount();

  const devView = render(() => <AppDetail app={{ ...baseApp, permission: 'runner', related_project_ids: [] }} page="設定" screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(screen.getByRole('tab', { name: '開発' })).toHaveAttribute('aria-selected', 'true');
  devView.unmount();
});

test('RepositoryDetailで作業一覧の進行中と終了折りたたみ・遷移・依頼送信・アプリを開く1ボタンを確認する', async () => {
  const posted: Record<string, unknown>[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps/repositories/r1/work-items') {
      return Response.json({
        id: 'r1', name: '外部ツール', path: 'D:/Dev/ext-tool', kind: 'external', source: 'manual',
        manual: true, app_id: 'app-99', default_branch: 'main', push_after_merge: false, scan_error: null,
        status: { available: true, clean: false, dirty: true, branch: 'feat/csv', revision: 'abcdef123456', files: [{ code: 'M', path: 'a.ts' }] },
        latest_commit: { sha: 'abcdef123456', author: 'dev', date: '2026-12-27T01:00:00Z', subject: '直近コミット' },
        counts: { total: 3, states: { working: 1, done: 1 } },
        items: [
          {
            id: 'card:c1', task_id: 't1', title: 'CSV出力を追加', task_status: 'in_progress',
            cards: [{ id: 'c1', title: 'CSV出力を追加', status: 'running', state: 'working', reason: null, branch: 'feat/csv', worktree: null, agent_name: 'codex', result_summary: '実装中' }],
            external_work: [],
          },
          {
            id: 'card:c2', task_id: 't2', title: '旧ログ整理', task_status: 'closed',
            cards: [{ id: 'c2', title: '旧ログ整理', status: 'done', state: 'done', reason: null, branch: null, worktree: null, agent_name: 'AoiDots', result_summary: '完了しました' }],
            external_work: [],
          },
          {
            id: 'task:t3', task_id: 't3', title: '手順確認タスク', task_status: 'open',
            cards: [], external_work: [],
          },
        ],
      });
    }
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/aoidots/chats' && init?.method === 'POST') {
      posted.push(JSON.parse(String(init.body)) as Record<string, unknown>);
      return Response.json({ id: 'card-new', title: '新規', status: 'queued' }, { status: 201 });
    }
    throw new Error('unexpected ' + path);
  }));

  const navigate = vi.fn();
  const open = vi.fn();
  render(() => <RepositoryDetail path="/api/apps/repositories/r1" screen={makeScreen({ navigate })} open={open} />);

  expect(await screen.findByRole('heading', { name: '外部ツール' })).toBeVisible();
  expect(screen.getByText('D:/Dev/ext-tool')).toBeVisible();
  expect(screen.getByText('feat/csv')).toBeVisible();
  expect(screen.getByText('未コミット 1件')).toBeVisible();

  // アプリ連携ボタンは「アプリを開く」1つだけ（「配布履歴」「アプリ設定」は廃止）
  expect(screen.getByRole('button', { name: 'アプリを開く' })).toBeVisible();
  expect(screen.queryByRole('button', { name: '配布履歴' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'アプリ設定' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'アプリを開く' })); flush();
  expect(open).toHaveBeenCalledWith('app-99');

  // 進行中のカードとタスクが表示され、押すと work / tasks へ遷移
  fireEvent.click(screen.getByRole('button', { name: /CSV出力を追加/ })); flush();
  expect(navigate).toHaveBeenCalledWith('work', 'c1');
  fireEvent.click(screen.getByRole('button', { name: /手順確認タスク/ })); flush();
  expect(navigate).toHaveBeenCalledWith('tasks', 't3');

  // 終わった作業は折りたたまれている
  expect(screen.getByText('終わった作業 1件')).toBeVisible();

  // リポジトリ詳細から直接依頼を送ると folder = repo.path が入り、再読込後も「チャットを開く」が残る
  const textarea = screen.getByLabelText('AoiDotsに頼む');
  fireEvent.input(textarea, { target: { value: 'テストを追加して' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: 'チャットで頼む' })); flush();
  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]!.folder).toBe('D:/Dev/ext-tool');
  expect(await screen.findByRole('button', { name: 'チャットを開く' })).toBeVisible();
});

test('固定された配布版(fixed_release)ではその表示を出し取り込みを隠す。オフラインでは依頼欄を無効化する', async () => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps/repositories') {
      return Response.json([{ id: 'r1', app_id: 'app-1', name: 'FW申請', path: 'D:/Work/app-1', kind: 'app' }]);
    }
    if (path === '/api/apps/repositories/r1/work-items') {
      return Response.json({
        id: 'r1', name: 'FW申請', path: 'D:/Work/app-1', kind: 'app', source: 'app', manual: false,
        push_after_merge: false, status: { available: true, clean: true, dirty: false, branch: 'main', revision: 'abc', files: [] },
        latest_commit: null, counts: { total: 0, states: {} }, items: [],
      });
    }
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [{ path: 'README.md' }], release_id: 'rel-1' });
    if (path === '/api/apps/app-1/files/content?path=README.md') return Response.json({ path: 'README.md', content: '固定版' });
    if (path === '/api/apps/app-1/git/status') {
      return Response.json({ available: true, fixed_release: true, clean: true, branch: 'release/1.0.0', files: [] });
    }
    return Response.json({});
  }));

  render(() => <AppDetail app={{ ...baseApp, related_project_ids: [] }} screen={makeScreen({ online: false })} refresh={vi.fn()} changed={vi.fn()} />);

  expect(await screen.findByText('固定された配布版')).toBeVisible();
  expect(screen.getByText('release/1.0.0')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'ファイルを取り込む' })).toBeNull();
  expect(screen.getByLabelText('AoiDotsに頼む')).toBeDisabled();
  expect(screen.getByRole('button', { name: 'チャットで頼む' })).toBeDisabled();
  expect(screen.getByText('オフライン中は依頼を送れません。')).toBeVisible();
});

test('依頼の書きかけと配布タブが visibilitychange による再読込後も残る', async () => {
  let appReads = 0;
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [baseApp] });
    if (path === '/api/apps/app-1') {
      appReads++;
      return Response.json({ app: baseApp });
    }
    if (path === '/api/projects') return Response.json({ projects: [{ id: 'proj-1', name: 'FWD' }] });
    if (path === '/api/apps/repositories') {
      return Response.json([{ id: 'repo-1', app_id: 'app-1', name: 'FW申請', path: 'D:/Work/apps/app-1', kind: 'app' }]);
    }
    if (path === '/api/apps/repositories/repo-1/work-items') {
      return Response.json({
        id: 'repo-1', name: 'FW申請', path: 'D:/Work/apps/app-1', kind: 'app', source: 'app', manual: false,
        push_after_merge: false, status: { available: true, clean: true, dirty: false, branch: 'main', revision: 'abc', files: [] },
        latest_commit: null, counts: { total: 0, states: {} }, items: [],
      });
    }
    if (path === '/api/aoidots/chats/choices') {
      return Response.json({ members: [{ id: 'codex', label: 'Codex CLI' }], models: [] });
    }
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  const textarea = await screen.findByLabelText('AoiDotsに頼む');
  await waitFor(() => expect(textarea).not.toBeDisabled());
  fireEvent.input(textarea, { target: { value: '書きかけの依頼文' } }); flush();
  const assignee = screen.getByLabelText('担当');
  await waitFor(() => expect(within(assignee).getByRole('option', { name: 'Codex CLI' })).toBeInTheDocument());
  fireEvent.change(assignee, { target: { value: 'codex' } }); flush();

  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(appReads).toBeGreaterThanOrEqual(2));

  expect(screen.getByLabelText('AoiDotsに頼む')).toHaveValue('書きかけの依頼文');
  expect(screen.getByLabelText('担当')).toHaveValue('codex');

  fireEvent.input(screen.getByLabelText('AoiDotsに頼む'), { target: { value: '' } }); flush();
  fireEvent.click(screen.getByRole('tab', { name: '配布' })); flush();
  expect(screen.getByRole('tab', { name: '配布' })).toHaveAttribute('aria-selected', 'true');

  const readsBefore = appReads;
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(appReads).toBeGreaterThan(readsBefore));
  expect(screen.getByRole('tab', { name: '配布' })).toHaveAttribute('aria-selected', 'true');
});

test('説明を入力中に自動保存と再読込が走っても入力欄の要素とフォーカスが同じままで上書きされない', async () => {
  let current: App = { ...baseApp, related_project_ids: [] };
  let appReads = 0;
  let patches = 0;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [current] });
    if (path === '/api/apps/app-1' && init?.method === 'PATCH') {
      patches++;
      const body = JSON.parse(String(init.body)) as Partial<App>;
      current = { ...current, ...body };
      return Response.json({ app: current });
    }
    if (path === '/api/apps/app-1') {
      appReads++;
      return Response.json({ app: current });
    }
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  const descEl = await screen.findByLabelText('アプリの説明') as HTMLTextAreaElement;
  descEl.focus();
  fireEvent.focus(descEl);
  fireEvent.input(descEl, { target: { value: '入力中の説明' } }); flush();

  await waitFor(() => expect(patches).toBeGreaterThanOrEqual(1), { timeout: 2000 });
  await waitFor(() => expect(appReads).toBeGreaterThanOrEqual(2));

  expect(screen.getByLabelText('アプリの説明')).toBe(descEl);
  expect(document.activeElement).toBe(descEl);
  expect(descEl).toHaveValue('入力中の説明');

  current = { ...current, description: 'サーバー側の別テキスト' };
  fireEvent.input(descEl, { target: { value: 'さらに追記中' } }); flush();
  const readsBefore = appReads;
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(appReads).toBeGreaterThan(readsBefore));

  expect(screen.getByLabelText('アプリの説明')).toBe(descEl);
  expect(document.activeElement).toBe(descEl);
  expect(descEl).toHaveValue('さらに追記中');
});

test('別のアプリへ移ると依頼文が残らず最初のタブになる', async () => {
  const app1: App = { ...baseApp, id: 'app-1', name: 'アプリ1', related_project_ids: [] };
  const app2: App = { ...baseApp, id: 'app-2', name: 'アプリ2', related_project_ids: [] };

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [app1, app2] });
    if (path === '/api/apps/app-1') return Response.json({ app: app1 });
    if (path === '/api/apps/app-2') return Response.json({ app: app2 });
    if (path === '/api/apps/repositories') {
      return Response.json([
        { id: 'repo-1', app_id: 'app-1', name: 'アプリ1', path: 'D:/Work/apps/app-1', kind: 'app' },
        { id: 'repo-2', app_id: 'app-2', name: 'アプリ2', path: 'D:/Work/apps/app-2', kind: 'app' },
      ]);
    }
    if (path.endsWith('/work-items')) {
      return Response.json({
        id: 'repo-1', name: 'アプリ', path: 'D:/Work/apps/app-1', kind: 'app', source: 'app', manual: false,
        push_after_merge: false, status: { available: true, clean: true, dirty: false, branch: 'main', revision: 'abc', files: [] },
        latest_commit: null, counts: { total: 0, states: {} }, items: [],
      });
    }
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path.endsWith('/files')) return Response.json({ files: [] });
    if (path.endsWith('/git/status')) return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  const [routeId, setRouteId] = createSignal('app-1');
  render(() => <Apps work={createWork()} route={{ section: 'apps', id: routeId() }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  const textarea1 = await screen.findByLabelText('AoiDotsに頼む');
  await waitFor(() => expect(textarea1).not.toBeDisabled());
  fireEvent.input(textarea1, { target: { value: 'アプリ1の書きかけ' } }); flush();
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
  fireEvent.click(screen.getByRole('tab', { name: '配布' })); flush();
  confirmSpy.mockRestore();
  expect(screen.getByRole('tab', { name: '配布' })).toHaveAttribute('aria-selected', 'true');

  // アプリ2へ移動すると、最初のタブ（開発）になり依頼文も空になる
  setRouteId('app-2'); flush();
  await waitFor(() => expect(screen.getByLabelText('アプリ名')).toHaveValue('アプリ2'));
  expect(screen.getByRole('tab', { name: '開発' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByLabelText('AoiDotsに頼む')).toHaveValue('');
});

test('再読込だけ500エラーで失敗すると表示は残りエラーが1行出て、404では表示を残さない', async () => {
  let mode: 'ok' | '500' | '404' = 'ok';
  let reads = 0;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [{ ...baseApp, related_project_ids: [] }] });
    if (path === '/api/apps/app-1') {
      reads++;
      if (mode === '500') return Response.json({ detail: 'サーバー一時エラー' }, { status: 500 });
      if (mode === '404') return Response.json({ detail: 'アプリが見つかりません' }, { status: 404 });
      return Response.json({ app: { ...baseApp, related_project_ids: [] } });
    }
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  expect(await screen.findByLabelText('アプリ名')).toHaveValue('FW申請');

  // 500 再読込失敗: 表示は残り、エラーが1行出る
  mode = '500';
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(reads).toBeGreaterThanOrEqual(2));
  expect(await screen.findByText('サーバー一時エラー')).toBeVisible();
  expect(screen.getByLabelText('アプリ名')).toHaveValue('FW申請');

  // 404 再読込失敗: 表示を残さずエラー画面と再試行になる
  mode = '404';
  const before404 = reads;
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(reads).toBeGreaterThan(before404));
  expect(await screen.findByText('アプリが見つかりません')).toBeVisible();
  expect(screen.queryByLabelText('アプリ名')).toBeNull();
  expect(screen.getByRole('button', { name: '再試行' })).toBeVisible();
});

test('所有者でない時は依頼欄と作業を出さず権限の状態だけ表示し、所有者でフォルダ不明時は案内1つと再試行を出す', async () => {
  let repoCalls = 0;
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps/repositories') {
      repoCalls++;
      return Response.json([]);
    }
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    return Response.json({});
  }));

  // 所有者でない時
  const notOwnerView = render(() => (
    <AppDetail
      app={{ ...baseApp, owner_user_id: 'owner-other', related_project_ids: [] }}
      screen={makeScreen({ user: { id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' } })}
      refresh={vi.fn()}
      changed={vi.fn()}
    />
  ));

  expect(await screen.findByText('開発の依頼権限なし')).toBeVisible();
  expect(screen.queryByLabelText('AoiDotsに頼む')).toBeNull();
  expect(screen.queryByRole('region', { name: '作業' })).toBeNull();
  expect(repoCalls).toBe(0);
  notOwnerView.unmount();

  // 所有者なのにフォルダ不明時: 案内は1回だけで再試行ボタンがある
  render(() => (
    <AppDetail
      app={{ ...baseApp, owner_user_id: 'u1', related_project_ids: [] }}
      screen={makeScreen({ user: { id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' } })}
      refresh={vi.fn()}
      changed={vi.fn()}
    />
  ));

  expect(await screen.findByText(/作業フォルダを確認できないため、ここからは依頼できません/)).toBeVisible();
  expect(screen.queryByText(/作業フォルダが未登録のため/)).toBeNull();
  expect(screen.queryByRole('region', { name: '作業' })).toBeNull();
  const retryBtn = screen.getByRole('button', { name: '再試行' });
  const beforeRetry = repoCalls;
  fireEvent.click(retryBtn); flush();
  await waitFor(() => expect(repoCalls).toBeGreaterThan(beforeRetry));
});

test('終わった作業だけの時は最初から開き、本人が閉じたら再読込でも勝手に開き直さない', async () => {
  let reloads = 0;
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps/repositories/r-ended/work-items') {
      reloads++;
      return Response.json({
        id: 'r-ended', name: '完了のみリポ', path: 'D:/Dev/ended', kind: 'external', source: 'manual',
        manual: true, app_id: null, default_branch: 'main', push_after_merge: false, scan_error: null,
        status: { available: true, clean: true, dirty: false, branch: 'main', revision: 'abc', files: [] },
        latest_commit: null, counts: { total: 1, states: { done: 1 } },
        items: [{
          id: 'card:c-done', task_id: 't-done', title: '完了済み作業', task_status: 'closed',
          cards: [{ id: 'c-done', title: '完了済み作業', status: 'done', state: 'done', reason: null, branch: null, worktree: null, agent_name: 'AoiDots', result_summary: '完了' }],
          external_work: [],
        }],
      });
    }
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <RepositoryDetail path="/api/apps/repositories/r-ended" screen={makeScreen()} open={vi.fn()} />);

  const summary = await screen.findByText('終わった作業 1件');
  const details = summary.closest('details') as HTMLDetailsElement;
  expect(details.open).toBe(true);

  // 本人が閉じる
  details.open = false;
  fireEvent(details, new Event('toggle')); flush();
  expect(details.open).toBe(false);

  // visibilitychange で再読込しても勝手に開き直さない
  const before = reloads;
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(reloads).toBeGreaterThan(before));
  expect(details.open).toBe(false);
});

test('ファイル選択後に同じアプリの再読込・名前の保存・visibilitychangeが起きても選択・絞り込み・木の開閉が残る', async () => {
  let current: App = { ...baseApp, related_project_ids: [] };
  let appReads = 0;
  let choiceReads = 0;
  let patches = 0;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [current] });
    if (path === '/api/apps/app-1' && init?.method === 'PATCH') {
      patches++;
      const body = JSON.parse(String(init.body)) as Partial<App>;
      current = { ...current, ...body };
      return Response.json({ app: current });
    }
    if (path === '/api/apps/app-1') {
      appReads++;
      return Response.json({ app: current });
    }
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') {
      choiceReads++;
      return Response.json({ members: [{ id: 'codex', label: 'Codex CLI' }], models: [] });
    }
    if (path === '/api/apps/app-1/files') {
      return Response.json({
        files: [
          { path: 'README.md', filename: 'README.md', size_bytes: 12 },
          { path: 'src/main.ts', filename: 'main.ts', size_bytes: 24 },
          { path: 'src/util.ts', filename: 'util.ts', size_bytes: 18 },
        ],
      });
    }
    if (path.startsWith('/api/apps/app-1/files/content?')) {
      const target = new URL(path, 'http://localhost').searchParams.get('path');
      if (target === 'src/main.ts') return Response.json({ path: target, content: 'export const main = 1;' });
      return Response.json({ path: target, content: '# Readme' });
    }
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  // 初期表示で README.md が開く
  await screen.findByText('Readme');

  // src フォルダを開き、src/main.ts を選択
  const srcFolder = await screen.findByRole('button', { name: 'src' });
  fireEvent.click(srcFolder); flush();
  expect(srcFolder).toHaveAttribute('aria-expanded', 'true');

  const mainFile = await screen.findByRole('button', { name: 'main.ts' });
  fireEvent.click(mainFile); flush();
  await screen.findByText('export const main = 1;');
  expect(mainFile).toHaveAttribute('aria-current', 'true');

  // 絞り込みを入力
  const filterInput = screen.getByLabelText('ファイルを絞り込み') as HTMLInputElement;
  fireEvent.input(filterInput, { target: { value: 'main' } }); flush();
  expect(filterInput).toHaveValue('main');

  // visibilitychange で同じアプリを再読込しても選択・絞り込みが残る
  const readsBeforeVis = appReads;
  const choicesBeforeVis = choiceReads;
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(appReads).toBeGreaterThan(readsBeforeVis));

  expect(screen.getByLabelText('ファイルを絞り込み')).toHaveValue('main');
  expect(screen.getByRole('button', { name: 'main.ts' })).toHaveAttribute('aria-current', 'true');
  expect(screen.getByText('export const main = 1;')).toBeInTheDocument();
  expect(choiceReads).toBe(choicesBeforeVis);

  // 名前の保存で詳細が再読込されても選択・絞り込み・木の開閉が残る
  const nameInput = screen.getByLabelText('アプリ名') as HTMLInputElement;
  fireEvent.focus(nameInput);
  fireEvent.input(nameInput, { target: { value: 'FW申請 v2' } }); flush();
  fireEvent.blur(nameInput); flush();
  await waitFor(() => expect(patches).toBeGreaterThanOrEqual(1));
  const readsAfterSave = appReads;
  await waitFor(() => expect(appReads).toBeGreaterThanOrEqual(readsAfterSave));

  expect(screen.getByLabelText('ファイルを絞り込み')).toHaveValue('main');
  expect(screen.getByRole('button', { name: 'main.ts' })).toHaveAttribute('aria-current', 'true');
  expect(screen.getByText('export const main = 1;')).toBeInTheDocument();

  // 絞り込みを消しても、開いていた src フォルダの開閉状態が残る
  fireEvent.input(screen.getByLabelText('ファイルを絞り込み'), { target: { value: '' } }); flush();
  expect(screen.getByRole('button', { name: 'src' })).toHaveAttribute('aria-expanded', 'true');
});

test('再読込で開いているファイルの中身を更新し、取得中は読み込み中に置き換えず前の中身を保つ', async () => {
  let contentCalls = 0;
  let releaseReload!: (res: Response) => void;
  let pendingReload = false;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [{ ...baseApp, related_project_ids: [] }] });
    if (path === '/api/apps/app-1') return Response.json({ app: { ...baseApp, related_project_ids: [] } });
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') {
      return Response.json({
        files: [
          { path: 'README.md', filename: 'README.md', size_bytes: 10 },
          { path: 'src/main.ts', filename: 'main.ts', size_bytes: 20 },
        ],
      });
    }
    if (path.startsWith('/api/apps/app-1/files/content?')) {
      const target = new URL(path, 'http://localhost').searchParams.get('path');
      if (target === 'src/main.ts') {
        contentCalls++;
        if (contentCalls === 1) return Response.json({ path: target, content: 'export const version = 1;' });
        pendingReload = true;
        return new Promise<Response>(resolve => { releaseReload = resolve; });
      }
      return Response.json({ path: target, content: '# Readme' });
    }
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  await screen.findByText('Readme');
  fireEvent.click(await screen.findByRole('button', { name: 'src' })); flush();
  fireEvent.click(await screen.findByRole('button', { name: 'main.ts' })); flush();
  expect(await screen.findByText('export const version = 1;')).toBeVisible();

  // visibilitychange で再読込を発生させる
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(pendingReload).toBe(true));

  // 再取得中も前の中身が表示され続け、「読み込み中…」に置き換わらない
  expect(screen.getByText('export const version = 1;')).toBeVisible();
  expect(screen.queryByText('読み込み中…')).toBeNull();

  // 新しい中身が返ると更新される
  releaseReload(Response.json({ path: 'src/main.ts', content: 'export const version = 2;' }));
  expect(await screen.findByText('export const version = 2;')).toBeVisible();
  expect(screen.getByRole('button', { name: 'main.ts' })).toHaveAttribute('aria-current', 'true');
});

test('ファイル一覧が同じ件数のまま入れ替わり開いているファイルが消えたら最初のファイルを選び直す', async () => {
  let swapped = false;
  let filesReads = 0;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps') return Response.json({ apps: [{ ...baseApp, related_project_ids: [] }] });
    if (path === '/api/apps/app-1') return Response.json({ app: { ...baseApp, related_project_ids: [] } });
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-1/files') {
      filesReads++;
      return Response.json({
        files: swapped
          ? [
              { path: 'README.md', filename: 'README.md', size_bytes: 10 },
              { path: 'src/new.ts', filename: 'new.ts', size_bytes: 20 },
            ]
          : [
              { path: 'README.md', filename: 'README.md', size_bytes: 10 },
              { path: 'src/old.ts', filename: 'old.ts', size_bytes: 20 },
            ],
      });
    }
    if (path.startsWith('/api/apps/app-1/files/content?')) {
      const target = new URL(path, 'http://localhost').searchParams.get('path');
      if (target === 'src/old.ts') return Response.json({ path: target, content: 'export const oldFile = true;' });
      if (target === 'README.md') return Response.json({ path: target, content: '# Readme Body' });
      return Response.json({ path: target, content: 'other' });
    }
    if (path === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    throw new Error('unexpected ' + path);
  }));

  render(() => <Apps work={createWork()} route={{ section: 'apps', id: 'app-1' }} online registerGuard={() => () => {}} navigate={vi.fn()}
    user={{ id: 'u1', username: 'qa', display_name: 'QA', auth_source: 'local', role: 'admin' }} />);

  await screen.findByText('Readme Body');
  fireEvent.click(await screen.findByRole('button', { name: 'src' })); flush();
  fireEvent.click(await screen.findByRole('button', { name: 'old.ts' })); flush();
  expect(await screen.findByText('export const oldFile = true;')).toBeVisible();

  // 件数(2)と先頭(README.md)は同じまま、選択中の src/old.ts が消えて src/new.ts に置き換わる
  swapped = true;
  const beforeReads = filesReads;
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  document.dispatchEvent(new Event('visibilitychange')); flush();
  await waitFor(() => expect(filesReads).toBeGreaterThan(beforeReads));

  // 消えたファイルの代わりに README.md が選び直される
  expect(await screen.findByText('Readme Body')).toBeVisible();
  expect(screen.getByRole('button', { name: 'README.md' })).toHaveAttribute('aria-current', 'true');
  expect(screen.queryByRole('button', { name: 'old.ts' })).toBeNull();
  expect(screen.getByRole('button', { name: 'new.ts' })).toBeInTheDocument();
});


test('埋め込みWebUIを持つアプリは配布前でも既定で実行タブを開きそのままiframe表示し、複数画面を切り替えられる', async () => {
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async url => {
    const path = String(url);
    if (path === '/api/apps/repositories') return Response.json([]);
    if (path === '/api/aoidots/chats/choices') return Response.json({ members: [], models: [] });
    if (path === '/api/apps/app-web/files') return Response.json({ files: [] });
    if (path === '/api/apps/app-web/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    return Response.json({});
  }));

  const webApp: App = {
    ...baseApp,
    id: 'app-web',
    name: 'メモWebUI',
    related_project_ids: [],
    releases: [],
    targets: [
      { id: 't-win', target_key: 'windows', display_name: 'Windows版', surface: 'standalone_web', runtime: 'python_service' },
      { id: 't-main', target_key: 'aoitalk', display_name: 'メイン画面', surface: 'embedded_web', runtime: 'static_web', entrypoint: 'src/index.html' },
      { id: 't-sub', target_key: 'preview', display_name: 'プレビュー', surface: 'embedded_web', runtime: 'static_web', entrypoint: 'src/preview.html' },
    ],
  };

  const view = render(() => (
    <AppDetail
      app={webApp}
      screen={makeScreen({ route: { section: 'apps', id: 'app-web', sub: 'proj-9' } })}
      refresh={vi.fn()}
      changed={vi.fn()}
    />
  ));

  expect(screen.getByRole('tab', { name: '実行' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.queryByText(/まだ配布版がありません/)).toBeNull();
  const frame = screen.getByTitle('メイン画面') as HTMLIFrameElement;
  expect(frame.tagName).toBe('IFRAME');
  expect(frame).toHaveAttribute('src', '/api/apps/app-web/targets/aoitalk/embed?project_id=proj-9');
  expect(frame).toHaveAttribute('sandbox', 'allow-scripts allow-forms allow-downloads');

  // 埋め込み対象のみ切り替えに表示され、押すと iframe src が切り替わる
  expect(screen.queryByRole('button', { name: 'Windows版' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'プレビュー' })); flush();
  const switched = screen.getByTitle('プレビュー') as HTMLIFrameElement;
  expect(switched).toHaveAttribute('src', '/api/apps/app-web/targets/preview/embed?project_id=proj-9');
  view.unmount();

  // page='設定' 指定時は開発タブが開く
  render(() => <AppDetail app={webApp} page="設定" screen={makeScreen()} refresh={vi.fn()} changed={vi.fn()} />);
  expect(screen.getByRole('tab', { name: '開発' })).toHaveAttribute('aria-selected', 'true');
});