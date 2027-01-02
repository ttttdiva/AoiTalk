import { mockUploadRequests } from '../../mockUploadRequests';
import { EditorView } from '@codemirror/view';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route, WorkspaceUser } from '../../platform';
import { UploadProvider } from './Uploads';
import { DownloadProvider } from './Downloads';
import Screen from './index';
import { editorWritable, locationFromRoute, scopedPath, type Entry, type Source } from './locations';
import { canEditText, saveText, transfer, uploadFile, type Upload } from './mutations';

const user: WorkspaceUser = { id: 'ann', role: 'user', display_name: '杏', username: 'ann', auth_source: 'local' };
const home = '_users/user_ann';
const ok = (data: unknown, status = 200) => Response.json(data, { status });
const denied = () => ok({ detail: '権限が変更されました。' }, 403);
const folder = (path = home) => ok({
  success: true, current_path: path, parent_path: path === home ? '_users' : home, can_go_up: true,
  directories: path === home ? [{ name: '作品', path: home + '/作品', item_count: 1 }] : [],
  files: [{ name: '作品メモ.txt', path: path + '/作品メモ.txt', size_bytes: 2048, modified_at: '2026-12-13T11:33' }],
});
const photo = (id: string, editable = true) => ({
  id, asset_id: 'shared', node_id: 'album', album_title: '街の記録', filename: id + '.jpg',
  can_edit: editable, tags: ['冬'], favorite: false, mime_type: 'image/jpeg', note: null, place: '大阪',
  captured_at: '2026-12-12T13:00', size_bytes: 200000, width: 900, height: 600, original_url: 'https://bad.invalid',
});
const photos = (...items: ReturnType<typeof photo>[]) => ok({ can_edit: true, items, next_cursor: null, cover_id: null });
const button = (name: string) => screen.getByRole('button', { name });
// FileEditor is a lazy CodeMirror chunk. Allow its first transform on a cold Vitest worker.
const editorField = () => screen.findByRole('textbox',{name:'ファイルの内容'},{timeout:3500});
const open = (name: string) => { fireEvent.click(button(name)); flush(); };
const input = (el: HTMLElement, value: string) => { fireEvent.input(el, { target: { value } }); flush(); };
const fileParams = (init?: RequestInit) => new URLSearchParams(new Headers(init?.headers).get('X-AoiTalk-Files') ?? '');
const setup = (ticket = vi.fn()) => {
  const caller = vi.fn<typeof fetch>();
  mockUploadRequests();
  vi.stubGlobal('fetch', (url: RequestInfo | URL, options?: RequestInit) => {
    if (url !== '/api/explorer/media-ticket') return caller(url, options);
    ticket(JSON.parse(String(options?.body)));
    return Promise.resolve(ok({ ticket: 'opaque' }));
  });
  return caller;
};

function mount(initial: Route = { section: 'files' }, remote = false, profile = 'personal', permission = remote, actor = user, online = true) {
  const guards = new Set<() => boolean>();
  const [route, setRoute] = createSignal(initial);
  const navigate = (section: string, id?: string, sub?: string) => {
    if ([...guards].every(canLeave => canLeave())) setRoute({ section, ...(id && { id }), ...(sub && { sub }) });
  };
  const view=render(() => <UploadProvider><DownloadProvider><Screen route={route()} user={actor} online={online} navigate={navigate}
    capabilities={{profile, features:{remote_server_view:permission}}} remoteEnabled={remote}
    registerGuard={fn => { guards.add(fn); return () => { guards.delete(fn); }; }}/></DownloadProvider></UploadProvider>);
  return { navigate, route, unmount:view.unmount };
}
afterEach(() => {
  vi.unstubAllGlobals(); vi.restoreAllMocks();
  localStorage.removeItem('aoitalk-files-sidebar:ann');
  localStorage.removeItem('aoitalk-files-sidebar:ann:project');
});

test('深いURLの再読込で選択した欄と内容を復元し、幅の変動や再読込でも明示した閉状態を保つ', async () => {
  let width=1200;
  const observers=new Set<()=>void>();
  vi.spyOn(Element.prototype,'clientWidth','get').mockImplementation(()=>width);
  vi.stubGlobal('ResizeObserver',class {
    constructor(readonly callback:(entries:ResizeObserverEntry[])=>void){}
    notify=()=>this.callback([]);
    observe(){observers.add(this.notify);}
    disconnect(){observers.delete(this.notify);}
  });
  const path=home+'/作品';
  const route={section:'files',sub:'user',id:path};
  const calls=setup().mockImplementation(async input=>{
    if(input==='/api/explorer/bookmarks')return ok({bookmarks:[{id:'b',name:'登録先',path}]});
    if(input==='/api/explorer/launchers')return ok({launchers:[{id:'l',name:'起動先',path:path+'/a.txt'}]});
    return folder(path);
  });
  const first=mount(route);
  await screen.findByText('登録先');
  fireEvent.keyDown(window,{altKey:true,key:'e'});
  await screen.findByText('起動先');
  first.unmount();
  width=0;
  const second=mount(route);
  await screen.findByText('2 KB');
  const measure=(value:number)=>{width=value;for(const notify of observers)notify();flush();};
  measure(660);
  await screen.findByText('起動先');
  measure(1200);
  measure(660);
  expect(screen.queryByRole('complementary')).toBeNull();
  measure(1200);
  await screen.findByText('起動先');
  open('サイドバーを閉じる');
  second.unmount();
  mount(route);
  await screen.findByText('2 KB');
  measure(660);
  measure(1200);
  expect(button('ブックマークを開閉')).toHaveAttribute('aria-expanded','false');
  expect(screen.queryByRole('complementary')).toBeNull();
  expect(calls.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
});

test('親階層を直開きするとプロジェクトの権限を再確認し、最新のSpaceからブックマークを読む', async () => {
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1200);
  let space='one';
  const admin={...user,role:'admin'};
  const calls=setup().mockImplementation(async input=>{
    const url=new URL(String(input),location.origin);
    if(url.pathname==='/api/projects/p')return ok({id:'p',name:'案件',space_id:space});
    if(url.pathname.endsWith('/storage-path'))return ok({permissions:{read:true}});
    if(url.pathname.endsWith('/bookmarks'))return ok({bookmarks:[{id:'b',name:url.pathname,path:'_projects/project_p/a'}]});
    if(url.pathname.endsWith('/files'))return ok({directories:[],files:[]});
    return ok({current_path:'_projects',directories:[],files:[]});
  });
  const first=mount({section:'files',sub:'workspace',id:'_projects/project_p/a'},false,'personal',false,admin);
  await screen.findByText('/api/spaces/one/explorer/bookmarks');
  first.unmount();
  space='two';
  mount({section:'files',sub:'root',id:'_projects'},false,'personal',false,admin);
  await screen.findByText('/api/spaces/two/explorer/bookmarks');
  expect(calls.mock.calls.filter(([url])=>String(url).endsWith('/storage-path'))).toHaveLength(2);
});

test('フォルダ画像はサムネイル表示だけで読み込み、画像ファイルは一覧でも表示する', async () => {
  const ticket = vi.fn();
  setup(ticket).mockResolvedValueOnce(ok({
    success: true, current_path: home,
    directories: [{ name: '作品', path: home + '/作品', item_count: 1, preview_path: home + '/作品/cover.jpg' }],
    files: [{ name: 'photo.jpg', path: home + '/photo.jpg' }],
  }));
  mount();
  await screen.findByRole('button', { name: '作品' });
  const checkList = () => {
    expect(button('作品').querySelector('img')).toBeNull();
    expect(button('作品').querySelector('svg')).toBeInTheDocument();
    expect(button('photo.jpg').querySelector('img')).toHaveAttribute('src','/api/explorer/image-thumbnail?ticket=opaque');
  };
  await waitFor(checkList);
  expect(ticket).toHaveBeenCalledWith({endpoint:'/api/explorer/image-thumbnail',params:'path=_users%2Fuser_ann%2Fphoto.jpg&size=320'});
  open('サムネイル');
  await waitFor(() => expect(button('作品').querySelector('img')).toHaveAttribute('src','/api/explorer/image-thumbnail?ticket=opaque'));
  expect(ticket).toHaveBeenCalledWith({endpoint:'/api/explorer/image-thumbnail',params:'path=_users%2Fuser_ann%2F%E4%BD%9C%E5%93%81%2Fcover.jpg&size=320'});
  open('一覧');
  await waitFor(checkList);
});

test('ファイルの閲覧・階層移動・絞り込み・戻る。上位の他ユーザー領域を開かない', async () => {
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(folder(home + '/作品')).mockResolvedValueOnce(folder());
  const { artifact } = await captureArtifact(async () => {
    mount();
    await screen.findByText('2 KB');
    expect(button('上の階層')).toBeDisabled();
    open('検索と絞り込み');
    input(screen.getByRole('searchbox'), 'メモ');
    expect(screen.queryByRole('button', { name: '作品' })).toBeNull();
    open('解除');
    const row = button('作品');
    fireEvent.click(row, { detail: 1 });
    flush();
    expect(row).toHaveAttribute('aria-pressed', 'true');
    expect(caller).toHaveBeenCalledTimes(1);
    fireEvent.dblClick(row);
    await waitFor(() => expect(button('上の階層')).toBeEnabled());
    open('上の階層');
    await waitFor(() => expect(button('上の階層')).toBeDisabled());
  }, { scenario: 'files-browse-and-return' });
  expectNoDiagnostics(artifact);
  expect(caller.mock.calls.map(call => call[0])).toEqual(Array(3).fill('/api/explorer/list'));
  expect(caller.mock.calls.map(call => fileParams(call[1]).toString())).toEqual([
    'path=_users%2Fuser_ann&details=0',
    'path=_users%2Fuser_ann%2F%E4%BD%9C%E5%93%81&details=0',
    'path=_users%2Fuser_ann&details=0',
  ]);
});

test('読み取り専用テキストは一覧内で閲覧し、Escで一覧に戻れる', async () => {
  setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({content:'閲覧用',editable:false}));
  mount();
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const pane = screen.getByRole('region',{name:'作品メモ.txt'});
  expect(await within(pane).findByText('閲覧用')).toBeVisible();
  expect(pane).toHaveFocus();
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.keyDown(pane,{key:'Escape'});
  flush();
  expect(pane.isConnected).toBe(false);
  expect(button('作品メモ.txt')).toBeVisible();
});

test('ワークスペース経由でも自分のUser FilesとプロジェクトのMarkdownを編集して保存できる', async () => {
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1200);
  localStorage.removeItem('aoitalk-files-sidebar:ann:project');
  const admin = { ...user, role: 'admin' };
  const rootFolder = (path: string, name: string) => ok({
    success: true, current_path: path, parent_path: '', can_go_up: true,
    directories: [], files: [{ name, path: path + '/' + name, size_bytes: 10 }],
  });
  const calls = setup().mockImplementation(async (input, init) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname.endsWith('/bookmarks')) return ok({ bookmarks: [] });
    if (url.pathname.endsWith('/launchers')) return ok({ launchers: [] });
    if (url.pathname === '/api/explorer/list') {
      const path = fileParams(init).get('path') ?? '';
      return path.startsWith('_projects') ? rootFolder(path, 'a.md') : rootFolder(path, 'memo.md');
    }
    if (url.pathname === '/api/explorer/content') {
      return ok({ content: '原文', etag: 'a'.repeat(64), editable: true });
    }
    if (init?.method === 'PUT') return ok({ success: true, etag: 'b'.repeat(64) });
    return ok({});
  });
  const first = mount({ section: 'files', sub: 'root', id: home }, false, 'personal', false, admin);
  await screen.findByText('memo.md');
  open('memo.md');
  const own = EditorView.findFromDOM(await editorField());
  expect(own!.contentDOM).toHaveAttribute('contenteditable', 'true');
  own!.dispatch({ changes: { from: 0, to: own!.state.doc.length, insert: '自分のメモ' } });
  flush();
  open('変更を保存');
  await waitFor(() => expect(calls.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true));
  const ownPut = calls.mock.calls.find(([, init]) => init?.method === 'PUT');
  expect(ownPut?.[0]).toBe('/api/explorer/save');
  expect(JSON.parse(String(ownPut?.[1]?.body))).toEqual({
    path: home + '/memo.md', content: '自分のメモ', etag: 'a'.repeat(64),
  });
  first.unmount();

  mount({ section: 'files', sub: 'root', id: '_projects/project_p/notes' }, false, 'personal', false, admin);
  await screen.findByText('a.md');
  open('a.md');
  const project = EditorView.findFromDOM(await editorField());
  expect(project!.contentDOM).toHaveAttribute('contenteditable', 'true');
  project!.dispatch({ changes: { from: 0, to: project!.state.doc.length, insert: '案件メモ' } });
  flush();
  open('変更を保存');
  await waitFor(() => expect(calls.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(2));
  const projectPut = calls.mock.calls.filter(([, init]) => init?.method === 'PUT')[1];
  expect(projectPut?.[0]).toBe('/api/projects/p/files/content');
  expect(JSON.parse(String(projectPut?.[1]?.body))).toEqual({
    path: 'notes/a.md', content: '案件メモ', etag: 'a'.repeat(64),
  });
});

test('オフラインや一覧の処理中でもエディタ自体は編集不能にならない', async () => {
  setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({ content: '原文', etag: 'a'.repeat(64), editable: true }));
  mount({ section: 'files' }, false, 'personal', false, user, false);
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const field = await editorField();
  expect(field).toHaveAttribute('contenteditable', 'true');
  expect(button('変更を保存')).toBeInTheDocument();
  const root: Source = { kind: 'root', id: 'workspace' };
  expect(editorWritable(root, home + '/memo.md', 'ann', false)).toBe(true);
  expect(editorWritable(root, '_users/user_other/memo.md', 'ann', false)).toBe(false);
  expect(editorWritable(root, '_projects/project_p/a.md', 'ann', false)).toBe(true);
  expect(editorWritable(root, '_projects/project_p', 'ann', false)).toBe(false);
  expect(editorWritable(root, '.aoitalk/a.md', 'ann', true)).toBe(false);
  expect(editorWritable({ kind: 'user', id: 'ann' }, 'memo.md', 'ann', false)).toBe(false);
});

