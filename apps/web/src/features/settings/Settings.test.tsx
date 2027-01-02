import {Bridge,Cli} from './Connections';
import Remote from '../personal-integrations/RemoteServers';
import Mcp from '../personal-integrations/Mcp';
import Browser from '../personal-integrations/Browser';
import Runtime from '../personal-integrations/Runtime';
import Notifications from './Notifications';
import Users from './Users';
import Lifecycle from './Lifecycle';
import Quotas from './Quotas';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import Settings from './index';
import SnippetSettings from './SnippetSettings';
import {Snippets} from '../../shell/Snippets';
import {
  buildCreditAllowancePayload,
  draftFromView,
  validateSignedSafetyOffset,
  type CreditAllowanceView,
} from './CreditAllowance';
import type { ScreenProps } from '../../platform';

function view(id:string, role='admin'): ScreenProps {
  return {
    route:{section:'settings',id},
    navigate: vi.fn(),
    registerGuard: () => () => {},
    online:true,
    capabilities:{ profile:'personal',features:{autonomous_agent_runtime:true} },
    user:{id:'u',username:'test',role,auth_source:'local',display_name:'テスト'},
  };
}
test('設定検索は権限内で上下に循環し、変換中の確定を無視し、Escで解除する',()=>{
  const props = view('account','user');
  render(() => <Settings {...props} />);
  flush();
  const field = document.querySelector('aside input')!;
  const search = (value:string) => {fireEvent.input(field,{target:{value}});flush();};
  const press = (key:string,isComposing=false) => {fireEvent.keyDown(field,{key,isComposing});flush();};
  search('モデル');
  const options = document.querySelectorAll('#setting-search-results [role="option"]');
  expect(options.length).toBeGreaterThan(1);
  expect(field).toHaveAttribute('aria-activedescendant','setting-search-opt-0');
  press('ArrowUp');
  expect(field).toHaveAttribute('aria-activedescendant',`setting-search-opt-${options.length - 1}`);
  press('ArrowDown');
  expect(field).toHaveAttribute('aria-activedescendant','setting-search-opt-0');
  press('Enter',true);
  expect(props.navigate).not.toHaveBeenCalled();
  press('Enter');
  expect(props.navigate).toHaveBeenCalledTimes(1);
  search('ＭＯＤＥＬＳ');
  expect(document.querySelector('#setting-search-results')?.textContent).toContain('モデル一覧');
  search('ユーザー管理');
  expect(document.querySelector('#setting-search-results')?.textContent).toContain('一致する設定はありません。');
  press('Enter');
  expect(props.navigate).toHaveBeenCalledTimes(1);
  press('Escape');
  expect(field).toHaveValue('');
  expect(field).not.toHaveAttribute('aria-activedescendant');
});

const button = (name:string) => screen.getByRole('button',{name});
const body = (request:RequestInit | undefined) => JSON.parse(String(request?.body));

afterEach(() => {vi.unstubAllGlobals();vi.restoreAllMocks();});

test.each(['scores','priorities','selection','quality'])('%s は担当の選び方へ送る',id=>{
  const caller = vi.fn<typeof fetch>();
  vi.stubGlobal('fetch',caller);
  const props = view(id);
  render(() => <Settings {...props} />);
  flush();
  expect(props.navigate).toHaveBeenCalledWith('settings','assignees','selection');
  expect(screen.queryByRole('button',{name:'モデル評価'})).not.toBeInTheDocument();
  expect(caller).not.toHaveBeenCalled();
});

test('通知だけを直接描画し、保存失敗時にも通知設定の入力は残す',async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    task_notification_minutes_before:15,task_notifications_default_enabled:true,
  })).mockResolvedValueOnce(Response.json({detail:'一時的に保存不可'},{status:503}));
  vi.stubGlobal('fetch',caller);
  render(() => <Notifications screen={{...view('notifications','user'), capabilities:{profile:'personal',features:{autonomous_agent_runtime:false}}}}/>);
  const minutes = await screen.findByRole('spinbutton');
  expect(caller).toHaveBeenCalledTimes(1);
  fireEvent.input(minutes,{target:{value:'0'}});
  flush();
  fireEvent.blur(minutes);
  expect(await screen.findByRole('alert')).toHaveTextContent('一時的に保存不可');
  expect(minutes).toHaveValue(0);
  expect(caller.mock.calls.every(([url]) => url === '/api/users/me/notification-preferences')).toBe(true);
});

test('Active Directoryの利用者情報を変更してもローカル認証の状態を送らない',async()=>{
  const account = {id:'other',role:'user',username:'other',email:'',display_name:'名前',auth_source:'active_directory',is_active:true};
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({users:[account],total_count:1})).mockResolvedValueOnce(
    Response.json({success:true,user:{...account,display_name:'変更済み'}}));
  const page = view('users');
  vi.stubGlobal('fetch',caller);
  render(() => <Users screen={page}/>);
  const field = await screen.findByLabelText('otherの表示名');
  expect(screen.queryByLabelText('otherの次回パスワード変更')).not.toBeInTheDocument();
  fireEvent.input(field,{target:{value:'変更済み'}});
  fireEvent.blur(field);
  await waitFor(()=>expect(caller).toHaveBeenCalledTimes(2));
  expect(page.navigate).not.toHaveBeenCalled();
  expect(caller.mock.calls[1]?.[1]?.method).toBe('PATCH');
  expect(body(caller.mock.calls[1]?.[1])).toEqual({display_name:'変更済み'});
});

