import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import {visibleSections} from './sections';
import Settings from './index';

const ok = (value:unknown) => Response.json(value);
const click = (text:string|RegExp) => { fireEvent.click(screen.getByRole('button',{name:text}));flush(); };
function mount(id:string,handler:(url:string,init:RequestInit)=>Response,role='admin',profile='personal') {
  const caller = vi.fn<typeof fetch>(async (url,init) => handler(String(url),init ?? {}));
  vi.stubGlobal('fetch',caller);
  const props:ScreenProps = {
    route:{section:'settings',id}, user:{id:'u',role,username:'u',display_name:'本人',auth_source:'local'},
    capabilities:{profile,features:{}}, projectId:'p', projectName:'資料', online:true,
    registerGuard:() => () => {}, navigate:vi.fn(),
  };
  const Component=visibleSections(props).find(s=>s.key===id)?.component;
  render(() => Component?<Component screen={props}/>:<Settings {...props}/>);
  return caller;
}
afterEach(() => {vi.unstubAllGlobals();vi.restoreAllMocks();});

test('知識ソースの検索は現在のプロジェクトを渡し、外部URL以外をリンク化しない',async () => {
  const caller=mount('knowledge-sources',url => url === '/api/knowledge/sources' ? ok({sources:[]}) :
    ok({results:[{score:0.9,source:{name:'社内資料'},document:{path:'説明書'},chunk:{text:'検索できました'},url:'javascript:alert(1)'}]}),'user');
  const input=await screen.findByPlaceholderText('文書、見出し、固有名詞を検索');
  fireEvent.input(input,{target:{value:'  説明書  '}});flush();
  fireEvent.submit(input.closest('form')!);
  await screen.findByText('検索できました');
  expect(screen.queryByRole('link',{name:'原文を開く'})).toBeNull();
  expect(caller).toHaveBeenCalledWith('/api/knowledge/search',expect.objectContaining({
    method:'POST',body:JSON.stringify({query:'説明書',project_id:'p',top_k:5}),
  }));
});

test('Clipの分類先を追加し、InboxとFilmを除外しfallbackを持たせない',async () => {
  const original={node_id:'a',label:'メモ',routing_hint:'',enabled:true,breadcrumb:[],fallback:true};
  const inbox={node_id:'inbox-1',label:'Inbox',routing_hint:'',enabled:true,breadcrumb:['Inbox'],fallback:true};
  const caller=mount('clip-ingest',(url,init) => {
    if (url.startsWith('/api/docs/pages?')) return ok({pages:[
      {id:'b',title:'資料',breadcrumb:['運用']},
      {id:'c',title:'禁止先',breadcrumb:['Film']},
      {id:'d',title:'Inbox',breadcrumb:['Inbox']},
      {id:'e',title:'クリップ受付箱',breadcrumb:['クリップ受付箱']},
    ]});
    return ok({settings:init.method === 'PATCH' ? JSON.parse(String(init.body)) : {clip_ingest:{targets:[original,inbox]}}});
  });
  expect(await screen.findByLabelText('メモの説明')).toBeVisible();
  expect(screen.queryByRole('button',{name:'Inbox'})).toBeNull();
  expect(screen.queryByLabelText(/分類できなかった場合/)).toBeNull();

  fireEvent.click(screen.getByRole('switch'));flush();
  fireEvent.input(screen.getByRole('searchbox'),{target:{value:'資料'}});flush();
  await screen.findByText('運用 / 資料');
  expect(screen.queryByText(/禁止先/)).toBeNull();
  expect(screen.queryByText(/^Inbox$/)).toBeNull();
  expect(screen.queryByText(/クリップ受付箱/)).toBeNull();
  click('運用 / 資料');
  await waitFor(()=>expect(caller.mock.calls.filter(([,init])=>init?.method==='PATCH')).toHaveLength(2));
  const patch=caller.mock.calls.at(-1);
  expect(JSON.parse(String(patch?.[1]?.body))).toEqual({clip_ingest:{targets:[
    {...original,enabled:false,fallback:false},
    {node_id:'b',label:'資料',routing_hint:'',enabled:true,breadcrumb:['運用'],fallback:false},
  ]}});
});

