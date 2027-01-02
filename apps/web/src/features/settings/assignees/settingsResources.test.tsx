import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../../platform';
import SettingsTab from './SettingsTab';
import { resourceSummary, resourceUnits, unitState, type Resource } from './settingsResources';

/** 架空の構成。実機・実 GPU・本番の記録は使わない。 */
const at = '2027-01-02T07:00:00Z';
const make = (id: string, kind: Resource['kind'], more: Partial<Resource> = {}): Resource =>
  ({ id, kind, name: id, subtitle: '', state: 'free', mode: 'exclusive', paused: false, capacity: null, holders: [], queue: [], last_used: null, specs: {}, ...more });
const cap = (slots_total: number, slots_used: number | null, more: Partial<NonNullable<Resource['capacity']>> = {}) =>
  ({ slots_total, slots_used, vram_total_mb: null, vram_used_mb: null, vram_parts: [], ...more });
const hold = (id: string, title: string, more: Partial<Resource['holders'][number]> = {}): Resource['holders'][number] => ({
  hold_id: id, holder: { kind: 'agent', id: 'a', name: '担当', external_label: null }, card: { id: 'c-' + id, title }, task: null, span: 'step', stale: false, stale_reason: null, subagent: false,
  can_confirm_finished: false, max_hold_seconds: 86400, uses: null, acquired_at: '2027-01-02T06:50:00Z', last_heartbeat_at: '2027-01-02T06:59:30Z', ...more });
const wait = (id: string, title: string, position = 1): Resource['queue'][number] => ({
  request_id: id, waiter: { kind: 'agent', id: 'b', name: '次の担当', external_label: null }, card: { id: 'c-' + id, title }, task: null, subagent: false, position, priority: 0, can_cancel: true,
  aged_priority: false, reason_code: 'held', reason_text: '使用中', needs: null, requested_at: '2027-01-02T06:55:00Z' });

const cpu = make('cpu:local', 'cpu', { name: 'CPU', mode: 'capacity', state: 'in_use', capacity: cap(24, 4), holders: [hold('build', 'ビルド', { uses: { slots: 4, vram_mb: 0 } })], specs: { CPU: '見本の CPU', '使用率': '12%' } });
const ram = make('ram:local', 'ram', { name: 'RAM', mode: 'capacity', state: 'in_use', capacity: cap(65536, 30720), holders: [hold('build', 'ビルド', { uses: { slots: 8192, vram_mb: 0 } })], specs: { RAM: '64.00 GiB', 'RAM 利用可能': '40.00 GiB' } });
/** 持ち主がほかのアプリで GPU を使っていて、AoiTalk の予約は0の時。 */
const gpu = make('gpu:0', 'gpu', { name: '見本の GPU', mode: 'capacity', state: 'in_use', specs: { '使用率': '93%' },
  capacity: cap(1, 0.93, { vram_total_mb: 24576, vram_used_mb: 21504, vram_parts: [{ kind: 'other', label: 'その他の使用', mb: 21504, reusable: false }] }) });
/** 使い終わったことを確かめられず、予約だけが7時間残っている。 */
const browser = make('browser:local', 'browser', { name: '管理 Chromium', mode: 'capacity', state: 'stale', capacity: cap(1, 1), queue: [wait('next', '次の調べ物')],
  holders: [hold('old', '昨夜の調べ物', { stale: true, stale_reason: '返却の確認中', acquired_at: '2027-01-02T00:00:00Z', last_heartbeat_at: '2027-01-02T00:02:00Z' })] });
const desktop = make('desktop:local', 'desktop', { name: 'デスクトップ操作' });
const same = { '同一端末': 'device:192.0.2.1:5555' };
const phones = [
  make('device:192.0.2.1:5555', 'device', { name: 'Sample_Phone', state: 'offline', specs: same }),
  make('device:adb-sample._adb-tls-connect._tcp', 'device', { name: 'Sample_Phone', specs: { ...same, OS: 'Android 17', 'バッテリー': '73%', '種別': '実機' } }),
  // 名前も住所も似ているが、同じ端末だと確かめられていない。
  make('device:192.0.2.1:5556', 'device', { name: 'Sample_Phone', state: 'offline' }),
];
const emulators = [make('device:emulator-5554', 'device', { name: 'sdk_gphone64_x86_64' }), make('device:emulator-5556', 'device', { name: 'sdk_gphone64_x86_64', state: 'offline' })];
const vm = make('vm-1', 'cue_vm', { name: 'Cue', mode: 'capacity', state: 'in_use', capacity: cap(2, 1, { subagent_slots: 3, used_subagent_slots: 0, free_subagent_slots: 3 }), holders: [hold('vm', 'VM の仕事')] });
const all = [browser, cpu, desktop, ...phones, ...emulators, gpu, ram, vm];
const snapshot = (resources: Resource[]) => ({ resources, can_manage: true, generated_at: at, summary: { in_use: 0, free: 0, waiting: 1, stale: 1 } });