test('エディタのEsc2回は間隔が空いても、フォーカスが外れていても閉じる', async () => {
  setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({content:'原文',etag:'a'.repeat(64),editable:true}));
  mount();
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const field = await editorField();
  const pane = screen.getByRole('region',{name:'作品メモ.txt'});
  vi.useFakeTimers();
  try {
    fireEvent.keyDown(field,{key:'Escape'}); flush();
    expect(pane).toBeVisible();
    vi.advanceTimersByTime(5000); flush();
    expect(pane).toBeVisible();
    fireEvent.keyDown(button('ホーム'),{key:'Escape'}); flush();
  } finally { vi.useRealTimers(); }
  expect(pane.isConnected).toBe(false);
  expect(button('作品メモ.txt')).toBeVisible();
});

test('検索パネルを閉じたEscも1回目に数え、次のEscでエディタを閉じる', async () => {
  setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({content:'原文',etag:'a'.repeat(64),editable:true}));
  mount();
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const field = await editorField();
  const pane = screen.getByRole('region',{name:'作品メモ.txt'});
  open('検索・置換');
  const search = await screen.findByRole('textbox',{name:'検索'});
  fireEvent.keyDown(search,{key:'Escape'}); flush();
  expect(screen.queryByRole('textbox',{name:'検索'})).toBeNull();
  expect(pane).toBeVisible();
  fireEvent.keyDown(field,{key:'Escape'}); flush();
  expect(pane.isConnected).toBe(false);
  expect(button('作品メモ.txt')).toBeVisible();
});

test('本文変更は読取時の原本の版を送り、競合時は下書きと離脱警告を残す', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({ content: '原文', etag: 'a'.repeat(64), editable: true }))
    .mockResolvedValueOnce(ok({ detail: '競合' }, 409));
  const app = mount();
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const editor = EditorView.findFromDOM(await editorField());
  expect(editor).toBeTruthy();
  expect(editor!.state.sliceDoc()).toBe('原文');
  expect(screen.getByRole('region',{name:'作品メモ.txt'})).toContainElement(editor!.dom);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(button('自分のファイル')).toBeEnabled();
  expect(screen.queryByRole('list',{name:'ファイル一覧'})).toBeNull();
  editor!.dispatch({changes:{from:0,to:editor!.state.doc.length,insert:'新しい原稿'}});
  flush();
  open('ホーム');
  expect(confirm).toHaveBeenCalledOnce();
  expect(editor!.dom.isConnected).toBe(true);
  confirm.mockClear();
  open('変更を保存');
  await screen.findByText(/別の変更があります/);
  app.navigate('files', undefined, 'photos');
  flush();
  expect(confirm).toHaveBeenCalled();
  expect(editor!.state.sliceDoc()).toBe('新しい原稿');
  expect(editor!.dom.isConnected).toBe(true);
  const puts = caller.mock.calls.filter(([, init]) => init?.method === 'PUT');
  expect(puts).toHaveLength(1);
  expect(puts[0]?.[0]).toBe('/api/explorer/save');
  expect(JSON.parse(String(puts[0]?.[1]?.body))).toEqual({
    path: home + '/作品メモ.txt', content: '新しい原稿', etag: 'a'.repeat(64),
  });
});

test('更新と削除の権限を分け、プロジェクト相対パスと復元トークンを送る', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  const caller = setup().mockImplementation(async (path, init) => {
    if (path === '/api/projects/p') return ok({ id: 'p', name: '部内資料', space_id: 'office' });
    if (path === '/api/projects/p/storage-path') return ok({ permissions: { read: true, write: false, delete: true } });
    if (init?.method === 'DELETE') return ok({ success: true, trash: { token: 'restore-1' } });
    if (init?.method === 'POST') return ok({ success: true });
    return ok({ current_path: '', directories: [], files: [{ name: 'p.txt', path: 'p.txt' }] });
  });
  mount({ section: 'files', sub: 'workspace', id: '_projects/project_p' });
  await screen.findByText('p.txt');
  fireEvent.click(screen.getByRole('checkbox', { name: 'p.txt を選択' }));
  flush();
  expect(screen.queryByRole('button', { name: '削除' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'アップロード' })).toBeNull();
  expect(screen.queryByRole('button', {name:'選択を解除'})).toBeNull();
  fireEvent.contextMenu(button('p.txt'));
  flush();
  fireEvent.keyDown(screen.getByRole('menu'),{key:'d'});
  flush();
  await screen.findByText('元に戻す');
  expect(caller).toHaveBeenCalledWith('/api/projects/p/files', expect.objectContaining({ method: 'DELETE' }));
  expect(button('元に戻す')).toBeDisabled();
});

test('確認後に生じた同名衝突ではブラウザ確認も上書き再送もしない', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({ detail: { code: 'already_exists', message: '重複' } }, 409));
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.change(screen.getByLabelText('ファイルを選択'), { target: { files: [new File(['new'], '追加.txt')] } });
  await screen.findByText(/重複/);
  expect(confirm).not.toHaveBeenCalled();
  expect(caller.mock.calls[2]?.[0]).toBe('/api/explorer/upload');
  expect((caller.mock.calls[2]![1]!.body as FormData).get('file')).toMatchObject({ name: '追加.txt', size: 3 });
  expect(caller).toHaveBeenCalledTimes(3);
});

test('権限失効後は直前の一覧と操作を隠す。旧検索応答を反映しない', async () => {
  const stale = Promise.withResolvers<Response>();
  const caller = setup().mockResolvedValueOnce(folder()).mockReturnValueOnce(stale.promise).mockResolvedValueOnce(denied());
  mount();
  await screen.findByText('作品メモ.txt');
  open('検索と絞り込み');
  fireEvent.click(screen.getByRole('button',{name:'検索範囲'})); flush();
  fireEvent.click(screen.getByRole('option',{name:'配下の本文'})); flush();
  expect(screen.getByLabelText('検索範囲')).toHaveTextContent('配下の本文');
  flush();
  input(screen.getByRole('searchbox'), '原稿');
  open('検索');
  input(screen.getByRole('searchbox'), 'メモ');
  open('検索');
  await screen.findByText(/権限が変更/);
  stale.resolve(ok({ results: [{ path: home + '/秘密', name: '秘密' }] }));
  await Promise.resolve();
  flush();
  expect(caller.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  expect(screen.queryByText('秘密')).toBeNull();
  expect(screen.queryByText('作品メモ.txt')).toBeNull();
  expect(screen.queryByRole('button', { name: 'アップロード' })).toBeNull();
});

test('写真は関連ID別に取得し、連続表示、権限と明示保存に従う', async () => {
  const caller = setup().mockResolvedValueOnce(photos(photo('p1'), photo('p2', false)))
    .mockResolvedValueOnce(ok({ tags: ['夜景'] })).mockResolvedValueOnce(ok({ ...photo('p1'), tags: ['冬','夜景'] }));
  const { artifact } = await captureArtifact(async () => {
    mount({ section: 'files', id: 'album', sub: 'photos' });
    await screen.findByRole('button', { name: 'p1.jpg' });
    open('p1.jpg');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByRole('link')).toHaveAttribute('href', '/api/docs/album-media/p1/file/original');
    open('詳細');
    open('AIでタグを提案');
    await screen.findByText('＋夜景');
    open('＋夜景');
    expect(dialog.getByLabelText('タグ')).toHaveValue('冬, 夜景');
    expect(caller).toHaveBeenCalledTimes(2);
    open('変更を保存');
    await screen.findByText('写真の情報を保存しました。');
    expect(caller.mock.calls[2]?.[1]?.body).toBe(JSON.stringify({ tags: ['冬', '夜景'] }));
    open('次へ');
    expect(dialog.getByRole('link')).toHaveAttribute('href', '/api/docs/album-media/p2/file/original');
    expect(dialog.queryByRole('button', { name: 'お気に入り' })).toBeNull();
    expect(dialog.queryByText('変更を保存')).toBeNull();
  }, { scenario: 'album-association-and-tag-draft' });
  expectNoDiagnostics(artifact);
});

test('大量一覧は画面付近のみ描画し、ページ境界で関連IDを重複させない', async () => {
  const items = Array.from({length: 100}, (_, i) => photo('p' + i));
  const caller = setup().mockResolvedValueOnce(ok({ items, next_cursor: 'abc+/=' }))
    .mockResolvedValueOnce(photos(photo('p99'), photo('p100')));
  mount({ section: 'files', sub: 'photos' });
  const first = await screen.findByRole('button', { name: 'p0.jpg' });
  expect(screen.getAllByRole('listitem').length).toBeLessThan(60);
  expect(caller).toHaveBeenCalledTimes(1);
  fireEvent.keyDown(first, { key: 'End' });
  await screen.findByRole('button', { name: 'p100.jpg' });
  expect(screen.getAllByRole('button', { name: 'p99.jpg' })).toHaveLength(1);
  expect(caller.mock.calls[1]?.[0]).toContain('cursor=abc%2B%2F%3D');
});

test('対象外のパス・管理者操作や別の保存先への書き換えを拒否する', () => {
  for (const id of ['_users/user_other/foo', '../name', 'folder/../file', 'D:/data', 'remote://a/b']) {
    expect(() => locationFromRoute({ section: 'files', sub: 'user', id }, user)).toThrow();
  }
  expect(() => locationFromRoute({ section: 'files', sub: 'host', id: '__drives__' }, user)).toThrow();
  expect(() => scopedPath({ kind: 'workspace', id: 'abc' }, '_projects/project_def/x')).toThrow();
});

test('プロジェクト本文も版と共に一度で保存する。旧サーバーの無条件上書きには戻さない', async () => {
  const source: Source = { kind: 'workspace', id: 'p' };
  const base = { content: '元の文', encoding: 'cp932', etag: 'f'.repeat(64), editable: true };
  expect(canEditText(source, base)).toBe(true);
  expect(canEditText(source, { ...base, editable: false })).toBe(false);
  expect(canEditText(source, { content: '旧形式' })).toBe(false);
  const caller = setup().mockResolvedValueOnce(ok({ success: true }));
  const entry: Entry = { name: 'a.md', path: 'folder/a.md', directory: false, shortcut: false };
  const signal = new AbortController().signal;
  await saveText(source, entry, base, '次の文', signal);
  expect(caller).toHaveBeenCalledTimes(1);
  expect(caller.mock.calls[0]?.[0]).toBe('/api/projects/p/files/content');
  expect(JSON.parse(String(caller.mock.calls[0]?.[1]?.body))).toEqual({
    path: entry.path, content: '次の文', etag: base.etag,
  });
  await expect(saveText(source, entry, { content: '旧形式' }, '次の文', signal)).rejects.toMatchObject({ status: 403 });
  expect(caller).toHaveBeenCalledTimes(1);
});

test('保存先のチャンク受信位置に従って再開し、起点のETagで保存', async () => {
  const source: Source = { kind: 'storage', id: 'usb' };
  const chunk = 32 * 1024 ** 2;
  const upload: Upload = { file: new File([new Uint8Array(chunk + 6)], 'x.txt') };
  const caller = setup().mockResolvedValueOnce(ok({ received: chunk + 4 }, 409))
    .mockResolvedValueOnce(ok({ received: chunk + 6 })).mockResolvedValueOnce(ok({})).mockResolvedValueOnce(ok({}));
  const signal = new AbortController().signal;
  await uploadFile({ source, path: 'folder' }, upload, signal, false);
  const id = (caller.mock.calls[2]![1]!.body as FormData).get('upload_id');
  expect(caller.mock.calls[1]?.[0]).toBe(`/api/uploads/${id}?root_id=usb&offset=${chunk+4}&total=${chunk+6}`);
  expect(caller.mock.calls[1]?.[1]?.body).toHaveProperty('size', 2);
  expect(caller.mock.calls[2]?.[0]).toBe('/api/storage/roots/usb/upload');
  expect(fileParams(caller.mock.calls[2]?.[1]).get('path')).toBe('folder');
  const item: Entry = { path: 'folder/x.txt', name: 'x.txt', directory: false, shortcut: false };
  await saveText(source, item, { etag: 'v1', content: 'old' }, 'new', signal);
  expect(caller.mock.calls[3]?.[1]?.body).toBe(JSON.stringify({ path: item.path, content: 'new', etag: 'v1' }));
});

test('移動と取り消しは同じプロジェクト内で行い、上書き後は取り消しを提供しない', async () => {
  const source: Source = { kind: 'workspace', id: 'proj' };
  const file: Entry = { name: 'a', directory: false, shortcut: false, path: 'before/a' };
  const caller = setup().mockResolvedValueOnce(ok({ new_path: 'after/a', undoable: true }))
    .mockResolvedValueOnce(ok({ new_path: 'before/a' }))
    .mockResolvedValueOnce(ok({ new_path: 'after/a', overwrote_existing: true }));
  const signal = new AbortController().signal;
  const undo = await transfer(source, file, 'after', false, false, signal);
  await undo?.apply(signal);
  expect(caller.mock.calls[0]?.[0]).toBe('/api/projects/proj/files/move');
  expect(caller.mock.calls[1]?.[1]?.body).toBe(JSON.stringify({ src: 'after/a', dest: 'before' }));
  expect(await transfer(source, file, 'after', false, true, signal)).toBeUndefined();
});

test('保存先切替後は保留中の一覧・選択・メニューを引き継がない', async () => {
  const slow = Promise.withResolvers<Response>();
  const ticket = vi.fn();
  const caller = setup(ticket).mockReturnValueOnce(slow.promise).mockResolvedValueOnce(ok({
    data: { current_path: '', directories: [], files: [{ path: 'remote.txt', name: 'remote.txt' }] },
  })).mockResolvedValueOnce(new Response('remote', {
    headers: { 'Content-Type': 'text/plain', 'Content-Length': '6' },
  }));
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:file';
    static override revokeObjectURL = () => {};
  });
  const { artifact } = await captureArtifact(async () => {
    const app = mount({section:'files'},true);
    await waitFor(() => expect(caller).toHaveBeenCalledTimes(1));
    app.navigate('files', 'remote://office/remote1', 'remote');
    flush();
    await screen.findByText('remote.txt');
    expect(caller.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
    expect(caller.mock.calls[1]?.[0]).toBe('/api/remote-servers/office/workspace/files');
    expect(fileParams(caller.mock.calls[1]?.[1]).toString()).toBe('project_id=remote1&path=');
    slow.resolve(folder());
    await Promise.resolve();
    flush();
    expect(screen.queryByText('作品メモ.txt')).toBeNull();
    fireEvent.click(screen.getByLabelText('remote.txt を選択'));
    flush();
    const click = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {});
    fireEvent.contextMenu(button('remote.txt'));
    flush();
    expect(screen.queryByRole('menuitem', {name:/削除/})).toBeNull();
    fireEvent.keyDown(screen.getByRole('menu'),{key:'l'});
    flush();
    await waitFor(() => expect(click.mock.contexts[0]).toHaveAttribute('download', 'remote.txt'));
    expect(click.mock.contexts[0]).toHaveAttribute('href', 'blob:file');
    expect(caller.mock.calls.at(-1)?.[0]).toBe('/api/remote-servers/office/workspace/download?ticket=opaque&prepare_only=true');
    expect(ticket).toHaveBeenCalledWith({endpoint:'/api/remote-servers/office/workspace/download',params:'project_id=remote1&path=remote.txt'});
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
    expect(screen.queryByRole('button', { name: '削除' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'フォルダ' })).toBeNull();
  }, { scenario: 'files-change-remote' });
  expectNoDiagnostics(artifact);
});

