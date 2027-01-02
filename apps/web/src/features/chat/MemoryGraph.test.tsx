import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { idle } from './live';
import { MemoryView } from './MemoryView';

const source = {
  id:'a',scope_type:'user',version:4,status:'active',content:'本文を表示',expires_at:null,
};
const hit = {kind:'conversation',ref_key:'ref',call_id:'call',source_id:'past',title:'過去の会話',
  href:'https://untrusted.invalid/',excerpt:'参照結果'};
function projection() {
  return {success:true,status:'available',binding:{session_id:'s',message_id:'m',active_branch:true},
    observation:{history:[],stages:{context_budget:{status:'completed'}},items:[
      {memory_id:'a',candidate_rank:1,title:'選択された項目',version:4,scope:'user',selected:true,excerpt:'抜粋'},
      {memory_id:'b',candidate_rank:2,title:'対象外の候補',version:2,scope:'project',selected:false,excerpt:'別の抜粋'},
    ]},tool_recall:{items:[hit]}};
}
function mount(original:()=>Response|Promise<Response>,selection:()=>unknown=projection) {
  const caller=vi.fn<typeof fetch>(async url => {
    if (String(url).includes('memory-selection?')) return Response.json(selection());
    if (url==='/api/memories/a') return original();
    throw new Error('unexpected path');
  });
  vi.stubGlobal('fetch',caller);
  const open=vi.fn();
  const [id,change]=createSignal('s');
  render(() => <MemoryView id={id()} rows={[{id:'m',session_id:id(),role:'assistant',content:'回答'}]} generation={idle()}
    sent={undefined} revision={0} online open={open}/>);
  return {open,caller,change};
}
const button=(name:string|RegExp) => screen.getByRole('button',{name});
const click=(name:string|RegExp) => {fireEvent.click(button(name));flush();};
afterEach(()=>vi.unstubAllGlobals());

test('候補と原本順位から同じ本文を開く。変換確定・キーリピートで原本を要求しない',async()=>{
  const {caller}=mount(()=>Response.json({success:true,memory:source}));
  const candidate=await screen.findByRole('button',{name:'選択された項目の原本を開く'});
  expect(button('対象外の候補の原本へ')).toBeVisible();
  for (const event of [{key:'Enter',isComposing:true},{key:'Enter',keyCode:229},{key:' ',repeat:true}]) {
    fireEvent.keyDown(candidate,event);flush();
  }
  expect(caller).toHaveBeenCalledOnce();
  fireEvent.keyDown(candidate,{key:'Enter'});flush();
  await screen.findByText('本文を表示');
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.keyDown(screen.getByRole('region',{name:'参照した原本'}),{key:'Escape'});flush();
  expect(candidate).toHaveFocus();
  fireEvent.keyDown(button('選択された項目の原本へ'),{key:' '});flush();
  await screen.findByText('本文を表示');
  expect(caller).toHaveBeenCalledTimes(3);
  expect(caller.mock.calls[2]?.[1]?.cache).toBe('no-store');
});

test.each([{id:'other'},{scope_type:'project'},{status:'forgotten'},{expires_at:'2000-01-01T00:00:00Z'},
  {expires_at:'invalid'},{version:5}])('古い版・別範囲・無効な原本を表示しない %o',async patch=>{
  mount(()=>Response.json({success:true,memory:{...source,...patch}}));
  await screen.findByText('選択された項目');
  click('選択された項目の原本へ');
  expect(await screen.findByRole('alert')).toHaveTextContent('有効状態');
  expect(screen.queryByText('本文を表示')).toBeNull();
});

test('原本取得時の403は候補と抜粋も破棄する',async()=>{
  mount(()=>Response.json({detail:'非公開'},{status:403}));
  await screen.findByText('選択された項目');
  click('選択された項目の原本へ');
  expect(await screen.findByRole('alert')).toHaveTextContent('権限');
  expect(screen.queryByText('抜粋')).toBeNull();
  expect(screen.queryByText('非公開')).toBeNull();
});

test('実検索は参照元を再照合して選択した会話のみを開く',async()=>{
  let changed=false;
  const {open,caller}=mount(()=>Response.json({}),()=>{
    const value=projection();
    value.tool_recall.items=[{...hit,excerpt:'再照合した本文',source_id:changed?'other':hit.source_id}];
    return value;
  });
  await screen.findByText('選択された項目');
  click(/^実検索/);
  click('過去の会話の原本へ');
  await screen.findByRole('button',{name:'参照元の会話を開く'});
  expect(caller).toHaveBeenCalledTimes(2);
  click('参照元の会話を開く');
  expect(open).toHaveBeenCalledWith('past');
  changed=true;
  click('過去の会話の原本を開く');
  await screen.findByRole('alert');
  expect(open).toHaveBeenCalledOnce();
  expect(screen.queryByText('再照合した本文')).toBeNull();
});

test('応答IDが同じでも会話が切り替わったら原本リクエストを取り消す',async()=>{
  const pending=Promise.withResolvers<Response>();
  const {change,caller}=mount(()=>pending.promise);
  await screen.findByText('選択された項目');
  click('選択された項目の原本へ');
  await waitFor(()=>expect(caller).toHaveBeenCalledTimes(2));
  change('other');flush();
  expect(caller.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  pending.resolve(Response.json({success:true,memory:source}));
  await screen.findByText('この応答で表示できる記憶はありません。');
  expect(screen.queryByText('本文を表示')).toBeNull();
});
