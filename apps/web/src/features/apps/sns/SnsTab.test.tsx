import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { Route, ScreenProps } from '../../../platform';
import Screen from '../../operations/index';
import { itemState, nextEvent, place, type Event, type Stock } from './sns';
import type { ActionItem } from '../../operations/dots';

const hash = 'a'.repeat(64), content = 'b'.repeat(64);
const owned = { owner_user_id: 'u', project_id: 'p', created_at: '2026-12-01T00:00:00Z' };
const revision = { ...owned, id: 'rev', persona_id: 'c1', version: 2, display_name: '試験チャンネル', content_hash: hash, platforms: ['x'], content_pillars: ['野草'] };
const person = { ...owned, id: 'c1', state: 'active', current_revision: revision, revisions: [revision], revision_history_truncated: false };
const item = { ...owned, id: 'i1', title: '春の野草', brief: '河原で見つけた草を並べる', status: 'draft', version: 1, content_hash: content, persona_revision_id: 'rev',
  input_kind: 'user_authored', objective: null, scheduled_at: null, source_findings: [], source_candidates: [] };
const stock = { id: 'i1', title: item.title, brief: item.brief, brand_name: '試験チャンネル', owner_user_id: 'u', project_id: 'p', content_hash: content, version: 1,
  status: 'draft', stock_status: 'awaiting_adoption', blockers: [], variants: [] };
const routine = { ...owned, id: 'r1', persona_id: 'c1', state: 'draft', enabled: false, next_due_at: null, current_revision: { name: '河原の調査', version: 1, questions: ['何が咲くか'], search_queries: [], objective: '季節を知る' } };

type Mock = (path: string, init: RequestInit) => Response | undefined;
function mount(opening: Route, mock: Mock = () => undefined, autonomous = false) {
  const [route, setRoute] = createSignal(opening);
  const guards = new Set<() => boolean>();
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const path = String(url).split('?')[0]!, own = mock(path, init ?? {});
    if (own) return own;
    if (path.endsWith('/brand-portfolio')) return Response.json({ owner_user_id: 'u', status: 'ready', headquarters_project_id: 'hq', source: { sha256: hash }, brands: [{ project_id: 'p', persona: person }] });
    if (path.endsWith('/media/personas')) return Response.json([person]);
    if (path.endsWith('/characters/c1')) return Response.json(person);
    if (path.endsWith('/media/stock')) return Response.json([stock]);
    if (path.endsWith('/content-items')) return Response.json([item]);
    if (path.endsWith('/content-items/i1')) return Response.json(item);
    if (path.endsWith('/research-routines')) return Response.json([routine]);
    if (path.endsWith('/research-routines/r1')) return Response.json(routine);
    if (path.endsWith('/calendar')) return Response.json({ start: '', end: '', items: [], total: 0, has_more: false });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  const props = () => ({ route: route(), online: true, user: { id: 'u', username: 'u', display_name: 'テスト', role: 'admin', auth_source: 'local' },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: autonomous } },
    registerGuard: (guard: () => boolean) => { guards.add(guard); return () => guards.delete(guard); },
    navigate: (section: string, id?: string, sub?: string) => { if ([...guards].every(guard => guard())) setRoute({ section, ...(id && { id }), ...(sub && { sub }) }); },
  }) as unknown as ScreenProps;
  render(() => <Screen {...props()} />);
  return { route, fetcher };
}
beforeEach(() => localStorage.clear());
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('リンク先の種類を、チャンネル、企画、調査に読み分ける', () => {
  expect(place('c1~profile')).toEqual({ kind: 'channel', id: 'c1', part: 'profile' });
  expect(place('c1~accounts')).toEqual({ kind: 'channel', id: 'c1', part: '' });
  expect(place('item~i1~variants')).toEqual({ kind: 'item', id: 'i1', part: 'variants' });
  expect(place('item~i1~unknown').part).toBe('plan');
  expect(place('research~r1').kind).toBe('research');
  expect(place().id).toBe('');
});

test('企画の状態は、確認待ちや失敗を企画の段階より先に出す', () => {
  const row = { id: 'i1', status: 'draft' as const };
  const action = (status: string, id = 'i1') => ({ id: 'a-' + status, content_item_id: id, status }) as ActionItem;
  expect(itemState(row, stock as unknown as Stock, [])).toMatchObject({ text: '採用待ち', tone: 'wait' });
  expect(itemState(row, undefined, [action('proposed')])).toMatchObject({ text: '確認待ち', action: 'a-proposed' });
  expect(itemState(row, undefined, [action('proposed'), action('failed')])).toMatchObject({ text: '投稿に失敗', action: 'a-failed' });
  expect(itemState(row, undefined, [action('failed', 'other')]).text).toBe('下書き');
  expect(itemState(row, undefined, [action('succeeded')]).text).toBe('投稿済み');
});

test('次の予定は、そのチャンネルのこれから先の最初の1件', () => {
  const event = (at: string, label: string) => ({ id: at, kind: 'publication', starts_at: at, persona_label: label }) as Event;
  const now = Date.parse('2026-12-10T00:00:00Z');
  expect(nextEvent([event('2026-12-12T00:00:00Z', 'A'), event('2026-12-11T00:00:00Z', 'A'), event('2026-12-01T00:00:00Z', 'A'), event('2026-12-10T12:00:00Z', 'B')], 'A', now)?.id).toBe('2026-12-11T00:00:00Z');
  expect(nextEvent([], 'A', now)).toBeUndefined();
});