test('ごみ箱の復元はトークンで1回だけ。削除に失敗した項目は復元しない', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  const caller = setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({ success: true, trash: { token: 'trash-x' } }))
    .mockResolvedValueOnce(ok({ success: true }))
    .mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.click(screen.getByLabelText('作品メモ.txt を選択'));
  flush();
  expect(screen.queryByRole('button', {name:'選択を解除'})).toBeNull();
  fireEvent.contextMenu(button('作品メモ.txt'));
  flush();
  fireEvent.keyDown(screen.getByRole('menu'),{key:'d'});
  flush();
  await waitFor(() => expect(button('元に戻す')).toBeEnabled());
  open('元に戻す');
  await screen.findByText('作品メモ.txt');
  expect(caller.mock.calls[2]?.[0]).toBe('/api/explorer/restore');
  expect(caller.mock.calls[2]?.[1]?.body).toBe(JSON.stringify({ token: 'trash-x' }));
  expect(screen.queryByRole('button', { name: '元に戻す' })).toBeNull();
});

test('写真の追加に失敗しても完了分を再送せず、重複は独立表示する', async () => {
  const caller = setup().mockResolvedValueOnce(photos())
    .mockResolvedValueOnce(ok({ duplicate: false }))
    .mockResolvedValueOnce(ok({ detail: '一時障害' }, 503))
    .mockResolvedValueOnce(ok({ duplicate: true }))
    .mockResolvedValueOnce(photos(photo('taken')));
  const { artifact } = await captureArtifact(async () => {
    mount({ section: 'files', id: 'album', sub: 'photos' });
    await screen.findByText('アップロード');
    const list = ['first.jpg', 'second.jpg'].map(name => new File(['image'], name, { type: 'image/jpeg' }));
    fireEvent.change(screen.getByLabelText('ファイルを選択'), { target: { files: list } });
    await screen.findByText('一時障害');
    open('未完了を再試行');
    await screen.findByRole('button', { name: 'taken.jpg' });
  }, { scenario: 'files-photo-retry' });
  expectNoDiagnostics(artifact);
  expect(caller.mock.calls.filter(([, init]) => init?.method === 'POST').map(([, init]) => {
    const body = init?.body as FormData;
    return (body.get('file') as File).name;
  })).toEqual(['first.jpg', 'second.jpg', 'second.jpg']);
});

test('右クリックの切り取りと貼り付けで移動し、同名衝突時は明示確認する', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const caller = setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({ detail: { code: 'already_exists' } }, 409))
    .mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.contextMenu(button('作品メモ.txt'));
  flush();
  const menu = screen.getByRole('menu');
  expect(menu).not.toHaveTextContent(/移動先を指定|コピー先を指定/);
  expect(within(menu).getByRole('menuitem', {name: /^コピー/})).toBeEnabled();
  fireEvent.keyDown(menu,{key:'k'});
  flush();
  fireEvent.contextMenu(button('作品'));
  flush();
  fireEvent.click(screen.getByRole('menuitem',{name:/貼り付け/}));
  await screen.findByText(/上書きせず/);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(caller.mock.calls[1]?.[1]?.body).toBe(JSON.stringify({ src: home + '/作品メモ.txt', dest: home + '/作品' }));
  expect(caller.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});

test('0 Bの選択チェックからDeleteで確認なしにごみ箱へ移し、入力中や連打では削除しない', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const caller = setup().mockResolvedValueOnce(ok({
    directories: [], files: [{name: '空', path: home + '/空', size_bytes: 0}, {name: '次', path: home + '/次'}],
  })).mockResolvedValueOnce(ok({success:true, trash:{token:'trash-0'}})).mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('0 B');
  const check = screen.getByLabelText('空 を選択');
  fireEvent.click(check);
  flush();
  check.focus();
  for (const extra of [{repeat:true}, {ctrlKey:true}, {shiftKey:true}, {isComposing:true}, {keyCode:229}]) {
    fireEvent.keyDown(check, {key:'Delete', ...extra});
  }
  open('検索と絞り込み');
  fireEvent.keyDown(screen.getByRole('searchbox'), {key:'Delete'});
  fireEvent.keyDown(button('検索範囲'), {key:'Delete'});
  expect(caller).toHaveBeenCalledTimes(1);
  const all = screen.getByLabelText('すべて選択');
  fireEvent.click(all);
  flush();
  fireEvent.click(screen.getByLabelText('次 を選択'));
  flush();
  fireEvent.keyDown(check, {key:'Delete'});
  await screen.findByText('元に戻す');
  expect(confirm).not.toHaveBeenCalled();
  expect(await screen.findByText('「空」をごみ箱へ移しました')).toBeTruthy();
  expect(caller.mock.calls[1]?.[1]?.method).toBe('DELETE');
  expect(fileParams(caller.mock.calls[1]?.[1]).get('path')).toBe(home + '/空');
});

test('選択していなくてもフォーカス行でDeleteすると確認なしで削除し、通知は一覧の外に出す', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const caller = setup().mockResolvedValueOnce(ok({
    directories: [], files: [{name: '空', path: home + '/空'}, {name: '次', path: home + '/次'}],
  })).mockResolvedValueOnce(ok({success:true, trash:{token:'trash-1'}})).mockResolvedValueOnce(folder());
  mount();
  const row = await screen.findByRole('button', {name:'次'});
  row.focus();
  flush();
  expect(screen.getByLabelText('次 を選択')).not.toBeChecked();
  fireEvent.keyDown(row, {key:'Delete'});
  const notice = await screen.findByText('「次」をごみ箱へ移しました');
  expect(confirm).not.toHaveBeenCalled();
  expect(caller.mock.calls[1]?.[1]?.method).toBe('DELETE');
  expect(fileParams(caller.mock.calls[1]?.[1]).get('path')).toBe(home + '/次');
  // The notice is a toast outside the pane, so the column labels never move.
  expect(notice.closest('[class*=_pane_]')).toBeNull();
  expect(document.querySelector('[class*=_headings_]')?.previousElementSibling?.getAttribute('role')).not.toBe('status');
});

test('子フォルダに貼り付けた直後のEnterでそのフォルダを開く', async () => {
  const target = home + '/B';
  const directories = ['A','B'].map(name => ({name, path:home+'/'+name, item_count:0}));
  setup().mockResolvedValueOnce(ok({directories, files:[{name:'memo.md', path:home+'/memo.md'}]}))
    .mockResolvedValueOnce(ok({success:true}))
    .mockResolvedValueOnce(ok({directories, files:[]}))
    .mockResolvedValueOnce(folder(target));
  const app = mount();
  fireEvent.keyDown(await screen.findByRole('button',{name:'memo.md'}),{key:'x',ctrlKey:true});
  flush();
  fireEvent.contextMenu(button('B'));
  flush();
  fireEvent.click(screen.getByRole('menuitem',{name:/貼り付け/}));
  await waitFor(() => expect(screen.queryByText('memo.md')).toBeNull());
  await waitFor(() => expect(button('B')).toHaveFocus());
  fireEvent.keyDown(document.activeElement!,{key:'Enter'});
  await waitFor(() => expect(app.route().id).toBe(target));
});

test('複数行の切り取り表示をEscとコピーで解除する', async () => {
  setup().mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('2 KB');
  const check = screen.getByLabelText('作品メモ.txt を選択');
  const press = (key:string) => {
    fireEvent.keyDown(check,{key, ctrlKey:key !== 'Escape'});
    flush();
  };
  fireEvent.click(check);
  fireEvent.click(screen.getByLabelText('作品 を選択'));
  flush();
  press('x');
  expect(document.querySelectorAll('[data-cut]')).toHaveLength(2);
  press('c');
  expect(document.querySelectorAll('[data-cut]')).toHaveLength(0);
  press('x');
  expect(document.querySelectorAll('[data-cut]')).toHaveLength(2);
  press('Escape');
  expect(document.querySelectorAll('[data-cut]')).toHaveLength(0);
  expect(screen.queryByRole('button',{name:/件を移動/})).toBeNull();
});

test.each(['x', 'c'])('Ctrl+%s の貼り付け後、移動先と戻った元の一覧が更新される', async key => {
  const target = home + '/作品';
  let pasted = false;
  setup().mockImplementation(async (url, init) => {
    if (init?.method === 'POST') {
      pasted = true;
      return ok({success:true});
    }
    const path = fileParams(init).get('path') || home;
    const visible = path === target ? pasted : !pasted || key === 'c';
    return ok({
      current_path: path,
      directories: path === home ? [{name:'作品', path:target, item_count:0}] : [],
      files: visible ? [{name:'memo.md', path:path + '/memo.md'}] : [],
    });
  });
  const app = mount();
  const row = await screen.findByRole('button',{name:'memo.md'});
  fireEvent.keyDown(row,{key, ctrlKey:true});
  flush();
  expect(row.parentElement?.hasAttribute('data-cut')).toBe(key === 'x');
  fireEvent.dblClick(button('作品'));
  await waitFor(() => expect(app.route().id).toBe(target));
  expect(screen.queryByText('memo.md')).toBeNull();
  fireEvent.keyDown(window,{key:'v', ctrlKey:true});
  expect((await screen.findByRole('button',{name:'memo.md'})).parentElement).not.toHaveAttribute('data-cut');
  open('戻る');
  await waitFor(() => expect(app.route().id).toBe(home));
  expect(!!screen.queryByText('memo.md')).toBe(key === 'c');
});

test('フォーカス行とチェック欄からCtrl+C・Ctrl+Vで複製できる', async () => {
  const caller = setup().mockImplementation(async (path, options) =>
    options?.method === 'POST' ? ok({success:true, name:'空_copy1'}) : ok({
      directories: [{name: '作品', path: home + '/作品'}], files: [{name: '空', path: home + '/空'}],
    }));
  mount();
  for (const name of ['空', '作品']) {
    const row = await screen.findByRole('button', {name});
    row.focus();
    flush();
    fireEvent.keyDown(row, {key:'c', ctrlKey:true});
    flush();
    const paste = await screen.findByRole('button', {name:/1件をコピー/});
    fireEvent.keyDown(row, {key:'v', ctrlKey:true});
    await waitFor(() => expect(caller.mock.calls.filter(([, o]) => o?.method === 'POST')).toHaveLength(name === '空' ? 1 : 2));
    expect(paste).toBeTruthy();
    await waitFor(() => {expect(screen.getByRole('button',{name:'ホーム'})).toBeEnabled();expect(screen.queryByText('読み込み中…')).toBeNull();});
    const body = caller.mock.calls.filter(([, o]) => o?.method === 'POST').at(-1)?.[1]?.body;
    expect(String(body)).toContain(home + '/' + name);
  }
  const check = screen.getByLabelText('空 を選択');
  fireEvent.click(check);
  flush();
  check.focus();
  fireEvent.keyDown(check, {key:'c', ctrlKey:true});
  flush();
  fireEvent.keyDown(check, {key:'v', ctrlKey:true});
  await waitFor(() => expect(caller.mock.calls.filter(([, o]) => o?.method === 'POST')).toHaveLength(3));
});

test.each([
  {profile:'personal', preference:false, permission:true},
  {profile:'personal', preference:true, permission:false},
  {profile:'enterprise', preference:true, permission:true},
])('外部接続が無効な場合は直リンクでも外向きの通信を発生させない $profile $preference $permission',
  async ({profile,preference,permission}) => {
    const caller = setup();
    mount({section:'files', id:'remote://office/project', sub:'remote'},preference,profile,permission);
    expect(await screen.findByRole('alert')).toHaveTextContent('外部サーバーへの接続が許可されていません');
    expect(caller).not.toHaveBeenCalled();
  });

test('Alt＋左右はブックマーク欄と一覧で履歴端も消費し、戻った後の別移動で進む先を破棄する', async () => {
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1220);
  const caller = setup().mockImplementation(async (url,init) => {
    if (String(url).endsWith('/bookmarks')) return ok({bookmarks:[{id:'b',name:'資料',path:home+'/資料',sort_order:1}]});
    const path = fileParams(init).get('path') || home;
    return path === home ? ok({success:true,current_path:home,files:[],
      directories:['作品','写真'].map(name => ({name,path:home+'/'+name}))}) : folder(path);
  });
  const app = mount();
  const bookmark = await screen.findByRole('button',{name:'資料'});
  const alt = (target:HTMLElement,key:string) => fireEvent.keyDown(target,{key,altKey:true});
  bookmark.focus();
  expect(alt(bookmark,'ArrowLeft')).toBe(false);
  fireEvent.dblClick(button('作品'));
  await waitFor(() => expect(app.route().id).toBe(home+'/作品'));
  bookmark.focus();
  expect(alt(bookmark,'ArrowLeft')).toBe(false);
  await waitFor(() => expect(app.route().id).toBe(home));
  expect(alt(button('作品'),'ArrowRight')).toBe(false);
  await waitFor(() => expect(app.route().id).toBe(home+'/作品'));
  expect(alt(document.body,'ArrowLeft')).toBe(false);
  fireEvent.dblClick(await screen.findByRole('button',{name:'写真'}));
  await waitFor(() => expect(app.route().id).toBe(home+'/写真'));
  expect(button('進む')).toBeDisabled();
  const count = caller.mock.calls.length;
  expect(alt(document.body,'ArrowRight')).toBe(false);
  expect(caller).toHaveBeenCalledTimes(count);
  open('検索と絞り込み');
  expect(alt(screen.getByRole('searchbox'),'ArrowLeft')).toBe(true);
  expect(fireEvent.keyDown(window,{key:'ArrowLeft',altKey:true,isComposing:true})).toBe(true);
  expect(caller).toHaveBeenCalledTimes(count);
  caller.mockResolvedValueOnce(photos());
  app.navigate('files',undefined,'photos');
  flush();
  expect(alt(document.body,'ArrowLeft')).toBe(true);
});

