import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { Archive } from './Archive';

const appId = '621c55e1-8027-40cd-bad4-83125f1dc103';
const roots = ['data', 'src', 'templates', 'run.bat', 'Start-FWRequest.ps1'];
const key = 'aoitalk-app-archive-download:p:' + appId;

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function click(name: string) {
  fireEvent.click(screen.getByRole('button', {name}));
  flush();
}
function choose(name: string) {
  fireEvent.click(screen.getByLabelText(name));
  flush();
}

test('マクロを選ぶと除外と差分を解除し、プロジェクトごとに保存した5要素をFilesと同じPOSTで受け取って保存する', async () => {
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (init.method === 'POST') return Response.json({ticket: 't1', filename: 'FW申請_Web.zip', size: 2});
    if (init.method === 'DELETE') return new Response(null, {status: 204});
    expect(url).toBe('/api/apps/' + appId + '/files/archive/t1');
    expect(new Headers(init.headers).get('Range')).toBe('bytes=0-1');
    return new Response('PK', {status: 206, headers: {'content-type': 'application/zip'}});
  });
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('URL', Object.assign(URL, {createObjectURL: vi.fn(() => 'blob:archive'), revokeObjectURL: vi.fn()}));
  const saved: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function(this: HTMLAnchorElement) {
    saved.push(this.getAttribute('href') + ' ' + this.download);
  });
  localStorage.setItem(key, JSON.stringify({includePaths: null, exclusions: {credentials: true, git: true}, latestCommitOnly: true}));
  const [project, setProject] = createSignal<string | undefined>('p');
  render(() => <Archive appId={appId} projectId={project()} online/>);
  click('ダウンロード設定');
  choose('マクロ本体のみ');
  expect(screen.getByLabelText('マクロ本体のみ')).toBeChecked();
  expect(screen.queryByLabelText('最新コミットの差分のみ')).toBeNull();
  click('設定を保存');
  expect(JSON.parse(localStorage.getItem(key)!)).toEqual({includePaths: roots, exclusions: {}, latestCommitOnly: false});
  setProject(undefined); flush();
  expect(screen.getByText(/すべての階層.*認証情報を除外/)).toBeVisible();
  setProject('p'); flush();
  expect(screen.getByText('マクロ本体のみ')).toBeVisible();
  click('ZIPをダウンロード');
  await waitFor(() => expect(saved).toEqual(['blob:archive FW申請_Web.zip']));
  expect(fetcher).toHaveBeenCalledTimes(3);
  const [path, init] = fetcher.mock.calls[0]!;
  expect(path).toBe('/api/apps/' + appId + '/files/archive');
  expect(init.method).toBe('POST');
  expect(JSON.parse(init.body as string)).toEqual({project_id: 'p', fwrequest_runnable: true, include_paths: roots, prepare_only: true});
});

test('個別選択では現在の作業領域を取得し、親フォルダから子を一つ外しても他の階層を保持する', async () => {
  const files = ['data/a/1.txt', 'data/a/2.txt', 'data/b/3.txt', 'other.txt'].map(path => ({path}));
  const fetcher = vi.fn(async (_url: string) => Response.json({files}));
  vi.stubGlobal('fetch', fetcher);
  render(() => <Archive appId="a" projectId="p" online/>);
  click('ダウンロード設定');
  expect(screen.queryByText('マクロ本体のみ')).toBeNull();
  choose('個別に選択');
  expect(screen.getByRole('button', {name: '設定を保存'})).toBeDisabled();
  await screen.findByLabelText('data');
  expect(fetcher.mock.calls[0]?.[0]).toBe('/api/apps/a/files?project_id=p&archive_current=true');
  choose('data');
  click('dataを展開');
  click('data/aを展開');
  expect(screen.getByLabelText('data/a/1.txt')).toBeChecked();
  choose('data/a/1.txt');
  expect(screen.getByLabelText('data')).toBePartiallyChecked();
  expect(screen.getByLabelText('data/a/2.txt')).toBeChecked();
  expect(screen.getByLabelText('data/b')).toBeChecked();
  expect(screen.getByLabelText('other.txt')).not.toBeChecked();
  click('設定を保存');
  expect(JSON.parse(localStorage.getItem('aoitalk-app-archive-download:p:a')!)).toEqual({
    includePaths: ['data/a/2.txt', 'data/b'], exclusions: {credentials: true}, latestCommitOnly: false,
  });
});