test('手動のSNS画面でも、チャンネルの予定と企画を開け、窓口や仕事の要求を出さない', async () => {
  const { fetcher } = mount({ section: 'operations', id: 'sns' });
  expect(await screen.findByRole('heading', { name: '試験チャンネル' }, { timeout: 5000 })).toBeInTheDocument();
  await screen.findByText('河原で見つけた草を並べる');
  expect(screen.getByRole('button', { name: /春の野草.*採用待ち/ })).toHaveAttribute('aria-current', 'true');
  expect(screen.queryByRole('button', { name: 'チャット' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'AoiDotsに相談' })).toBeNull();
  expect(fetcher.mock.calls.every(([path]) => String(path).startsWith('/api/operations/'))).toBe(true);
});

test('入力途中で別の企画を開こうとした時は、本人が断れば入力と場所を変えない', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const opening = { section: 'operations', id: 'sns', sub: 'c1~research' };
  const { route } = mount(opening);
  const input = await screen.findByRole('textbox', { name: /調査名/ });
  fireEvent.input(input, { target: { value: '夏の野草' } }); flush();
  fireEvent.click(await screen.findByRole('button', { name: /春の野草/ })); flush();
  expect(confirm).toHaveBeenCalledOnce();
  expect(input).toHaveValue('夏の野草');
  expect(route()).toEqual(opening);
  confirm.mockReturnValue(true);
  fireEvent.click(screen.getByRole('button', { name: /春の野草/ })); flush();
  expect(route().sub).toBe('item~i1');
  await screen.findByText('河原で見つけた草を並べる');
});

test('プロフィールは読み込んだ版に対して変えた項目だけを送る', async () => {
  const sent: unknown[] = [];
  mount({ section: 'operations', id: 'sns', sub: 'c1~profile' }, (path, init) => {
    if (init.method !== 'PATCH' || !path.endsWith('/characters/c1')) return undefined;
    sent.push(JSON.parse(String(init.body)));
    return Response.json(person);
  });
  const save = await screen.findByRole('button', { name: '保存' });
  expect(save).toBeDisabled();
  fireEvent.input(screen.getByRole('textbox', { name: /主要テーマ/ }), { target: { value: '野草\n\n 川魚 ' } }); flush();
  fireEvent.click(save);
  await screen.findByText('保存しました。');
  expect(sent).toEqual([{ content_pillars: ['野草', '川魚'], expected_revision_id: 'rev', expected_revision_version: 2, expected_revision_content_hash: hash }]);
});

test('企画の採用は、表示している版だけを対象にし、確認済みの内容と違えば止める', async () => {
  const sent: unknown[] = [];
  mount({ section: 'operations', id: 'sns', sub: 'item~i1' }, (path, init) => {
    if (!path.endsWith('/stock-adoption')) return undefined;
    sent.push(JSON.parse(String(init.body)));
    return Response.json({ ...owned, id: 'd', content_item_id: 'other', event_type: 'adopt', decision_hash: hash });
  });
  fireEvent.click(await screen.findByRole('button', { name: '企画を採用' }));
  await screen.findByText('採用の記録を確認できませんでした。');
  expect(sent).toEqual([{ action: 'adopt', expected_content_item_hash: content, expected_version: 1 }]);
});

test('前のチャンネル設定で作った企画は、読めるが変えられない', async () => {
  mount({ section: 'operations', id: 'sns', sub: 'item~i1~variants' }, path => path.endsWith('/content-items/i1') ? Response.json({ ...item, persona_revision_id: 'old' }) : undefined);
  await screen.findByText(/前のチャンネル設定で作った企画です/);
  expect(screen.queryByRole('button', { name: '原稿を追加' })).toBeNull();
});

test('調査を開いた時は、そのチャンネルを中央に残して右に条件を出す', async () => {
  mount({ section: 'operations', id: 'sns', sub: 'research~r1' });
  await screen.findByText('何が咲くか');
  await waitFor(() => expect(screen.getAllByRole('heading', { name: '試験チャンネル' })).toHaveLength(1));
  expect(screen.getByRole('heading', { name: '河原の調査' })).toBeInTheDocument();
});

test('投稿数の上限は、制作計画の他の内容を保ったまま新しい版で保存する', async () => {
  const revision = { id: 'pr1', editorial_program_id: 'g1', version: 3, name: '制作計画', objective: '確認する', content_type: 'social_content', cadence: 'manual', target_platforms: ['x'], target_account_refs: [],
    content_pillar: null, required_resources: [], default_creative_recipe_ref: null, default_qa_policy_ref: null, experiment_ref: null, draft_generation_policy: 'human_review', max_publications: null };
  const sent: unknown[] = [];
  mount({ section: 'operations', id: 'sns' }, (path, init) => {
    if (path.endsWith('/editorial-programs')) return Response.json([{ id: 'g1', owner_user_id: 'u', project_id: 'p', persona_id: 'c1', state: 'draft', current_revision: revision }]);
    if (!path.endsWith('/editorial-programs/g1/revisions')) return undefined;
    sent.push(JSON.parse(String(init.body)));
    return Response.json({ ...revision, version: 4, max_publications: 20 });
  });
  const box = await screen.findByLabelText('投稿数の上限');
  expect(box).toHaveValue(null);
  fireEvent.input(box, { target: { value: '20' } }); fireEvent.change(box); flush();
  await waitFor(() => expect(sent).toHaveLength(1));
  const { id: _id, editorial_program_id: _program, version: _version, ...kept } = revision;
  expect(sent[0]).toEqual({ ...kept, expected_version: 3, max_publications: 20 });
});