test('Alt＋上・左右で戻るとフォルダごとにフォーカスしていた行へ戻る', async () => {
  setup().mockImplementation(async (url, init) => {
    if (String(url).endsWith('/bookmarks')) return ok({bookmarks:[]});
    if (String(url).endsWith('/launchers')) return ok({launchers:[]});
    const path = fileParams(init).get('path') || home;
    return path === home ? ok({success:true,current_path:home,can_go_up:true,parent_path:'_users',files:[],
      directories:['a-folder','b-folder','c-folder'].map(name => ({name,path:home+'/'+name,item_count:2}))})
      : ok({success:true,current_path:path,can_go_up:true,parent_path:home,directories:[],
        files:['one.txt','two.txt'].map(name => ({name,path:path+'/'+name,size_bytes:1}))});
  });
  const app = mount();
  // Focus the third folder, enter it, and focus the second file inside.
  const third = await screen.findByRole('button',{name:'c-folder'});
  third.focus();
  flush();
  fireEvent.keyDown(third,{key:'Enter'});
  await waitFor(() => expect(app.route().id).toBe(home+'/c-folder'));
  const inside = await screen.findByRole('button',{name:'two.txt'});
  inside.focus();
  flush();
  // Alt+Up returns focus to the folder that was entered, without checking it.
  fireEvent.keyDown(window,{key:'ArrowUp',altKey:true});
  await waitFor(() => expect(app.route().id).toBe(home));
  await waitFor(() => expect(document.activeElement).toBe(button('c-folder')));
  expect(screen.getByLabelText('c-folder を選択')).not.toBeChecked();
  // Alt+Left goes back inside and restores that folder's own focused row.
  fireEvent.keyDown(window,{key:'ArrowLeft',altKey:true});
  await waitFor(() => expect(app.route().id).toBe(home+'/c-folder'));
  await waitFor(() => expect(document.activeElement).toBe(button('two.txt')));
  // Alt+Right returns to the parent row again.
  fireEvent.keyDown(window,{key:'ArrowRight',altKey:true});
  await waitFor(() => expect(app.route().id).toBe(home));
  await waitFor(() => expect(document.activeElement).toBe(button('c-folder')));
});

test('フォルダ履歴は選択だけで増やさず、入力中とIMEを避けて戻る・進む・親へ移動する', async () => {
  const caller = setup().mockImplementation(async (_,init) =>
    folder(fileParams(init).get('path') || home));
  const app = mount();
  const row = await screen.findByRole('button', { name:'作品' });
  fireEvent.click(row, {detail:1});
  flush();
  expect(button('戻る')).toBeDisabled();
  fireEvent.dblClick(row);
  await waitFor(() => expect(button('戻る')).toBeEnabled());
  expect(app.route().id).toBe(home + '/作品');
  open('検索と絞り込み');
  fireEvent.keyDown(screen.getByRole('searchbox'), {key:'Backspace'});
  fireEvent.keyDown(window, {key:'Backspace', isComposing:true});
  expect(caller).toHaveBeenCalledTimes(2);
  fireEvent.keyDown(window, {key:'Backspace'});
  await waitFor(() => expect(button('進む')).toBeEnabled());
  expect(app.route().id).toBe(home);
  fireEvent.keyDown(window, {key:'ArrowRight',altKey:true});
  await waitFor(() => expect(button('進む')).toBeDisabled());
  expect(app.route().id).toBe(home + '/作品');
  fireEvent.keyDown(window, {key:'ArrowUp',altKey:true});
  await waitFor(() => expect(button('上の階層')).toBeDisabled());
  expect(app.route().id).toBe(home);
  expect(caller).toHaveBeenCalledTimes(5);
});

test('管理者が読み取り専用プロジェクトから上がると一般項目を作成でき、管理ルートは変更できない', async () => {
  const created: unknown[] = [];
  setup().mockImplementation(async (url, init) => {
    if (url === '/api/projects/p') return ok({id:'p',name:'部内資料'});
    if (url === '/api/projects/p/storage-path') return ok({permissions:{read:true,write:false,delete:false}});
    if (url === '/api/explorer/mkdir') {
      created.push(JSON.parse(String(init?.body)));
      return ok({name:'共有'});
    }
    if (String(url).startsWith('/api/projects/p/files'))
      return ok({directories:[],files:[],can_go_up:true,parent_path:'_projects'});
    const path = fileParams(init).get('path');
    const project = path === '_projects';
    return ok({current_path:path,can_go_up:project,parent_path:project ? '' : null,files:[],
      directories:[project ? {name:'project_p',path:'_projects/project_p'} : {name:'_projects',path:'_projects'}]});
  });
  const app = mount({section:'files',sub:'workspace',id:'_projects/project_p'},false,'personal',false,{...user,role:'admin'});
  await screen.findByText('読み取り専用');
  for (const path of ['_projects','']) {
    open('上の階層');
    await waitFor(() => expect(app.route().id ?? '').toBe(path));
    const entry = await screen.findByTitle(path ? '_projects/project_p' : '_projects');
    fireEvent.contextMenu(entry);
    flush();
    const menu = screen.getByRole('menu');
    expect(within(menu).queryByRole('menuitem',{name:/リネーム|削除/})).toBeNull();
    fireEvent.keyDown(menu,{key:'Escape'});
    flush();
    open('フォルダ');
    input(screen.getByLabelText('名前'),'共有');
    open('作成');
    await screen.findByRole('button',{name:'共有'});
    expect(created.at(-1)).toEqual({path,name:'共有'});
  }
});

test('管理者だけがサーバーの親指定に従いユーザー領域からコンテナと空文字ルートへ移動できる', async () => {
  expect(() => locationFromRoute({section:'files',sub:'root',id:'_users'},user)).toThrow();
  setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({
    current_path:'_users',parent_path:'',can_go_up:true,directories:[],files:[],
  })).mockResolvedValueOnce(ok({
    current_path:'',parent_path:'D:/safe',can_go_up:false,directories:[],files:[],
  }));
  const app = mount({section:'files'}, false, 'personal', false, {...user,role:'admin'});
  await waitFor(() => expect(button('上の階層')).toBeEnabled());
  open('上の階層');
  await waitFor(() => expect(button('上の階層')).toBeEnabled());
  expect(app.route()).toEqual({section:'files',sub:'root',id:'_users'});
  open('上の階層');
  await waitFor(() => expect(button('上の階層')).toBeDisabled());
  expect(app.route()).toEqual({section:'files',sub:'root'});
  expect(button('ホーム')).toHaveAttribute('aria-keyshortcuts','Control+Alt+h');
  expect(fireEvent.keyDown(window,{key:'Home',altKey:true})).toBe(true);
  expect(app.route()).toEqual({section:'files',sub:'root'});
  expect(fireEvent.keyDown(window,{key:'h',ctrlKey:true,altKey:true})).toBe(false);
  flush();
  expect(app.route()).toEqual({section:'files'});
});

test('ブックマークフォルダの右クリック→Dは確認1枚で止まり、内容変更時は削除しない', async () => {
  const parent = {id:'a',kind:'folder',name:'資料集',path:'aoitalk-bookmark-folder:a'};
  const child = {id:'b',parent_id:'a',name:'作業',path:home + '/作品'};
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({bookmarks:[parent,child]}))
    .mockResolvedValueOnce(ok({bookmarks:[parent]}));
  mount();
  await screen.findByText('2 KB');
  open('ブックマークを開閉');
  const row = await screen.findByRole('button',{name:'資料集'});
  function ask() {
    fireEvent.contextMenu(row);
    flush();
    fireEvent.keyDown(button('削除 (D)'),{key:'d'});
    flush();
    fireEvent.keyDown(button('キャンセル'),{key:'d'});
    flush();
    expect(screen.getAllByRole('dialog',{name:'ブックマークフォルダの削除'})).toHaveLength(1);
  }
  ask();
  expect(screen.getByText(/資料集.*1 件/)).toBeVisible();
  open('キャンセル');
  expect(row).toHaveFocus();
  ask();
  open('削除');
  await screen.findByText(/確認中に登録内容が変わりました/);
  expect(caller.mock.calls.some(([,options]) => options?.method === 'DELETE')).toBe(false);
});

test('作成、絞り込み、検索、表示切替は修飾キーを区別し入力とIMEを保護する', async () => {
  setup().mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('2 KB');
  const press = (key: string, options: KeyboardEventInit = {}) => {
    fireEvent.keyDown(window, {key,...options});
    flush();
  };
  press(':');
  expect(button('サムネイル').getAttribute('aria-pressed')).toBe('true');
  press(';');
  expect(button('一覧')).toHaveAttribute('aria-pressed','true');
  press('F3');
  expect(screen.getByLabelText('検索範囲')).toHaveTextContent('配下の名前');
  press('s',{ctrlKey:true});
  expect(screen.getByLabelText('検索範囲')).toHaveTextContent('このフォルダ');
  const field = screen.getByRole('searchbox');
  expect(field).toHaveFocus();
  fireEvent.keyDown(field,{key:'n',ctrlKey:true});
  press('F7',{isComposing:true});
  expect(screen.queryByRole('dialog')).toBeNull();
  press('n',{ctrlKey:true,shiftKey:true});
  expect(screen.getByRole('form',{name:'新しいテキスト'})).toBeVisible();
  open('キャンセル');
  press('F7');
  expect(screen.getByRole('form',{name:'新しいフォルダ'})).toBeVisible();
});

test('F2で元の名前を確定すると通信せず編集だけを終了する', async () => {
  const caller = setup().mockImplementation(async () => folder());
  mount();
  await screen.findByText('2 KB');
  fireEvent.click(button('作品メモ.txt'),{detail:1});
  flush();
  for (const edit of [false,true]) {
    fireEvent.keyDown(window,{key:'F2'});
    flush();
    const field = screen.getByLabelText<HTMLInputElement>('名前');
    expect(field.value.slice(field.selectionStart!, field.selectionEnd!)).toBe('作品メモ');
    if (edit) {
      input(field,'別名.txt');
      input(field,'作品メモ.txt');
    }
    const before = caller.mock.calls.length;
    fireEvent.submit(screen.getByRole('form',{name:'名前の変更'}));
    flush();
    expect(screen.queryByLabelText('名前')).toBeNull();
    expect(caller.mock.calls).toHaveLength(before);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByRole('button',{name:'元に戻す'})).toBeNull();
  }
});

test('名前変更を取り消してやり直すと、同じ保存先で逆操作を再び提供する', async () => {
  const caller = setup().mockImplementation(async path => String(path).includes('/rename') ? ok({success:true}) : folder());
  mount();
  await screen.findByText('2 KB');
  fireEvent.click(button('作品メモ.txt'),{detail:1});
  flush();
  fireEvent.keyDown(window,{key:'F2'});
  flush();
  input(screen.getByLabelText('名前'),'改訂.txt');
  open('変更');
  await waitFor(() => expect(button('元に戻す')).toBeEnabled());
  fireEvent.keyDown(window,{key:'z',ctrlKey:true});
  await waitFor(() => expect(button('やり直す')).toBeEnabled());
  fireEvent.keyDown(window,{key:'z',ctrlKey:true,shiftKey:true});
  await waitFor(() => expect(button('元に戻す')).toBeEnabled());
  const names = caller.mock.calls.filter(([path]) => String(path).endsWith('/rename'))
    .map(([,options]) => JSON.parse(String(options?.body)).new_name);
  expect(names).toEqual(['改訂.txt','作品メモ.txt','改訂.txt']);
});

test('Filesのツールバーと右クリックは旧お気に入りを表示せず、選択項目をブックマークに登録できる', async () => {
  const caller = setup().mockImplementation(async path =>
    String(path).includes('/list') ? folder() : ok({bookmarks:[],success:true}));
  mount();
  await screen.findByText('2 KB');
  expect(screen.queryByRole('button',{name:/お気に入り/})).toBeNull();
  fireEvent.contextMenu(screen.getByRole('list',{name:'ファイル一覧'}));
  flush();
  const menu = screen.getByRole('menu');
  expect(menu).not.toHaveTextContent('お気に入り');
  fireEvent.keyDown(menu,{key:'Escape'});
  fireEvent.click(button('作品メモ.txt'),{detail:1});
  flush();
  expect(screen.queryByRole('button',{name:/お気に入り/})).toBeNull();
  fireEvent.contextMenu(button('作品メモ.txt'));
  flush();
  expect(screen.getByRole('menu')).not.toHaveTextContent('お気に入り');
  fireEvent.click(screen.getByRole('menuitem',{name:/ブックマークに登録/}));
  await screen.findByText('ブックマークに登録しました。');
  expect(caller.mock.calls.filter(([,options]) => options?.method === 'POST')
    .map(([path,options]) => [path, JSON.parse(String(options?.body)).path]))
    .toEqual([['/api/explorer/bookmarks',home+'/作品メモ.txt']]);
});

test('Ctrl+Dは現在のフォルダ、Ctrl+Shift+Dは選択中のファイルを一度だけ登録する', async () => {
  const caller = setup().mockImplementation(async path =>
    String(path).includes('/list') ? folder() : ok({bookmarks:[],launchers:[],success:true}));
  mount();
  await screen.findByText('2 KB');
  open('検索と絞り込み');
  fireEvent.keyDown(screen.getByRole('searchbox'),{key:'d',ctrlKey:true});
  await screen.findByText('ブックマークに登録しました。');
  fireEvent.click(button('作品メモ.txt'), {detail:1});
  flush();
  fireEvent.keyDown(window,{key:'d',ctrlKey:true,shiftKey:true});
  fireEvent.keyDown(window,{key:'d',ctrlKey:true,shiftKey:true,repeat:true});
  await screen.findByText('ランチャーに登録しました。');
  expect(caller.mock.calls.filter(([,options]) => options?.method === 'POST')
    .map(([path,options]) => [path, JSON.parse(String(options?.body)).path]))
    .toEqual([['/api/explorer/bookmarks',home],['/api/explorer/launchers',home+'/作品メモ.txt']]);
});