function mount(target = 'resources', resources = all) {
  const fetcher = vi.fn<typeof fetch>(async input => {
    const path = String(input).replace(/^https?:\/\/[^/]+/, '').split('?')[0]!;
    if (path === '/api/resources') return Response.json(snapshot(resources));
    if (path === '/api/automations') return Response.json({ automations: [] });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  const [current, setCurrent] = createSignal<string | undefined>(target);
  const props = { get route() { return { section: 'settings', id: 'assignees', sub: current() }; }, online: true, registerGuard: () => () => undefined,
    navigate: vi.fn((section: string, id?: string, sub?: string) => { if (section === 'settings' && id === 'assignees') setCurrent(sub); }),
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: true } }, user: { id: 'u', username: 'u', display_name: 'テスト', role: 'admin', auth_source: 'local' } } as unknown as ScreenProps;
  render(() => <SettingsTab screen={props} />);
  return { current, posts: () => fetcher.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url).replace(/^https?:\/\/[^/]+/, '')) };
}
const area = (name: '本体' | '詳細') => within(screen.getByRole('region', { name }));
const card = (name: RegExp) => area('本体').findByRole('button', { name });
beforeEach(() => { localStorage.clear(); sessionStorage.clear(); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('CPUとメモリは1つ、確かめた同じ端末も1つにし、似ているだけの端末と記録は残す', () => {
  const units = resourceUnits(all);
  expect(units.map(unit => unit.kind)).toEqual(['host', 'gpu', 'browser', 'desktop', 'phone', 'phone', 'emulator', 'emulator', 'vm']);
  expect(units[0]!.rows.map(row => row.id)).toEqual(['cpu:local', 'ram:local']);
  expect(units[4]!.rows.map(row => row.id)).toEqual(['device:192.0.2.1:5555', 'device:adb-sample._adb-tls-connect._tcp']);
  expect(units[4]!.row.id).toBe('device:adb-sample._adb-tls-connect._tcp');
  expect(units[5]!.rows.map(row => row.id)).toEqual(['device:192.0.2.1:5556']);
  expect(units.flatMap(unit => unit.rows)).toHaveLength(all.length);
});

test('状態は、割り当てられるか・使用中か・確かめられないかで分ける', () => {
  const state = (row: Resource) => unitState(resourceUnits([row])[0]!)[0];
  expect(unitState(resourceUnits([cpu, ram])[0]!)[0]).toBe('空きあり');
  expect(unitState(resourceUnits([cpu, { ...ram, paused: true }])[0]!)[0]).toBe('メモリは利用停止中');
  expect(state(gpu)).toBe('AoiTalk以外が使用中');
  expect(state({ ...gpu, capacity: cap(1, 0, { vram_total_mb: 24576, vram_used_mb: 1024 }) })).toBe('空きあり');
  expect(state({ ...gpu, state: 'offline', capacity: cap(1, null, { vram_total_mb: 24576 }) })).toBe('計測待ち');
  expect(state(browser)).toBe('返却の確認待ち');
  expect(state({ ...browser, state: 'offline' })).toBe('返却の確認待ち');
  expect(state({ ...browser, holders: [{ ...browser.holders[0]!, stale_reason: '応答なしまたは期限切れ' }] })).toBe('応答を確認できません');
  expect(state(desktop)).toBe('空き');
  expect(state(vm)).toBe('空きあり');
  expect(resourceSummary(snapshot(all))).toBe('使用中2 · 待ち1 · 応答なし1');
});

test('GPUは実測の空きをGiBで出し、ほかのアプリの負荷を割り当て枠に数えない', async () => {
  mount('resources~gpu:0');
  const button = await card(/^見本の GPU/);
  expect(button).toHaveTextContent('空き 3.0 / 24.0 GiB');
  expect(button).toHaveTextContent('使用 93%');
  expect(button).toHaveTextContent('割り当て 0 / 1枠');
  const pane = area('詳細');
  expect(pane.getByRole('progressbar', { name: 'GPU' })).toHaveAttribute('value', '0');
  pane.getByText('21.0 GiB');
  pane.getByText('AoiTalk以外で使われています。');
});

test('残った予約は使用時間として見せず、最後の応答と待機中の仕事を出す', async () => {
  const { posts } = mount('resources~browser:local');
  const button = await card(/^専用ブラウザ/);
  expect(button).toHaveTextContent('予約 昨夜の調べ物');
  expect(button).toHaveTextContent('最後の応答から6時間58分');
  expect(button).toHaveTextContent('待機1件 次の調べ物');
  const pane = area('詳細');
  pane.getByText('返却の確認中 · 最後の応答から6時間58分');
  pane.getByText(/^予約から7時間0分/);
  expect(pane.queryByText(/^使用7時間/)).toBeNull();
  expect(posts()).toEqual([]);
});

test('CPUとメモリを両方予約した仕事は1件にまとめ、止める時は両方を止める', async () => {
  const { posts } = mount();
  const button = await card(/^CPU・メモリ/);
  expect(button).toHaveAttribute('aria-current', 'true');
  expect(button).toHaveTextContent('空き 40.0 / 64.0 GiB');
  const pane = area('詳細');
  expect(pane.getAllByText('ビルド')).toHaveLength(1);
  pane.getByText(/CPU 4枠、メモリ 8\.0 GiB/);
  fireEvent.click(pane.getByRole('switch', { name: '新規割り当て' })); flush();
  await waitFor(() => expect(posts()).toEqual(['/api/resources/cpu%3Alocal/pause', '/api/resources/ram%3Alocal/pause']));
});

test('以前の接続先のリンクからも、まとめた端末と全部の記録を開ける', async () => {
  mount('resources~device:192.0.2.1:5555');
  await waitFor(() => expect(area('詳細').getByText('接続先の記録')).toBeInTheDocument());
  const pane = area('詳細');
  for (const row of phones.slice(0, 2)) expect(pane.getAllByText(row.id.replace('device:', '')).length).toBeGreaterThan(0);
  expect(pane.queryByText('192.0.2.1:5556')).toBeNull();
  expect(await card(/^Sample Phone.*Android 17 · 73% · 接続先2件/)).toHaveAttribute('aria-current', 'true');
});