test('Cookie管理は状態だけを表示し、選択領域を開いただけでは更新しない',async () => {
  const caller=mount('cookie-management',() => ok({source:'server_shared',status:'available',configured:true,detail:'非表示項目'}));
  const picker=vi.spyOn(HTMLInputElement.prototype,'click').mockImplementation(()=>{});
  await screen.findByText('利用可能 ・ サーバー共有を適用中');
  expect(screen.queryByText('非表示項目')).toBeNull();
  expect(screen.queryByText('個人用の設定を削除')).toBeNull();
  click('Cookieファイルを選択またはドロップ');
  expect(picker).toHaveBeenCalledOnce();
  expect(caller).toHaveBeenCalledOnce();
});

test('フィードバックは管理者が行内で回答を確認して解決済みにできる',async () => {
  const caller=mount('feedback',(url,init) => init.method==='POST' ? ok({success:true}) :
    ok({feedback:[{id:'entry',category:'slow',message:'出力',comment:'反応が遅い',user_input:'質問文',resolved:false}],count:1}));
  await screen.findByText('反応が遅い');

  expect(screen.getByText('質問文')).toBeVisible();
  click('解決済みにする');
  await waitFor(()=>expect(caller).toHaveBeenCalledWith('/api/feedback/entry/resolve',expect.objectContaining({method:'POST'})));
});

test.each([['feedback','user','personal'],['cookie-management','admin','enterprise']])(
  '表示できない画面 %s は直接URLを開いても取得しない',(id,role,profile)=>{
    const caller=mount(id!,()=>ok({}),role,profile);
    flush();
    expect(caller.mock.calls.some(([path])=>String(path).includes(id==='feedback'?'feedback':'cookie'))).toBe(false);
    expect(screen.getByText('該当する設定が見つかりません。')).toBeVisible();
  });

test('提供元の任意IDの保存は候補選択や会話の切り替えと独立する',async () => {
  const caller=mount('connection',(url,init)=>url.startsWith('/api/free-team')?ok({profile:{},candidates:[]}):init.method === 'POST' ? ok({success:true,provider:'test',model:'custom'}) :
    ok({providers:[{id:'test',label:'候補',models:[{id:'standard',label:'既定'}],configured_model:'standard',supports_custom_model:true}]}));
  const model=await screen.findByLabelText('既定モデル');
  fireEvent.change(model,{target:{value:'__custom__'}});flush();
  const input=screen.getByLabelText('カスタムモデルID');
  fireEvent.input(input,{target:{value:'  custom  '}});flush();
  fireEvent.keyDown(input,{key:'Enter'});flush();
  expect(caller.mock.calls.some(([,opts])=>opts?.method==='POST')).toBe(false);
  fireEvent.blur(input);
  await screen.findByText('既定モデルを保存しました。');
  expect(caller).toHaveBeenCalledWith('/api/llm/provider-settings',expect.objectContaining({
    method:'POST',body:JSON.stringify({provider:'test',model:'custom'}),
  }));
});

test('接続中の提供元には別のモデルIDを上書きせず会話画面へ案内する', async()=>{
  const caller=mount('connection',url=>url.startsWith('/api/llm')?ok({current:{provider:'test',model:'a'},providers:[
    {id:'test',label:'候補',models:[{id:'a'},{id:'b'}],configured_model:'a',supports_custom_model:true},
  ]}):ok({profile:{},candidates:[]}));
  expect(await screen.findByLabelText('既定モデル')).toBeDisabled();
  expect(screen.getByLabelText('カスタムモデルID')).toBeDisabled();
  expect(screen.getByRole('button',{name:'チャットを開く'})).toBeVisible();
  expect(caller.mock.calls.some(([,opts])=>opts?.method==='POST')).toBe(false);
});