test('インクリメンタル検索はかな・漢字に対応し、Ctrl+Jで末尾から折り返し、移動後に候補を破棄する', async () => {
  const caller = setup().mockImplementation(async (input,init) => {
    const url = new URL(String(input),location.origin);
    if (url.pathname === '/api/migemo') return ok({terms:['せっけい','設計']});
    return fileParams(init).get('path') === home ? ok({
      directories:[{name:'作品',path:home + '/作品'}],
      files:['セッケイ.txt','設計.md','構成.txt'].map(name=>({name,path:home+'/'+name})),
    }) : folder(home + '/作品');
  });
  mount();
  await screen.findByText('設計.md');
  for (const key of 'sekkei') fireEvent.keyDown(window,{key});
  await waitFor(() => expect(button('セッケイ.txt')).toHaveFocus());
  await waitFor(() => expect(caller.mock.calls.some(([,init]) => fileParams(init).get('q') === 'sekkei')).toBe(true));
  expect(fireEvent.keyDown(document.activeElement!,{key:'Unidentified',code:'KeyJ',ctrlKey:true})).toBe(false);
  await waitFor(() => expect(button('設計.md')).toHaveFocus());
  await new Promise(resolve => setTimeout(resolve,1050));
  expect(fireEvent.keyDown(document.activeElement!,{key:'j',ctrlKey:true})).toBe(false);
  await waitFor(() => expect(button('セッケイ.txt')).toHaveFocus());
  fireEvent.dblClick(button('作品'));
  await screen.findByText('2 KB');
  expect(fireEvent.keyDown(window,{key:'j',ctrlKey:true})).toBe(true);
});

test('仮想一覧は未描画の端までキーボードで移動し、フォーカスと選択を分ける', async () => {
  const entries = Array.from({length:240},(_,index) => ({name:'entry'+index,path:home+'/entry'+index}));
  setup().mockResolvedValueOnce(ok({directories:[],files:entries}));
  mount();
  await screen.findByText('entry0');
  const grid = button('entry0').closest('[data-position]')!.parentElement!;
  expect(grid.style.gridAutoRows).toBe('52px');
  expect(grid.style.height).toBe(240 * 52 + 'px');
  expect(screen.queryByText('entry239')).toBeNull();
  fireEvent.keyDown(window,{key:'End'});
  await waitFor(() => expect(button('entry239')).toHaveFocus());
  expect(screen.getByLabelText('entry239 を選択')).not.toBeChecked();
  fireEvent.keyDown(window,{key:' ',ctrlKey:true,code:'Space'});
  flush();
  expect(screen.getByLabelText('entry239 を選択')).toBeChecked();
  fireEvent.keyDown(window,{key:'Home',shiftKey:true,ctrlKey:true});
  await waitFor(() => expect(button('entry0')).toHaveFocus());
  expect(screen.getByLabelText('すべて選択')).toBeChecked();
});

test('Ctrl+上下は選択を変えずフォーカスだけ移動し、Ctrl+Spaceと併用できる', async () => {
  const files = ['a.txt','b.txt','c.txt'].map(name => ({name,path:home+'/'+name}));
  setup().mockResolvedValueOnce(ok({directories:[],files}));
  mount();
  const first = await screen.findByRole('button',{name:'a.txt'});
  first.focus();
  const press = (key:string, options: KeyboardEventInit = {}) => {
    fireEvent.keyDown(document.activeElement!,{key,ctrlKey:true,...options}); flush();
  };
  press(' ',{code:'Space'});
  expect(screen.getByLabelText('a.txt を選択')).toBeChecked();
  press('ArrowDown');
  await waitFor(() => expect(button('b.txt')).toHaveFocus());
  expect(screen.getByLabelText('a.txt を選択')).toBeChecked();
  expect(screen.getByLabelText('b.txt を選択')).not.toBeChecked();
  press('ArrowDown');
  await waitFor(() => expect(button('c.txt')).toHaveFocus());
  press(' ',{code:'Space'});
  expect(screen.getByLabelText('c.txt を選択')).toBeChecked();
  expect(screen.getByLabelText('b.txt を選択')).not.toBeChecked();
  press('ArrowUp');
  await waitFor(() => expect(button('b.txt')).toHaveFocus());
  expect(screen.getByLabelText('a.txt を選択')).toBeChecked();
  expect(screen.getByLabelText('c.txt を選択')).toBeChecked();
  press('ArrowDown',{shiftKey:true});
  await waitFor(() => expect(button('c.txt')).toHaveFocus());
  expect(screen.getByLabelText('b.txt を選択')).toBeChecked();
});

test('右クリックした行の削除は確認なしで実行し、結果を左下に出す。空白の操作とは区別する', async () => {
  const caller = setup().mockImplementation(async (path, options) =>
    options?.method === 'DELETE' ? ok({success:true}) : folder());
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(false);
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.contextMenu(button('作品メモ.txt'));
  flush();
  const menu = screen.getByRole('menu');
  fireEvent.keyDown(menu,{key:'d',isComposing:true});
  expect(caller.mock.calls.filter(([,options]) => options?.method === 'DELETE')).toHaveLength(0);
  fireEvent.keyDown(menu,{key:'d'});
  flush();
  await waitFor(() => expect(caller.mock.calls.filter(([,options]) => options?.method === 'DELETE')).toHaveLength(1));
  expect(confirm).not.toHaveBeenCalled();
  expect(await screen.findByText(/作品メモ.txt」をごみ箱へ移しました/)).toBeVisible();
  expect(screen.queryByRole('menu')).toBeNull();
  await waitFor(() => {expect(screen.getByRole('button',{name:'ホーム'})).toBeEnabled();expect(screen.queryByText('読み込み中…')).toBeNull();});
  fireEvent.contextMenu(screen.getByRole('list',{name:'ファイル一覧'}));
  flush();
  fireEvent.keyDown(screen.getByRole('menu'),{key:'n'});
  flush();
  expect(screen.getByRole('form',{name:'新しいフォルダ'})).toBeVisible();
});

test('Ctrl+左右はProject FilesとUser Filesの各現在地を保ち入力中には移動しない', async () => {
  setup().mockImplementation(async input => {
    const url = new URL(String(input),location.origin);
    if (url.pathname === '/api/projects/p') return ok({id:'p',name:'案件'});
    if (url.pathname.endsWith('/storage-path')) return ok({permissions:{read:true,write:true}});
    if (url.pathname.endsWith('/files')) return ok({directories:[],files:[{name:'案件資料',path:'資料/案件資料'}]});
    return folder();
  });
  const app=mount({section:'files',sub:'workspace',id:'_projects/project_p/資料'});
  await screen.findByText('案件資料');
  open('検索と絞り込み');
  fireEvent.keyDown(screen.getByRole('searchbox'),{key:'ArrowRight',ctrlKey:true});
  expect(app.route().sub).toBe('workspace');
  fireEvent.keyDown(window,{key:'ArrowRight',ctrlKey:true});
  await screen.findByText('作品メモ.txt');
  fireEvent.keyDown(window,{key:'ArrowLeft',ctrlKey:true});
  await screen.findByText('案件資料');
  expect(app.route().id).toBe('_projects/project_p/資料');
});

test('Escで選択を解除しても行カーソルを残し、F2とCtrl+Spaceは同じ行を操作する', async () => {
  setup().mockResolvedValueOnce(folder());
  mount();
  const row = await screen.findByRole('button',{name:'作品メモ.txt'});
  row.focus();
  fireEvent.click(row,{detail:1});
  flush();
  const press = (key:string, options: KeyboardEventInit = {}) => {
    fireEvent.keyDown(document.activeElement!,{key,...options}); flush();
  };
  press('Escape');
  expect(row).toHaveFocus();
  press(' ',{ctrlKey:true});
  expect(screen.getByLabelText('作品メモ.txt を選択')).toBeChecked();
  expect(screen.getByLabelText('作品 を選択')).not.toBeChecked();
  press('Escape');
  press('F2');
  expect(row.parentElement).toContainElement(screen.getByLabelText('名前'));
  expect(row).not.toBeVisible();
  expect(screen.getByLabelText('名前')).toHaveFocus();
  expect(screen.getByLabelText('名前')).toHaveValue('作品メモ.txt');
  open('キャンセル');
  press('F7');
  expect(screen.getByLabelText('名前')).toHaveFocus();
  open('キャンセル');
  press('F7',{shiftKey:true});
  expect(screen.getByLabelText('名前')).toHaveFocus();
});

test('名前の一括置換は親を後に変更し、既存名・同名への衝突を最初に拒否する', async () => {
  const {planNames} = await import('./replacement');
  const rows = [{path:'v1',name:'v1'}, {path:'v1/v1.txt',name:'v1.txt'}];
  expect(planNames({query:'v1',value:'v2',rows,regex:false})).toEqual([
    {...rows[1],next:'v2.txt'}, {...rows[0],next:'v2'},
  ]);
  expect(planNames({query:'v(1)',value:'new-$1',rows,regex:true})[0]?.next).toBe('new-1.txt');
  expect(() => planNames({query:'v1',value:'v2',rows:[...rows,{path:'V2',name:'V2'}],regex:false})).toThrow('duplicate');
  expect(() => planNames({query:'*',value:'all',rows:[...rows,{path:'x',name:'x'}],regex:false})).toThrow('duplicate');
});

test('意味検索は現在の所有者とフォルダを確認して該当箇所をまとめ、件数の空白と失敗を区別する', async () => {
  const caller = setup().mockImplementation(async (path,init) => {
    if (String(path).includes('/api/explorer/list')) return folder(home+'/資料');
    if (String(path).includes('/api/search/files/status')) return ok({
      enabled:true,semantic_available:true,counts:{ready:9,indexable:12,failed:1},queue_waiting:2,
    });
    if (init?.method === 'POST' && path === '/api/search/media') {
      const hit = (id:string, prefix:string, relative:string,score:number) => ({
        target_kind:'files',title:id,text:id,unit_id:id,page_number:3,score,
        files_location:{scope:'user',path:prefix+'/'+relative,relative_path:relative},
      });
      return ok({results:[hit('other','_users/user_b','資料/a.pdf',99),hit('outside',home,'資料外/abc.txt',6),
        hit('traversal',home,'資料/../bad.txt',5),hit('low',home,'資料/a.pdf',1),hit('best',home,'資料/a.pdf',2)],
        complete:false,warnings:['索引未完了']});
    }
    return denied();
  });
  mount({section:'files',sub:'user',id:home+'/資料'});
  await screen.findByText('2 KB');
  open('検索と絞り込み');
  open('意味検索');
  await screen.findByText(/索引済み 9/);
  input(screen.getByLabelText('探したい内容'),'設計資料');
  open('内容を検索');
  await screen.findByText('索引未完了');
  expect(screen.getByText('best')).toBeVisible();
  expect(screen.getByText('low')).toBeVisible();
  expect(screen.queryByText('outside')).toBeNull();
  expect(screen.queryByText('traversal')).toBeNull();
  expect(screen.queryByText('other')).toBeNull();
  expect(screen.getAllByRole('link',{name:'3ページ'})[0]).toHaveAttribute('href','/api/search/media/best/content#page=3');
  expect(screen.getAllByText('資料/a.pdf')).toHaveLength(1);
  fireEvent.click(screen.getByLabelText('現在のフォルダ配下のみ'));
  flush();
  expect(screen.getByText('outside')).toBeVisible();
  expect(screen.queryByText('other')).toBeNull();
  const posts = caller.mock.calls.filter(([,init])=>init?.method === 'POST');
  expect(posts).toHaveLength(1);
  expect(JSON.parse(String(posts[0]?.[1]?.body))).toMatchObject({
    plan:{targets:['files'],scope:'current_context',instruction:'設計資料'},project_id:null,
  });
});

function recordSource(write=true) {
  const table = {id:'grid',name:'受注台帳',description:'',updated_at:'2026-12-14T00:00:00.000001Z',schema_version:7};
  const row = {id:'one',values:{title:'原稿'},updatedAt:'2026-12-14T01:00:00.200001Z'};
  const caller = setup().mockImplementation(async (raw,init) => {
    const url = new URL(String(raw),location.origin);
    const path = url.pathname;
    if (path === '/api/projects/p') return ok({id:'p',name:'案件'});
    if (path.endsWith('/storage-path')) return ok({permissions:{read:true,write}});
    if (path.endsWith('/files')) return ok({directories:[],files:[]});
    if (path.endsWith('/records')) return init?.method === 'POST' ? ok({table},201) : ok({tables:[table]});
    if (path.endsWith('/records/grid')) return ok({table,more:false,rows:[row],fields:[
      {id:'f1',key:'title',label:'件名',fieldType:'text',isTitle:true},
    ]});
    if (path.endsWith('/rows/one')) return ok({detail:'更新が競合しています。'},409);
    return denied();
  });
  return caller;
}

test('Project Filesのレコード表をダブルクリックし、版競合でもセル原稿を残す',async()=>{
  const calls=recordSource();
  const app=mount({section:'files',sub:'workspace',id:'_projects/project_p'});
  const grid=await screen.findByRole('button',{name:'受注台帳.dbtable'});
  fireEvent.click(grid,{detail:1});flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.dblClick(grid);flush();
  await screen.findByText('原稿');
  expect(app.route()).toEqual({section:'files',id:'p/grid',sub:'records'});
  open('1行目 件名');
  input(screen.getByLabelText('件名'),'更新後');
  open('保存');
  await screen.findAllByText(/更新が競合/);
  expect(screen.getByLabelText('件名')).toHaveValue('更新後');
  const patches = calls.mock.calls.filter(([,init])=>init?.method==='PATCH');
  expect(patches).toHaveLength(1);
  expect(patches[0]?.[0]).toContain('/records/grid/rows/one?expected_updated_at=');
  expect(JSON.parse(String(patches[0]?.[1]?.body))).toEqual({schema_version:7,values:{title:'更新後'}});
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(false);
  app.navigate('tasks');
  expect(confirm).toHaveBeenCalled();
  expect(app.route().sub).toBe('records');
});

test('レコード表への直接リンクは案件権限で絞り、閲覧のみで作成・変更しない',async()=>{
  recordSource(false);
  const app=mount({section:'files',id:'p/grid',sub:'records'});
  await screen.findByText('原稿');
  expect(button('1行目 件名')).toBeDisabled();
  expect(screen.queryByRole('button',{name:'行を追加'})).toBeNull();
  expect(screen.queryByRole('button',{name:'表の設定'})).toBeNull();
  open('閉じる');
  expect(app.route()).toEqual({section:'files',id:'_projects/project_p',sub:'workspace'});
});

