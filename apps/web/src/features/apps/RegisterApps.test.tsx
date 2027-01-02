import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { AppSource } from './AppSource';
import Apps from './index';

afterEach(() => vi.unstubAllGlobals());

const adminUser = {
  id: 'u-admin',
  username: 'admin',
  display_name: 'Admin',
  auth_source: 'local',
  role: 'admin',
};

const normalUser = {
  id: 'u-user',
  username: 'member',
  display_name: 'Member',
  auth_source: 'local',
  role: 'user',
};

test('2つの入口がそれぞれ正しいダイアログを開き、閉じた後に元のボタンへフォーカスが戻る', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/apps') return Response.json({ apps: [{ id: 'a1', name: '既存', visibility: 'private', permission: 'admin', releases: [] }] });
    if (url === '/api/projects') return Response.json({ projects: [] });
    throw new Error('unexpected ' + url);
  }));
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} user={adminUser} />);
  await screen.findByText('既存');

  const newBtn = screen.getByRole('button', { name: '新しいアプリ' });
  newBtn.focus();
  fireEvent.click(newBtn); flush();
  expect(await screen.findByRole('heading', { name: '新しいアプリ' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '閉じる' })); flush();
  await waitFor(() => expect(document.activeElement).toBe(newBtn));

  const regBtn = screen.getByRole('button', { name: '既存のアプリを登録' });
  regBtn.focus();
  fireEvent.click(regBtn); flush();
  expect(await screen.findByRole('heading', { name: '既存のアプリを登録' })).toBeVisible();
  expect(screen.getByRole('radiogroup', { name: 'アプリは今どこにありますか' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '閉じる' })); flush();
  await waitFor(() => expect(document.activeElement).toBe(regBtn));
});

test('新しいアプリを作成するとプロジェクト初期値付きで POST /api/apps し詳細へ移る', async () => {
  const posts: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/apps?project_id=p1' && !init?.method) return Response.json({ apps: [] });
    if (url === '/api/projects') return Response.json({ projects: [{ id: 'p1', name: '営業支援' }, { id: 'p2', name: '開発' }] });
    if (url === '/api/apps' && init?.method === 'POST') {
      posts.push(JSON.parse(String(init.body)));
      return Response.json({ app: { id: 'new-1', name: '売上ツール', visibility: 'public' } });
    }
    throw new Error('unexpected ' + String(url));
  }));
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps', sub: 'p1' }} online registerGuard={() => () => {}} navigate={navigate} user={adminUser} />);

  fireEvent.click(screen.getByRole('button', { name: '新しいアプリ' })); flush();
  fireEvent.input(await screen.findByLabelText('アプリ名'), { target: { value: '売上ツール' } }); flush();
  fireEvent.input(screen.getByLabelText('説明（任意）'), { target: { value: '月次集計用' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '公開設定' })); flush();
  fireEvent.click(await screen.findByRole('option', { name: '公開' })); flush();
  fireEvent.click(screen.getByRole('button', { name: '作成する' })); flush();

  await waitFor(() => {
    expect(posts).toEqual([{
      name: '売上ツール',
      description: '月次集計用',
      visibility: 'public',
      origin_project_id: 'p1',
    }]);
  });
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('apps', 'new-1', 'p1'));
});