test('非管理者はユーザー管理・CLI・ログイン履歴を直接開いても管理APIへ送らない',()=>{
  const caller = vi.fn<typeof fetch>();
  vi.stubGlobal('fetch',caller);
  for (const key of ['users','cli','history']) {
    const page = render(() => <Settings {...view(key,'user')} />);
    flush();
    expect(screen.getByRole('alert')).toHaveTextContent('該当する設定が見つかりません。');
    page.unmount();
  }
  expect(caller.mock.calls.some(([url])=>/^\/api\/(users\?|cli-sessions|auth\/login-history)/.test(String(url)))).toBe(false);
});

test('CLI送信は改行を含む原文を保持し、結果不明時も同一操作IDでのみ明示再送する',async()=>{
  const caller = vi.fn<typeof fetch>().mockImplementation(async(url,init)=>{
    if (url === '/api/cli-sessions/status') return Response.json({enabled:true,available:true});
    if (url === '/api/cli-sessions?limit=100') return Response.json({sessions:[{session_id:'selected',status:'ready'}]});
    if (url === '/api/cli-sessions/selected') return Response.json({status:'ready'});
    if (url === '/api/cli-sessions/selected/events?limit=50') return Response.json({events:[]});
    if (url === '/api/cli-sessions/selected/messages' && init?.method === 'POST') return Response.json({}, {status:503});
    throw new Error('想定外の経路');
  });
  vi.stubGlobal('fetch',caller);
  render(() => <Cli screen={{...view('cli'),route:{section:'settings',id:'cli',sub:'selected'}}}/>);
  const input = await screen.findByLabelText('メッセージ');
  const original = '  進捗を確認してください。\n\n';
  fireEvent.input(input,{target:{value:original}});
  flush();
  fireEvent.click(button('送信'));
  await screen.findByRole('alert');
  const posts = () => caller.mock.calls.filter(([,init]) => init?.method === 'POST');
  expect(posts()).toHaveLength(1);
  expect(input).toHaveValue(original);
  fireEvent.click(button('送信'));
  await waitFor(() => expect(posts()).toHaveLength(2));
  expect(body(posts()[0]?.[1])).toEqual({idempotency_key:expect.any(String), message:original});
  expect(body(posts()[0]?.[1])).toEqual(body(posts()[1]?.[1]));
});

test('PC接続は本人が選択した1台だけに切り替え、コマンドは自動送信しない',async()=>{
  const devices = [{id:'from', name:'現在', online:true},{id:'to',name:'次のPC',online:true}];
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({success:true,result:{devices,selected_device_id:'from'}}))
    .mockResolvedValueOnce(Response.json({success:true,result:{selected_device_id:'to'}}))
    .mockResolvedValueOnce(Response.json({success:true,result:{devices,selected_device_id:'to'}}));
  vi.stubGlobal('fetch',caller);
  render(() => <Bridge screen={view('bridge','user')}/>);
  fireEvent.click(await screen.findByRole('button',{name:'このPCを選択'}));
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(3));
  expect(caller.mock.calls[1]?.[0]).toEqual('/api/pc-bridge/selection');
  expect(body(caller.mock.calls[1]?.[1])).toEqual({device_id:'to'});
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(0);
});

test('MCP接続中のサーバーだけでツール一覧を自動取得する',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({success:true,servers:[{name:'a',status:'connected'},{name:'b',status:'disconnected'}]}))
    .mockResolvedValueOnce(Response.json({success:true,server:'a',tools:[{name:'確認',description:'状態を読み取ります'}]}));
  vi.stubGlobal('fetch',caller);
  render(() => <Mcp screen={view('mcp','user')}/>);
  await waitFor(()=>expect(caller).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole('button',{name:'再起動'})).not.toBeInTheDocument();

  await screen.findByText('状態を読み取ります');
  expect(caller.mock.calls[1]?.[0]).toBe('/api/mcp/servers/a/tools');
});

test('外部接続は本人が設定を有効化してから許可し、設定保存だけでは接続しない',async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({profiles:[
    {id:'external',name:'確認用',user_id:'u',base_url:'https://fixture.example',enabled:true},
    {id:'other',name:'非公開',user_id:'other',base_url:'https://other.example',enabled:true},
  ]})).mockResolvedValueOnce(Response.json({settings:{remote_server_connection_enabled:true}}));
  vi.stubGlobal('fetch',caller);
  const updated = vi.fn();
  render(() => <Remote screen={{...view('remote','user'),remoteEnabled:false,remoteChanged:updated,capabilities:{profile:'personal',features:{remote_server_view:true}}}}/>);
  await screen.findByText('確認用');
  expect(screen.queryByText('非公開')).toBeNull();
  expect(button('接続テスト')).toBeDisabled();
  fireEvent.click(screen.getByRole('switch',{name:'外部への接続'}));
  await waitFor(() => expect(updated).toHaveBeenCalledWith(true));
  expect(caller.mock.calls.map(call => call[0])).toEqual(['/api/remote-servers','/api/users/me/settings']);
});

