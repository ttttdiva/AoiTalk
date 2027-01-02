import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import Quotas, { formatFreeTierGroupLabel, formatWindowLabel, formatWindowNote, windowPercent } from './Quotas';
import { formatBindingLabel } from './CreditAllowance';
import { percentText, usageStatus, usedPercent } from './UsageMeter';
import type { components } from '../../openapi';
import type { ScreenProps } from '../../platform';

const limits:components['schemas']['ProviderUsageLimitsResponse'] = {
  generated_at:'2026-12-15T01:00:00+09:00',
  providers:[{id:'claude_duet',label:'Claude Duet',status:'unavailable',windows:[]}],
};
function props(role:string):ScreenProps {
  return {
    route:{section:'settings',id:'usage'},
    navigate:vi.fn(),registerGuard:()=>()=>{},online:true,
    capabilities:{profile:'personal',features:{autonomous_agent_runtime:true}},
    user:{id:'u',username:'test',role,auth_source:'local',display_name:'テスト'},
  };
}
function mockFetch(snapshot = limits) {
  const caller=vi.fn<typeof fetch>().mockImplementation(async(url,init)=>{
    if(url==='/api/usage/free-tier')return Response.json({success:true,enabled:false,groups:[]});
    if(url==='/api/provider-usage/limits')return Response.json(snapshot);
    if(url==='/api/provider-usage/claude-duet/credit' && init?.method==='PUT')return Response.json(limits);
    throw new Error('予期しない外部リクエスト');
  });
  vi.stubGlobal('fetch',caller);
  return caller;
}
afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();});

test('ブラウザで確認した24時間枠の残り0を未確認と区別する',async()=>{
  mockFetch({...limits, providers:[{
    id:'claude_duet',label:'Claude Duet',status:'ok',source:'Claude Web 使用量（登録済みEdge）',
    windows:[{key:'duet_daily',label:'Duet 24時間上限',unit:'usd',used:75,limit:75,remaining:0,rolls_over:false}],
  }]});
  render(()=><Quotas screen={props('user')}/>);
  fireEvent.click(await screen.findByText('提供元の内訳'));
  await screen.findByText('Claude Duet');
  const meter=screen.getByRole('meter',{name:'Claude Duet（Duet 24時間上限）の使用率'});
  expect(meter).toHaveAttribute('aria-valuenow','100');
  expect(meter.parentElement).toHaveTextContent(/枠切れ.*使用 100%.*残り 0 USD/);
  expect(screen.getByText(/Claude Web 使用量（登録済みEdge）/)).toBeVisible();
  expect(screen.getByText('Duet 24時間上限')).toBeVisible();
  expect(screen.getByText('75 USD',{selector:'[data-l=使用]'})).toBeVisible();
  expect(screen.getByText('0 USD',{selector:'[data-l=残り]'})).toBeVisible();
});

test('利用枠の表示はローカルAPIだけを読み、確認と入力が済むまで保存しない',async()=>{
  const caller=mockFetch();
  render(()=><Quotas screen={props('admin')}/>);
  fireEvent.click(await screen.findByText('Claude Duet の残高'));
  expect(await screen.findByRole('link',{name:'Claude公式の使用量を開く'})).toBeVisible();
  expect(screen.getByText('Duetと同じアカウントの使用量を公式画面で確認済み')).toBeVisible();
  const save=screen.getByRole('button',{name:'確認値を保存'});
  expect(save).toBeDisabled();
  expect(caller.mock.calls.every(([url,init])=>String(url).startsWith('/api/') && init?.method!=='PUT')).toBe(true);
  fireEvent.input(screen.getByLabelText('週次使用額（USD）'),{target:{value:'271'}});
  fireEvent.input(screen.getByLabelText('週次上限（USD）'),{target:{value:'500'}});
  fireEvent.change(screen.getByLabelText('24時間上限'),{target:{value:'limited'}});
  flush();
  fireEvent.input(screen.getByLabelText('24時間使用額（USD）'),{target:{value:'75'}});
  fireEvent.input(screen.getByLabelText('24時間上限（USD）'),{target:{value:'75'}});
  fireEvent.click(screen.getByRole('checkbox'));
  flush();
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(()=>expect(caller.mock.calls.filter(([,init])=>init?.method==='PUT')).toHaveLength(1));
  const [url,init]=caller.mock.calls.find(([,init])=>init?.method==='PUT')!;
  expect(url).toBe('/api/provider-usage/claude-duet/credit');
  expect(JSON.parse(String(init?.body))).toEqual({
    weekly:{used:271,limit:500,resets_at:null},daily_limit_state:'limited',
    daily:{used:75,limit:75,resets_at:null},same_account_confirmed:true,
  });
});