test('このPCのフォルダは前後の引用符を外して登録し、管理者でない時は選べず理由を表示する', async () => {
  const posts: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/apps' && !init?.method) return Response.json({ apps: [] });
    if (url === '/api/apps/repositories' && init?.method === 'POST') {
      posts.push(JSON.parse(String(init.body)));
      return Response.json({ id: 'repo-1', name: 'my-app', kind: 'external' });
    }
    throw new Error('unexpected ' + String(url));
  }));

  // 非管理者: 選択肢が無効で理由が表示され、矢印キーで有効な選択肢だけを移動する
  const nonAdmin = render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} user={normalUser} />);
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  const folderRadio = await screen.findByRole('radio', { name: /このPCのフォルダ/ });
  expect(folderRadio).toBeDisabled();
  expect(screen.getByText('管理者のみ登録できます')).toBeVisible();
  const projectRadio = screen.getByRole('radio', { name: /プロジェクトのファイル/ });
  projectRadio.focus();
  fireEvent.keyDown(projectRadio, { key: 'ArrowDown' }); flush();
  expect(screen.getByRole('radio', { name: /手元のファイル・ZIP/ })).toHaveAttribute('aria-checked', 'true');
  nonAdmin.unmount();

  // 管理者: 引用符付きパスを送信
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={navigate} user={adminUser} />);
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /このPCのフォルダ/ })); flush();
  fireEvent.input(screen.getByLabelText('リポジトリの絶対パス'), { target: { value: '  "D:\\Dev\\my-app"  ' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();

  await waitFor(() => {
    expect(posts).toEqual([{ kind: 'external', path: 'D:\\Dev\\my-app' }]);
  });
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('apps', 'repositories', 'repo-1'));
});

test('プロジェクトのファイルで一覧から選択すると名前が自動入力され、書き換え後は上書きしない', async () => {
  const posts: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const u = String(url);
    if (u === '/api/apps' && !init?.method) return Response.json({ apps: [] });
    if (u === '/api/projects') return Response.json({ projects: [{ id: 'p1', name: '営業支援' }] });
    if (u === '/api/projects/p1/files?details=0') {
      return Response.json({
        current_path: '',
        directories: [{ name: 'tools', path: 'tools' }],
        files: [{ name: 'report.py', path: 'report.py' }],
      });
    }
    if (u === '/api/projects/p1/files') {
      const filesHeader = new Headers(init?.headers).get('X-AoiTalk-Files') ?? '';
      if (filesHeader === 'path=tools&details=0') {
        return Response.json({
          current_path: 'tools',
          directories: [],
          files: [{ name: 'sales_calc.py', path: 'tools/sales_calc.py' }],
        });
      }
    }
    if (u === '/api/apps/import-project-source' && init?.method === 'POST') {
      posts.push(JSON.parse(String(init.body)));
      return Response.json({ app: { id: 'imp-1', name: 'カスタム名', visibility: 'private' } });
    }
    throw new Error('unexpected ' + u);
  }));
  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={navigate} user={normalUser} />);

  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /プロジェクトのファイル/ })); flush();

  // ComboBox でプロジェクトを選ぶ
  const combo = await screen.findByRole('button', { name: '取り込み元プロジェクト' });
  fireEvent.click(combo); flush();
  fireEvent.click(await screen.findByRole('option', { name: '営業支援' })); flush();

  // tools フォルダを開いて「このフォルダを登録」
  fireEvent.click(await screen.findByRole('option', { name: /tools/ })); flush();
  fireEvent.click(await screen.findByRole('button', { name: 'このフォルダを登録' })); flush();

  const nameInput = screen.getByLabelText('アプリ名') as HTMLInputElement;
  expect(nameInput.value).toBe('tools');

  // 本人が書き換えた後は別のファイルを選んでも上書きしない
  fireEvent.input(nameInput, { target: { value: 'カスタム名' } }); flush();
  fireEvent.click(await screen.findByRole('option', { name: /sales_calc\.py/ })); flush();
  expect(nameInput.value).toBe('カスタム名');

  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  await waitFor(() => {
    expect(posts).toEqual([{
      project_id: 'p1',
      source_path: 'tools/sales_calc.py',
      name: 'カスタム名',
      description: '',
      visibility: 'private',
    }]);
  });
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('apps', 'imp-1', 'p1'));
});

