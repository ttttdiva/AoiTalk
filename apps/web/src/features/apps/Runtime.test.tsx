import { afterEach, expect, test, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { flush } from 'solid-js';

import type { ScreenProps } from '../../platform';
import { endpoint, pending, reconcile, submit, validateRun, type Descriptor, type Run } from './action';
import Runtime from './Runtime';

const scope = { app:'notes', project:'group', user:'user1' };
const action:Descriptor = {
  action_id:'a', label:'分析する', available:true, target_key:'analyze', execution_target_id:'local',
  input_schema:{},output_schema:{},capabilities:[],execution:{kind:'target_command', mode:'finite'},
};

function run(key:string, status:Run['status']='succeeded'):Run {
  return {id:'result', action_id:'a', app_id:scope.app, project_id:scope.project,
    idempotency_key:key, release_id:'version', target_id:'local',result:'出力を確認',
    mode:'finite',process_status:'exited',readiness_status:'not_required',status,exit_code:0};
}

const view:ScreenProps = {
  route:{section:'apps',id:scope.app,sub:scope.project}, online:true, registerGuard:() => () => {},
  navigate:vi.fn(),user:{id:scope.user,username:'one',display_name:'名前',role:'user',auth_source:'local'},
};

afterEach(() => {
  const key = pending(scope,'a');
  if (key) validateRun(scope,run(key));
  localStorage.clear();
  vi.unstubAllGlobals();
});

test('実行先と操作は配布版の契約から解決し、フォームの入力だけを1回送る',async()=>{
  const receiver = vi.fn(async (url:string, init:RequestInit) => {
    if (url.endsWith('/runtime?project_id=group')) return Response.json({
      app_id:'notes', actions:[action], release:{id:'version', version:'1.1'}, target:{target_key:'analyze'},
      availability:{available:true}, latest_runs:[], ui:{schema_version:1,root:{
        kind:'form', action_id:'a', fields:[{name:'comment',kind:'text',label:'コメント',required:true}],
      }},
    });
    const headers = new Headers(init.headers);
    return Response.json({run:run(headers.get('Idempotency-Key')!)});
  });
  vi.stubGlobal('fetch', receiver);
  const {artifact} = await captureArtifact(async()=>{
    render(() => <Runtime screen={view} appId="notes" canRun />);
    fireEvent.input(await screen.findByRole('textbox'),{target:{value:'記録'}});
    fireEvent.click(screen.getByRole('button',{name:'分析する'}));
    await screen.findByText(/出力を確認/);
  },{scenario:'app-action'});
  expectNoDiagnostics(artifact);
  expect(receiver).toHaveBeenCalledTimes(2);
  expect(receiver.mock.calls[1]?.[0]).toBe('/api/apps/notes/actions/a/runs?project_id=group');
  expect(receiver.mock.calls[1]?.[1]?.body).toEqual(JSON.stringify({input:{comment:'記録'}}));
  expect(new Headers(receiver.mock.calls[1]?.[1]?.headers).get('Idempotency-Key')).toBeTruthy();
  expect(pending(scope,'a')).toBeFalsy();
});

test('未確定POSTの同一操作を禁止し、状態照会で照合。別ユーザーの実行で解除しない',async()=>{
  const caller = vi.fn<typeof fetch>().mockRejectedValueOnce(new Error('接続切断'));
  vi.stubGlobal('fetch',caller);
  const {signal} = new AbortController();
  await expect(submit(scope,action,{text:'非公開入力'},signal)).rejects.toMatchObject({status:0});
  const key = pending(scope,'a')!;
  expect(key).toBeTruthy();
  expect(JSON.stringify(localStorage)).not.toContain('非公開入力');
  expect(pending({...scope,user:'user2'},'a')).toBeFalsy();
  await expect(submit(scope,action,{},signal)).rejects.toMatchObject({status:409});
  expect(caller).toHaveBeenCalledTimes(1);
  expect(() => validateRun(scope,{...run(key),project_id:'other'})).toThrow();
  expect(pending(scope,'a')).toEqual(key);
  caller.mockResolvedValueOnce(Response.json({runs:[run(key,'running')]}));
  expect((await reconcile(scope,'a',key,signal))?.status).toBe('running');
  expect(pending(scope,'a')).toEqual(key);
  caller.mockResolvedValueOnce(Response.json({runs:[run(key)]}));
  expect((await reconcile(scope,'a',key,signal))?.status).toBe('succeeded');
  expect(pending(scope,'a')).toBeFalsy();
  expect(caller.mock.calls[2]?.[0]).toContain('idempotency_key='+key);
});

test('不正な添付メタデータは実行前に拒否し、同じ入力を自動再送しない',async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({id:'file'}));
  vi.stubGlobal('fetch',caller);
  const file = new File(['test'],'test.txt');
  await expect(submit(scope,action,{file},new AbortController().signal)).rejects.toMatchObject({status:502});
  expect(caller.mock.calls[0]?.[0]).toBe(endpoint(scope,'/actions/a/files'));
  expect(caller).toHaveBeenCalledTimes(1);
  expect(pending(scope,'a')).toBeFalsy();
});