test('非管理者にはWeb確認値の保存フォームを表示しない', async () => {
  const caller = mockFetch();
  render(() => <Quotas screen={props('user')} />);
  expect((await screen.findAllByText('Claude Duet')).length).toBeGreaterThanOrEqual(1);
  expect(screen.queryByText('Claude Duet の残高')).not.toBeInTheDocument();
  expect(caller.mock.calls.every(([, init]) => init?.method !== 'PUT')).toBe(true);
});

test('取得できない提供元は前回取れた値といつの値かを表示する', async () => {
  mockFetch({
    ...limits,
    providers: [{
      id: 'openai_api',
      label: 'OpenAI API',
      status: 'stale',
      observed_at: '2026-12-14T12:30:00+09:00',
      detail_message: '一時的に接続できません',
      windows: [{ key: 'daily', label: '日次枠', unit: 'tokens', used: 1000, limit: 5000, remaining: 4000, rolls_over: false }],
    }],
  });
  render(() => <Quotas screen={props('user')} />);
  expect((await screen.findAllByText('OpenAI API')).length).toBeGreaterThanOrEqual(1);
  expect(await screen.findByText(/前回残り 4,000 トークン（.*時点）/)).toBeInTheDocument();
  fireEvent.click(screen.getByText('提供元の内訳'));
  expect(screen.getByText(/時点の値/)).toBeVisible();
  expect(screen.getByText('4,000 トークン', { selector: '[data-l=残り]' })).toBeVisible();
});

test('使用量の棒は今ある値だけで描き、分からない値を0%にせず、履歴のAPIも呼ばない', async () => {
  const window = { rolls_over: false };
  const caller = vi.fn<typeof fetch>().mockImplementation(async url => {
    if (url === '/api/usage/free-tier') {
      return Response.json({ success: true, enabled: true, utc_date: '2026-12-15', groups: [
        { group: '1m', used_tokens: 1000, limit_tokens: 250000, remaining_tokens: 249000 },
        { group: '10m', used_tokens: 0, limit_tokens: 0, remaining_tokens: 0 },
      ] });
    }
    if (url === '/api/provider-usage/limits') {
      return Response.json({ generated_at: '2026-12-15T01:00:00+09:00', providers: [
        { id: 'grok_build', label: 'Grok Build', status: 'not_configured', windows: [] },
        { id: 'muse', label: 'Muse', status: 'unavailable', windows: [] },
        { id: 'deepseek_credit', label: 'DeepSeek', status: 'ok', windows: [{ ...window, key: 'balance', label: '残高', unit: 'usd', remaining: 5 }] },
        { id: 'codex', label: 'Codex', status: 'ok', windows: [
          { ...window, key: '5h', label: '5h', unit: 'percent', used: 10, limit: 100, remaining: 90 },
          { ...window, key: 'weekly', label: 'weekly', unit: 'percent', used: 80, limit: 100, remaining: 20 },
        ] },
      ] });
    }
    if (url === '/api/credit-allowance/openai') {
      return Response.json({
        provider: 'openai', funding_class: 'granted_credit', enabled: false, open: false, reason: 'grant_unconfirmed',
        reason_label: '配布額の確認待ち', safety_offset_usd: '-1.2', effective_cap_usd: null, limit_usd: null, binding: '',
        period_used_usd: null, external_limit: { read_only: true, confirmed: false, state: 'unconfirmed' },
        external_reserve_usd: '0', config_version: 1, ledger_available: true,
      });
    }
    throw new Error('unexpected: ' + String(url));
  });
  vi.stubGlobal('fetch', caller);
  render(() => <Quotas screen={props('user')} />);

  const codex = await screen.findByRole('meter', { name: 'Codex（週次枠）の使用率' });
  expect(codex).toHaveAttribute('aria-valuenow', '80');
  expect(codex.parentElement).toHaveTextContent(/残り少.*使用 80%.*残り 20%/);
  expect(await screen.findByRole('meter', { name: 'Sol 枠の使用率' })).toHaveAttribute('aria-valuetext', '使用 1%未満');
  // 残高だけ、取得不可、上限が0の枠、確認待ちのクレジットは、棒ではなく「不明」になる。
  await screen.findByText('残り 未確認');
  expect(screen.getAllByRole('meter')).toHaveLength(2);
  expect(screen.getAllByText('使用率 不明')).toHaveLength(4);
  expect(screen.getByText('残り 5 USD')).toBeVisible();
  expect(screen.getByText('使用 未確認 / 上限 未確認')).toBeVisible();
  expect(screen.queryByText('残り 0.00 USD')).not.toBeInTheDocument();
  expect(new Set(caller.mock.calls.map(([url]) => String(url)))).toEqual(new Set([
    '/api/usage/free-tier', '/api/provider-usage/limits', '/api/credit-allowance/openai',
  ]));
});