test('Enterpriseでは外部接続設定の直リンクも取得しない',async()=>{
  const caller = vi.fn<typeof fetch>();
  vi.stubGlobal('fetch',caller);
  render(() => <Settings {...view('remote')} remoteEnabled capabilities={{profile:'enterprise',features:{remote_server_view:true}}} />);
  flush();
  expect(screen.queryByText('外部サーバー',{selector:'button'})).not.toBeInTheDocument();
  expect(caller).not.toHaveBeenCalled();
});

test('採用記録の編集は測定条件と更新時刻を保持し、経路選出の変更を送らない',async()=>{
  const modelRecord = {
    label:'記録用', status:'testing', usage:'抽出', reason:'試験中', tags:['事務','日本語'],
    introduced_on:'2026-11-10', last_evaluated_on:'2026-11-20', updated_at:'2026-12-13T00:00:00Z',
    measurements:[{kind:'reported', measured_on:'2026-11-10', metrics:'10件', conditions:'合成', source:'検証記録'}],
  };
  const model_lifecycle = {
    statuses:[{id:'testing',label:'検証中'}],measurement_kinds:[{id:'reported',label:'申告'}],
    rows:[{id:'m',label:'試験',active_uses:[],record:modelRecord,history:[],history_count:0,effective_status:'testing'}],
  };
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({settings:{job_team:{model_lifecycle}}}))
    .mockResolvedValueOnce(Response.json({}, {status:409}));
  vi.stubGlobal('fetch',caller);
  render(() => <Lifecycle screen={{...view('lifecycle'),route:{section:'settings',id:'lifecycle',sub:'m'}}}/>);
  const field = await screen.findByLabelText('採否理由');
  fireEvent.input(field,{target:{value:'再確認が必要'}});
  flush();
  fireEvent.focusOut(field);
  await screen.findByRole('alert');
  const data = body(caller.mock.calls[1]?.[1]);
  expect(data.key).toBe('agent_jobs.model_lifecycle');
  expect(data.value.expected_updated_at).toBe(modelRecord.updated_at);
  expect(data.value.record.measurements).toEqual(modelRecord.measurements);
  expect(data.value.record.tags).toEqual(modelRecord.tags);
  expect(data.value.record).not.toHaveProperty('updated_at');
  expect(field).toHaveValue('再確認が必要');
});

test('管理者にはMCP設定を常時表示し、確認後に一度変更する',async()=>{
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({settings:{agents:{mcp:{enabled:true}}}}))
    .mockResolvedValueOnce(Response.json({servers:[]}))
    .mockResolvedValueOnce(Response.json({success:true,persisted:true,key:'mcp_enabled',value:false}))
    .mockResolvedValueOnce(Response.json({settings:{agents:{mcp:{enabled:false}}}}));
  vi.stubGlobal('fetch',caller);
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(() => <Mcp screen={view('mcp')}/>);
  await screen.findByText('登録されたサーバーはありません。');
  expect(caller).toHaveBeenCalledTimes(2);
  const toggle = await screen.findByRole('switch');
  fireEvent.click(toggle);
  expect(caller).toHaveBeenCalledTimes(2);
  fireEvent.click(toggle);
  await screen.findByText('サーバー設定を保存しました。');
  expect(caller.mock.calls.filter(call => call[1]?.method === 'PATCH')).toHaveLength(1);
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(body(caller.mock.calls[2]?.[1])).toEqual({key:'mcp_enabled',value:false,persist:true});
});

test('ユーザー管理で更新が拒否されても表示名・権限・チェック状態を保持する',async()=>{
  const account = {id:'other',role:'user',username:'other',email:'',display_name:'変更前',
    auth_source:'local',is_active:true,is_password_reset_required:false};
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({users:[account],total_count:1}))
    .mockResolvedValueOnce(Response.json({detail:'保存に失敗しました。'},{status:409}));
  vi.stubGlobal('fetch',caller);
  vi.spyOn(window,'confirm').mockReturnValue(true);
  render(() => <Users screen={{...view('users'),route:{section:'settings',id:'users',sub:'other'}}}/>);
  const field = await screen.findByLabelText('otherの表示名');
  const active = screen.getByLabelText('otherを有効にする');
  const role = screen.getByLabelText('otherの権限');
  fireEvent.input(field,{target:{value:'変更後'}});
  fireEvent.change(role,{target:{value:'admin'}});
  fireEvent.click(active);

  await screen.findByRole('alert');
  expect(field).toHaveValue('変更後');
  expect(active).not.toBeChecked();
  expect(role).toHaveValue('admin');
  expect(body(caller.mock.calls[1]?.[1])).toEqual({display_name:'変更後',role:'admin',is_active:false});
});