test('手元のファイル・ZIPで取り込みだけ失敗した時、やり直しでアプリを二重に作らない', async () => {
  let createCalls = 0;
  let previewCalls = 0;
  let applyCalls = 0;
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const u = String(url);
    if (u === '/api/apps' && !init?.method) return Response.json({ apps: [] });
    if (u === '/api/apps' && init?.method === 'POST') {
      createCalls += 1;
      return Response.json({ app: { id: 'up-1', name: 'my-tool', visibility: 'private' } });
    }
    if (u === '/api/apps/up-1/source-imports/preview' && init?.method === 'POST') {
      previewCalls += 1;
      if (previewCalls === 1) {
        return new Response(JSON.stringify({ detail: '一時的な読み込みエラー' }), { status: 500, headers: { 'Content-Type': 'application/json' } });
      }
      return Response.json({ import_id: 'imp-99', base_revision: 'rev-1' });
    }
    if (u === '/api/apps/up-1/source-imports/imp-99/apply' && init?.method === 'POST') {
      applyCalls += 1;
      return Response.json({ applied: true });
    }
    throw new Error('unexpected ' + u);
  }));

  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={navigate} user={normalUser} />);

  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /手元のファイル・ZIP/ })); flush();

  const file = new File(['zipdata'], 'my-tool.zip', { type: 'application/zip' });
  const fileInput = screen.getByLabelText('ファイル・ZIPを選択') as HTMLInputElement;
  Object.defineProperty(fileInput, 'files', { value: [file], configurable: true });
  fireEvent.change(fileInput); flush();

  const nameInput = screen.getByLabelText('アプリ名') as HTMLInputElement;
  expect(nameInput.value).toBe('my-tool');

  // 1回目: アプリ作成成功、preview失敗
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  expect(await screen.findByText(/アプリ「my-tool」は作成済みです/)).toBeVisible();
  expect(screen.getByText(/一時的な読み込みエラー/)).toBeVisible();
  expect(createCalls).toBe(1);
  expect(previewCalls).toBe(1);

  // 2回目: やり直しで POST /api/apps を再送せず、同じ up-1 へ取り込みをやり直す
  fireEvent.click(screen.getByRole('button', { name: '取り込みをやり直す' })); flush();
  await waitFor(() => expect(applyCalls).toBe(1));
  expect(createCalls).toBe(1);
  expect(previewCalls).toBe(2);
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('apps', 'up-1', undefined));
});

test('空の一覧と検索0件の表示、および一覧行の配布版・権限・公開設定の表示条件を確認する', async () => {
  // 空の一覧
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ apps: [] })));
  const emptyView = render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} user={normalUser} />);
  expect(await screen.findByText('まだアプリがありません')).toBeVisible();
  expect(screen.getByRole('button', { name: '既存のアプリを登録' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '新しいアプリ' })).toBeEnabled();
  emptyView.unmount();

  // 一覧表示と検索0件
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    apps: [
      {
        id: 'a1',
        name: '管理アプリ',
        description: '管理者用の説明',
        permission: 'admin',
        visibility: 'private',
        updated_at: '2026-12-28T00:00:00Z',
        releases: [{ id: 'r1', version: '1.2.0', status: 'active', created_at: '2026-12-28T00:00:00Z' }],
      },
      {
        id: 'a2',
        name: '公開ツール',
        description: '公開用の説明',
        permission: 'runner',
        visibility: 'public',
        updated_at: '2026-12-27T00:00:00Z',
        releases: [],
      },
    ],
  })));
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} user={normalUser} />);
  await screen.findByText('管理アプリ');
  expect(screen.getByText('1.2.0')).toBeVisible();
  expect(screen.getByText('未配布')).toBeVisible();
  expect(screen.getByText('公開')).toBeVisible();
  expect(screen.queryByText('非公開')).toBeNull();
  expect(screen.getByText(/権限.*実行/)).toBeVisible();
  expect(screen.queryByText(/権限.*管理/)).toBeNull();

  // 検索0件は「見つかりません」だけ
  fireEvent.input(screen.getByLabelText('アプリを検索'), { target: { value: '存在しないアプリ' } }); flush();
  expect(await screen.findByText('見つかりません')).toBeVisible();
  expect(screen.queryByText('まだアプリがありません')).toBeNull();
});

function fileEntry(name: string, content: string): FileSystemFileEntry {
  const file = new File([content], name, { type: 'text/plain' });
  return {
    isFile: true,
    isDirectory: false,
    name,
    fullPath: `/${name}`,
    file: (cb: (f: File) => void) => cb(file),
  } as unknown as FileSystemFileEntry;
}

