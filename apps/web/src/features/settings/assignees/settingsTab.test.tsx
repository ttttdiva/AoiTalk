import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../../platform';
import type { Automation, Schema } from '../../operations/domain';
import { pendingExecution, manualExecutionKey } from './manualExecution';
import SettingsTab from './SettingsTab';

type Handler = (path: string, init: RequestInit, url: string) => Response | Promise<Response> | undefined;
const body = (init?: RequestInit) => JSON.parse(String(init?.body ?? 'null'));
const conflict = () => Response.json({ detail: '版が違います' }, { status: 409 });

const role = { efforts: {}, banned: [], reserve: [] };
const roles = Object.fromEntries(['desk', 'coding', 'research', 'worker', 'design', 'review', 'secretary', 'librarian'].map(id =>
  [id, ['coding', 'research', 'worker', 'review'].includes(id) ? role : { ...role, minimum: 80 }]));
const catalog = { opus: { label: 'Opus', score: 90, input_usd_per_1m: null, output_usd_per_1m: null }, sol: { label: 'Sol', score: 80, input_usd_per_1m: null, output_usd_per_1m: null } };
const team = {
  disabled_models: [], model_catalog: catalog,
  model_selection: { version: 2, roles, role_order: {} },
  model_ledger: [{ id: 'a', model_id: 'opus', executor: 'claude_code', label: 'Opus', route: { provider: 'claude_code' }, cost_tier: 'subscription' },
    { id: 'b', model_id: 'sol', executor: 'codex', label: 'Sol', route: { provider: 'codex' }, cost_tier: 'subscription' }],
  model_job_harness_scope_groups: [{ id: 'claude_code', label: 'Claude Code', ledger_ids: ['a'] }],
  auto_routes: Object.fromEntries(Object.keys(roles).map(id => [id, { standard: [{ ledger_id: 'a', model_id: 'opus', selection_reason: 'automatic' }, { ledger_id: 'b', model_id: 'sol', selection_reason: 'automatic' }] }])),
};
const plane = { can_update: true, mode: 'cloud', paused_harnesses: [], models: [], roles: [], configured_model_id: null, model_id: null, cloud_fallback: true, keep_warm: false,
  concurrency: 1, adult_routing_enabled: false, runtime: { state: 'idle', active: 0, queued: 0 } };
const prompts = (text = '元の文') => ({ can_update: true, prompts: [{ role: 'desk', text, built_in: '元の文', customized: text !== '元の文' }] });
const automation: Automation = {
  id: 'a', name: '毎週の日記', goal: '見出しを提案する', enabled: true, execution_mode: 'card', missed_policy: 'skip', overlap_policy: 'wait', notify: 'failure', agent_id: null, steps: [],
  trigger: { kind: 'schedule', mode: 'weekly', weekdays: [0, 3], time: '18:00', timezone: 'Asia/Tokyo' },
};
const hold = { hold_id: 'h', holder: { kind: 'agent', id: 'editor', name: '編集担当' }, span: 'session', stale: false, acquired_at: '2026-12-22T00:00:00Z', last_heartbeat_at: '2026-12-22T00:00:00Z' };
const gpu = { id: 'gpu', kind: 'gpu', name: '画像用GPU', subtitle: '', state: 'in_use', mode: 'exclusive', holders: [hold], queue: [], specs: {} };
const crowdworks = { id: 'cw', provider_key: 'crowdworks', display_name: 'CrowdWorks', auth_status: 'browser_session', remote_account_ref: 'worker', project_id: null, version: 1 };
const hash = 'a'.repeat(64), own = { owner_user_id: 'u', project_id: 'p' };
const account = { ...own, id: 'x1', persona_id: 'person', connection_id: 'linked', account_ref: '@sample', platform: 'x', status: 'active', remote_url: null, account_type: 'profile',
  current_revision: { ...own, id: 'r', version: 2, display_name: '見本', platform_account_id: 'x1', content_hash: hash } };
const person = { ...own, id: 'person', state: 'active', current_revision: { ...own, id: 'pr', persona_id: 'person', content_hash: hash, display_name: 'チャンネル' } };
const credential = { ...own, id: 'c', connection_id: 'linked', platform_account_id: 'x1', platform: 'x', account_ref: '@sample', connection_type: 'cookie_export', status: 'verified', revision: 3,
  last_verified_at: null, capabilities: { identity: 'available', publish: 'available', media: 'unknown', analytics: 'unknown' } };