test('使用率は記録された値だけから求め、超過と不足を区別する', () => {
  const base = { key: 'k', label: 'k', rolls_over: false };
  expect(usedPercent(0, 100)).toBe(0);
  expect(usedPercent(120, 100)).toBe(120);
  expect(usedPercent(null, 100)).toBeNull();
  expect(usedPercent(10, 0)).toBeNull();
  expect(windowPercent({ ...base, unit: 'usd', used_percent: 42 })).toBe(42);
  expect(windowPercent({ ...base, unit: 'percent', remaining: 30 })).toBe(70);
  expect(windowPercent({ ...base, unit: 'requests', limit: 50, remaining: 10 })).toBe(80);
  expect(windowPercent({ ...base, unit: 'usd', remaining: 5 })).toBeNull();
  expect([percentText(0), percentText(0.4), percentText(99.9), percentText(104.2)]).toEqual(['0%', '1%未満', '99%', '104%']);
  expect(usageStatus(null)).toBeUndefined();
  expect(usageStatus(null, 0)?.label).toBe('枠切れ');
  expect(usageStatus(75, 25)?.label).toBe('残り少');
});

test('確認記録の入力途中は確認ポップアップなしで破棄でき、再表示時にメモリ下書きから再開できる', async () => {
  const allowance = {
    provider: 'openai',
    funding_class: 'granted_credit',
    enabled: false,
    open: false,
    reason: 'allowance_disabled',
    reason_label: '無効です',
    safety_offset_usd: '-1.2',
    effective_cap_usd: '28.80',
    limit_usd: '0.00',
    binding: 'effective_cap',
    period_used_usd: '0',
    external_limit: { read_only: true, confirmed: false, state: 'unconfirmed' },
    external_reserve_usd: '0',
    config_version: 1,
    ledger_available: true,
  };
  const caller = vi.fn<typeof fetch>().mockImplementation(async url => {
    if (url === '/api/usage/free-tier') return Response.json({ success: true, enabled: false, utc_date: '2026-12-15', groups: [] });
    if (url === '/api/provider-usage/limits') return Response.json({ generated_at: '2026-12-15T01:00:00+09:00', providers: [] });
    if (url === '/api/credit-allowance/openai') return Response.json(allowance);
    throw new Error('unexpected: ' + String(url));
  });
  vi.stubGlobal('fetch', caller);
  const confirmSpy = vi.spyOn(window, 'confirm');

  const first = render(() => <Quotas screen={props('admin')} />);
  const input = await screen.findByLabelText('符号付き安全補正値 (USD)');
  fireEvent.input(input, { target: { value: '-2.5' } });
  flush();
  first.unmount();

  render(() => <Quotas screen={props('admin')} />);
  expect(await screen.findByText('入力の途中から再開しています。')).toBeInTheDocument();
  expect(screen.getByLabelText('符号付き安全補正値 (USD)')).toHaveValue('-2.5');
  fireEvent.click(screen.getByRole('button', { name: '入力を戻す' }));
  flush();
  expect(confirmSpy).not.toHaveBeenCalled();
  expect(screen.getByLabelText('符号付き安全補正値 (USD)')).toHaveValue('-1.2');
});