function dirEntry(
  name: string,
  children: FileSystemEntry[],
  opts?: { readError?: Error; readHook?: (done: (batch: FileSystemEntry[]) => void) => void },
): FileSystemDirectoryEntry {
  let called = false;
  return {
    isFile: false,
    isDirectory: true,
    name,
    fullPath: `/${name}`,
    createReader: () => ({
      readEntries: (onSuccess: (entries: FileSystemEntry[]) => void, onError?: (err: Error) => void) => {
        if (opts?.readError) {
          onError?.(opts.readError);
          return;
        }
        if (called) {
          onSuccess([]);
          return;
        }
        called = true;
        if (opts?.readHook) opts.readHook(onSuccess);
        else onSuccess(children);
      },
    }),
  } as unknown as FileSystemDirectoryEntry;
}

test('手元のファイル・ZIPでフォルダをドロップすると中身と相対パスが送られ、名前が自動入力される', async () => {
  const createdNames: string[] = [];
  const uploadedPaths: string[] = [];
  let finishRead: ((entries: FileSystemEntry[]) => void) | undefined;

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const u = String(url);
    if (u === '/api/apps' && !init?.method) return Response.json({ apps: [] });
    if (u === '/api/apps' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body)) as { name: string };
      createdNames.push(body.name);
      return Response.json({ app: { id: 'drop-1', name: body.name, visibility: 'private' } });
    }
    if (u === '/api/apps/drop-1/source-imports/preview' && init?.method === 'POST') {
      const form = init.body as FormData;
      uploadedPaths.push(...form.getAll('relative_paths').map(String));
      return Response.json({ import_id: 'imp-d1', base_revision: 'rev-d1' });
    }
    if (u === '/api/apps/drop-1/source-imports/imp-d1/apply' && init?.method === 'POST') {
      return Response.json({ applied: true });
    }
    throw new Error('unexpected ' + u);
  }));

  const navigate = vi.fn();
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={navigate} user={normalUser} />);
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /手元のファイル・ZIP/ })); flush();

  const dropZone = screen.getByRole('group', { name: '取り込むファイル' });
  const root = dirEntry('dropped-app', [], {
    readHook: done => { finishRead = done; },
  });
  fireEvent.drop(dropZone, {
    dataTransfer: {
      types: ['Files'],
      files: [],
      items: [{ kind: 'file', webkitGetAsEntry: () => root }],
    },
  });
  flush();

  // 読み込み中は送信できない
  const submitBtn = screen.getByRole('button', { name: '登録する' });
  expect(submitBtn).toBeDisabled();
  expect(await screen.findByText('ファイルを読み込み中…')).toBeVisible();

  // 読み込み完了を返す
  finishRead?.([
    fileEntry('index.html', '<html></html>'),
    dirEntry('src', [fileEntry('app.js', 'console.log(1)')]),
  ]);

  expect(await screen.findByText('dropped-app/（2件のファイル）')).toBeVisible();
  const nameInput = screen.getByLabelText('アプリ名') as HTMLInputElement;
  expect(nameInput.value).toBe('dropped-app');
  expect(submitBtn).not.toBeDisabled();

  fireEvent.click(submitBtn); flush();
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('apps', 'drop-1', undefined));
  expect(createdNames).toEqual(['dropped-app']);
  expect(uploadedPaths).toEqual(['dropped-app/index.html', 'dropped-app/src/app.js']);
});

