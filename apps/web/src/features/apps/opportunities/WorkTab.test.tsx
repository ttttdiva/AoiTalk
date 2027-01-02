import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { Route, ScreenProps } from '../../../platform';
import Screen from '../../operations/index';
import { placeOf, reward, workStage, workState } from './WorkTab';

const work = { id: 'w1', title: '台帳を整える', group: 'new', state: 'adopted', reason: '同じ形の仕事を納品済み', deadline_at: '2027-01-08T15:00:00Z', deadline_passed: false,
  reward_text: '固定報酬制 5,000円〜10,000円', delivery_text: '2027年1月20日', action_id: null };
const waiting = { ...work, id: 'w2', title: '記事を書く', group: 'confirm', state: 'proposed', action_id: 'act1' };
const detail = { id: 'w1', title: work.title, status: 'open', source_text: '顧客台帳40件を整えるお仕事です', source_url: 'https://crowdworks.jp/public/jobs/1', project_id: null, connection_id: 'cn',
  drafts: [], evaluations: [], actions: [], work };

type Mock = (path: string, init: RequestInit, url: string) => Response | undefined;
function mount(opening: Route, mock: Mock = () => undefined) {
  const [route, setRoute] = createSignal(opening);
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url).split('?')[0]!, own = mock(path, init ?? {}, String(url));
    if (own) return own;
    if (path.endsWith('/worklist')) return Response.json({ items: [work, waiting], more: false, passed_count: 5, archived_count: 2 });
    if (path.endsWith('/opportunities/w1')) return Response.json(detail);
    if (path.endsWith('/opportunities/w2')) return Response.json({ ...detail, id: 'w2', title: waiting.title, work: waiting, drafts: [{ id: 'd', version: 1, message: 'はじめまして', offered_price: 8000, currency: 'JPY' }] });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  const props = () => ({ route: route(), online: true, user: { id: 'u', username: 'u', display_name: 'テスト', role: 'admin', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: false } }, registerGuard: () => () => {},
    navigate: (section: string, id?: string, sub?: string) => setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
  }) as unknown as ScreenProps;
  render(() => <Screen {...props()} />);
  return { route, fetcher };
}
beforeEach(() => localStorage.clear());
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('段階と状況は、記録された区分から決まる', () => {
  expect(workStage({ group: 'new', state: 'adopted' })).toEqual([1, 'run']);
  expect(workStage({ group: 'confirm', state: 'proposed' })).toEqual([3, 'wait']);
  expect(workStage({ group: 'reply', state: 'applied' })[0]).toBe(4);
  expect(workStage({ group: 'active', state: 'contract' })[0]).toBe(5);
  expect(workStage({ group: 'passed', state: 'rejected' })[1]).toBeUndefined();
  expect(workState({ state: 'contract' })).toBe('契約中');
  expect(placeOf({ group: 'confirm', state: 'proposed', deadline_passed: true })).toBe('late');
  expect(placeOf({ group: 'confirm', state: 'uncertain', deadline_passed: true })).toBe('confirm');
  expect(reward({ ...work, reward_text: '時間単価制 1,500円' } as never)).toBe('時給 1,500円');
  expect(reward({ ...work, reward_text: null, reward_yen: 8000 } as never)).toBe('8,000円');
});

test('要確認を先に並べ、開いた案件の判断理由と募集文を同じ画面に出す', async () => {
  const { route } = mount({ section: 'operations', id: 'opportunities' });
  expect((await screen.findAllByText('はじめまして')).length).toBeGreaterThan(0);
  expect(screen.getByRole('button', { name: '「確認」で開く' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /台帳を整える/ })); flush();
  expect(route().sub).toBe('w1');
  await screen.findByText('顧客台帳40件を整えるお仕事です');
  expect(screen.getByText('同じ形の仕事を納品済み')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'CrowdWorksで開く ↗' })).toHaveAttribute('href', detail.source_url);
  expect(screen.getByRole('button', { name: '見送り 7件 ›' })).toBeInTheDocument();
});

test('見送りは保管だけを要求し、応募や送信の要求を出さない', async () => {
  const { fetcher } = mount({ section: 'operations', id: 'opportunities', sub: 'w1' }, (path, init) => init.method === 'POST' ? Response.json({ ...detail, status: 'archived' }) : undefined);
  fireEvent.click(await screen.findByRole('button', { name: /^\d+ 見送り$/ }));
  await waitFor(() => expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url))).toEqual(['/api/operations/opportunities/w1/archive']));
});

test('応募文を「確認」に出す時は、選んだ版とサービスだけを送り、違う返事なら止める', async () => {
  const sent: unknown[] = [];
  const drafted = { ...work, state: 'drafted' };
  mount({ section: 'operations', id: 'opportunities', sub: 'w1' }, (path, init) => {
    if (path.endsWith('/opportunities/w1')) return Response.json({ ...detail, work: drafted, drafts: [{ id: 'd1', version: 1, message: '整えます' }] });
    if (path.endsWith('/operations/connections')) return Response.json([{ id: 'cn', display_name: '応募用', provider_key: 'crowdworks', project_id: null }, { id: 'other', display_name: '別の場所', provider_key: 'x', project_id: 'p' }]);
    if (path.endsWith('/operations/actions') && init.method === 'POST') { sent.push(JSON.parse(String(init.body))); return Response.json({ id: 'a', connection_id: 'cn', application_draft_id: 'different' }); }
    return undefined;
  });
  const button = await screen.findByRole('button', { name: '「確認」に出す' });
  expect(screen.queryByRole('option', { name: '別の場所' })).toBeNull();
  fireEvent.click(button);
  await screen.findByText('「確認」に出せたか確かめられませんでした。');
  expect(sent).toEqual([{ connection_id: 'cn', application_draft_id: 'd1', idempotency_key: expect.any(String) }]);
});

test('登録の結果が分からない時は、もう一度登録できないようにする', async () => {
  mount({ section: 'operations', id: 'opportunities', sub: 'new' }, (path, init) => init.method === 'POST' ? Response.json({ detail: '応答なし' }, { status: 503 }) : undefined);
  fireEvent.input(await screen.findByRole('textbox', { name: '案件名' }), { target: { value: '試験' } });
  fireEvent.input(screen.getByRole('textbox', { name: '募集文' }), { target: { value: '本文' } }); flush();
  fireEvent.click(screen.getByRole('button', { name: '案件を登録', current: false }));
  await screen.findByText(/登録できたか確認できませんでした/);
  expect(screen.getByRole('textbox', { name: '案件名' })).toBeDisabled();
});