test('専用Chromiumの許可を旧Bridgeの既定OFFと混同せず、明示した項目だけを変更する',async()=>{
  const prefs = {enabled:true,jev_enabled:true,dedicated_enabled:false,jev_model:'configured',max_steps:30,timeout_seconds:300};
  const changed = {...prefs,jev_enabled:false};
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({settings:{browser_agent:{...prefs,jev_configured:true}}}))
    .mockResolvedValueOnce(Response.json({key:'browser_agent',success:true,persisted:true,value:changed}))
    .mockResolvedValueOnce(Response.json({settings:{browser_agent:{...changed,jev_configured:true}}}));
  vi.stubGlobal('fetch',caller);
  render(() => <Browser screen={view('browser')}/>);
  await screen.findByText('設定で許可');
  expect(caller).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByLabelText('Jevによる自動操作を許可'));
  flush();
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(2));
  expect(body(caller.mock.calls[1]?.[1])).toEqual({key:'browser_agent',value:changed,persist:true});
  expect(await screen.findByLabelText('Jevによる自動操作を許可')).not.toBeChecked();
});

test('スニペットは一覧の元の位置で更新し、成功後の追加で上書きしない',async()=>{
  const items = [{prefix:'memo',body:'挿入'},{prefix:'go',body:'送信',quickAccess:true}];
  const replace = vi.fn();
  const caller = vi.fn(async (_url:string,init:RequestInit)=>Response.json({settings:JSON.parse(String(init.body))}));
  vi.stubGlobal('fetch',caller);
  render(()=><Snippets value={{read:()=>items,replace}}><SnippetSettings screen={view('snippets','user')}/></Snippets>);
  flush();
  const field=screen.getAllByLabelText('本文')[1]!;
  fireEvent.input(field,{target:{value:'更新後'}});flush();
  fireEvent.blur(field);flush();
  await waitFor(()=>expect(replace).toHaveBeenCalledOnce());
  expect(screen.getAllByLabelText('本文')[2]).toHaveValue('');
  expect(replace).toHaveBeenCalledWith([items[0],{prefix:'go',body:'更新後',quickAccess:true}]);
  expect(JSON.parse(String(caller.mock.calls[0]?.[1].body))).toMatchObject({expected_snippet_owner:'u',expected_snippets:items});
});

test('定型文を続けて変えて閉じても、2件目は1件目の内容を照合値にして送る',async()=>{
  const items=[{prefix:'memo',body:'元'}];
  const first=Promise.withResolvers<Response>();
  const caller=vi.fn<typeof fetch>().mockReturnValueOnce(first.promise)
    .mockImplementation(async(_url,init)=>Response.json({settings:JSON.parse(String(init?.body))}));
  vi.stubGlobal('fetch',caller);
  render(()=><Snippets value={{read:()=>items,replace:vi.fn()}}><SnippetSettings screen={view('snippets','user')}/></Snippets>);
  flush();
  const field=screen.getAllByLabelText('本文')[0]!;
  fireEvent.input(field,{target:{value:'一回目'}});flush();
  fireEvent.blur(field);flush();
  await waitFor(()=>expect(caller).toHaveBeenCalledOnce());
  fireEvent.input(field,{target:{value:'二回目'}});flush();
  window.dispatchEvent(new Event('pagehide'));
  expect(caller).toHaveBeenCalledTimes(2);
  expect(caller.mock.calls[1]?.[1]?.keepalive).toBe(true);
  expect(body(caller.mock.calls[1]?.[1])).toMatchObject({
    snippets:[{prefix:'memo',body:'二回目'}],expected_snippets:[{prefix:'memo',body:'一回目'}],
  });
  first.resolve(Response.json({settings:body(caller.mock.calls[0]?.[1])}));
  window.dispatchEvent(new Event('pageshow'));
});