const preferences={settings:{
  model_routing:{media:{image_mode:'auto',video_mode:'off'},classes:{audio:{provider:'openai',model:'whisper'}}},
  external_model_privacy:{mode:'protected',review_policy:'high_risk'},
}};
test('提供元から移した読み取りと外部送信は、同じキーへ保存し、直接送信の確認を残す',async()=>{
  const handler=(_url:string,init:RequestInit)=>init.method==='PATCH'?ok({success:true}):ok(preferences);
  const sent=(caller:ReturnType<typeof mount>)=>caller.mock.calls.filter(([,init])=>init?.method==='PATCH').map(([,init])=>JSON.parse(String(init?.body)));

  const media=mount('media',handler);
  fireEvent.change(await screen.findByLabelText('画像の読み取り'),{target:{value:'off'}});flush();
  await waitFor(()=>expect(sent(media)).toEqual([{key:'model_routing.media.image_mode',value:'off',persist:true}]));
  expect(screen.getByLabelText('動画の読み取り')).toHaveValue('off');
  expect(screen.getByText(/whisper/)).toBeVisible();

  const sending=mount('external-sending',handler);
  const mode=await screen.findByLabelText('送信方針');
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false);
  fireEvent.change(mode,{target:{value:'direct'}});flush();
  expect(confirm).toHaveBeenCalledOnce();
  expect(mode).toHaveValue('protected');
  fireEvent.change(mode,{target:{value:'local_only'}});flush();
  await waitFor(()=>expect(sent(sending)).toEqual([{key:'external_model_privacy.mode',value:'local_only',persist:true}]));
});

test('読み取りと外部送信は、管理者以外には値だけを見せる',async()=>{
  const caller=mount('external-sending',()=>ok(preferences),'user');
  expect(await screen.findByLabelText('送信方針')).toBeDisabled();
  expect(screen.getByLabelText('送信前の確認')).toHaveValue('high_risk');
  expect(screen.getByLabelText('送信前の確認')).toBeDisabled();
  expect(caller).toHaveBeenCalledOnce();
});

test('解決済みを含む一覧で処理した後、未解決一覧から同じ項目を再処理できない',async()=>{
  let resolved=false;
  const caller=mount('feedback',(url,init)=>{
    if (init.method==='POST') {
      resolved=true;
      return ok({success:true});
    }
    const entry={id:'audit',category:'other',message:'要調査',resolved};
    return ok({feedback:resolved && url.endsWith('false')?[]:[entry]});
  });
  const toggle=()=>{fireEvent.click(screen.getByLabelText('解決済みも含める'));flush();};
  await screen.findByText('要調査');
  toggle();
  await screen.findByText('要調査');
  click('解決済みにする');
  await screen.findByText(/^解決済み /);
  toggle();
  await screen.findByText('0件');
  expect(screen.queryByText('解決済みにする')).toBeNull();
  expect(caller.mock.calls.filter(([,init])=>init?.method==='POST')).toHaveLength(1);
});

test('自動失敗記録の要約とともにタスク・実行IDと入力を保持する',async()=>{
  const comment=JSON.stringify({error_type:'Error',error_message:'失敗',source:'job',operation:'run',
    task_id:'task-1',run_id:'run-2',input_summary:'入力要約',stack_trace:'trace details'});
  mount('feedback',()=>ok({feedback:[{id:'auto',category:'auto_failure',comment,message:'回答',user_input:'質問'}]}));
  await screen.findByText('Error: 失敗');
  expect(screen.getByText(/task-1/)).toHaveTextContent(/run-2.*入力要約/);
  expect(screen.getByText('質問')).toBeVisible();
  click('スタックトレース');
  expect(screen.getByText('trace details')).toBeVisible();
});