function mount(target: string | undefined, handler: Handler = () => undefined, { user = 'admin', auto = true }: { user?: string; auto?: boolean } = {}) {
  const fetcher = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input).replace(/^https?:\/\/[^/]+/, ''), path = url.split('?')[0]!;
    const given = await handler(path, init ?? {}, url);
    if (given) return given;
    if (url === '/api/settings?section=models') return Response.json({ settings: { job_team: team } });
    if (path === '/api/settings') return Response.json({ success: true });
    if (path === '/api/aoidots/control-plane') return Response.json(plane);
    if (path === '/api/aoidots/nsfw-models') return Response.json({ can_update: true, local_models: [], local_model_id: null });
    if (path === '/api/aoidots/kanban') return Response.json({ can_update: true, paused: false, max_concurrent: 3, max_concurrent_limit: 10, ...(init?.body ? body(init) : {}) });
    if (path === '/api/aoidots/skills') return Response.json({ can_update: true, learning: true, skills: [], removed: [] });
    if (path === '/api/aoidots/role-prompts') return Response.json(prompts());
    if (path === '/api/model-priorities') return Response.json({ rules: [] });
    if (path === '/api/automations') return Response.json({ automations: [automation] });
    if (path === '/api/automations/a/history') return Response.json({ runs: [] });
    if (path === '/api/resources') return Response.json({ resources: [gpu], summary: { free: 0, in_use: 1, stale: 0, waiting: 0 }, generated_at: '2026-12-22T01:00:00Z', can_manage: user === 'admin' });
    if (path === '/api/agents') return Response.json({ agents: [] });
    if (path === '/api/projects') return Response.json({ projects: [{ id: 'p', name: '見本の計画' }] });
    if (path.endsWith('/operations/connections')) return Response.json([crowdworks, { ...crowdworks, id: 'linked', provider_key: 'x', display_name: '隠れる連携' }]);
    if (path.endsWith('/media/platform-accounts')) return Response.json([account]);
    if (path.endsWith('/media/personas')) return Response.json([person]);
    if (path.endsWith('/platform-accounts/x1/credential')) return Response.json(credential);
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetcher);
  const [current, setCurrent] = createSignal(target);
  const guards = new Set<() => boolean>();
  const props = { get route() { return { section: 'settings', id: 'assignees', sub: current() }; },
    navigate: vi.fn((section: string, id?: string, sub?: string) => { if (section === 'settings' && id === 'assignees') open(section, sub); }), online: true, registerGuard(guard: () => boolean) { guards.add(guard); return () => { guards.delete(guard); }; },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: auto } }, user: { id: 'u', username: 'u', display_name: 'テスト', role: user, auth_source: 'local' } } as unknown as ScreenProps;
  const open = vi.fn((_tab: string, id?: string) => { if ([...guards].every(guard => guard())) setCurrent(id); });
  render(() => <SettingsTab screen={props} />);
  const sent = (method = 'PATCH') => fetcher.mock.calls.filter(([, init]) => init?.method === method).map(([url, init]) => [String(url), init?.body instanceof FormData ? init.body : body(init)] as const);
  return { fetcher, current, open, props, sent };
}
const area = (name: '一覧' | '本体' | '詳細') => within(screen.getByRole('region', { name }));
const click = (at: ReturnType<typeof area>, name: string | RegExp) => { fireEvent.click(at.getByRole('button', { name })); flush(); };
const type = (at: ReturnType<typeof area>, name: string | RegExp, value: string) => { fireEvent.input(at.getByLabelText(name), { target: { value } }); flush(); };
beforeEach(() => { localStorage.clear(); sessionStorage.clear(); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('左に8項目と今の状態を並べ、手動の環境と一般の利用者には使える項目だけを出す', async () => {
  const { fetcher } = mount(undefined);
  await area('一覧').findByText('有効2 · 無効0');
  expect(area('一覧').getAllByRole('button').map(row => row.querySelector('strong')?.textContent)).toEqual(['担当の選び方', 'プロバイダー', '利用モデル', '学んだスキル', '自動化', 'リソース', '外部連携', '詳細設定']);
  await area('一覧').findByText('すべて有効');
  await area('一覧').findByText('使用中1 · 待ち0 · 応答なし0');
  await area('一覧').findByText('2件');
  expect(fetcher.mock.calls.every(([, init]) => !init?.method)).toBe(true);
});
test('手動の環境では、モデルの設定を読まない', async () => {
  const { fetcher } = mount('selection', undefined, { auto: false });
  expect(area('一覧').getAllByRole('button').map(row => row.querySelector('strong')?.textContent)).toEqual(['自動化', 'リソース', '外部連携']);
  await area('詳細').findByText('閲覧のみ');
  expect(fetcher.mock.calls.some(([url]) => /control-plane|section=models/.test(String(url)))).toBe(false);
});
test('管理者でない利用者には、モデルの保存済みの設定を取得させない', async () => {
  const { fetcher } = mount('providers', undefined, { user: 'user' });
  await area('本体').findByText('管理者専用');
  expect(fetcher.mock.calls.some(([url]) => /section=models|model-priorities|nsfw/.test(String(url)))).toBe(false);
});

test('スコアは保存済みの全体を期待値にして1件だけ変え、衝突したら保存済みの値に戻す', async () => {
  let fail = false;
  const { sent } = mount('selection', (path, init) => path === '/api/settings' && init.method === 'PATCH' && fail ? conflict() : undefined);
  const score = await area('本体').findByLabelText('Opusのスコア');
  const set = (value: string) => { fireEvent.input(score, { target: { value } }); fireEvent.change(score); flush(); };
  set('70');
  await waitFor(() => expect(sent()).toHaveLength(1));
  expect(sent()[0]![1]).toEqual({ key: 'agent_jobs.model_catalog', persist: true, value: { expected: catalog, settings: { ...catalog, opus: { ...catalog.opus, score: 70 } } } });
  fail = true;
  set('60');
  await screen.findAllByText('版が違います');
  await waitFor(() => expect(area('本体').getByLabelText('Opusのスコア')).toHaveValue(90));
});
test('観測中のスコアは一覧と詳細で同じ値を表示し、別モデルの点数を上書きしない', async () => {
  const data = { ...team, model_ledger: [{ ...team.model_ledger[0], observed_model_id: 'sol', score: 80 }] };
  const { sent } = mount('selection~model:opus', (_path, _init, url) =>
    url === '/api/settings?section=models' ? Response.json({ settings: { job_team: data } }) : undefined);
  for (const field of [await area('本体').findByLabelText('Opusのスコア'), await area('詳細').findByLabelText('スコア')]) {
    expect(field).toHaveValue(80);
    expect(field).toBeDisabled();
  }
  expect(sent()).toHaveLength(0);
});

test('料金編集は開いた時の台帳で照合し、競合しても入力を残す', async () => {
  const { sent } = mount('selection~model:opus', (path, init) =>
    path === '/api/settings' && init.method === 'PATCH' ? conflict() : undefined);
  const pane = area('詳細');
  fireEvent.click(await pane.findByRole('button', { name: '料金と確認日を編集' })); flush();
  type(pane, /入力の料金/, '3.5');
  click(pane, '保存');
  await pane.findByText('版が違います');
  expect(pane.getByLabelText(/入力の料金/)).toHaveValue(3.5);
  expect(sent()[0]![1].value).toEqual({ expected: catalog, settings: { ...catalog, opus: { ...catalog.opus, input_usd_per_1m: 3.5 } } });
});

test('役割は使うものだけを並べ、右側は最初に会話を出して、閉じるとそこへ戻る', async () => {
  const { current } = mount('selection');
  await area('詳細').findByRole('heading', { name: '会話' });
  expect(area('詳細').queryByRole('button', { name: '閉じる' })).toBeNull();
  const rank = await area('詳細').findByText('選出順位');
  expect(rank.parentElement!.querySelectorAll('[data-reorder-index]')).toHaveLength(2);
  expect(area('詳細').queryByRole('button', { name: /上へ|下へ/ })).toBeNull();
  expect(area('詳細').queryByLabelText(/の扱い$/)).toBeNull();
  expect(area('本体').getByRole('switch', { name: 'NSFWモデルを使う' })).not.toBeChecked();
  await area('本体').findByRole('button', { name: /^秘書/ });
  expect(area('本体').queryByText(/統括|設計|窓口|外部担当/)).toBeNull();
  click(area('本体'), /^秘書/);
  await area('詳細').findByRole('heading', { name: '秘書' });
  expect(current()).toBe('selection~secretary');
  click(area('詳細'), '閉じる');
  await area('詳細').findByRole('heading', { name: '会話' });
  expect(current()).toBe('selection');
});
test('担当のモデルに要るスコアは難易度で決まり、役割ごとの欄は会話・計画・秘書・司書だけに出す', async () => {
  const routes = (needed: number) => [{ ledger_id: 'a', model_id: 'opus', selection_reason: 'automatic', quality_target: needed }];
  const levels = { light: routes(60), standard: routes(70), hard: routes(80) };
  const { open } = mount('selection~coding', path => path === '/api/settings' ? Response.json({ settings: { job_team: { ...team, auto_routes: Object.fromEntries(Object.keys(roles).map(id => [id, levels])) } } }) : undefined);
  for (const id of ['coding', 'research', 'worker', 'review']) {
    open('assignees', 'selection~' + id); flush();
    await area('詳細').findByText('最低スコア 70');
    expect(area('詳細').queryByLabelText('最低スコア')).toBeNull();
  }
  click(area('詳細'), '高難度');
  await area('詳細').findByText('最低スコア 80');
  for (const id of ['desk', 'design', 'secretary', 'librarian']) {
    open('assignees', 'selection~' + id); flush();
    expect(await area('詳細').findByLabelText('最低スコア')).toHaveValue(80);
  }
});
test('プロンプトは読んだ文を添えて保存し、衝突したら書いた文を残す。元の文は空にして保存する', async () => {
  let saved = '元の文', fail = true;
  const { sent } = mount('selection~desk', (path, init) => {
    if (path !== '/api/aoidots/role-prompts') return undefined;
    if (init.method) { if (fail) { fail = false; return conflict(); } saved = body(init).text || '元の文'; }
    return Response.json(prompts(saved));
  });
  const pane = area('詳細');
  click(pane, (await pane.findByRole('button', { name: 'プロンプトを編集' })).textContent!);
  type(pane, 'プロンプト', '書き直した文'); click(pane, '保存');
  await pane.findByText(/別の画面でプロンプトが変わりました/);
  expect(pane.getByLabelText('プロンプト')).toHaveValue('書き直した文');
  click(pane, '保存');
  await pane.findByText('書き直した文', { selector: 'p' });
  click(pane, 'プロンプトを編集'); click(pane, '初期の文に戻す'); click(pane, '保存');
  await pane.findByText('元の文', { selector: 'p' });
  expect(sent().map(([, value]) => value)).toEqual([{ role: 'desk', text: '書き直した文', expected: '元の文' }, { role: 'desk', text: '書き直した文', expected: '元の文' }, { role: 'desk', text: '', expected: '書き直した文' }]);
});
test('経路は個別に停止し、モデルは強度と経路をまとめて切り替える', async () => {
  const data = { ...team, disabled_models: ['sol'], model_ledger: [...team.model_ledger,
    { ...team.model_ledger[0], id: 'a2', route: { provider: 'claude_code', effort: 'xhigh' } },
    { ...team.model_ledger[0], id: 'a3', executor: 'codex', route: { provider: 'codex' } }] };
  const { sent, open } = mount('providers', (path, init, url) => {
    if (url === '/api/settings?section=models') return Response.json({ settings: { job_team: data } });
    if (path.endsWith('/control-plane') && init.method === 'PATCH') return Response.json({ ...plane, ...body(init) });
  });
  fireEvent.click(await area('本体').findByRole('switch', { name: 'Codexを有効にする' })); flush();
  await waitFor(() => expect(sent()).toEqual([['/api/aoidots/control-plane', { paused_harnesses: ['codex'] }]]));
  open('settings', 'models'); flush();
  const list = area('本体');
  expect(await list.findAllByRole('switch', { name: /を有効にする$/ })).toHaveLength(2);
  expect(list.getByRole('switch', { name: 'Solを有効にする' })).not.toBeChecked();
  fireEvent.click(list.getByRole('switch', { name: 'Opusを有効にする' })); flush();
  await waitFor(() => expect(sent()).toHaveLength(2));
  expect(sent()[1]![1]).toEqual({ key: 'agent_jobs.team', persist: true, value: { disabled_models: ['sol', 'opus'], expected_disabled_models: ['sol'] } });
});

test('一覧の温存は有効とは別のスイッチで、モデルごとに1つだけ出し、右側と同じ値を変える', async () => {
  const { sent, open } = mount('providers~claude_code', (path, init) => path === '/api/settings' && init.method === 'PATCH' ? Response.json({ success: true }) : undefined);
  const list = area('本体');
  await list.findByRole('switch', { name: 'Claude Codeを温存する' });
  expect(list.getAllByRole('switch', { name: /を温存する$/ }).length).toBeLessThan(list.getAllByRole('switch', { name: /を有効にする$/ }).length);
  fireEvent.click(list.getByRole('switch', { name: 'Claude Codeを温存する' })); flush();
  await waitFor(() => expect(area('詳細').getByRole('switch', { name: '温存' })).toBeChecked());
  await waitFor(() => expect(sent()).toHaveLength(1));
  open('settings', 'models'); flush();
  expect(await list.findAllByRole('switch', { name: 'Solを温存する' })).toHaveLength(1);
});

test('Museのサインインは右側から始めて、やめられる。ほかの提供元には出さない', async () => {
  let status = 'sign_in_required';
  const { sent, open } = mount('providers~muse', (path, init) => {
    if (path !== '/api/settings/remote-targets/muse/sign-in') return undefined;
    if (init.method) status = init.method === 'POST' ? 'signing_in' : 'sign_in_required';
    return Response.json({ status, checked_at: null, message: '' });
  });
  const pane = area('詳細');
  await pane.findByText('サインインが必要です');
  click(pane, 'Museにサインイン');
  await pane.findByText('サインインを待っています');
  click(pane, 'やめる');
  await pane.findByRole('button', { name: 'Museにサインイン' });
  expect([sent('POST').length, sent('DELETE').length]).toEqual([1, 1]);
  open('settings', 'providers~claude_code'); flush();
  await pane.findByRole('switch', { name: '温存' });
  expect(pane.queryByRole('button', { name: 'Museにサインイン' })).toBeNull();
});
test('GPT dotsの接続先は形を確かめて保存し、接続の結果をその場に出す', async () => {
  const { sent } = mount('providers~gpt_dots', (path, init) => {
    if (path === '/api/aoidots/gpt-dots') return Response.json({ can_update: true, target: 'D1', bot_id: 'B1' });
    return path === '/api/settings' && init.method && body(init).key === 'gpt_dots.test' ? Response.json({ ok: false, message: 'Slack に接続できませんでした。' }) : undefined;
  });
  const pane = area('詳細');
  const set = (name: string, value: string) => { const input = pane.getByLabelText(name); fireEvent.input(input, { target: { value } }); fireEvent.change(input); flush(); };
  await pane.findByLabelText('Bot ID');
  set('Bot ID', 'まちがい');
  expect(pane.getByLabelText('Bot ID')).toHaveValue('B1');
  set('宛先のメンバーIDまたはDM ID', 'U234');
  await waitFor(() => expect(sent()).toEqual([['/api/settings', { key: 'gpt_dots.target', value: 'U234', persist: true }]]));
  await waitFor(() => expect(pane.getByRole('button', { name: '接続を確かめる' })).toBeEnabled());
  click(pane, '接続を確かめる');
  await pane.findByText('Slack に接続できませんでした。');
});
test('同時に動ける担当の人数を担当の選び方で保存する', async () => {
  const { sent } = mount('selection');
  const count = await area('本体').findByLabelText('同時に動ける担当の人数');
  expect(count).toHaveValue('3');
  expect(within(count).getAllByRole('option')).toHaveLength(10);
  expect(area('本体').queryByText(/自動着手|会話で使う/)).toBeNull();
  fireEvent.change(count, { target: { value: '5' } }); flush();
  await waitFor(() => expect(sent()).toEqual([['/api/aoidots/kanban', { max_concurrent: 5 }]]));
});

test('人数の保存に失敗したら保存済みの数を表示し、同じ値でやり直せる', async () => {
  let fail = true;
  const { sent } = mount('selection', (path, init) => path.endsWith('/kanban') && init.method && fail
    ? Response.json({ detail: '人数を変更できませんでした' }, { status: 503 }) : undefined);
  const count = await area('本体').findByLabelText('同時に動ける担当の人数');
  const change = () => { fireEvent.change(count, { target: { value: '6' } }); flush(); };
  change();
  await area('本体').findByText('人数を変更できませんでした');
  await waitFor(() => expect(count).toHaveValue('3'));
  fail = false;
  change();
  await waitFor(() => expect(sent()).toHaveLength(2));
  expect(count).toHaveValue('6');
});

test('詳細をEscで閉じ、一覧を矢印で移動できる', async () => {
  const { current } = mount('selection~secretary');
  const back = await area('詳細').findByRole('button', { name: '閉じる' });
  fireEvent.keyDown(back, { key: 'Escape', isComposing: true }); flush();
  expect(current()).toBe('selection~secretary');
  fireEvent.keyDown(back, { key: 'Escape' }); flush();
  expect(current()).toBe('selection');
  const rows = area('一覧').getAllByRole('button');
  fireEvent.keyDown(rows[0]!, { key: 'ArrowUp' }); flush();
  expect(document.activeElement).toBe(rows.at(-1));
});

test('自動化の作成は、応答がない時も同じ受付番号で送り直す', async () => {
  const urls: string[] = [], bodies: unknown[] = [];
  const { current } = mount('automation~new', (_path, init, url) => {
    if (!url.startsWith('/api/automations?request_id=')) return undefined;
    urls.push(url); bodies.push(body(init));
    return urls.length === 1 ? Response.json({ detail: '再確認' }, { status: 503 }) : Response.json({ ...automation, id: 'n', name: '週の予定' });
  });
  await area('詳細').findByRole('heading', { name: '自動化の作成' });
  const pane = area('詳細');
  type(pane, '名前', '週の予定'); type(pane, '作業内容', '見出しを提案する');
  fireEvent.change(pane.getByLabelText('頻度'), { target: { value: 'weekly' } }); flush();
  click(pane, '作成');
  await pane.findByText('再確認');
  click(pane, '作成');
  await waitFor(() => expect(current()).toBe('automation~n'));
  expect(urls[0]).toBe(urls[1]);
  expect(bodies[0]).toEqual(bodies[1]);
  expect(bodies[0]).toMatchObject({ name: '週の予定', trigger: { mode: 'weekly' } });
});
test('自動化の編集は、別の画面での変更を上書きせず入力を残す', async () => {
  const { sent } = mount('automation~a~edit', path => path === '/api/automations/a' ? Response.json({ ...automation, goal: '別の内容' }) : undefined);
  const pane = area('詳細');
  await pane.findByRole('heading', { name: '自動化の編集' });
  expect(pane.queryByText('通知')).toBeNull();
  type(pane, '名前', '更新中');
  click(pane, '保存');
  await pane.findByText(/別の画面でこの自動化が変わりました/);
  expect(sent('PUT')).toHaveLength(0);
  expect(pane.getByLabelText('名前')).toHaveValue('更新中');
});
test('受付を確認できない実行は同じ番号で再送し、別の実行は選んだ時だけ新しい番号にする', async () => {
  const ids: string[] = [];
  mount('automation~a', (path, init) => {
    if (path !== '/api/automations/a/run') return undefined;
    ids.push(body(init).request_id);
    return ids.length === 2 ? Response.json({ id: 'run', state: 'pending', source: 'manual', created_at: '2026-12-22T00:00:00Z' }) : Response.json({}, { status: 503 });
  });
  const pane = area('詳細'), key = manualExecutionKey('u', 'a');
  await pane.findByText('見出しを提案する');
  click(pane, '今すぐ実行');
  await pane.findByText('受付を確認できません');
  expect(pendingExecution(key)).toBe(ids[0]);
  click(pane, '再送');
  await pane.findByText('実行を受け付けました。');
  expect(ids[1]).toBe(ids[0]);
  expect(pendingExecution(key)).toBe('');
  click(pane, '今すぐ実行');
  await pane.findByText('受付を確認できません');
  click(pane, '新規実行');
  await waitFor(() => expect(ids).toHaveLength(4));
  expect(ids[3]).not.toBe(ids[2]);
});
test('システムが管理する自動化は、確認だけができる', async () => {
  const { fetcher } = mount('automation~a', path => path === '/api/automations' ? Response.json({ automations: [{ ...automation, system_key: 'project_steward' }] }) : undefined);
  await area('詳細').findByText('システム管理・閲覧のみ');
  for (const name of ['今すぐ実行', '編集', '削除', '一時停止']) expect(area('詳細').queryByRole('button', { name })).toBeNull();
  expect(fetcher.mock.calls.every(([, init]) => !init?.method)).toBe(true);
});
test('CrowdWorksの巡回の自動化から、条件のある外部連携へ移れる', async () => {
  const { current } = mount('automation~a', path => path === '/api/automations' ? Response.json({ automations: [{ ...automation, system_key: 'crowdworks:scan:p1' }] }) : undefined);
  fireEvent.click(await area('詳細').findByRole('button', { name: '外部連携 ›' })); flush();
  await waitFor(() => expect(current()).toContain('connections'));
});

test('強制返却は理由と終了の確認を求め、送り直しでも操作の番号を変えない', async () => {
  const requests: unknown[] = [];
  mount('resources', (path, init) => {
    if (path === '/api/resources') return Response.json({ resources: [{ ...gpu, holders: [{ ...hold, can_confirm_finished: true, stale: true }] }], can_manage: true, summary: { free: 0, in_use: 0, stale: 1, waiting: 0 }, generated_at: '2026-12-22T01:00:00Z' });
    if (path !== '/api/resources/gpu/holds/h/force-release') return undefined;
    requests.push(body(init));
    return requests.length === 1 ? Response.json({ detail: '応答なし' }, { status: 503 }) : Response.json({ id: 'h', state: 'released' });
  });
  const pane = area('詳細');
  await pane.findByRole('button', { name: '強制返却' });
  click(pane, '強制返却');
  expect(pane.getByRole('button', { name: '強制返却する' })).toBeDisabled();
  type(pane, '理由', ' 全端末の停止を確認 ');
  expect(pane.getByRole('button', { name: '強制返却する' })).toBeDisabled();
  fireEvent.click(pane.getByRole('checkbox', { name: /終わっていることを確認/ })); flush();
  click(pane, '強制返却する');
  await pane.findByText('応答なし');
  click(pane, '強制返却する');
  await pane.findByText('返却しました。');
  expect(requests[0]).toEqual({ confirmed_finished: true, reason: '全端末の停止を確認', operation_id: expect.any(String) });
  expect(requests[1]).toEqual(requests[0]);
});
test('管理者でない利用者は、リソースを見られても操作できない', async () => {
  mount('resources', undefined, { user: 'user' });
  await area('詳細').findByText('編集担当');
  expect(area('詳細').queryByRole('button', { name: '強制返却' })).toBeNull();
  expect(area('詳細').queryByRole('switch')).toBeNull();
});

test('SNSのアカウントに付いた連携先は1行にまとめ、検証は確かめた版で送る', async () => {
  const { sent } = mount('connections', (path, init) => path.endsWith('/credential/verify') ? Response.json({ ...credential, revision: 4, account: init.method }) : undefined);
  await area('本体').findByRole('button', { name: '@sample ›' });
  expect(area('本体').queryByText(/隠れる連携/)).toBeNull();
  click(area('本体'), '@sample ›');
  const pane = area('詳細');
  await pane.findByText('投稿');
  await waitFor(() => expect(pane.getByRole('button', { name: '接続を検証' })).toBeEnabled());
  click(pane, '接続を検証');
  await pane.findByText('接続できました。');
  expect(sent('POST')).toEqual([[expect.stringContaining('/platform-accounts/x1/credential/verify'), { expected_revision: 3 }]]);
  click(pane, '認証を無効化');
  pane.getByText('このアカウントの認証を無効にしますか？ 接続し直すまで使えません。');
  expect(sent('POST')).toHaveLength(1);
});
test('接続ファイルは名前と中身を画面に出さず、応答が不明なら同じ番号で送り直す', async () => {
  const keys: string[] = [], names: string[] = [];
  mount('connections~x1', (path, init) => {
    if (!path.endsWith('/credential/rotate')) return undefined;
    keys.push(new Headers(init.headers).get('Idempotency-Key')!);
    names.push(((init.body as FormData).get('file') as File).name);
    expect((init.body as FormData).get('expected_revision')).toBe('3');
    return keys.length === 1 ? Response.json({ detail: 'secret-value private.txt' }, { status: 503 }) : Response.json({ ...credential, revision: 4 });
  });
  const pane = area('詳細');
  await waitFor(() => expect(pane.getByRole('button', { name: '接続ファイル' })).toBeEnabled());
  await pane.findByText('見本の計画 ›');
  click(pane, '接続ファイル');
  const choose = async (size = 4) => { fireEvent.change(await pane.findByLabelText('接続ファイルを選択'), { target: { files: [new File([new Uint8Array(size)], 'private.txt')] } }); flush(); };
  await choose(2 * 1024 * 1024 + 1);
  pane.getByText('2MBまでのファイルを選んでください。');
  await choose(); click(pane, '更新');
  await pane.findByText(/登録できたか確認できません/);
  expect(document.body.textContent).not.toMatch(/private|secret/);
  await choose(); click(pane, '更新');
  await pane.findByText('接続ファイルを登録しました。');
  expect(keys[0]).toBe(keys[1]);
  expect(names).toEqual(['package', 'package']);
});

const rules = { action_type: 'engagement.submit_application', connection_id: 'cw', rate_limit: { window_seconds: 86400, max_actions: 4 },
  constraints: { search_urls: ['https://crowdworks.jp/public/jobs/'], scan_interval_minutes: 180, max_pages_per_scan: 3, min_expected_profit: 0, min_profit_per_hour: 0 } };
const applications: Handler = (path, init, url) => {
  if (path === '/api/agent-action-policies') return url.endsWith('?connection_id=cw') ? Response.json({ policies: [{ id: 'pol', version: 5, state: 'active', current_revision: rules }] }) : undefined;
  if (!path.startsWith('/api/agent-action-policies/pol') || !init.method) return undefined;
  const { expected_version, state, ...next } = body(init);
  return Response.json({ policy: { id: 'pol', version: expected_version + 1, state: state ?? 'active', current_revision: state ? rules : next } });
};
test('応募条件は1項目だけ変えて保存する。巡回と応募は状態だけを変える', async () => {
  const { sent } = mount('connections~cw', applications);
  const pane = area('詳細');
  const profit = await pane.findByLabelText('最低利益（円）');
  expect(pane.queryByRole('button', { name: '自動' })).toBeNull();
  fireEvent.input(profit, { target: { value: '3000' } }); fireEvent.change(profit); flush();
  await waitFor(() => expect(sent('POST')).toEqual([[expect.stringContaining('/agent-action-policies/pol/revisions'),
    { ...rules, constraints: { ...rules.constraints, min_expected_profit: 3000 }, expected_version: 5, idempotency_key: expect.any(String) }]]));
  await waitFor(() => expect(pane.getByRole('switch', { name: '巡回と応募' })).toBeEnabled());
  fireEvent.click(pane.getByRole('switch', { name: '巡回と応募' })); flush();
  await waitFor(() => expect(sent('PATCH').map(([, value]) => value)).toEqual([{ expected_version: 6, state: 'paused' }]));
});
test('巡回間隔は30分より短くできない', async () => {
  const { sent } = mount('connections~cw', applications);
  const box = await area('詳細').findByLabelText('巡回間隔（分）');
  fireEvent.input(box, { target: { value: '29' } }); fireEvent.change(box); flush();
  expect(sent('POST')).toHaveLength(0);
});
test('応募条件が無い接続では、作成してもまだ動かない', async () => {
  const { sent } = mount('connections~cw', (path, init) => path === '/api/agent-action-policies' ? Response.json({ policies: [] }) :
    path === '/api/marketplace/crowdworks/setup' && init.method ? Response.json({ success: true, policy: { id: 'pol', version: 2, state: 'draft', current_revision: rules } }) : undefined);
  const pane = area('詳細');
  await pane.findByRole('button', { name: '応募条件の作成' });
  click(pane, '応募条件の作成');
  expect(await pane.findByRole('switch', { name: '巡回と応募' })).toHaveAttribute('aria-checked', 'false');
  expect(sent('POST').map(([, value]) => value)).toEqual([{ connection_id: 'cw' }]);
});
test('外部連携の削除は確認してから送り、断られた理由をそのまま出す', async () => {
  let blocked = true;
  const { sent } = mount('connections~cw', (path, init, url) => init.method === 'DELETE' ? blocked ?
    Response.json({ detail: 'この接続の案件が残っているため削除できません。' }, { status: 409 }) : Response.json({ id: 'cw', deleted: true }) : applications(path, init, url));
  const pane = area('詳細');
  await pane.findByLabelText('最低利益（円）');
  click(pane, '削除');
  expect(sent('DELETE')).toHaveLength(0);
  fireEvent.click(pane.getAllByRole('button', { name: '削除' }).at(-1)!); flush();
  await pane.findByText('この接続の案件が残っているため削除できません。');
  blocked = false;
  click(pane, '削除');
  fireEvent.click(pane.getAllByRole('button', { name: '削除' }).at(-1)!); flush();
  await waitFor(() => expect(sent('DELETE').map(([url]) => url)).toEqual(Array(2).fill(expect.stringContaining('/operations/connections/cw'))));
});
test('検索URLはCrowdWorksのものだけを受け付ける', async () => {
  const { sent } = mount('connections~cw', applications);
  const box = await area('詳細').findByLabelText(/検索URL/);
  fireEvent.input(box, { target: { value: 'https://crowdworks.jp.example.com/' } }); fireEvent.change(box); flush();
  area('詳細').getByText('CrowdWorksの検索URLを入力してください。');
  expect(sent('POST')).toHaveLength(0);
});
test('追加の入力中に移動しても確認を出さず、戻ると続きから始められる', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const { current, open } = mount('connections~new');
  const pane = area('詳細');
  type(pane, '表示名', '新しい連携');
  open('settings', 'resources'); flush();
  expect(confirm).not.toHaveBeenCalled();
  expect(current()).toBe('resources');
  open('settings', 'connections~new'); flush();
  await waitFor(() => expect(area('詳細').getByLabelText('表示名')).toHaveValue('新しい連携'));
});

test('詳細設定は変えた項目だけを送り、空欄を自動として保存する', async () => {
  const settings: Schema['ContextSettings'] = { cache_reuse: 'auto', cache_retention: 'auto', max_output_tokens: 4000 };
  const { sent } = mount('advanced', (path, init) => {
    if (path === '/api/aoidots/context-settings') return Response.json({ can_update: true, defaults: { cache_reuse: 'auto', cache_retention: 'auto' }, settings: { ...settings, ...(init.method && body(init)) } });
    if (path === '/api/aoidots/fastsh-settings') return Response.json({ available: true, can_edit: true, configured_enabled: true, enabled: true, env_override: null, version: '1' });
    return undefined;
  });
  const main = area('本体');
  const output = await main.findByLabelText('出力の上限（トークン）');
  fireEvent.input(output, { target: { value: '' } }); fireEvent.change(output); flush();
  fireEvent.click(await main.findByRole('switch', { name: 'fastsh' })); flush();
  await waitFor(() => expect(sent()).toHaveLength(2));
  expect(sent().map(([, value]) => value)).toEqual(expect.arrayContaining([{ max_output_tokens: null }, { enabled: false }]));
});

test('学んだスキルを見て、止めて、直して、消せる', async () => {
  let skill = { id: 's', name: '出力の読み方', occasion: '長い出力を読む時', steps: '- tail_lines は使わない', enabled: true, off_reason: null as string | null, given: 2, helped: 1, edited: false,
    model: 'free/model', card_id: 'c', last_given_at: null, updated_at: null };
  let removed: string[] = [];
  const all = () => ({ can_update: true, learning: true, skills: removed.length ? [] : [skill], removed });
  const { sent } = mount('skills', (path, init) => {
    if (!path.startsWith('/api/aoidots/skills')) return;
    if (init.method === 'DELETE') { removed = [skill.name]; return Response.json(all()); }
    if (init.method === 'PATCH' && path.endsWith('/s')) { skill = { ...skill, ...body(init) }; return Response.json(skill); }
    if (init.method === 'PATCH') return Response.json({ ...all(), ...body(init) });
    return Response.json(all());
  });
  await waitFor(() => expect(area('詳細').getByText('長い出力を読む時')).toBeTruthy());
  expect(area('詳細').getByText('2回')).toBeTruthy();
  expect(area('詳細').getByText('50%（1回）')).toBeTruthy();
  expect(area('本体').getByText('利用2回 · 成功50%')).toBeTruthy();
  fireEvent.click(area('本体').getByRole('switch', { name: '出力の読み方を使う' })); flush();
  await waitFor(() => expect(sent()).toContainEqual(['/api/aoidots/skills/s', { enabled: false }]));
  fireEvent.click(area('本体').getByRole('switch', { name: '学習' })); flush();
  await waitFor(() => expect(sent()).toContainEqual(['/api/aoidots/skills', { learning: false }]));
  click(area('詳細'), '編集');
  type(area('詳細'), '手順', '- 量で決める');
  click(area('詳細'), '保存');
  await waitFor(() => expect(sent()).toContainEqual(['/api/aoidots/skills/s', { name: '出力の読み方', occasion: '長い出力を読む時', steps: '- 量で決める' }]));
  await waitFor(() => expect(area('詳細').getByRole('button', { name: '削除' })).toBeTruthy());
  click(area('詳細'), '削除');
  click(area('詳細'), '削除する');
  await waitFor(() => expect(area('本体').getByText('まだありません。')).toBeTruthy());
  expect(area('本体').getByText('出力の読み方')).toBeTruthy();
});

/** 合成した見本。長い手順、未使用、停止中を1件ずつ含む。 */
function manySkills() {
  const sample = { enabled: true, off_reason: null as string | null, given: 0, helped: 0, edited: false, model: 'free/model', card_id: null, last_given_at: null, updated_at: null };
  let skills = [
    { ...sample, id: 'long', name: '月次の集計', occasion: '集計スクリプトを動かす時', steps: Array.from({ length: 60 }, (_, i) => `- 手順${i + 1}を順に確かめる`).join('\n'), given: 3, helped: 2 },
    { ...sample, id: 'new', name: '画像の書き出し', occasion: '画像を書き出す時', steps: '- ＰＮＧ で保存する' },
    { ...sample, id: 'off', name: 'ログの確認', occasion: 'ログを読む時', steps: '- 末尾から読む', enabled: false, off_reason: '続けてつまずいたため', given: 9, helped: 0 },
  ];
  const view = mount('skills', (path, init) => {
    if (!path.startsWith('/api/aoidots/skills')) return;
    const id = path.split('/')[4];
    if (init.method === 'PATCH' && id) {
      skills = skills.map(skill => skill.id === id ? { ...skill, ...body(init) } : skill);
      return Response.json(skills.find(skill => skill.id === id));
    }
    return Response.json({ can_update: true, learning: true, skills, removed: [] });
  });
  const names = () => area('本体').getAllByRole('switch').map(row => row.getAttribute('aria-label')).filter(name => name !== '学習');
  return { ...view, names };
}

test('学んだスキルを名前・場面・手順から探し、並べ替えられる', async () => {
  const { names, sent } = manySkills();
  await waitFor(() => expect(names()).toEqual(['月次の集計を使う', '画像の書き出しを使う', 'ログの確認を使う']));
  expect(area('本体').getByText('未使用')).toBeTruthy();
  expect(area('本体').getByText('停止中：続けてつまずいたため')).toBeTruthy();
  fireEvent.change(area('本体').getByLabelText('並び順'), { target: { value: 'given' } }); flush();
  expect(names()).toEqual(['ログの確認を使う', '月次の集計を使う', '画像の書き出しを使う']);
  type(area('本体'), 'スキルを検索', 'png 保存');
  expect(names()).toEqual(['画像の書き出しを使う']);
  type(area('本体'), 'スキルを検索', '見つからない語');
  expect(area('本体').getByText('該当するスキルはありません。')).toBeTruthy();
  expect(area('詳細').getByRole('heading', { name: '月次の集計' })).toBeTruthy();
  expect(sent()).toHaveLength(0);
});

test('学んだスキルの索引は矢印キーで移動し、戻っても読んでいた本文を替えない', async () => {
  const { names, current } = manySkills();
  await waitFor(() => expect(names()).toHaveLength(3));
  const first = area('本体').getByRole('button', { name: '月次の集計' });
  first.focus();
  fireEvent.keyDown(first, { key: 'ArrowDown' });
  const second = area('本体').getByRole('button', { name: '画像の書き出し' });
  expect(document.activeElement).toBe(second);
  fireEvent.click(second); flush();
  expect(current()).toBe('skills~new');
  expect(second.getAttribute('aria-current')).toBe('true');
  fireEvent.keyDown(area('詳細').getByRole('button', { name: '編集' }), { key: 'Escape' }); flush();
  expect(current()).toBe('skills');
  expect(area('詳細').getByRole('heading', { name: '画像の書き出し' })).toBeTruthy();
});

test('学んだスキルの長い手順は、途中で移動しても入力を残し、キーで保存できる', async () => {
  const { names, sent } = manySkills();
  await waitFor(() => expect(names()).toHaveLength(3));
  click(area('詳細'), '編集');
  await waitFor(() => expect(document.activeElement).toBe(area('詳細').getByLabelText('手順')));
  expect(area('詳細').getByRole('button', { name: '保存' })).toBeDisabled();
  type(area('詳細'), '手順', '- 書き直した手順');
  click(area('本体'), '画像の書き出し');
  expect(area('詳細').getByRole('button', { name: '編集' })).toBeTruthy();
  click(area('本体'), '月次の集計');
  expect(area('詳細').getByLabelText('手順')).toHaveValue('- 書き直した手順');
  fireEvent.keyDown(area('詳細').getByLabelText('手順'), { key: 's', ctrlKey: true }); flush();
  await waitFor(() => expect(sent()).toEqual([['/api/aoidots/skills/long', { name: '月次の集計', occasion: '集計スクリプトを動かす時', steps: '- 書き直した手順' }]]));
  await waitFor(() => expect(area('詳細').getByRole('button', { name: '編集' })).toBeTruthy());
  expect(await area('詳細').findByText('書き直した手順')).toBeTruthy();
});

test('学んだスキルの編集と削除は、取り消すと何も送らず元に戻る', async () => {
  const { names, sent } = manySkills();
  await waitFor(() => expect(names()).toHaveLength(3));
  click(area('詳細'), '編集');
  type(area('詳細'), '名前', '別の名前');
  click(area('詳細'), 'キャンセル');
  expect(area('詳細').getByRole('heading', { name: '月次の集計' })).toBeTruthy();
  click(area('詳細'), '削除');
  fireEvent.keyDown(area('詳細').getByRole('button', { name: '削除する' }), { key: 'Escape' }); flush();
  expect(area('詳細').queryByRole('button', { name: '削除する' })).toBeNull();
  expect(area('詳細').getByRole('button', { name: '削除' })).toBeTruthy();
  expect(sent()).toHaveLength(0);
  expect(sent('DELETE')).toHaveLength(0);
});