const creditAllowanceFixture: CreditAllowanceView = {
  provider: 'openai',
  funding_class: 'granted_credit',
  enabled: false,
  open: false,
  reason: 'allowance_disabled',
  reason_label: '月次配布クレジット利用枠が無効です（新規配布額の確認待ち）',
  safety_offset_usd: '-1.2',
  effective_cap_usd: '28.870000',
  limit_usd: '0.000000',
  binding: 'effective_cap',
  period_used_usd: '30.070000',
  plan: {
    monthly_fee_usd: '20',
    billing_day_of_month: 20,
    next_renewal_on: '2026-12-20',
  },
  grant: {
    amount_usd: '30.07',
    observed_at: '2026-12-13T15:00:00+00:00',
    source: 'owner_declared',
    grant_id: '2026-11-20-grant',
    expires_at: '2026-12-20T00:00:00+00:00',
  },
  balance: {
    amount_usd: '0',
    observed_at: '2026-12-13T15:00:00+00:00',
    source: 'owner_declared',
    target: 'openai_org_credit_balance',
  },
  period_usage: {
    amount_usd: '30.07',
    observed_at: '2026-12-13T15:00:00+00:00',
    source: 'owner_declared',
  },
  auto_recharge: {
    off: true,
    observed_at: '2026-12-13T15:00:00+00:00',
  },
  external_limit: {
    read_only: true,
    confirmed: true,
    enforce_limit_usd: '29.50',
    month: '2026-12',
    month_spend_usd: '30.07',
    observed_at: '2026-12-13T15:00:00+00:00',
    source: 'owner_declared',
    state: 'confirmed',
    recommended_usd: '29.50',
    recommended_exact: false,
  },
  epoch: {
    id: '2026-11-20-cycle',
    confirmed_at: '2026-12-13T15:00:00+00:00',
    pool_epoch_id: '2026-11-20-cycle',
    rotation_ready: false,
    rotation_missing: [],
  },
  terms: {},
  ledger: {
    settled_usd: '30.070000',
    uncertain_usd: '0.500000',
    reserved_usd: '0.250000',
    untracked_unknown: false,
    active_reservations_count: 1,
    uncertain_count: 1,
    uncertain_holds: [
      {
        id: 'res-uncertain-1',
        pool_id: 'openai:default',
        epoch_id: '2026-11-20-cycle',
        status: 'uncertain',
        kind: 'request',
        provider: 'openai',
        organization_id: '',
        model: 'gpt-5.6-luna',
        caller: 'job_worker',
        estimate_usd: '0.500000',
        actual_usd: null,
        created_at: '2026-12-13T14:00:00+00:00',
        expires_at: '2026-12-13T14:30:00+00:00',
        settled_at: null,
        detail: {},
      },
    ],
  },
  eligible_models: ['gpt-5.6-luna'],
  organization_id: '',
  external_reserve_usd: '0',
  legacy_history: { historical_grant_usd: '26' },
  config_version: 3,
  ledger_available: true,
};

test('符号付き安全補正値は0以下のみ受理し、保存ペイロードに固定cap_usdを含めない', () => {
  expect(validateSignedSafetyOffset('-1.2')).toEqual({ ok: true, value: '-1.2' });
  expect(validateSignedSafetyOffset('0')).toEqual({ ok: true, value: '0' });
  expect(validateSignedSafetyOffset('1.2').ok).toBe(false);
  expect(validateSignedSafetyOffset('abc').ok).toBe(false);

  const draft = draftFromView(creditAllowanceFixture);
  const payload = buildCreditAllowancePayload(creditAllowanceFixture, {
    ...draft,
    safetyOffsetUsd: '-1.5',
  }, '2026-12-14T00:00:00Z');
  expect(payload.safety_offset_usd).toBe('-1.5');
  expect(payload.expected_config_version).toBe(3);
  expect(payload).not.toHaveProperty('cap_usd');
  expect(payload).not.toHaveProperty('safety_margin_usd');
  expect((payload.external_limit as Record<string, unknown>).read_only).toBe(true);
});

test('補正値のみの保存で異なる確認元の証跡や時刻を更新せず、予定額を送信しない', () => {
  const initial: CreditAllowanceView = {
    ...creditAllowanceFixture,
    grant: { ...creditAllowanceFixture.grant!, source: 'provider_dashboard' },
    balance: { ...creditAllowanceFixture.balance!, source: 'provider_api', grant_only: true, purchased_balance_usd: '0' },
    period_usage: { ...creditAllowanceFixture.period_usage!, epoch_id: 'previous' },
    epoch: { ...creditAllowanceFixture.epoch!, confirmed_at: null },
    owner_observation: { planned_usd: '29.50' },
    external_limit: { ...creditAllowanceFixture.external_limit, source: 'provider_api', planned_usd: '29.50' },
  };
  const draft = { ...draftFromView(initial), safetyOffsetUsd: '-1.5' };
  const payload = buildCreditAllowancePayload(initial, draft);
  expect(payload.grant).toEqual(initial.grant);
  expect(payload.balance).toMatchObject({ source: 'provider_api', observed_at: initial.balance?.observed_at });
  expect(payload.balance).not.toHaveProperty('grant_only');
  expect(payload.balance).not.toHaveProperty('purchased_balance_usd');
  expect(payload.period_usage).toEqual(initial.period_usage);
  expect(payload.epoch).toMatchObject({ confirmed_at: null });
  expect(payload.external_limit).toMatchObject({
    source: 'provider_api', observed_at: initial.external_limit.observed_at,
  });
  expect(payload.external_limit).not.toHaveProperty('planned_usd');
  expect(payload).not.toHaveProperty('owner_observation');
  const changed = buildCreditAllowancePayload(initial, { ...draft, periodUsageAmountUsd: '31' }, '2026-12-15T00:00:00Z');
  expect(changed.period_usage).toMatchObject({
    amount_usd: '31', source: 'provider_dashboard', observed_at: '2026-12-15T00:00:00Z',
  });
});