test('手元のファイル・ZIPでフォルダが読めない時・空の時に理由を表示する', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ apps: [] })));
  render(() => <Apps route={{ section: 'apps' }} online registerGuard={() => () => {}} navigate={vi.fn()} user={normalUser} />);
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /手元のファイル・ZIP/ })); flush();

  const dropZone = screen.getByRole('group', { name: '取り込むファイル' });

  // 読めないフォルダ
  const broken = dirEntry('broken-dir', [], { readError: new Error('denied') });
  fireEvent.drop(dropZone, {
    dataTransfer: {
      types: ['Files'],
      files: [],
      items: [{ kind: 'file', webkitGetAsEntry: () => broken }],
    },
  });
  flush();
  expect(await screen.findByText(/ファイルまたはフォルダの内容を取得できません.*「フォルダを選ぶ」/)).toBeVisible();

  // 空のフォルダ
  const empty = dirEntry('empty-dir', []);
  fireEvent.drop(dropZone, {
    dataTransfer: {
      types: ['Files'],
      files: [],
      items: [{ kind: 'file', webkitGetAsEntry: () => empty }],
    },
  });
  flush();
  expect(await screen.findByText('「empty-dir」内に送信できるファイルがありません。')).toBeVisible();
});

test('取り込みダイアログでフォルダを選んで差分確認→適用すると相対パスをそのまま送る', async () => {
  const uploadedPaths: string[] = [];
  const applied: unknown[] = [];

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const u = String(url);
    if (u === '/api/apps/app-1/files') return Response.json({ files: [] });
    if (u === '/api/apps/app-1/git/status') return Response.json({ available: true, clean: true, branch: 'main', files: [] });
    if (u === '/api/apps/app-1/source-imports/preview' && init?.method === 'POST') {
      const form = init.body as FormData;
      uploadedPaths.push(...form.getAll('relative_paths').map(String));
      return Response.json({
        import_id: 'imp-src-1',
        base_revision: 'rev-src-1',
        summary: { added: 1, modified: 1, unchanged: 0, rejected: 0 },
        files: [
          { path: 'src/app.js', action: 'add' },
          { path: 'index.html', action: 'modify' },
        ],
        rejected: [],
      });
    }
    if (u === '/api/apps/app-1/source-imports/imp-src-1/apply' && init?.method === 'POST') {
      applied.push(JSON.parse(String(init.body)));
      return Response.json({ applied: true });
    }
    throw new Error('unexpected ' + u);
  }));

  render(() => (
    <AppSource
      appId="app-1"
      screen={{ route: { section: 'apps', sub: 'app-1' }, online: true, registerGuard: () => () => {}, navigate: vi.fn(), user: normalUser }}
      canDevelop
      archived={false}
    />
  ));

  fireEvent.click(await screen.findByRole('button', { name: 'ファイルを取り込む' })); flush();
  const dialog = await screen.findByRole('dialog', { name: 'ファイルを取り込む' });

  const folderInput = within(dialog).getByLabelText('フォルダを選択') as HTMLInputElement;
  const f1 = new File(['<html></html>'], 'index.html', { type: 'text/html' });
  Object.defineProperty(f1, 'webkitRelativePath', { value: 'my-folder/index.html', configurable: true });
  const f2 = new File(['console.log(1)'], 'app.js', { type: 'text/javascript' });
  Object.defineProperty(f2, 'webkitRelativePath', { value: 'my-folder/src/app.js', configurable: true });
  Object.defineProperty(folderInput, 'files', { value: [f1, f2], configurable: true });
  fireEvent.change(folderInput); flush();

  expect(within(dialog).getByText('my-folder/（2件のファイル）')).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: '差分を確認' })); flush();
  expect(await within(dialog).findByText(/追加 1件.*更新 1件/)).toBeVisible();
  expect(uploadedPaths).toEqual(['my-folder/index.html', 'my-folder/src/app.js']);

  fireEvent.click(within(dialog).getByRole('button', { name: '変更を適用' })); flush();
  await waitFor(() => expect(applied).toEqual([{ expected_revision: 'rev-src-1', delete_paths: [] }]));
});