test('内部の枠IDや未知の識別子をそのまま主表示に出さない', () => {
  expect(formatFreeTierGroupLabel('1m')).toEqual({ title: 'Sol 枠', raw: '1m' });
  expect(formatFreeTierGroupLabel('10m')).toEqual({ title: 'Luna 枠', raw: '10m' });
  expect(formatFreeTierGroupLabel('unknown_tier_x')).toEqual({ title: '無料枠', raw: 'unknown_tier_x' });
  expect(formatWindowLabel({
    key: 'gemini-free-model:gemini-4-hydrogen:rpd',
    label: 'gemini-free-model:gemini-4-hydrogen:rpd',
    unit: 'requests',
    rolls_over: false,
  })).toEqual({ title: 'Gemini 4 Hydrogen の1日の回数', raw: 'gemini-free-model:gemini-4-hydrogen:rpd' });
  expect(formatWindowLabel({
    key: 'opaque_vendor_quota_v2',
    label: 'opaque_vendor_quota_v2',
    unit: 'tokens',
    rolls_over: false,
  })).toEqual({ title: '利用枠', raw: 'opaque_vendor_quota_v2' });
  expect(formatBindingLabel('allowance_disabled')).toBe('クレジット枠が無効');
  expect(formatBindingLabel('budget')).toBe('当期予算枠');
  expect(formatBindingLabel('unknown_future_binding')).toBe('');
  expect(formatWindowNote('予約: 28.27736 / 状態: active / gemini_credential_unverified')).toEqual({
    text: '予約: 28.27736 / 状態: 有効 / Gemini 認証情報が未確認',
    rawCodes: [],
  });
  expect(formatWindowNote('状態: active / unknown_raw_stop_code')).toEqual({
    text: '状態: 有効',
    rawCodes: ['unknown_raw_stop_code'],
  });
});

test('月次配布クレジットの未知の binding 値は主表示に出さず詳細の生の値にだけ出す', async () => {
  const allowance = {
    provider: 'openai',
    funding_class: 'granted_credit',
    enabled: true,
    open: true,
    reason: null,
    reason_label: null,
    safety_offset_usd: '-1.2',
    effective_cap_usd: '28.80',
    limit_usd: '12.34',
    binding: 'custom_unknown_binding_code',
    period_used_usd: '16.46',
    external_limit: { read_only: true, confirmed: true, state: 'confirmed' },
    external_reserve_usd: '0',
    config_version: 2,
    ledger_available: true,
  };
  const caller = vi.fn<typeof fetch>().mockImplementation(async url => {
    if (url === '/api/usage/free-tier') return Response.json({ success: true, enabled: false, utc_date: '2026-12-15', groups: [] });
    if (url === '/api/provider-usage/limits') return Response.json({ generated_at: '2026-12-15T01:00:00+09:00', providers: [] });
    if (url === '/api/credit-allowance/openai') return Response.json(allowance);
    throw new Error('unexpected: ' + String(url));
  });
  vi.stubGlobal('fetch', caller);

  render(() => <Quotas screen={props('user')} />);
  expect(await screen.findByText('残り 12.34 USD')).toBeInTheDocument();
  expect(screen.queryByText(/基準: custom_unknown_binding_code/)).not.toBeInTheDocument();
  expect(screen.getByText('基準コード: custom_unknown_binding_code')).toBeInTheDocument();
});
