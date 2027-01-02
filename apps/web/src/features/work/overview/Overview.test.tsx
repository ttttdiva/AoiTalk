import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { Route, ScreenProps } from '../../../platform';
import WorkScreen from '..';
import { createFake } from '../fake';
import { createWork } from '../store';
import { Beside, Entrance } from './Beside';

let width = 1600;
beforeEach(() => {
  width = 1600;
  localStorage.clear();
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async () => Response.json({ can_update: true, max_concurrent: 3, max_concurrent_limit: 10, paused: false })));
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => width);
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function mount(extra: Partial<ScreenProps> = {}) {
  const { api } = createFake();
  const timeline = vi.spyOn(api, 'timeline'), log = vi.spyOn(api, 'log'), navigate = vi.fn();
  const work = createWork('demo', api);
  await work.reload();
  const view = render(() => <Beside screen={{ route: { section: 'desk' }, online: true, registerGuard: () => () => {}, navigate, work, ...extra } as unknown as ScreenProps}>{view =>
    <>{!extra.dotsDrawer && <Entrance view={view} />}<p>会話の中身</p></>}</Beside>);
  flush();
  return { ...view, timeline, log, navigate, work };
}
const press = (name: string | RegExp) => { fireEvent.click(screen.getByRole('button', { name })); flush(); };

test('会話の横にタイムラインを並べ、状態・題名・担当ごとの線を出して、押した仕事のチャットを開く', async () => {
  const { navigate, timeline } = await mount();
  const pane = await screen.findByRole('complementary', { name: '仕事の流れ' });
  expect(screen.getByText('会話の中身')).toBeVisible();
  const row = (await within(pane).findByRole('button', { name: '家計簿にサブスクとレシートを集める（進行中）' })).parentElement!.parentElement!;
  expect(row.querySelectorAll('i[data-s=run]')).toHaveLength(2);
  fireEvent.click(within(row).getByRole('button', { name: '担当3人' })); flush();
  expect(within(row).getByText('Codex')).toBeInTheDocument();
  expect(within(row).getByText('Gemini')).toBeInTheDocument();
  expect(within(row).queryByText('Gemini Pro')).toBeNull();
  expect(timeline).toHaveBeenLastCalledWith({ hours: 6 });
  press('24時間');
  await waitFor(() => expect(timeline).toHaveBeenLastCalledWith({ hours: 24 }));
  press('10分');
  await waitFor(() => expect(timeline).toHaveBeenLastCalledWith({ hours: 1 }));
  press('家計簿にサブスクとレシートを集める（進行中）');
  expect(navigate).toHaveBeenCalledWith('work', 'ledger');
});

test('閉じたことと選んだ表示を覚え、入口から開き直す', async () => {
  const first = await mount();
  await screen.findByRole('complementary');
  press('ログ');
  expect((await screen.findAllByText('pnpm vitest run')).length).toBeGreaterThan(1);
  press('閉じる');
  expect(screen.queryByRole('complementary')).toBeNull();
  first.unmount();
  const { log } = await mount();
  expect(screen.queryByRole('complementary')).toBeNull();
  press(/^実行中 2件/);
  await screen.findByRole('complementary');
  await waitFor(() => expect(log).toHaveBeenCalled());
  fireEvent.change(await screen.findByLabelText('チャット'), { target: { value: 'clip' } }); flush();
  await waitFor(() => expect(log).toHaveBeenLastCalledWith({ limit: 200, chat_id: 'clip' }));
});

test('幅が足りない所では会話と入れ替え、閉じると会話に戻る', async () => {
  width = 700;
  await mount({ dotsDrawer: 'open' });
  expect(screen.queryByRole('complementary')).toBeNull();
  press(/^実行中 2件/);
  await screen.findByRole('complementary');
  expect(screen.getByText('会話の中身')).not.toBeVisible();
  press('実行中');
  expect(screen.getByRole('heading', { name: '返事待ち 2' })).toBeInTheDocument();
  press('閉じる');
  expect(screen.getByText('会話の中身')).toBeVisible();
});

test('カードやカンバンを開いても欄と選んだ表示を残し、どの画面にも開閉の入口を出す', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const { api } = createFake(), work = createWork('demo', api);
  await work.reload();
  const [route, setRoute] = createSignal<Route>({ section: 'work', id: 'ledger' });
  const page = { get route() { return route(); }, online: true, registerGuard: () => () => {}, navigate: vi.fn(), work } as unknown as ScreenProps;
  render(() => <WorkScreen {...page} />); flush();
  const pane = await screen.findByRole('complementary', { name: '仕事の流れ' });
  press('ログ');
  for (const next of [{ section: 'work', id: 'clip' }, { section: 'work', id: 'new' }]) {
    setRoute(next); flush();
    expect(screen.getByRole('complementary', { name: '仕事の流れ' })).toBe(pane);
    expect(await screen.findByRole('button', { name: /^実行中 2件/ })).toBeVisible();
  }
  setRoute({ section: 'board' }); flush();
  await screen.findByRole('complementary', { name: '仕事の流れ' });
  expect(screen.getByRole('button', { name: 'ログ' })).toHaveAttribute('aria-pressed', 'true');
  press(/^実行中 2件/);
  expect(screen.queryByRole('complementary', { name: '仕事の流れ' })).toBeNull();
  setRoute({ section: 'work', id: 'ledger' }); flush();
  press(/^実行中 2件/);
  await screen.findByRole('complementary', { name: '仕事の流れ' });
});

test('担当の状態が変わったら、すぐ読み直す', async () => {
  const { timeline, work } = await mount();
  await screen.findByRole('button', { name: /^家計簿/ });
  const before = timeline.mock.calls.length, chat = work.chats().find(row => row.id === 'ledger')!;
  work.apply({ type: 'chat.changed', chat: { ...chat, status: 'done', updated_at: new Date().toISOString() } }); flush();
  await waitFor(() => expect(timeline.mock.calls.length).toBeGreaterThan(before));
});
