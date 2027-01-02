import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Screen from './index';

const item = (value:string,version=1)=>({
  id:'item-'+version,version,user_id:'me',scope_type:'user',scope_id:'me',status:'active',memory_type:'fact',
  dedupe_key:'personal-fact:key',structured_data:{personal_fact:{category:'好み',field:'好きな色',value}},
  source_type:'agent_tool_current_chat',evidence_span:{personal_fact_quote:'好きな色は'+value+'です'},
});
const page=(...memories:unknown[])=>Response.json({success:true,memories,has_more:false});
const receipt=(memory:ReturnType<typeof item>)=>Response.json({success:true,memory,memory_id:memory.id});
const button=(name:string)=>screen.getByRole('button',{name});
const click=(name:string)=>{fireEvent.click(button(name));flush();};
const input=(name:string,value:string)=>{fireEvent.input(screen.getByLabelText(name),{target:{value}});flush();};
function mount(caller:typeof fetch) {
  const [id,setId]=createSignal('me');
  const navigate=vi.fn();
  const guards=new Set<()=>boolean>();
  const props:ScreenProps={
    route:{section:'personal'},get user(){return {id:id(),username:'me',display_name:'小川',role:'user',auth_source:'local'};},
    capabilities:{profile:'personal',features:{}},online:true,navigate,
    registerGuard(fn){guards.add(fn);return ()=>{guards.delete(fn);};},
  };
  vi.stubGlobal('fetch',caller);
  render(()=><Screen {...props}/>);
  return {setId,navigate,guards};
}
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});

test('本人情報の新規作成は入力から構造化し、通信エラー後は同じ操作IDで照合',async()=>{
  const writes:RequestInit[]=[];
  const row=item('藍色');
  mount(async (url,init)=>{
    if(init?.method==='POST'){
      writes.push(init);
      return writes.length===1 ? Response.json({},{status:503}) : receipt(row);
    }
    expect(String(url)).toContain('scope=user&personal_facts_only=true');
    return writes.length>1?page(row):page();
  });
  await screen.findByText('登録済みの項目はありません。');
  click('項目を追加');
  input('分類','好み');input('項目名','好きな色');input('内容','藍色');
  click('保存');await screen.findByRole('alert');click('保存');
  await screen.findByText('藍色');
  expect(writes).toHaveLength(2);
  expect(writes[0]?.body).toEqual(writes[1]?.body);
  expect(JSON.parse(String(writes[0]?.body))).toEqual({scope:'user',memory_type:'fact',create_only:true,
    structured_data:row.structured_data,idempotency_key:expect.any(String)});
  expect(new Headers(writes[0]?.headers).get('X-AoiTalk-Memory-Owner')).toBe('me');
});

test('AIによる競合は下書きと最新版を並べる。明示してから新しいIDと版に反映する',async()=>{
  const caller=vi.fn<typeof fetch>().mockResolvedValueOnce(page(item('藍色')))
    .mockResolvedValueOnce(Response.json({},{status:409})).mockResolvedValueOnce(page(item('桜色',2)))
    .mockResolvedValueOnce(receipt(item('若草色',3))).mockResolvedValueOnce(page(item('若草色',3)));
  const {guards}=mount(caller);
  await screen.findByText('藍色');click('好きな色を編集');input('内容','若草色');
  const confirmSpy=vi.spyOn(window,'confirm');
  expect([...guards]).toHaveLength(0);
  expect(sessionStorage.length).toBe(0);
  click('保存');
  await screen.findByText(/第2版.*桜色/);
  expect(screen.getByLabelText('内容')).toHaveValue('若草色');
  expect(caller).toHaveBeenCalledTimes(3);
  click('入力内容を最新版に反映');await screen.findByText('若草色');
  for (const [index,version] of [[1,1],[3,2]] as const) {
    const request=caller.mock.calls[index]!;
    expect(request[0]).toBe('/api/memories/item-'+version);
    expect(request[1]?.method).toBe('PATCH');
    expect(JSON.parse(String(request[1]?.body))).toEqual({version,structured_data:item('若草色').structured_data});
  }
  expect(confirmSpy).not.toHaveBeenCalled();
});

test('過去版の原文は履歴だけに表示し編集不可。旧サーバーや別人の応答は拒否',async()=>{
  const caller=vi.fn<typeof fetch>().mockResolvedValueOnce(page(item('藍色')))
    .mockResolvedValueOnce(page({...item('桜色'),status:'superseded'}))
    .mockResolvedValueOnce(page({...item('秘密'),scope_id:'other'}))
    .mockResolvedValueOnce(Response.json({success:true,memories:[]}));
  mount(caller);
  await screen.findByText('藍色');
  expect(screen.queryByText('好きな色は藍色です')).toBeNull();
  click('変更履歴');await screen.findByText('好きな色は桜色です');
  expect(caller.mock.calls[1]?.[0]).toContain('include_history=true');
  expect(screen.queryByText('項目を追加')).toBeNull();
  expect(screen.queryByRole('button',{name:'好きな色を編集'})).toBeNull();
  click('現在の情報に戻る');
  await screen.findByRole('alert');
  expect(screen.queryByText('秘密')).toBeNull();
  click('再試行');await screen.findByRole('alert');expect(button('項目を追加')).toBeDisabled();
});

test('別ユーザーへの切替時に旧応答を破棄。各分野は同じ階層から既存URLへ移動する',async()=>{
  const pending=Promise.withResolvers<Response>();
  const {setId,navigate}=mount(vi.fn<typeof fetch>().mockReturnValueOnce(pending.promise).mockResolvedValueOnce(page()));
  setId('other');flush();
  pending.resolve(page(item('非公開')));
  await screen.findByText('登録済みの項目はありません。');
  await waitFor(()=>expect(screen.queryByText('非公開')).toBeNull());
  click('期限');click('在庫');click('家計簿');click('職歴');click('台帳履歴');
  expect(navigate.mock.calls).toEqual([['personal','ledger','deadline'],['personal','ledger','inventory'],
    ['personal','finance'],['personal','career'],['personal','ledger','history']]);
});

test('同じ行でドラッグを終えても編集を開かず、次のキーボード操作は有効',async()=>{
  mount(async()=>page(item('藍色')));
  await screen.findByText('藍色');
  const row=button('好きな色を編集');
  fireEvent.pointerDown(row,{clientX:12,clientY:10});
  fireEvent.pointerMove(row,{clientX:100,clientY:10});
  fireEvent.click(row,{clientX:100,clientY:10,detail:1});flush();
  expect(screen.queryByLabelText('内容')).toBeNull();
  fireEvent.click(row,{detail:0});flush();
  expect(screen.getByLabelText('内容')).toHaveValue('藍色');
  fireEvent.keyDown(screen.getByLabelText('内容'),{key:'Escape'});flush();
  await waitFor(()=>expect(button('好きな色を編集')).toHaveFocus());
});