test('利用枠画面で日次無料枠と月次配布クレジットを独立表示し、非管理者には編集欄を出さない', async () => {
  const caller = vi.fn<typeof fetch>().mockImplementation(async url => {
    if (url === '/api/usage/free-tier') {
      return Response.json({
        success: true,
        enabled: true,
        utc_date: '2026-12-14',
        groups: [{ group: 'gpt-6.1-sol', used_tokens: 1000, limit_tokens: 250000, remaining_tokens: 249000 }],
      });
    }
    if (url === '/api/credit-allowance/openai') {
      return Response.json({ ...creditAllowanceFixture, owner_observation: { planned_usd: '29.50' } });
    }
    if (url === '/api/provider-usage/limits') {
      return Response.json({ generated_at: '2026-12-14T00:00:00Z', providers: [] });
    }
    throw new Error('unexpected url: ' + String(url));
  });
  vi.stubGlobal('fetch', caller);
  render(() => <Quotas screen={view('usage', 'user')}/>);
  expect(await screen.findByText('日次無料枠')).toBeInTheDocument();
  expect(await screen.findByText(/gpt-6\.1-sol/)).toBeInTheDocument();
  expect((await screen.findAllByText('月のクレジット')).length).toBeGreaterThanOrEqual(1);
  expect(screen.getByText('停止中')).toBeInTheDocument();
  expect(screen.getByText(/月次配布クレジット利用枠が無効です（新規配布額の確認待ち）/)).toBeInTheDocument();
  expect(screen.getByText('-1.2 USD')).toBeInTheDocument();
  expect(screen.getByText('28.87 USD')).toBeInTheDocument();
  expect(screen.getByText(/毎月20日/)).toBeInTheDocument();
  expect(screen.getByText(/2026-12-20/)).toBeInTheDocument();
  expect(screen.getByText(/Enforce Limit 29.50 USD/)).toBeInTheDocument();
  expect(screen.getByText('外部上限（読取表示のみ）')).toBeInTheDocument();
  expect(screen.queryByText('確認記録と補正値')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '実績で精算' })).not.toBeInTheDocument();
  expect(screen.queryByText(/設定予定額/)).not.toBeInTheDocument();
});

test('管理者は符号付き補正値のみ保存でき、正の値は拒否・409時は入力を保持し、未確定予約を精算できる', async () => {
  const caller = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
    if (url === '/api/usage/free-tier') {
      return Response.json({ success: true, enabled: true, utc_date: '2026-12-14', groups: [] });
    }
    if (url === '/api/provider-usage/limits') {
      return Response.json({ generated_at: '2026-12-14T00:00:00Z', providers: [] });
    }
    if (url === '/api/credit-allowance/openai' && (!init?.method || init.method === 'GET')) {
      return Response.json({
        ...creditAllowanceFixture,
        balance: { ...creditAllowanceFixture.balance, source: 'provider_api' },
        owner_observation: { planned_usd: '29.50', reported_spend_usd: '30.07', reported_balance_usd: '0' },
        external_limit: { ...creditAllowanceFixture.external_limit, enforce_limit_usd: null, confirmed: false },
      });
    }
    if (url === '/api/credit-allowance/openai' && init?.method === 'PUT') {
      return Response.json({ detail: { code: 'config_version_conflict', message: '設定版が競合しています' } }, { status: 409 });
    }
    if (url === '/api/credit-allowance/openai/reconcile/res-uncertain-1' && init?.method === 'POST') {
      return Response.json({ ...creditAllowanceFixture, ledger: { ...creditAllowanceFixture.ledger, uncertain_count: 0, uncertain_holds: [] } });
    }
    throw new Error('unexpected call: ' + String(url));
  });
  vi.stubGlobal('fetch', caller);
  render(() => <Quotas screen={view('usage', 'admin')}/>);

  const offsetInput = await screen.findByLabelText('符号付き安全補正値 (USD)');
  expect(screen.getByText(/本人申告（未確認・送信許可の判定対象外）/)).toBeInTheDocument();
  expect(screen.getByText(/当期消費額 30.07 USD.*配布残高 0.00 USD.*設定予定額 29.50 USD/)).toBeInTheDocument();
  expect(screen.getByText('確認条件チェック')).toBeInTheDocument();
  expect(screen.getByLabelText('確認済み配布残高 (USD)')).toHaveAttribute('readonly');
  expect(screen.getByLabelText('外部 Enforce Limit 確認値 (USD)')).toHaveValue('');
  fireEvent.input(offsetInput, { target: { value: '1.2' } });
  flush();
  expect(button('記録する')).toBeDisabled();
  expect(screen.getByRole('alert')).toHaveTextContent('0 以下の符号付き数値のみ保存できます');

  fireEvent.input(offsetInput, { target: { value: '-1.5' } });
  flush();
  expect(button('記録する')).toBeEnabled();
  fireEvent.click(button('記録する'));
  expect(await screen.findByRole('alert')).toHaveTextContent('別の変更が先に保存されています');
  expect(offsetInput).toHaveValue('-1.5');

  const putCall = caller.mock.calls.find(([url, init]) => url === '/api/credit-allowance/openai' && init?.method === 'PUT');
  expect(putCall).toBeTruthy();
  const sent = body(putCall?.[1]);
  expect(sent.safety_offset_usd).toBe('-1.5');
  expect(sent.expected_config_version).toBe(3);
  expect(sent).not.toHaveProperty('cap_usd');
  expect(sent).not.toHaveProperty('safety_margin_usd');

  const actualInput = screen.getByLabelText('gpt-5.6-luna の確認済み実績額 (USD)');
  expect(actualInput).toHaveValue('');
  expect(button('実績で精算')).toBeDisabled();
  fireEvent.input(actualInput, { target: { value: '0.12' } });
  flush();
  fireEvent.click(button('実績で精算'));
  await waitFor(() => {
    expect(caller.mock.calls.some(([url, init]) =>
      url === '/api/credit-allowance/openai/reconcile/res-uncertain-1' && init?.method === 'POST'
    )).toBe(true);
  });
  const reconcileCall = caller.mock.calls.find(([url, init]) =>
    url === '/api/credit-allowance/openai/reconcile/res-uncertain-1' && init?.method === 'POST'
  );
  expect(body(reconcileCall?.[1])).toEqual({
    actual_usd: '0.12',
    source: 'provider_dashboard',
    note: 'UIから実績精算',
  });
});

