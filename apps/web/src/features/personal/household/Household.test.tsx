import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from '../index';
import {
  byWeekday, group, noMethod, recurringTotals, shopName, timeline, top, totals,
  type Board, type Entry, type Recurring, type Source,
} from './stats';

const ok = (body: unknown, status = 200) => Response.json(body, { status });

const sampleEntry = (over: Partial<Entry> = {}): Entry => ({
  id: 'e1',
  title: 'ディスプレイ',
  date: '2026-11-10',
  amount: 42000,
  kind: '支出',
  category: '家電・家具・PC',
  merchant: 'ヨドバシ 新宿店',
  payment_method: 'クレジットカード',
  memo: '',
  related_node_id: 'src-1',
  receipts: [],
  origin: 'purchase',
  date_precision: '日',
  item_type: 'モニター',
  ...over,
});

const sampleRecurring = (over: Partial<Recurring> = {}): Recurring => ({
  id: 'r1',
  name: '動画配信',
  group: 'サブスク',
  monthly: 1490,
  next_on: null,
  payment_method: '',
  status: '利用中',
  contract: '',
  condition: '',
  kind: 'recurring',
  ...over,
});

const sampleSource = (over: Partial<Source> = {}): Source => ({
  id: 'src-1',
  title: 'ディスプレイ',
  kind: 'purchase',
  group: 'PC構成',
  item_type: 'モニター',
  date: '2026-11-10',
  date_precision: '日',
  amount: 42000,
  raw_amount: '42,000円',
  category: '家電・家具・PC',
  merchant: 'ヨドバシ',
  payment_method: 'クレジットカード',
  quantity: 1,
  state: 'linked',
  entry_id: 'e1',
  duplicate_of: null,
  missing: [],
  ...over,
});

const makeBoard = (over: Partial<Board> = {}): Board => ({
  today: '2026-12-26',
  entries: [
    sampleEntry(),
    sampleEntry({
      id: 'e2',
      title: 'キーボード',
      date: '2026-11-01',
      amount: 18000,
      merchant: 'Amazon',
      payment_method: '',
      date_precision: '月',
      related_node_id: 'src-2',
    }),
    sampleEntry({
      id: 'e3',
      title: 'カフェ',
      date: '2025-10-05',
      amount: 1200,
      category: '食費',
      merchant: 'カフェ 渋谷店',
      payment_method: 'QR決済',
      origin: 'receipt',
      related_node_id: 'src-3',
    }),
  ],
  recurring: [
    sampleRecurring(),
    sampleRecurring({ id: 'r2', name: '旧回線', monthly: 5000, status: '解約済み' }),
  ],
  sources: [sampleSource()],
  budgets: [],
  ...over,
});

function mountFinance(handler: (url: string, init: RequestInit) => Response | Promise<Response>) {
  const fetcher = vi.fn<typeof fetch>(async (url, init) => handler(String(url), init ?? {}));
  vi.stubGlobal('fetch', fetcher);
  const navigate = vi.fn();
  const user = { id: 'u1', role: 'user', display_name: '本人', username: 'owner', auth_source: 'local' };
  render(() => (
    <Screen
      route={{ section: 'personal', id: 'finance' }}
      user={user}
      capabilities={{ profile: 'personal', features: {} }}
      navigate={navigate}
      registerGuard={() => () => {}}
      online
    />
  ));
  return { fetcher, navigate };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('すべての統計の合計が表の合計と一致し、月精度の明細は日別・曜日別から外す', () => {
  const board = makeBoard();
  const entries = board.entries;
  const sum = totals(entries);
  expect(sum).toEqual({ income: 0, expense: 61200, balance: -61200, count: 3 });

  const sumOf = (rows: readonly { amount: number }[]) => rows.reduce((acc, row) => acc + row.amount, 0);
  expect(sumOf(group(entries, row => row.category))).toBe(sum.expense);
  expect(sumOf(top(group(entries, row => shopName(row.merchant)), 2))).toBe(sum.expense);
  expect(sumOf(group(entries, row => row.payment_method || noMethod))).toBe(sum.expense);

  const byYear = timeline(entries, 'all');
  expect(byYear.buckets.reduce((acc, row) => acc + row.expense, 0) + byYear.undated).toBe(sum.expense);

  const nov = entries.filter(row => row.date.startsWith('2026-11'));
  const byDay = timeline(nov, '2026-11');
  expect(byDay.undated).toBe(18000);
  expect(byDay.buckets.reduce((acc, row) => acc + row.expense, 0) + byDay.undated).toBe(totals(nov).expense);

  // 曜日別は日精度の明細(42,000 + 1,200)だけを集計する
  expect(sumOf(byWeekday(entries))).toBe(43200);

  // 定期支出は利用中だけを集計し、支出合計へ足さない
  expect(recurringTotals(board.recurring).monthly).toBe(1490);
  expect(recurringTotals(board.recurring).yearly).toBe(17880);
});

test('未取込の記録がある時は自動で集約してから表示し、0件表示にしない', async () => {
  let synced = false;
  const { fetcher } = mountFinance((url, init) => {
    if (url.endsWith('/ledger/dashboard')) {
      return ok(synced ? makeBoard() : makeBoard({
        entries: [],
        sources: [sampleSource({ state: 'new', entry_id: null })],
      }));
    }
    if (url.endsWith('/ledger/sync') && init.method === 'POST') {
      synced = true;
      return ok({ created: 3, skipped_existing: 0, skipped_duplicate: 0, skipped_removed: 0, missing: 0 });
    }
    return ok({}, 404);
  });

  const tableSection = await screen.findByRole('region', { name: '明細' });
  expect(within(tableSection).getByText('3件')).toBeInTheDocument();
  expect(within(tableSection).getByText('¥61,200')).toBeInTheDocument();
  expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith('/ledger/sync') && init?.method === 'POST')).toBe(true);
});