test('実行権限がなければ操作はできない',async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id:'notes', actions:[action], release:{id:'version', version:'1.1'}, target:{target_key:'analyze'},
    availability:{available:true}, latest_runs:[], ui:{schema_version:1,root:{kind:'button', action_id:'a'}},
  }));
  vi.stubGlobal('fetch',caller);
  render(() => <Runtime screen={view} appId="notes" canRun={false} />);
  await waitFor(() => expect(screen.getByRole('button',{name:'分析する'})).toBeDisabled());
  flush();
  expect(caller).toHaveBeenCalledTimes(1);
});

test('受付応答が失われた後はキー照合だけを実行し、解除操作だけでは再送しない', async()=>{
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id:'notes', actions:[action], release:{id:'version', version:'1.1'}, target:{target_key:'analyze'},
    availability:{available:true}, latest_runs:[], ui:{schema_version:1,root:{kind:'button', action_id:'a'}},
  })).mockRejectedValueOnce(new Error('接続切断')).mockResolvedValueOnce(Response.json({runs:[]}));
  vi.stubGlobal('fetch',caller);
  vi.spyOn(window,'confirm').mockReturnValue(true);
  render(() => <Runtime screen={view} appId="notes" canRun />);
  fireEvent.click(await screen.findByRole('button',{name:'分析する'}));
  const release = await screen.findByRole('button',{name:'再実行の保護を解除'});
  expect(screen.getByRole('button',{name:'分析する'})).toBeDisabled();
  const sentKey = new Headers(caller.mock.calls[1]?.[1]?.headers).get('Idempotency-Key');
  expect(caller.mock.calls[2]?.[0]).toContain('idempotency_key='+sentKey);
  fireEvent.click(release);
  await waitFor(() => expect(screen.getByRole('button',{name:'分析する'})).toBeEnabled());
  expect(caller.mock.calls.filter(([,init])=>init?.method==='POST')).toHaveLength(1);
});

test('操作定義がない版では赤い警告を出さずZIP利用の1文だけを表示する', async () => {
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id: 'notes',
    actions: [],
    release: { id: 'v1', version: '0.1.0' },
    availability: { available: false, reason: '利用可能なAction execution targetがありません' },
    latest_runs: [],
    ui: null,
  }));
  vi.stubGlobal('fetch', caller);
  render(() => <Runtime screen={view} appId="notes" canRun />);
  expect(await screen.findByText('この版は、AoiTalkの画面からは実行できません。')).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByText(/Action execution target/)).toBeNull();
  expect(screen.queryByText('この配布版に操作画面はありません。')).toBeNull();
});

test('操作はあるが実行先が使えない時は自然な日本語で理由を表示し、未知の理由は元の文を添える', async () => {
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id: 'notes',
    actions: [action],
    release: { id: 'v1', version: '0.1.0' },
    availability: { available: false, reason: '利用可能なAction execution targetがありません' },
    latest_runs: [],
    ui: { schema_version: 1, root: { kind: 'button', action_id: 'a' } },
  }));
  vi.stubGlobal('fetch', caller);
  const { unmount } = render(() => <Runtime screen={view} appId="notes" canRun />);
  expect(await screen.findByRole('alert')).toHaveTextContent('実行先のPCが利用できません。');
  expect(screen.queryByText(/Action execution target/)).toBeNull();
  unmount();

  const callerOffline = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id: 'notes',
    actions: [action],
    release: { id: 'v1', version: '0.1.0' },
    availability: { available: false, reason: 'Target is offline' },
    latest_runs: [],
    ui: { schema_version: 1, root: { kind: 'button', action_id: 'a' } },
  }));
  vi.stubGlobal('fetch', callerOffline);
  const { unmount: unmountOffline } = render(() => <Runtime screen={view} appId="notes" canRun />);
  expect(await screen.findByRole('alert')).toHaveTextContent('実行先のPCにつながっていません。');
  expect(screen.queryByText(/offline/i)).toBeNull();
  unmountOffline();

  const caller2 = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({
    app_id: 'notes',
    actions: [action],
    release: { id: 'v1', version: '0.1.0' },
    availability: { available: false, reason: 'unexpected backend reason xyz' },
    latest_runs: [],
    ui: { schema_version: 1, root: { kind: 'button', action_id: 'a' } },
  }));
  vi.stubGlobal('fetch', caller2);
  render(() => <Runtime screen={view} appId="notes" canRun />);
  const unknownAlert = await screen.findByRole('alert');
  expect(unknownAlert).toHaveTextContent('今は実行できません。');
  expect(unknownAlert).toHaveTextContent('unexpected backend reason xyz');
});