test('用途で検索中に一致しなくなっても行を離れるまで採用記録を保持して一度保存する',async()=>{
  const row={id:'m',label:'試験',active_uses:[],record:{usage:'抽出',updated_at:'v1'},effective_status:'testing'};
  const model_lifecycle={rows:[row],statuses:[{id:'testing',label:'検証中'}],measurement_kinds:[]};
  const caller=vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({settings:{job_team:{model_lifecycle}}}))
    .mockResolvedValueOnce(Response.json({success:true,record:{updated_at:'v2'}}));
  vi.stubGlobal('fetch',caller);
  render(()=><Lifecycle screen={view('lifecycle')}/>);
  const input=await screen.findByLabelText('用途');
  fireEvent.input(screen.getByLabelText('採用記録を検索'),{target:{value:'抽出'}});
  flush();
  fireEvent.input(input,{target:{value:'分類'}});
  flush();
  expect(input).toBeVisible();
  expect(caller).toHaveBeenCalledOnce();
  fireEvent.focusOut(input);
  await waitFor(()=>expect(input).not.toBeInTheDocument());
  expect(caller).toHaveBeenCalledTimes(2);
  expect(body(caller.mock.calls[1]?.[1]).value.record.usage).toBe('分類');
});

test('マイク・スピーカー・Discordは機能ごとに状態とトグルを出し、保存失敗時も一覧を残して再試行できる', async () => {
  const initial = {
    features: { local_mic: true, discord_bot: false, web_ui: true },
    application_features: { voice_input: true, discord_bot: true },
    definitions: [
      { key: 'web_ui', label: 'WebUI', restart_required: false },
      { key: 'local_mic', label: 'ローカルマイク', restart_required: false },
      { key: 'discord_bot', label: 'Discord Bot', restart_required: true },
    ],
  };
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(initial))
    .mockResolvedValueOnce(Response.json({ detail: '一時的な障害' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json({
      status: 'updated',
      restart_required: true,
      features: { local_mic: true, discord_bot: true, web_ui: true },
      application_features: initial.application_features,
      definitions: initial.definitions,
    }));
  vi.stubGlobal('fetch', caller);
  render(() => <Runtime screen={view('runtime', 'admin')} />);
  const discordSwitch = await screen.findByRole('switch', { name: 'Discord Bot' });
  expect(screen.queryByRole('switch', { name: 'WebUI' })).toBeNull();
  expect(screen.getByText('WebUI')).toBeVisible();
  expect(discordSwitch.compareDocumentPosition(screen.getByText('WebUI')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(discordSwitch);
  flush();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('Discord Bot');
  expect(screen.getByRole('switch', { name: 'ローカルマイク' })).toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: '再試行' }));
  flush();
  await screen.findByText(/再起動待ち/);
  expect(screen.getByRole('switch', { name: 'Discord Bot' })).toBeChecked();
});

test('MCPサーバー一覧の取得が503でもMCP連携トグルと再試行が見える', async () => {
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ settings: { agents: { mcp: { enabled: true } } } }))
    .mockResolvedValueOnce(Response.json({ detail: 'unavailable' }, { status: 503 }));
  vi.stubGlobal('fetch', caller);
  render(() => <Mcp screen={view('mcp', 'admin')} />);
  await screen.findByRole('switch', { name: 'MCP連携' });
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('MCPサーバー一覧を取得できません');
  expect(screen.getByRole('button', { name: 'MCPサーバー一覧を再試行' })).toBeEnabled();
});