test('キャンセルや権限エラーでは対象を変えず、空選択を全体取得に変更しない', async () => {
  const anchor = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({detail: '権限がありません'}, {status: 403})));
  localStorage.setItem(key, JSON.stringify({includePaths: [], exclusions: {credentials: true}, latestCommitOnly: false}));
  render(() => <Archive appId={appId} projectId="p" online/>);
  expect(screen.getByRole('button', {name: 'ZIPをダウンロード'})).toBeDisabled();
  click('ダウンロード設定');
  choose('マクロ本体のみ');
  click('キャンセル');
  expect(screen.getByRole('button', {name: 'ZIPをダウンロード'})).toBeDisabled();
  click('ダウンロード設定');
  choose('すべての階層');
  click('設定を保存');
  click('ZIPをダウンロード');
  expect(await screen.findByRole('alert')).toHaveTextContent('権限がありません');
  expect(anchor).not.toHaveBeenCalled();
});

test('ブラウザの保存が失敗した場合は設定画面と選択を維持し、再試行できる', () => {
  render(() => <Archive appId={appId} projectId="p" online/>);
  click('ダウンロード設定');
  choose('マクロ本体のみ');
  vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => { throw new DOMException('denied'); });
  click('設定を保存');
  expect(screen.getByRole('alert')).toHaveTextContent('設定を保存できません');
  expect(screen.getByLabelText('マクロ本体のみ')).toBeChecked();
  expect(localStorage.getItem(key)).toBeNull();
  click('設定を保存');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(JSON.parse(localStorage.getItem(key)!).includePaths).toEqual(roots);
});

test('空のZIP応答とオフライン時は保存を開始しない', async () => {
  const fetcher = vi.fn(async () => new Response(null, {headers: {'content-type': 'application/zip'}}));
  vi.stubGlobal('fetch', fetcher);
  const anchor = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  const [online, setOnline] = createSignal(false);
  render(() => <Archive appId="a" online={online()}/>);
  expect(screen.getByRole('button', {name: 'ZIPをダウンロード'})).toBeDisabled();
  setOnline(true); flush();
  click('ZIPをダウンロード');
  expect(await screen.findByRole('alert')).toHaveTextContent('ZIPファイルを取得できませんでした');
  expect(fetcher).toHaveBeenCalledExactlyOnceWith('/api/apps/a/files/archive', expect.objectContaining({method: 'POST', body: JSON.stringify({exclude_credentials: true, prepare_only: true})}));
  expect(anchor).not.toHaveBeenCalled();
});

test('範囲取得が途中で切れても小さくして再試行し、最後まで保存する', async () => {
  vi.useFakeTimers();
  const ranges: string[] = [];
  const fetcher = vi.fn(async (_url: string, init: RequestInit) => {
    if (init.method === 'POST') return Response.json({ticket: 't2', filename: 'a.zip', size: 4});
    if (init.method === 'DELETE') return new Response(null, {status: 204});
    const range = new Headers(init.headers).get('Range')!;
    ranges.push(range);
    if (ranges.length === 1) throw new TypeError('network cut');
    return new Response('PK..', {status: 206, headers: {'content-type': 'application/zip'}});
  });
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('URL', Object.assign(URL, {createObjectURL: vi.fn(() => 'blob:archive'), revokeObjectURL: vi.fn()}));
  const saved: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function(this: HTMLAnchorElement) {
    saved.push(this.download);
  });
  render(() => <Archive appId="a" online/>);
  click('ZIPをダウンロード');
  await vi.advanceTimersByTimeAsync(1000);
  expect(saved).toEqual(['a.zip']);
  expect(ranges).toEqual(['bytes=0-3', 'bytes=0-3']);
  vi.useRealTimers();
});

test('ZIP準備中は状態と経過時間とやめるボタンをすぐ表示し、やめるで中断できる', async () => {
  vi.useFakeTimers();
  let aborted = false;
  vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => {
      aborted = true;
      reject(new DOMException('Aborted', 'AbortError'));
    });
  })));
  render(() => <Archive appId="a" online/>);
  click('ZIPをダウンロード');
  const statusEl = screen.getByRole('status');
  expect(statusEl).toHaveTextContent('ZIPを準備中…');
  expect(statusEl).not.toHaveTextContent('0秒');
  const elapsed0 = screen.getByText('0秒');
  expect(elapsed0).toBeVisible();
  expect(elapsed0).toHaveAttribute('aria-hidden', 'true');
  expect(screen.getByRole('button', { name: 'やめる' })).toBeVisible();
  await vi.advanceTimersByTimeAsync(2000);
  const elapsed2 = screen.getByText('2秒');
  expect(elapsed2).toBeVisible();
  expect(elapsed2).toHaveAttribute('aria-hidden', 'true');
  expect(statusEl).not.toHaveTextContent('2秒');
  click('やめる');
  await vi.advanceTimersByTimeAsync(0);
  expect(aborted).toBe(true);
  expect(screen.queryByRole('button', { name: 'やめる' })).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  vi.useRealTimers();
});