test('新規表は作成結果のIDを使って開き、二重に作成しない',async()=>{
  const calls=recordSource();
  const app=mount({section:'files',sub:'workspace',id:'_projects/project_p'});
  const list=await screen.findByRole('list',{name:'ファイル一覧'});
  expect(screen.queryByRole('button',{name:'レコード表を作成'})).toBeNull();
  fireEvent.contextMenu(list);flush();
  fireEvent.click(await screen.findByRole('menuitem',{name:/レコード表を作成/}));flush();
  const name=await screen.findByLabelText('表の名前');
  input(name,'受注台帳');
  open('保存');
  await screen.findByText('原稿');
  expect(app.route().id).toBe('p/grid');
  expect(calls.mock.calls.filter(([,init])=>init?.method==='POST')).toHaveLength(1);
});

test('Task添付へのリンクは案件内の親一覧で実在を確認してから本文を開く',async()=>{
  const caller = setup().mockImplementation(async (raw,init) => {
    const url = new URL(String(raw),location.origin);
    if (url.pathname === '/api/projects/p') return ok({id:'p',name:'案件'});
    if (url.pathname.endsWith('/storage-path')) return ok({permissions:{read:true}});
    if (url.pathname.endsWith('/files') && fileParams(init).get('path') === '資料')
      return ok({directories:[],files:[{name:'memo.txt',path:'資料/memo.txt'}]});
    if (url.pathname.endsWith('/files/content') && fileParams(init).get('path') === '資料/memo.txt')
      return ok({content:'参照中のファイル',editable:false});
    return denied();
  });
  const app = mount({section:'files',sub:'open',id:'_projects/project_p/資料/memo.txt'});
  await screen.findByText('参照中のファイル');
  expect(caller.mock.calls.every(([path])=>String(path).startsWith('/api/projects/p'))).toBe(true);
  open('閉じる');
  expect(app.route()).toEqual({section:'files',sub:'workspace',id:'_projects/project_p/資料'});
});

test('ファイルを開くリンクは所有者・案件・ホストの境界を越えない',()=>{
  for (const path of ['_users/user_other/a.txt','_projects/project_p/../x','C:/private.txt','__drives__','_projects/project_p/_users/user_ann/b']) {
    expect(()=>locationFromRoute({section:'files',sub:'open',id:path},user)).toThrow();
  }
});

test('FilesのCtrl+Sを繰り返して絞り込みを開閉し、入力中のEscでも一覧へ戻る',async()=>{
  setup().mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.keyDown(window,{key:'s',ctrlKey:true});
  flush();
  const field=screen.getByRole('searchbox');
  expect(field).toHaveFocus();
  input(field,'メモ');
  expect(screen.queryByText('作品')).toBeNull();
  fireEvent.keyDown(field,{key:'s',ctrlKey:true});
  flush();
  expect(field).not.toHaveFocus();
  expect(screen.getByText('作品')).toBeVisible();
  fireEvent.keyDown(window,{key:'F3'});
  flush();
  expect(screen.getByLabelText('検索範囲')).toHaveTextContent('配下の名前');
  fireEvent.keyDown(field,{key:'Escape'});
  flush();
  expect(field).not.toHaveFocus();
});

test('Markdown編集中の見出し・行選択・複数選択はFiles本体の操作より優先し、改行を維持する',async()=>{
  const name='資料.md';
  setup().mockResolvedValueOnce(ok({success:true,current_path:home,directories:[],files:[{name,path:home+'/'+name,size_bytes:15}]}))
    .mockResolvedValueOnce(ok({content:'abc abc\r\n次',etag:'b'.repeat(64),editable:true}));
  mount();
  await screen.findByText(name);
  open(name);
  const field=await editorField();
  const view=EditorView.findFromDOM(field)!;
  const key=(key:string,code:string,shiftKey=false)=>{
    fireEvent.keyDown(field,{ctrlKey:true,key,code,shiftKey});flush();
  };
  fireEvent.keyDown(field,{key:'V',ctrlKey:true,shiftKey:true,keyCode:229});flush();
  expect(screen.queryByLabelText('Markdownプレビュー')).toBeNull();
  key('}','BracketRight',true);
  expect(view.state.sliceDoc()).toBe('# abc abc\r\n次');
  key('{','BracketLeft',true);
  expect(view.state.sliceDoc()).toBe('abc abc\r\n次');
  key('l','KeyL');
  expect(view.state.selection.main.to).toBe(8);
  view.dispatch({selection:{anchor:1}});
  key('d','KeyD');key('d','KeyD');
  expect(view.state.selection.ranges.map(r=>[r.from,r.to])).toEqual([[0,3],[4,7]]);
});

test('Markdownのプレビュー切替は未保存の編集・履歴と選択を保持し、質問は送信するまで通信しない', async () => {
  const name='説明.md';
  const calls=setup().mockResolvedValueOnce(ok({success:true,current_path:home,directories:[],files:[{name,path:home+'/'+name}]}))
    .mockResolvedValueOnce(ok({content:'設計案',etag:'c'.repeat(64),editable:true}));
  mount();
  await screen.findByText(name);
  open(name);
  const field=await editorField();
  const view=EditorView.findFromDOM(field)!;
  view.dispatch({changes:{from:0,insert:'# '},selection:{anchor:2,head:5}});
  flush();
  fireEvent.keyDown(field,{key:'V',code:'KeyV',ctrlKey:true,shiftKey:true});
  flush();
  const preview=screen.getByRole('region',{name:'Markdownプレビュー'});
  expect(within(preview).getByRole('heading',{level:1})).toHaveTextContent('設計案');
  fireEvent.keyDown(preview,{key:'V',code:'KeyV',ctrlKey:true,shiftKey:true});
  flush();
  expect(EditorView.findFromDOM(field)).toBe(view);
  expect(view.state.selection.main.to).toBe(5);
  open('AIに質問');
  expect(screen.getByText('選択範囲（3文字）')).toBeVisible();
  open('質問欄を閉じる');
  expect(calls).toHaveBeenCalledTimes(2);
  const discard=vi.spyOn(window,'confirm').mockReturnValue(false);
  fireEvent.keyDown(field,{key:'Escape'}); flush();
  expect(discard).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Escape'}); flush();
  expect(discard).toHaveBeenCalledOnce();
  expect(view.state.sliceDoc()).toBe('# 設計案');
});

test('画像は同じフォルダに上書きなしで保存し、成功した相対参照だけをプレビューする', async () => {
  const name='図解.md';
  const calls=setup().mockResolvedValueOnce(ok({success:true,current_path:home,directories:[],files:[{name,path:home+'/'+name}]}))
    .mockResolvedValueOnce(ok({content:'\n![外部](https://outside.invalid/x.png)\n![対象外](../x.png)',etag:'d'.repeat(64),editable:true}))
    .mockResolvedValueOnce(ok({success:true})).mockResolvedValueOnce(ok({detail:'既に存在します'},409));
  mount();
  await screen.findByText(name);
  open(name);
  const field=await editorField();
  const view=EditorView.findFromDOM(field)!;
  const file=(n:string)=>new File(['x'],n,{type:'image/png'});
  fireEvent.change(screen.getByLabelText('挿入する画像'),{target:{files:[file('x (2).png'),file('duplicate.png')]}});
  await screen.findByText(/画像の保存に失敗しました/);
  expect(calls.mock.calls[2]?.[0]).toBe('/api/explorer/upload');
  expect(view.state.sliceDoc()).toContain('![x (2).png](x%20%282%29.png)');
  expect(view.state.sliceDoc()).not.toContain('duplicate.png');
  open('プレビュー');
  const preview=screen.getByRole('region',{name:'Markdownプレビュー'});
  expect(within(preview).getAllByRole('img')).toHaveLength(1);
  await waitFor(() => expect(within(preview).getByRole('img',{name:'x (2).png'})).toHaveAttribute('src','/api/explorer/serve?ticket=opaque'));
});

test('テキスト保存後もエディタを保ち、続く編集には保存した版を使う',async()=>{
  const calls=setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({content:'前',editable:true,etag:'a'.repeat(64)}))
    .mockResolvedValueOnce(ok({success:true,etag:'b'.repeat(64)}))
    .mockResolvedValueOnce(ok({success:true,etag:'c'.repeat(64)}));
  mount();
  await screen.findByText('作品メモ.txt');
  open('作品メモ.txt');
  const field=await editorField();
  const view=EditorView.findFromDOM(field)!;
  for (const text of ['一','二']) {
    view.dispatch({changes:{from:0,insert:text}});flush();
    fireEvent.keyDown(field,{key:'s',ctrlKey:true});flush();
    await screen.findByText('保存しました。');
  }
  expect(calls).toHaveBeenCalledTimes(4);
  expect(JSON.parse(String(calls.mock.calls[3]?.[1]?.body))).toMatchObject({etag:'b'.repeat(64),content:'二一前'});
  expect(field.isConnected).toBe(true);
});

test('行のサイズをクリックして選択し、フォルダに移動して元に戻せる',async()=>{
  const calls=setup().mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({success:true,new_path:home+'/作品/作品メモ.txt'}))
    .mockResolvedValueOnce(ok({directories:[{name:'作品',path:home+'/作品',item_count:2}],files:[]}))
    .mockResolvedValueOnce(ok({success:true})).mockResolvedValueOnce(folder());
  mount();
  fireEvent.click(await screen.findByText('2 KB'),{detail:1});flush();
  const row=button('作品メモ.txt');
  expect(row).toHaveAttribute('aria-pressed','true');
  const dataTransfer={setData:vi.fn(),types:['application/x-aoitalk-file-selection']};
  fireEvent.dragStart(row,{dataTransfer});
  fireEvent.dragOver(button('作品'),{dataTransfer});
  fireEvent.drop(button('作品'),{dataTransfer});
  await screen.findByText(/1件を処理しました/);
  expect(JSON.parse(String(calls.mock.calls[1]?.[1]?.body))).toMatchObject({src:home+'/作品メモ.txt',dest:home+'/作品'});
  await waitFor(()=>expect(button('元に戻す')).toBeEnabled());
  expect(screen.queryByText('作品メモ.txt')).toBeNull();
  open('元に戻す');
  await screen.findByText('作品メモ.txt');
  expect(JSON.parse(String(calls.mock.calls[3]?.[1]?.body))).toMatchObject({src:home+'/作品/作品メモ.txt',dest:home});
});

test('PC幅では一覧からフォーカスを奪わず一度だけ登録一覧を読み、並び替えは対象だけを更新する',async()=>{
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1220);
  const bookmarks=['作業','日程','記録'].map((name,i)=>({id:'b'+i,path:home+'/'+name,name,sort_order:i}));
  let gets=0;
  const caller=setup().mockImplementation(async (path,init)=>{
    if(String(path).endsWith('/list')) return folder();
    if(String(path).endsWith('/bookmarks') && ++gets<=2) return ok({bookmarks});
    if(String(path).endsWith('/bookmarks/b0') && init?.method==='PATCH') {
      bookmarks[0]!.sort_order=JSON.parse(String(init.body)).sort_order;
      bookmarks.sort((a,b)=>a.sort_order-b.sort_order);
      return ok({success:true});
    }
    return denied();
  });
  mount();
  const bar=await screen.findByRole('complementary',{name:'ブックマーク'});
  const first=await within(bar).findByRole('button',{name:'作業'});
  expect(bar.contains(document.activeElement)).toBe(false);
  expect(gets).toBe(1);
  first.focus();flush();
  fireEvent.keyDown(first,{key:'ArrowDown',shiftKey:true});flush();
  await waitFor(()=>expect(gets).toBe(2));
  await waitFor(()=>expect(bar.querySelector('[data-bookmark]')).toHaveTextContent('日程'));
  expect(caller.mock.calls.filter(([,init])=>init?.method==='PATCH')).toHaveLength(1);
  await waitFor(()=>expect(within(bar).getByRole('button',{name:'作業'})).toHaveFocus());
});

test('同じスペースの別案件への登録先を保持し、フォルダ移動で権限詳細を重複取得しない', async()=>{
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1200);
  const caller=setup().mockImplementation(async (input,init) =>{
    const url=new URL(String(input),'https://local.invalid');
    const p=url.pathname;
    if(p.endsWith('/bookmarks'))return ok({bookmarks:[
      {id:'a',kind:'folder',name:'登録先',path:'aoitalk-bookmark-folder:a'},
      {id:'b',parent_id:'a',name:'画像資料',path:'_projects/project_other/画像'},
    ]});
    if(p.endsWith('/launchers'))return ok({launchers:[{id:'l',name:'提出用',path:'_projects/project_other/原稿.md'}]});
    if(p.endsWith('/info'))return ok({is_directory:true,name:'画像'});
    if(p.endsWith('/storage-path'))return ok({permissions:{read:true,write:true,delete:true}});
    if(p.endsWith('/records'))return ok({tables:[]});
    if(p.endsWith('/files'))return ok({current_path:fileParams(init).get('path'),can_go_up:true,parent_path:'',
      directories:[{name:'作業中',path:'作業中',is_directory:true}],files:[]});
    if(p.startsWith('/api/projects/'))return ok({id:p.split('/').at(-1),name:'案件',space_id:'s'});
    return denied();
  });
  const app=mount({section:'files',id:'_projects/project_first',sub:'workspace'});
  await screen.findByText('登録先');
  await screen.findByText('画像資料');
  fireEvent.keyDown(window,{key:'e',altKey:true});flush();
  await screen.findByText('提出用');
  fireEvent.dblClick(button('作業中'));flush();
  await waitFor(()=>expect(app.route().id).toBe('_projects/project_first/作業中'));
  expect(screen.getByText('提出用')).toBeVisible();
  expect(caller.mock.calls.filter(([url])=>String(url).endsWith('/storage-path'))).toHaveLength(1);
  fireEvent.keyDown(window,{key:'q',altKey:true});flush();
  await screen.findByText('画像資料');
  open('画像資料');
  await waitFor(()=>expect(app.route().id).toBe('_projects/project_other/画像'));
  await screen.findByText('画像資料');
  expect(caller.mock.calls.filter(([url])=>String(url).endsWith('/storage-path'))).toHaveLength(2);
});