test('明細と定期支出はその場編集で自動保存される', async () => {
  const patches: { url: string; body: Record<string, unknown> }[] = [];
  const board = makeBoard();
  mountFinance((url, init) => {
    if (url.endsWith('/ledger/dashboard')) return ok(board);
    if (url.includes('/ledger/entries/e1') && init.method === 'PATCH') {
      const body = JSON.parse(String(init.body));
      patches.push({ url, body });
      return ok({ entry: { ...board.entries[0]!, ...body } });
    }
    if (url.includes('/ledger/recurring/r1') && init.method === 'PATCH') {
      const body = JSON.parse(String(init.body));
      patches.push({ url, body });
      return ok({ ...board.recurring[0]!, ...body });
    }
    return ok({}, 404);
  });

  const tableSection = await screen.findByRole('region', { name: '明細' });
  const titleInput = within(tableSection).getAllByLabelText('内容')[0] as HTMLInputElement;
  fireEvent.change(titleInput, { target: { value: '4Kディスプレイ' } });
  flush();

  const recurringSection = screen.getByRole('region', { name: '定期支出' });
  const monthlyInput = within(recurringSection).getAllByLabelText('月額')[0] as HTMLInputElement;
  fireEvent.change(monthlyInput, { target: { value: '1980' } });
  flush();

  await waitFor(() => expect(patches).toHaveLength(2));
  expect(patches[0]).toEqual({ url: expect.stringContaining('/ledger/entries/e1'), body: { title: '4Kディスプレイ' } });
  expect(patches[1]).toEqual({ url: expect.stringContaining('/ledger/recurring/r1'), body: { monthly: 1980 } });
});

test('足りない記録に金額を入れると原本ID付きで明細へ登録される', async () => {
  const posted: Record<string, unknown>[] = [];
  const missingSource = sampleSource({
    id: 'src-missing',
    title: 'USBハブ',
    date: '2026-12-01',
    amount: null,
    raw_amount: '',
    state: 'missing',
    entry_id: null,
  });
  mountFinance((url, init) => {
    if (url.endsWith('/ledger/dashboard')) return ok(makeBoard({ sources: [sampleSource(), missingSource] }));
    if (url.endsWith('/ledger/entries') && init.method === 'POST') {
      const body = JSON.parse(String(init.body));
      posted.push(body);
      return ok({ entry: { ...body, id: 'e-new', receipts: [] } });
    }
    return ok({}, 404);
  });

  const amountInput = await screen.findByLabelText('USBハブの金額');
  fireEvent.change(amountInput, { target: { value: '3500' } });
  flush();

  await waitFor(() => expect(posted).toHaveLength(1));
  expect(posted[0]).toMatchObject({
    title: 'USBハブ',
    date: '2026-12-01',
    amount: 3500,
    related_node_id: 'src-missing',
    dedupe_key: 'source:src-missing',
  });
  const tableSection = screen.getByRole('region', { name: '明細' });
  await waitFor(() => expect(within(tableSection).getByText('4件')).toBeInTheDocument());
  expect(within(tableSection).getByText('¥64,700')).toBeInTheDocument();
});

test('新しい明細の追加は応答喪失で原稿を保持し、再試行時に同じ重複防止キーを送る', async () => {
  const keys: string[] = [];
  mountFinance((url, init) => {
    if (url.endsWith('/ledger/dashboard')) return ok(makeBoard({ entries: [] }));
    if (url.endsWith('/ledger/entries') && init.method === 'POST') {
      const body = JSON.parse(String(init.body));
      keys.push(body.dedupe_key);
      if (keys.length === 1) return ok({ detail: '確認中' }, 503);
      return ok({ entry: { ...body, id: 'e-added', receipts: [] } });
    }
    return ok({}, 404);
  });

  const addBtn = await screen.findByRole('button', { name: '明細を追加' });
  fireEvent.click(addBtn);
  flush();

  fireEvent.input(screen.getByLabelText('新しい明細の内容'), { target: { value: '試験用' } });
  flush();
  fireEvent.change(screen.getByLabelText('新しい明細の金額'), { target: { value: '120' } });
  flush();

  const submitBtn = screen.getByRole('button', { name: '追加' });
  fireEvent.click(submitBtn);
  flush();

  await screen.findByRole('alert');
  expect(screen.getByLabelText('新しい明細の内容')).toHaveValue('試験用');

  fireEvent.click(submitBtn);
  flush();

  await waitFor(() => expect(keys).toHaveLength(2));
  expect(keys[0]).toBeTruthy();
  expect(keys[0]).toBe(keys[1]);
  const tableSection = screen.getByRole('region', { name: '明細' });
  await waitFor(() => expect(within(tableSection).getByText('¥120')).toBeInTheDocument());
});
