import { fireEvent,render,screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach,expect,test,vi } from 'vitest';
import { ScopeManager } from './ScopeManager';

const user={id:'me',username:'qa',display_name:'QA',auth_source:'local',role:'user'};
const entry={id:'m1',user_id:'me',scope_type:'user',scope_id:'me',memory_type:'fact',content:'原文',version:3,status:'active',is_pinned:false};
const click=(text:string)=>{fireEvent.click(screen.getByRole('button',{name:text}));flush();};
function mount(){
  render(()=><ScopeManager back={vi.fn()} screen={{route:{section:'memories'},user,online:true,
    navigate:vi.fn(),registerGuard:()=>()=>{}}}/>);
}
afterEach(()=>vi.unstubAllGlobals());

test('範囲と本人の一致を確認できない記憶は表示しない',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json({success:true,memories:[{...entry,user_id:'other'}]})));
  mount();
  await screen.findByRole('alert');
  expect(screen.queryByText('原文')).toBeNull();
});

test('履歴はセッション参照の欠落・他人・未知の範囲を検索対象から外し、照合済みの行だけを残す',async()=>{
  const session={...entry,scope_type:'session',scope_id:'s',status:'superseded'};
  vi.stubGlobal('fetch',vi.fn(async(url:string)=>Response.json({success:true,memories:url.includes('include_history=true')?[
    entry,{...session,id:'m2',session_id:'s',content:'照合済みの履歴'},
    {...session,id:'m3',session_id:null,content:'非公開1'},
    {...session,id:'m4',session_id:'other',content:'非公開2'},
    {...entry,id:'m5',user_id:'other',scope_id:'other',content:'非公開3'},
    {...entry,id:'m6',scope_type:'unknown',content:'非公開4'},
  ]:[entry]})));
  mount();await screen.findByText('原文');
  click('履歴');await screen.findByText('照合済みの履歴');
  expect(screen.getByText('原文')).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByRole('status')).toHaveTextContent('表示していません');
  expect(screen.queryByText(/非公開/)).toBeNull();
  fireEvent.input(screen.getByLabelText('内容・種類で検索'),{target:{value:'非公開'}});flush();
  expect(screen.getByText('該当する記憶はありません。')).toBeVisible();
});

test('固定には表示した版を添え、本人情報は共有先へ移せず履歴は読み取り専用',async()=>{
  const actions:unknown[]=[];
  const saved={...entry,id:'m2',version:4,is_pinned:true};
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(path,init)=>{
    if(init?.method==='PATCH'){
      actions.push([path,JSON.parse(String(init.body))]);
      return Response.json({success:true,memory_id:'m2',memory:saved,replaced_id:'m1'});
    }
    return Response.json({success:true,memories:[{...(actions.length?saved:entry),structured_data:{personal_fact:{value:'情報'}}}]});
  }));
  mount();await screen.findByText('原文');
  expect(screen.queryByText('スコープを移動')).toBeNull();
  click('固定');await screen.findByText('固定解除');
  expect(actions).toEqual([['/api/memories/m1',{version:3,is_pinned:true}]]);
  click('履歴');await screen.findByText('原文');
  expect(screen.queryByText('固定解除')).toBeNull();
});