test.each(['テキスト','フォルダ'])('%s作成はIMEと二重送信を防ぎ、成功した行だけを再取得なしで追加する',async kind=>{
  let finish!: (response:Response)=>void;
  const caller=setup().mockResolvedValueOnce(folder()).mockReturnValueOnce(new Promise(resolve=>{finish=resolve;}));
  mount();
  await screen.findByText('2 KB');
  open(kind);
  const dialog=screen.getByRole('dialog');
  const field=within(dialog).getByLabelText('名前');
  expect(field).toHaveFocus();
  input(field,'作品メモ.txt');
  open('作成');
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('同名');
  const name=kind==='テキスト'?'原稿.txt':'原稿';
  input(field,name);
  const form=within(dialog).getByRole('form');
  fireEvent.compositionStart(field);
  fireEvent.keyDown(field,{key:'Enter',isComposing:true});
  fireEvent.submit(form);
  fireEvent.compositionEnd(field);
  expect(caller).toHaveBeenCalledTimes(1);
  fireEvent.submit(form);
  fireEvent.submit(form);
  flush();
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(2));
  expect(caller.mock.calls[1]?.[0]).toBe('/api/explorer/'+(kind==='テキスト'?'upload':'mkdir'));
  expect(screen.queryByRole('button',{name})).toBeNull();
  finish(ok({success:true,name,path:home+'/'+name}));
  expect(await screen.findByRole('button',{name})).toBeVisible();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(caller).toHaveBeenCalledTimes(2);
});

test('作成競合時は入力を保持し、Escで閉じて起点に戻る',async()=>{
  const caller=setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({detail:'既に存在します'},409));
  mount();
  await screen.findByText('2 KB');
  button('テキスト').focus();
  open('テキスト');
  const field=screen.getByLabelText('名前');
  input(field,'競合.txt');
  open('作成');
  expect(await screen.findByRole('alert')).toHaveTextContent('既に存在します');
  expect(field).toHaveValue('競合.txt');
  expect(field).toHaveFocus();
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(button('テキスト')).toHaveFocus();
  expect(caller).toHaveBeenCalledTimes(2);
});

test('新しいテキストは拡張子がなければ.mdを付け、入れた拡張子はそのまま使う',async()=>{
  const created:string[]=[];
  const caller=setup().mockImplementation(async (url,init)=>{
    if (String(url).endsWith('/upload')) {
      const name=((init!.body as FormData).get('file') as File).name;
      created.push(name);
      return ok({success:true,name,path:home+'/'+name});
    }
    return folder();
  });
  mount();
  await screen.findByText('2 KB');
  const create=async (typed:string,expected:string)=>{
    fireEvent.keyDown(window,{key:'F7',shiftKey:true});flush();
    const field=screen.getByLabelText('名前');
    expect(field).toHaveValue('新規.md');
    input(field,typed);
    open('作成');
    expect(await screen.findByRole('button',{name:expected})).toBeVisible();
    expect(screen.queryByRole('dialog')).toBeNull();
  };
  await create('メモ','メモ.md');
  await create('原稿.txt','原稿.txt');
  await create('日記.markdown','日記.markdown');
  expect(created).toEqual(['メモ.md','原稿.txt','日記.markdown']);
  // The duplicate check also runs on the name after .md is appended.
  fireEvent.keyDown(window,{key:'F7',shiftKey:true});flush();
  input(screen.getByLabelText('名前'),'メモ');
  open('作成');
  expect(await screen.findByRole('alert')).toHaveTextContent('同名');
  expect(created).toHaveLength(3);
  expect(caller.mock.calls.filter(([url])=>String(url).endsWith('/upload'))).toHaveLength(3);
});

test('新規作成で Alt+D は選択部分だけを日付に置き換え、IMEや長押しでは入力しない',async()=>{
  const caller=setup().mockResolvedValueOnce(folder());
  mount();
  const row=await screen.findByText('作品メモ.txt');
  fireEvent.keyDown(row,{key:'F7',shiftKey:true});flush();
  const field=screen.getByLabelText('名前') as HTMLInputElement;
  input(field,'aX.txt');field.setSelectionRange(1,2);
  const shortcut={altKey:true,code:'KeyD',key:'d'};
  fireEvent.keyDown(field,{...shortcut,isComposing:true});
  fireEvent.keyDown(field,{...shortcut,repeat:true});flush();
  expect(field).toHaveValue('aX.txt');
  fireEvent.keyDown(field,shortcut);flush();
  expect(field.value).toMatch(/^a[0-9]{8}\.txt$/);
  expect(field.selectionStart).toBe(9);
  expect(caller).toHaveBeenCalledTimes(1);
});

test('一覧の更新中に転送が完了しても、古い応答の後で新しい一覧を表示する', async () => {
  let finish!: (response: Response) => void;
  let stale!: (response: Response) => void;
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(folder())
    .mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockReturnValueOnce(new Promise(resolve => { stale = resolve; }))
    .mockResolvedValueOnce(ok({ directories: [], files: [{ name:'new.txt', path:home + '/new.txt' }] }));
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.change(screen.getByLabelText('ファイルを選択'), { target: { files: [new File(['a'], 'new.txt')] } });
  const dialog = await screen.findByRole('dialog', { name: 'アップロード' });
  await screen.findByText('送信中');
  fireEvent(dialog, new Event('cancel', { cancelable: true }));
  await screen.findByText(/^アップロード中 0 \/ 1 件/);
  await waitFor(() => expect(caller.mock.calls[2]?.[1]?.method).toBe('POST'));
  fireEvent.keyDown(screen.getByRole('list',{name:'ファイル一覧'}),{key:'F5',shiftKey:true});flush();
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(4));
  finish(ok({ success:true }));
  await waitFor(() => expect(screen.queryByText(/アップロード中/)).toBeNull());
  stale(folder());
  await screen.findByRole('button',{name:'new.txt'});
  for (const index of [0,3,4]) expect(fileParams(caller.mock.calls[index]![1]).get('details')).toBe('0');
});

test('転送中に閉じても送信を続け、成功後に一覧を更新する', async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(folder()).mockReturnValueOnce(pending).mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.change(screen.getByLabelText('ファイルを選択'), { target: { files: [new File(['a'], 'new.txt')] } });
  const dialog = await screen.findByRole('dialog', { name: 'アップロード' });
  await screen.findByText('送信中');
  await waitFor(() => expect(screen.getByRole('progressbar', { name: 'アップロード進捗' }))
    .toHaveAttribute('aria-valuenow', '99'));
  expect(screen.getByText('転送速度')).toBeVisible();
  fireEvent(dialog, new Event('cancel', { cancelable: true }));
  await screen.findByText(/^アップロード中 0 \/ 1 件/);
  expect(dialog.isConnected).toBe(false);
  await waitFor(() => expect(caller.mock.calls[2]?.[1]?.signal?.aborted).toBe(false));
  open('検索と絞り込み');
  input(screen.getByRole('searchbox'), 'メモ');
  finish(ok({ success: true }));
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(4));
  expect(screen.queryByText(/アップロード中/)).toBeNull();
  expect(screen.getByRole('searchbox')).toHaveValue('メモ');
});

test.each(['すべて上書き', '同名をスキップ', 'キャンセル'])('送信前に同名ファイルを一括確認する：%s', async action => {
  const names = ['a.txt', 'b.txt', 'c.txt'];
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({
    directories: [], files: names.slice(0, 2).map(name => ({ name, path: home + '/' + name })),
  })).mockImplementation(async (_, init) => init?.method === 'POST' ? ok({ success: true }) : folder());
  mount();
  await screen.findByText('作品メモ.txt');
  fireEvent.change(screen.getByLabelText('ファイルを選択'), { target: { files: names.map(name => new File(['a'], name)) } });
  await screen.findByText(/同名のファイルが2件/);
  expect(caller).toHaveBeenCalledTimes(2);
  open(action);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const sent = caller.mock.calls.filter(([, init]) => init?.method === 'POST').map(([, init]) =>
    [((init!.body as FormData).get('file') as File).name, fileParams(init).get('overwrite') === 'true']);
  expect(sent).toEqual(action === 'キャンセル' ? [] : action === '同名をスキップ'
    ? [['c.txt', false]] : [['a.txt', true], ['b.txt', true], ['c.txt', false]]);
});

test('D&Dはフォルダ名の0 B代理ファイルを送らず、全バッチ・複数ルート・空ファイルを保つ', async () => {
  const caller = setup().mockImplementation(async (_, init) => init?.method === 'POST' ? ok({success:true}) : folder());
  mount();
  await screen.findByText('作品メモ.txt');
  const leaf = (name: string, text: string) => ({
    name, isFile: true, file: (accept: (file: File) => void) => accept(new File([text], name)),
  });
  const directory = (name: string, ...batches: unknown[][]) => ({
    name, isDirectory: true,
    createReader: () => ({readEntries: (accept: (entries: unknown[]) => void) => accept(batches.shift() ?? [])}),
  });
  const entries = [directory('資料', [leaf('空', '')], [directory('下層', [leaf('本文', 'abc')])]), leaf('別', 'X')];
  const items = entries.map(entry => ({kind:'file', webkitGetAsEntry:vi.fn(() => entry)}));
  fireEvent.drop(button('作品'), {dataTransfer: {items, files:[new File([], '資料'), new File(['X'], '別')]}});
  for (const item of items) expect(item.webkitGetAsEntry).toHaveBeenCalledOnce();
  await waitFor(() => expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(3));
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST').map(([,init]) => {
    const form = init?.body as FormData;
    const file = form.get('file') as File;
    return [file.name, form.get('relative_path'), file.size];
  })).toEqual([['空','資料/空',0], ['本文','資料/下層/本文',3], ['別',null,1]]);
});

test.each(['途中失敗', '空フォルダ', '相対パスなし', 'ディレクトリの代理ファイル'])('フォルダ列挙不能時は一件も送信しない：%s', async mode => {
  const caller = setup().mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  const placeholder = new File([], '資料');
  if (mode === '相対パスなし') {
    fireEvent.change(screen.getByLabelText('フォルダを選択'), {target:{files:[placeholder]}});
  } else if (mode === 'ディレクトリの代理ファイル') {
    fireEvent.drop(button('作品'), {dataTransfer:{files:[new File([], '資料', {type:'inode/directory'})]}});
  } else {
    let batch = 0;
    const dir = {name:'資料', isDirectory:true, createReader: () => ({
      readEntries(accept: (entries: unknown[]) => void, reject: (error: Error) => void) {
        if (mode === '空フォルダ') accept([]);
        else if (batch++) reject(new Error('read failed'));
        else accept([{name:'先頭', isFile:true, file:(done: (file: File) => void) => done(new File(['a'], '先頭'))}]);
      },
    })};
    fireEvent.drop(button('作品'), {dataTransfer:{
      items:[{kind:'file', webkitGetAsEntry:() => dir, getAsFile:() => placeholder}], files:[placeholder],
    }});
  }
  expect(await screen.findByRole('alert')).toHaveTextContent(/送信できるファイルがありません|内容を取得できません/);
  expect(caller).toHaveBeenCalledTimes(1);
});

test('フォルダと同名の0 Bファイルが既にある場合は上書きも部分送信もしない', async () => {
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(ok({
    directories: [], files: [{name:'資料', path:home + '/資料', size_bytes:0}],
  }));
  mount();
  await screen.findByText('作品メモ.txt');
  const file = Object.defineProperty(new File(['x'], '本文'), 'webkitRelativePath', {value:'資料/本文'});
  fireEvent.change(screen.getByLabelText('フォルダを選択'), {target:{files:[file]}});
  expect(await screen.findByRole('alert')).toHaveTextContent('フォルダ「資料」を作成できません');
  expect(caller).toHaveBeenCalledTimes(2);
  expect(caller.mock.calls.every(([,init]) => !init?.method || init.method === 'GET')).toBe(true);
});

test('フォルダ選択の相対パスを保ち、受信サイズが違えば成功扱いせず再送できる', async () => {
  const caller = setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({success:true, size_bytes:0})).mockResolvedValueOnce(folder())
    .mockResolvedValueOnce(ok({success:true, size_bytes:3})).mockResolvedValueOnce(folder());
  mount();
  await screen.findByText('作品メモ.txt');
  const picker = screen.getByLabelText('フォルダを選択');
  expect(picker).toHaveAttribute('webkitdirectory');
  const file = Object.defineProperty(new File(['abc'], '本文'), 'webkitRelativePath', {value:'資料/下層/本文'});
  fireEvent.change(picker, {target:{files:[file]}});
  expect(await screen.findByRole('alert')).toHaveTextContent('転送したサイズ');
  open('未完了を再試行');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  for (const index of [2,4]) {
    const body = caller.mock.calls[index]?.[1]?.body as FormData;
    expect(body.get('file')).toMatchObject({name:'本文',size:3});
    expect(body.get('relative_path')).toBe('資料/下層/本文');
  }
});

test('0 Bでも読み取り不能なら書き込まない', async () => {
  const caller = setup();
  const file = new File([], '空');
  vi.spyOn(file, 'arrayBuffer').mockRejectedValue(new Error());
  await expect(uploadFile({source:{kind:'workspace', id:'p'}, path:''}, {file},
    new AbortController().signal, false)).rejects.toThrow('読み取れません');
  expect(caller).not.toHaveBeenCalled();
});

test('プロジェクトのフォルダ転送は親パスを維持する', async () => {
  const caller = setup().mockResolvedValueOnce(ok({}));
  const target = { source: { kind: 'workspace', id: 'p' } as const, path: 'docs' };
  const item = { file: new File([new Uint8Array([0, 255])], '絵.bin'), relative: 'sub/絵.bin' };
  const signal = new AbortController().signal;
  await uploadFile(target, item, signal, false);
  expect(caller.mock.calls[0]?.[0]).toBe('/api/projects/p/files/upload');
  expect(fileParams(caller.mock.calls[0]?.[1]).get('path')).toBe('docs/sub');
  expect((caller.mock.calls[0]![1]!.body as FormData).get('file')).toMatchObject({name:'絵.bin',size:2});
});

test('件数が後から届いても選択したフォルダのフォーカスを維持する', async () => {
  const path = home + '/作品';
  const album = (count?: number) => ok({ current_path: path, parent_path: home, can_go_up: true,
    directories: [{ name: '原画', path: path + '/原画', item_count: count }], files: [] });
  setup().mockResolvedValueOnce(folder()).mockResolvedValueOnce(album()).mockResolvedValueOnce(album(42));
  mount();
  fireEvent.dblClick(await screen.findByRole('button', { name: '作品' }));
  const row = await screen.findByRole('button', { name: '原画' });
  fireEvent.click(row, { detail: 1 });
  flush();
  await screen.findByText('42件');
  expect(row).toHaveFocus();
  expect(row).toHaveAttribute('aria-pressed', 'true');
});