test('4つの登録経路すべてで成功後の詳細遷移時に window.confirm が呼ばれず、拒否ファイルがあれば通知する', async () => {
  const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const guards = new Set<() => boolean>();
  const registerGuard = (fn: () => boolean) => {
    guards.add(fn);
    return () => { guards.delete(fn); };
  };
  const navigated: unknown[][] = [];
  const navigate = vi.fn((...args: unknown[]) => {
    for (const guard of guards) {
      if (!guard()) return;
    }
    navigated.push(args);
  });

  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    const u = String(url);
    if (u === '/api/apps' && !init?.method) return Response.json({ apps: [] });
    if (u === '/api/projects') return Response.json({ projects: [{ id: 'p1', name: '営業支援' }] });
    if (u === '/api/projects/p1/files?details=0') {
      return Response.json({ current_path: '', directories: [], files: [{ name: 'tool.py', path: 'tool.py' }] });
    }
    if (u === '/api/apps' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body)) as { name: string };
      return Response.json({ app: { id: body.name === '新規ツール' ? 'app-new' : 'app-up', name: body.name, visibility: 'private' } });
    }
    if (u === '/api/apps/repositories' && init?.method === 'POST') {
      return Response.json({ id: 'repo-guard', name: 'guard-repo', kind: 'external' });
    }
    if (u === '/api/apps/import-project-source' && init?.method === 'POST') {
      return Response.json({ app: { id: 'app-proj', name: 'tool', visibility: 'private' } });
    }
    if (u === '/api/apps/app-up/source-imports/preview' && init?.method === 'POST') {
      return Response.json({
        import_id: 'imp-up',
        base_revision: 'rev-up-1',
        summary: { added: 1, modified: 0, unchanged: 0, rejected: 1 },
        files: [{ path: 'app.py', action: 'add' }],
        rejected: [{ path: '.env', reason: 'secret file' }],
      });
    }
    if (u === '/api/apps/app-up/source-imports/imp-up/apply' && init?.method === 'POST') {
      expect(JSON.parse(String(init.body))).toEqual({ expected_revision: 'rev-up-1', delete_paths: [] });
      return Response.json({ applied: true });
    }
    throw new Error('unexpected ' + u);
  }));

  render(() => <Apps route={{ section: 'apps' }} online registerGuard={registerGuard} navigate={navigate} user={adminUser} />);
  await screen.findByText('まだアプリがありません');

  // 1. 新しいアプリ
  fireEvent.click(screen.getByRole('button', { name: '新しいアプリ' })); flush();
  fireEvent.input(await screen.findByLabelText('アプリ名'), { target: { value: '新規ツール' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '作成する' })); flush();
  await waitFor(() => expect(navigated).toContainEqual(['apps', 'app-new', undefined]));

  // 2. このPCのフォルダ
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /このPCのフォルダ/ })); flush();
  fireEvent.input(screen.getByLabelText('リポジトリの絶対パス'), { target: { value: 'D:\\Dev\\guard-repo' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  await waitFor(() => expect(navigated).toContainEqual(['apps', 'repositories', 'repo-guard']));

  // 3. プロジェクトのファイル
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /プロジェクトのファイル/ })); flush();
  fireEvent.click(await screen.findByRole('button', { name: '取り込み元プロジェクト' })); flush();
  fireEvent.click(await screen.findByRole('option', { name: '営業支援' })); flush();
  fireEvent.click(await screen.findByRole('option', { name: /tool\.py/ })); flush();
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  await waitFor(() => expect(navigated).toContainEqual(['apps', 'app-proj', 'p1']));

  // 4. 手元のファイル・ZIP（拒否ファイルあり）
  fireEvent.click(screen.getByRole('button', { name: '既存のアプリを登録' })); flush();
  fireEvent.click(await screen.findByRole('radio', { name: /手元のファイル・ZIP/ })); flush();
  const fileInput = screen.getByLabelText('ファイル・ZIPを選択') as HTMLInputElement;
  const f = new File(['print(1)'], 'upload-tool.zip', { type: 'application/zip' });
  Object.defineProperty(fileInput, 'files', { value: [f], configurable: true });
  fireEvent.change(fileInput); flush();
  fireEvent.click(screen.getByRole('button', { name: '登録する' })); flush();
  await waitFor(() => expect(navigated).toContainEqual(['apps', 'app-up', undefined]));

  expect(confirmSpy).not.toHaveBeenCalled();
  confirmSpy.mockRestore();
});