test('PC接続は管理者が操作許可を切り替えられ、PC未登録時はEmptyを表示する', async () => {
  const caller = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ settings: { pc_bridge: { remote_enabled: true } } }))
    .mockResolvedValueOnce(Response.json({ success: true, result: { devices: [], selected_device_id: null } }))
    .mockResolvedValueOnce(Response.json({ success: true, persisted: true, key: 'pc_bridge.remote_enabled', value: false }));
  vi.stubGlobal('fetch', caller);
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  render(() => <Bridge screen={view('bridge', 'admin')} />);
  await screen.findByText('登録されたPCはありません');
  const toggle = await screen.findByRole('switch', { name: '他のPCの操作を許可' });
  fireEvent.click(toggle);
  flush();
  await screen.findByText('サーバー設定を保存しました。');
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(body(caller.mock.calls[2]?.[1])).toEqual({ key: 'pc_bridge.remote_enabled', value: false, persist: true });
});

test('定型文は取得前・取得失敗・0件を区別し、失敗時は対象名入り再試行を出し遅延到着後も空のままにしない', async () => {
  const [items, setItems] = await import('solid-js').then(m => m.createSignal<{ prefix: string; body: string }[] | undefined>(undefined));
  const [status, setStatus] = await import('solid-js').then(m => m.createSignal<'loading' | 'ready' | 'error'>('loading'));
  const [err, setErr] = await import('solid-js').then(m => m.createSignal(''));
  const reload = vi.fn(() => {
    setStatus('loading');
    setErr('');
  });

  render(() => (
    <Snippets value={{ read: items, replace: v => { setItems(v); setStatus('ready'); setErr(''); }, status, error: err, reload }}>
      <SnippetSettings screen={view('snippets', 'user')} />
    </Snippets>
  ));
  flush();

  // 取得前は読み込み中のみ表示し、「まだありません」や空入力行は出さない
  expect(screen.getByLabelText('読み込み中')).toBeInTheDocument();
  expect(screen.queryByText('定型文はまだありません')).toBeNull();
  expect(screen.queryByLabelText('呼び出し名')).toBeNull();

  // 500 等の取得失敗時は対象名入りのエラーと「定型文を再試行」を出し、0件扱いしない
  setErr('サーバーエラー');
  setStatus('error');
  flush();
  expect(screen.getByRole('alert')).toHaveTextContent('定型文を取得できませんでした。サーバーエラー');
  expect(screen.queryByText('定型文はまだありません')).toBeNull();
  expect(screen.queryByLabelText('呼び出し名')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '定型文を再試行' }));
  flush();
  expect(reload).toHaveBeenCalledOnce();
  expect(screen.getByLabelText('読み込み中')).toBeInTheDocument();

  // 応答が後から届いたら既存定型文を表示する（空のままにしない）
  setItems([{ prefix: 'hello', body: 'こんにちは' }]);
  setStatus('ready');
  flush();
  expect(screen.queryByText('定型文はまだありません')).toBeNull();
  expect(screen.getAllByLabelText('呼び出し名')[0]).toHaveValue('hello');
  expect(screen.getAllByLabelText('本文')[0]).toHaveValue('こんにちは');
});

test('通知を変更して設定内検索から移動しても同じ保存を2回送らず、戻った時に保存済みの値を保つ', async () => {
  const saved = { task_notification_minutes_before: 15, task_notifications_default_enabled: true };
  const caller = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/users/me/notification-preferences') {
      if (init?.method === 'PATCH') {
        Object.assign(saved, JSON.parse(String(init.body)));
      }
      return Response.json({ ...saved });
    }
    return Response.json({ ok: true });
  });
  vi.stubGlobal('fetch', caller);

  const { createSignal } = await import('solid-js');
  const [route, setRoute] = createSignal<ScreenProps['route']>({ section: 'settings', id: 'notifications' });
  const props: ScreenProps = {
    get route() { return route(); },
    online: true,
    navigate: (section, id, sub) => setRoute({ section, ...(id ? { id } : {}), ...(sub ? { sub } : {}) }),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'user', username: 'test', display_name: 'テスト', auth_source: 'local' },
    capabilities: { profile: 'personal', features: {} },
  };
  render(() => <Settings {...props} />);
  const minutes = await screen.findByLabelText('開始の何分前');
  fireEvent.input(minutes, { target: { value: '27' } });
  flush();
  // 設定内検索欄にフォーカスが移る（blur）→ 検索して別ページへ移動
  fireEvent.blur(minutes);
  const search = document.querySelector('aside input[type="search"]')!;
  fireEvent.focusIn(search);
  fireEvent.input(search, { target: { value: '表示名' } });
  flush();
  fireEvent.keyDown(search, { key: 'Enter' });
  flush();

  await waitFor(() => expect(document.querySelector('#settings-account')).not.toBeNull());
  const patches = caller.mock.calls.filter(([url, init]) => url === '/api/users/me/notification-preferences' && init?.method === 'PATCH');
  expect(patches).toHaveLength(1);
  expect(body(patches[0]?.[1])).toMatchObject({ task_notification_minutes_before: 27 });

  // 通知ページへ戻った時にキャッシュが古い15ではなく27を保つ
  setRoute({ section: 'settings', id: 'notifications' });
  flush();
  await waitFor(() => expect(screen.getByLabelText('開始の何分前')).toHaveValue(27));
});