test('行のフォーカスと右クリックから実際のWindowsパス・名前・現在地をコピーできる', async () => {
  setup().mockImplementation(async path => String(path).includes('/system-root')
    ? ok({root:'D:\\Data\\workspaces\\_users\\user_ann'}) : folder());
  const root = 'D:\\Data\\workspaces\\_users\\user_ann';
  const writeText = vi.fn().mockResolvedValue(undefined);
  const previous = Object.getOwnPropertyDescriptor(navigator,'clipboard');
  Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText}});
  try {
    mount();
    await screen.findByText('作品メモ.txt');
    const row = button('作品メモ.txt');
    row.focus();
    flush();
    fireEvent.keyDown(row,{key:'p',ctrlKey:true});
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(root + '\\作品メモ.txt'));
    expect((await screen.findByText('パスをコピーしました')).closest('[role=status]')).not.toBeNull();
    expect(row).toHaveFocus();
    fireEvent.keyDown(row,{key:'P',ctrlKey:true,shiftKey:true});
    expect(await screen.findByText('ファイル名をコピーしました')).toBeVisible();
    expect(writeText).toHaveBeenLastCalledWith('作品メモ.txt');
    expect(screen.queryByText('パスをコピーしました')).toBeNull();
    expect(row).toHaveFocus();
    fireEvent.contextMenu(row);
    flush();
    expect(screen.getByRole('menuitem',{name:/パスをコピー/})).toBeVisible();
    expect(screen.getByRole('menuitem',{name:/ランチャーに登録/})).toBeVisible();
    fireEvent.click(screen.getByRole('menuitem',{name:/名前をコピー/}));
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('作品メモ.txt'));
    expect(await screen.findByText('ファイル名をコピーしました')).toBeVisible();
    fireEvent.contextMenu(screen.getByRole('list',{name:'ファイル一覧'}));
    flush();
    fireEvent.click(screen.getByRole('menuitem',{name:/現在のパスをコピー/}));
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(root));
    expect(await screen.findByText('パスをコピーしました')).toBeVisible();
    writeText.mockRejectedValueOnce(new Error('denied'));
    row.focus();
    fireEvent.keyDown(row,{key:'p',ctrlKey:true});
    expect(await screen.findByText('クリップボードにコピーできませんでした。')).toBeVisible();
    expect(screen.queryByText('パスをコピーしました')).toBeNull();
  } finally {
    if (previous) Object.defineProperty(navigator,'clipboard',previous);
    else Reflect.deleteProperty(navigator,'clipboard');
  }
});

test('Ctrl+Shift+Lでフォーカス行と選択チェックから単体を直接ダウンロードする', async () => {
  setup().mockImplementation(async input => String(input).includes('/api/explorer/download')
    ? new Response('x'.repeat(2048), { headers: { 'Content-Type': 'text/plain', 'Content-Length': '2048' } })
    : folder());
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:file';
    static override revokeObjectURL = () => {};
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {});
  mount();
  const row = await screen.findByRole('button',{name:'作品メモ.txt'});
  const keys = {key:'L',code:'KeyL',ctrlKey:true,shiftKey:true};
  row.focus();
  flush();
  expect(fireEvent.keyDown(row, keys)).toBe(false);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(click.mock.contexts[0]).toHaveAttribute('download','作品メモ.txt');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
  const check = screen.getByLabelText('作品メモ.txt を選択');
  fireEvent.click(check);
  check.focus();
  flush();
  for (const extra of [{repeat:true},{altKey:true},{isComposing:true},{keyCode:229}]) {
    fireEvent.keyDown(check,{...keys,...extra});
    flush();
  }
  expect(click).toHaveBeenCalledTimes(1);
  expect(fireEvent.keyDown(check,keys)).toBe(false);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
  expect(click.mock.contexts[1]).toHaveAttribute('download','作品メモ.txt');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
});

test('矢印移動後はチェックなしで一覧やbodyから現在行を保存し、検索を抑止する', async () => {
  const files = ['a.txt','b.txt','c.txt'].map(name => ({name,path:home+'/'+name}));
  setup().mockImplementation(async input => String(input).includes('/api/explorer/download')
    ? new Response('data', { headers: { 'Content-Type': 'text/plain', 'Content-Length': '4' } })
    : ok({directories:[],files}));
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:file';
    static override revokeObjectURL = () => {};
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {});
  mount();
  const first = await screen.findByRole('button',{name:'a.txt'});
  first.focus();
  fireEvent.keyDown(first,{key:'ArrowDown'});
  await waitFor(() => expect(button('b.txt')).toHaveFocus());
  expect(screen.getByLabelText('b.txt を選択')).not.toBeChecked();
  button('b.txt').blur();
  const keys = {key:'L',code:'KeyL',ctrlKey:true,shiftKey:true};
  expect(fireEvent.keyDown(document.body,keys)).toBe(false);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(click.mock.contexts[0]).toHaveAttribute('download','b.txt');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
  fireEvent.keyDown(document.body,{key:'ArrowDown'});
  await waitFor(() => expect(button('c.txt')).toHaveFocus());
  expect(fireEvent.keyDown(button('c.txt'), keys)).toBe(false);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(2));
  expect(click.mock.contexts[1]).toHaveAttribute('download','c.txt');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
  button('c.txt').focus();
  expect(fireEvent.keyDown(button('c.txt'),{key:'Enter',shiftKey:true})).toBe(false);
  await waitFor(() => expect(click).toHaveBeenCalledTimes(3));
  expect(click.mock.contexts[2]).toHaveAttribute('download','c.txt');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'ダウンロード' })).toBeNull());
});

test('ダウンロード中もモーダルを閉じて一覧のフォーカス操作を続けられる', async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const caller = setup().mockImplementation(async (input, init) => {
    const url = String(input);
    if (url === '/api/explorer/download' && init?.method === 'POST') return pending;
    if (url.includes('/bookmarks')) return ok({ bookmarks: [] });
    if (url.includes('/launchers')) return ok({ launchers: [] });
    return ok({ directories: [], files: ['a.txt','b.txt'].map(name =>
      ({ name, path: home + '/' + name, size_bytes: 1024 })) });
  });
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:zip';
    static override revokeObjectURL = () => {};
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(() => {});
  mount();
  const first = await screen.findByRole('button',{name:'a.txt'});
  fireEvent.click(screen.getByLabelText('a.txt を選択'));
  fireEvent.click(screen.getByLabelText('b.txt を選択'));
  first.focus();
  flush();
  fireEvent.keyDown(first,{key:'L',code:'KeyL',ctrlKey:true,shiftKey:true});
  const dialog = await screen.findByRole('dialog', { name: 'ダウンロード' });
  expect(within(dialog).getByText('ZIPを作成中…')).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button',{name:'閉じてバックグラウンドで続ける'}));
  await screen.findByText(/^ダウンロード中 0 \/ 2 件/);
  expect(screen.queryByRole('dialog')).toBeNull();
  // The transfer must not lock focus movement or navigation.
  expect(button('ホーム')).toBeEnabled();
  first.focus();
  fireEvent.keyDown(first,{key:'ArrowDown'});
  await waitFor(() => expect(button('b.txt')).toHaveFocus());
  fireEvent.click(within(screen.getByText(/^ダウンロード中/).closest<HTMLElement>('[role=status]')!).getByRole('button',{name:'開く'}));
  await screen.findByRole('dialog', { name: 'ダウンロード' });
  finish(new Response('PKzip', { headers: { 'Content-Type': 'application/zip', 'Content-Length': '5' } }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(click.mock.contexts[0]).toHaveAttribute('download','Files.zip');
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(caller.mock.calls.filter(([url, init]) =>
    String(url) === '/api/explorer/download' && init?.method === 'POST')).toHaveLength(1);
});

test('フォルダのリネームは右クリックした行で編集し、Escで元の表示に戻る', async () => {
  setup().mockResolvedValueOnce(folder());
  mount();
  const row = await screen.findByRole('button',{name:'作品'});
  fireEvent.contextMenu(row);
  flush();
  fireEvent.click(screen.getByRole('menuitem',{name:/リネーム/}));
  flush();
  const field = screen.getByLabelText('名前');
  expect(row.parentElement).toContainElement(field);
  expect(field).toHaveValue('作品');
  fireEvent.keyDown(field,{key:'Escape'});
  flush();
  expect(field).not.toBeInTheDocument();
  expect(row).toBeVisible();
});

test('プロジェクトとユーザーファイルを行き来しても読み込み中にブックマークバーとランチャーバーが消えず、前回の一覧を保持する', async () => {
  vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1200);
  const deferred = () => {
    let resolve!: (value: Response) => void;
    return { promise: new Promise<Response>(r => { resolve = r; }), resolve };
  };
  let projectAccessGate: ReturnType<typeof deferred> | undefined;
  let projectLaunchersGate: ReturnType<typeof deferred> | undefined;
  setup().mockImplementation(async input => {
    const url = new URL(String(input), location.origin);
    if (url.pathname === '/api/projects') return ok({ projects: [{ id: 'p', name: '案件', space_id: 's1' }] });
    if (url.pathname === '/api/projects/p') {
      if (projectAccessGate) {
        const gate = projectAccessGate;
        projectAccessGate = undefined;
        return gate.promise;
      }
      return ok({ id: 'p', name: '案件', space_id: 's1' });
    }
    if (url.pathname.endsWith('/storage-path')) return ok({ permissions: { read: true } });
    if (url.pathname === '/api/projects/p/files') return ok({ directories: [], files: [{ name: 'spec.md', path: 'spec.md' }] });
    if (url.pathname === '/api/spaces/s1/explorer/bookmarks') {
      return ok({ bookmarks: [{ id: 'pb1', name: '案件BM', path: '_projects/project_p' }] });
    }
    if (url.pathname === '/api/spaces/s1/explorer/launchers') {
      if (projectLaunchersGate) {
        const gate = projectLaunchersGate;
        projectLaunchersGate = undefined;
        return gate.promise;
      }
      return ok({ launchers: [{ id: 'pl1', name: '案件ランチャー', path: '_projects/project_p/spec.md' }] });
    }
    if (url.pathname === '/api/explorer/bookmarks') {
      return ok({ bookmarks: [{ id: 'ub1', name: 'ユーザーBM', path: home }] });
    }
    if (url.pathname === '/api/explorer/launchers') {
      return ok({ launchers: [{ id: 'ul1', name: 'ユーザーランチャー', path: home + '/作品メモ.txt' }] });
    }
    return folder();
  });
  const [route, setRoute] = createSignal<Route>({ section: 'files', sub: 'user' });
  render(() => <UploadProvider><DownloadProvider><Screen route={route()} user={user} online navigate={setRoute} registerGuard={() => () => {}}/></DownloadProvider></UploadProvider>);
  await screen.findByRole('button', { name: 'ユーザーBM' });
  expect(document.querySelector('[data-files-sidebar]')).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: 'ランチャー' })).toHaveLength(2);
  expect(button('ブックマークを開閉')).toBeInTheDocument();

  const accessGate = deferred();
  projectAccessGate = accessGate;
  setRoute({ section: 'files', sub: 'workspace', id: '_projects/project_p' });
  flush();
  const pendingSidebar = document.querySelector('[data-files-sidebar]');
  expect(pendingSidebar).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: 'ランチャー' })).toHaveLength(2);
  expect(button('ブックマークを開閉')).toBeInTheDocument();
  expect(within(pendingSidebar as HTMLElement).queryByText('処理中…')).toBeNull();
  expect(within(pendingSidebar as HTMLElement).queryByText(/はありません/)).toBeNull();
  expect(pendingSidebar?.querySelector('[data-bookmark-list][aria-busy="true"] > [aria-hidden="true"]')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'ユーザーBM' })).toBeNull();

  accessGate.resolve(ok({ id: 'p', name: '案件', space_id: 's1' }));
  await screen.findByRole('button', { name: '案件BM' });
  expect(pendingSidebar?.querySelector('[data-bookmark-list]')).toHaveAttribute('aria-busy', 'false');

  const sidebarBeforeTab = document.querySelector('[data-files-sidebar]');
  fireEvent.click(within(sidebarBeforeTab as HTMLElement).getByRole('button', { name: 'ランチャー' }));
  flush();
  expect(document.querySelector('[data-files-sidebar]')).toBe(sidebarBeforeTab);
  await screen.findByRole('button', { name: '案件ランチャー' });

  setRoute({ section: 'files', sub: 'user' });
  flush();
  expect(document.querySelector('[data-files-sidebar]')).toBeInTheDocument();
  await screen.findByRole('button', { name: 'ユーザーランチャー' });

  const launchersGate = deferred();
  projectLaunchersGate = launchersGate;
  setRoute({ section: 'files', sub: 'workspace', id: '_projects/project_p' });
  flush();
  expect(document.querySelector('[data-files-sidebar]')).toBeInTheDocument();
  await screen.findByRole('button', { name: '案件ランチャー' });
  launchersGate.resolve(ok({ launchers: [{ id: 'pl1', name: '案件ランチャー更新', path: '_projects/project_p/spec.md' }] }));
  await screen.findByRole('button', { name: '案件ランチャー更新' });
});

test('別ユーザーに切り替わった時は前のユーザーのブックマークキャッシュを引き継がない', async () => {
  vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1200);
  let resolveBob!: (value: Response) => void;
  let reads = 0;
  setup().mockImplementation(async (input, init) => {
    const url = new URL(String(input), location.origin);
    if (url.pathname === '/api/explorer/bookmarks') {
      if (!reads++) return ok({ bookmarks: [{ id: 'a1', name: '杏のBM', path: home }] });
      return new Promise<Response>(r => { resolveBob = r; });
    }
    const requestedPath = fileParams(init).get('path') ?? home;
    return folder(requestedPath);
  });
  const [actor, setActor] = createSignal(user);
  render(() => <UploadProvider><DownloadProvider><Screen route={{ section: 'files', sub: 'user' }} user={actor()} online navigate={vi.fn()} registerGuard={() => () => {}}/></DownloadProvider></UploadProvider>);
  await screen.findByRole('button', { name: '杏のBM' });
  setActor({ ...user, id: 'bob', username: 'bob', display_name: 'ボブ' });
  flush();
  await waitFor(() => expect(reads).toBe(2));
  expect(screen.queryByRole('button', { name: '杏のBM' })).toBeNull();
  resolveBob(ok({ bookmarks: [{ id: 'b1', name: 'ボブのBM', path: '_users/user_bob' }] }));
  await screen.findByRole('button', { name: 'ボブのBM' });
});
