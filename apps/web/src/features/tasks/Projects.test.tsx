import { fireEvent, render, screen, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../platform';
import type { Workspace } from './model';
import { Projects } from './Projects';

afterEach(()=>vi.unstubAllGlobals());

test('すべてのスペースから選んだスペースの盤面へ移り、詳細から戻ると同じスペースに戻る',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json({spaces:[
    {id:'one',name:'開発',color:'#123456'}, {id:'two',name:'広報'},
  ]})));
  const [route,setRoute]=createSignal<Route>({section:'projects'});
  const ctx:Workspace={
    get route(){return route();},online:true,registerGuard:()=>()=>{},refreshProjects:vi.fn(),
    navigate:(section,id,sub)=>setRoute({section,...(id&&{id}),...(sub&&{sub})}),
    projects:[
      {id:'a',name:'設計',space_id:'one',metadata:{color:'#112233'},owner_id:'me',is_completed:false},
      {id:'b',name:'発表',space_id:'two',owner_id:'me',is_completed:false},
    ],
  };
  render(()=><Projects ctx={ctx}/>);
  const group=await screen.findByRole('region',{name:'開発'});
  expect(screen.getByRole('region',{name:'広報'})).toHaveTextContent('発表');
  const line=within(group).getByRole('button',{name:/設計/});
  expect(line.querySelector('span[aria-hidden="true"]')).toHaveStyle({'background-color':'#112233'});
  expect(within(group).getByRole('button',{name:/このスペースを見る/}).querySelector('span[aria-hidden="true"]')).toHaveStyle({'background-color':'#123456'});
  fireEvent.click(within(screen.getByRole('navigation',{name:'スペース'})).getByRole('button',{name:/開発/}));flush();
  expect(ctx.route).toEqual({section:'projects',sub:'space:one'});
  expect(screen.queryByText('発表')).toBeNull();
  fireEvent.click(within(screen.getByRole('region',{name:'開発'})).getByRole('button',{name:'設計'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'a'});
  expect(screen.getByRole('heading',{name:'設計'})).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'← 開発'}));flush();
  expect(ctx.route).toEqual({section:'projects',sub:'space:one'});
  expect(screen.queryByText('発表')).toBeNull();
});

test('書き込み可能なスペースだけ編集・タグ操作を表示し、Escapeで変更を取消す',async()=>{
  const spaces=[{id:'s1',name:'開発',can_write:true},{id:'s2',name:'資料',can_write:false}];
  const caller=vi.fn<typeof fetch>(async path=>Response.json(String(path)==='/api/spaces'?{spaces}:
    [{id:'tag',space_id:String(path).split('/')[3],name:'調整'}]));
  vi.stubGlobal('fetch',caller);
  const ctx:Workspace={route:{section:'projects',sub:'space:s1'},online:true,registerGuard:()=>()=>{},navigate:vi.fn(),projects:[],refreshProjects:vi.fn()};
  render(()=><Projects ctx={ctx}/>);
  const click=(text:string)=>{fireEvent.click(screen.getByRole('button',{name:text}));flush();};
  await screen.findByRole('button',{name:/開発/});
  click('並び順とスペースの操作');
  fireEvent.click(screen.getByRole('menuitem',{name:'スペースとタグを管理'}));flush();
  await screen.findByText('調整');
  click('スペースを編集');
  const field=screen.getByLabelText('スペース名');
  fireEvent.input(field,{target:{value:'変更'}});
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(screen.queryByLabelText('スペース名')).toBeNull();
  click('資料');
  await screen.findByText('調整');
  expect(screen.queryByText('タグを追加')).toBeNull();
  expect(screen.queryByText('スペースを編集')).toBeNull();
  expect(caller.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
});

test('プロジェクトから表を作り、同じ画面で版付きのセル変更を行う',async()=>{
  const actions:unknown[]=[];
  const stamp='2026-12-15T05:12:10Z';
  const table={id:'t',name:'機材',updated_at:stamp,schema_version:4};
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(path,init)=>{
    const url=new URL(String(path),location.origin);
    if(init?.method==='POST' || init?.method==='PATCH'){
      actions.push([url.pathname,url.searchParams.get('expected_updated_at'),JSON.parse(String(init.body))]);
      return Response.json({table});
    }
    if(url.pathname==='/api/spaces')return Response.json({spaces:[]});
    if(url.pathname.endsWith('/records'))return Response.json({tables:[]});
    return Response.json({table,fields:[{id:'f',label:'名前',key:'name',fieldType:'text',updatedAt:stamp}],
      rows:[{id:'r',updatedAt:stamp,values:{name:'机'}}]});
  }));
  const ctx:Workspace={route:{section:'projects',id:'a'},online:true,registerGuard:()=>()=>{},navigate:vi.fn(),
    projects:[{id:'a',name:'テスト',owner_id:'me',is_completed:false}],refreshProjects:vi.fn(),
    user:{id:'me',username:'qa',display_name:'QA',role:'user',auth_source:'local'}};
  render(()=><Projects ctx={ctx}/>);
  const click=(text:string)=>{fireEvent.click(screen.getByRole('button',{name:text}));flush();};
  click('記録表');
  fireEvent.input(screen.getByLabelText('新しい表の名前'),{target:{value:'機材'}});flush();click('表を作成');
  await screen.findByText('机');
  click('1行目 名前');
  expect(screen.getAllByRole('dialog')).toHaveLength(1);
  fireEvent.input(screen.getByLabelText('名前'),{target:{value:'椅子'}});flush();click('保存');
  await screen.findByText('机');
  expect(actions).toEqual([
    ['/api/projects/a/records',null,{name:'機材'}],
    ['/api/projects/a/records/t/rows/r',stamp,{schema_version:4,values:{name:'椅子'}}],
  ]);
});

test('関連資料は既存の参照を解除せず、新規の関連付けに種類と優先度を指定する',async()=>{
  const writes:unknown[]=[];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(path,init)=>{
    if(init?.method==='POST' || init?.method==='DELETE')writes.push([init.method,JSON.parse(String(init.body))]);
    if(String(path)==='/api/spaces')return Response.json({spaces:[]});
    if(String(path).startsWith('/api/docs/search'))return Response.json({results:[{id:'d2',title:'資料2'}]});
    return Response.json({canonical:[],related:[{title:'資料1',priority:74,node_id:'d1',relation_type:'reference'}]});
  }));
  const ctx:Workspace={route:{section:'projects',id:'a'},online:true,registerGuard:()=>()=>{},navigate:vi.fn(),
    projects:[{id:'a',name:'テスト',owner_id:'me',is_completed:false}],refreshProjects:vi.fn(),
    user:{id:'me',username:'qa',display_name:'QA',role:'user',auth_source:'local'}};
  render(()=><Projects ctx={ctx}/>);
  const click=(text:string)=>{fireEvent.click(screen.getByRole('button',{name:text}));flush();};
  click('Docs');await screen.findByText(/優先度 74/);
  const search=screen.getByLabelText('関連付けるDocsを検索');
  fireEvent.input(search,{target:{value:'資料'}});flush();click('検索');
  await screen.findByText('資料2');
  fireEvent.change(screen.getByLabelText('資料2 の関係'),{target:{value:'reference'}});
  fireEvent.input(screen.getByLabelText('資料2 の優先度'),{target:{value:'43'}});flush();
  click('関連付ける');
  expect(writes).toEqual([['POST',{node_id:'d2',relation_type:'reference',priority:43}]]);
});

const reference={id:'node-a',node_id:'node-a',ref_id:'link-1',title:'参照先',priority:74,relation_type:'reference'};
function mountPriority(handler:(init:RequestInit)=>Response|Promise<Response>,manager=true) {
  const guards=new Set<()=>boolean>();
  const caller=vi.fn<typeof fetch>(async(path,init)=>{
    if(String(path)==='/api/projects/p/knowledge')return handler(init??{});
    if(String(path)==='/api/spaces')return Response.json({spaces:[]});
    throw new Error('想定していないリクエスト');
  });
  vi.stubGlobal('fetch',caller);
  const ctx:Workspace={route:{section:'projects',id:'p'},online:true,navigate:vi.fn(),refreshProjects:vi.fn(),
    registerGuard:guard=>{guards.add(guard);return ()=>{guards.delete(guard);};},
    projects:[{id:'p',name:'開発',owner_id:'owner',is_completed:false,membership:{
      user_id:'me',role:'member',permissions:{read:true,write:true,manage_settings:manager},
    }}],user:{id:'me',username:'qa',display_name:'QA',role:'user',auth_source:'local'}};
  render(()=><Projects ctx={ctx}/>);
  const click=(text:string)=>{fireEvent.click(screen.getByRole('button',{name:text}));flush();};
  click('Docs');
  const input=()=>screen.getByLabelText('参照先 の優先度');
  const change=(value:string)=>{fireEvent.input(input(),{target:{value}});flush();};
  const key=(key:string,isComposing=false)=>{fireEvent.keyDown(input(),{key,isComposing});flush();};
  return {caller,click,input,change,key,canLeave:()=>[...guards].every(guard=>guard())};
}

test('既存参照の優先度は Enter で表示時の参照IDと優先度を一度だけ照合し、最新一覧を読み直す',async()=>{
  const writes:unknown[]=[];
  let saved=reference;
  const {input,change,key}=mountPriority(init=>{
    if(init.method==='POST'){
      writes.push(JSON.parse(String(init.body)));
      saved={...reference,priority:0};return Response.json(saved);
    }
    return Response.json({canonical:[],related:[saved]});
  });
  await screen.findByText('参照先');
  change('0');key('Enter',true);expect(writes).toHaveLength(0);
  key('Enter');key('Enter');
  await screen.findByText('優先度を保存しました。');
  expect(writes).toEqual([{node_id:'node-a',relation_type:'reference',priority:0,expected_ref_id:'link-1',expected_priority:74}]);
  expect(input()).toHaveValue(0);
});

test('未送信の優先度はタブ・画面遷移で破棄を確認し、Escapeで元の値へ戻す',async()=>{
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false);
  try {
    const {input,change,key,click,caller,canLeave}=mountPriority(()=>Response.json({canonical:[],related:[reference]}));
    await screen.findByText('参照先');
    change('49');click('概要');expect(input()).toHaveValue(49);
    click('予定');expect(input()).toHaveValue(49);
    expect(canLeave()).toBe(false);key('Escape');
    expect(input()).toHaveValue(74);expect(canLeave()).toBe(true);
    expect(caller.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
  } finally {confirm.mockRestore();}
});

test('同一参照の競合時は原稿を維持し、最新値を明示的に確認してから再送できる',async()=>{
  const requests:unknown[]=[];
  let latest=reference;
  const {input,change,key,click}=mountPriority(init=>{
    if(init.method==='POST'){
      requests.push(JSON.parse(String(init.body)));
      if(requests.length===1){
        latest={...reference,priority:31};
        return Response.json({detail:'競合'}, {status:409});
      }
      latest={...reference,priority:28};return Response.json(latest);
    }
    return Response.json({canonical:[],related:[latest]});
  });
  await screen.findByText('参照先');
  change('28');key('Enter');await screen.findByText('最新値（31）を基準に再編集');
  expect(input()).toHaveValue(28);
  key('Enter');expect(requests).toHaveLength(1);
  click('最新値（31）を基準に再編集');key('Enter');
  await screen.findByText('優先度を保存しました。');
  expect(requests[1]).toMatchObject({expected_ref_id:'link-1',expected_priority:31,priority:28});
});

test('付け直された別参照には旧原稿を送らない',async()=>{
  let latest=reference;
  const {change,key}=mountPriority(init=>{
    if(init.method==='POST'){
      latest={...reference,ref_id:'other-link'};return Response.json({detail:'競合'},{status:409});
    }
    return Response.json({canonical:[],related:[latest]});
  });
  await screen.findByText('参照先');
  change('22');key('Enter');
  await screen.findByText(/入力した優先度 22/);
  expect(screen.queryByText(/基準に再編集/)).toBeNull();
  expect(screen.queryByText('優先度を保存')).toBeNull();
});

test.each([true,false])('正本・参照IDなし・設定権限なしの優先度は変更できない（設定管理 %s）',async manager=>{
  mountPriority(()=>Response.json({canonical:[{...reference,title:'正本',relation_type:'canonical'}],
    related:[manager?{...reference,ref_id:null}:reference]}),manager);
  await screen.findByText('参照先');
  expect(screen.queryByRole('spinbutton')).toBeNull();
});

test('集計の親タスク数からは子を除き、時間には子の作業記録を含める',async()=>{
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>Response.json(path==='/api/spaces'?{spaces:[]}:[
    {id:'t1',project_id:'p',status:'in_progress',title:'親の作業',tracked_seconds:60},
    {id:'t2',parent_task_id:'t1',project_id:'p',status:'closed',title:'子の作業',tracked_seconds:120},
    {id:'t3',project_id:'q',status:'closed',title:'他の作業',tracked_seconds:600},
  ])));
  const ctx:Workspace={route:{section:'projects',id:'p'},online:true,registerGuard:()=>()=>{},
    refreshProjects:vi.fn(),navigate:vi.fn(),projects:[{id:'p',name:'開発',owner_id:'me',is_completed:false}]};
  render(()=><Projects ctx={ctx}/>);
  const total=await screen.findByRole('button',{name:/親タスク数.*1件/});
  fireEvent.click(total);flush();
  expect(screen.getByText('親の作業')).toBeVisible();
  expect(screen.queryByText('子の作業')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/合計時間.*0:03:00/}));flush();
  expect(screen.getByText('子の作業')).toBeVisible();
  expect(screen.queryByText('他の作業')).toBeNull();
});

test('参照先は表示を選んだときだけ加わり、詳細では参照先だけの範囲で集計し、関連アプリへ移れる',async()=>{
  const navigate=vi.fn();
  const projects=['B','A','メモ'].map((name,i)=>({id:name,name,owner_id:'other',space_id:i===2?null:'s',
    is_participating:false,is_completed:false}));
  const fetcher=vi.fn(async(path:string)=>{
    if(path==='/api/spaces')return Response.json({spaces:[{id:'s',name:'開発'}]});
    if(path==='/api/apps?project_id=A')return Response.json({apps:[
      {id:'a',name:'申請',permission:'runner',related_project_ids:['A']},
      {id:'b',name:'無関係',permission:'admin',related_project_ids:['B']},
    ]});
    return Response.json([{id:'task',status:'closed',project_id:'A',title:'済み'}]);
  });
  vi.stubGlobal('fetch',fetcher);
  const [route,setRoute]=createSignal<Route>({section:'projects'});
  const ctx:Workspace={get route(){return route();},online:true,registerGuard:()=>()=>{},navigate,projects,refreshProjects:vi.fn()};
  render(()=><Projects ctx={ctx}/>);
  await screen.findByRole('button',{name:/開発/});
  expect(screen.queryByRole('region',{name:'開発'})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'参加していないプロジェクト 3件を表示'}));flush();
  expect(screen.getByRole('region',{name:'未所属'})).toHaveTextContent('メモ');
  fireEvent.click(screen.getByRole('button',{name:'並び順とスペースの操作'}));flush();
  fireEvent.click(screen.getByRole('menuitemradio',{name:'名前順'}));flush();
  expect(screen.getByRole('region',{name:'開発'}).textContent).toMatch(/A.*参照先.*B.*参照先/);
  setRoute({section:'projects',id:'A'});flush();
  await screen.findByText('親タスクの完了 1/1');
  expect(fetcher.mock.calls.filter(([path])=>path.startsWith('/api/tasks?')).map(([path])=>new URL(path,location.origin).searchParams.get('browse_project_id'))).toEqual(['A']);
  expect(screen.queryByText(/無関係/)).toBeNull();
  fireEvent.click(await screen.findByText('申請を開く'));flush();
  expect(navigate).toHaveBeenCalledWith('apps','a','A');
});

test('詳細の予定タブと作業時間タブを開いてもURLのセクションが変わらず、タスクはモーダルで開く',async()=>{
  const taskDetail={
    id:'t1',title:'設計レビュー',status:'open',priority:'medium',project_id:'p',project_name:'開発',
    start_at:'2026-12-15T10:00:00',end_at:'2026-12-15T11:00:00',all_day:false,updated_at:'v1',
    description:'',estimated_hours:null,notifications_enabled:false,reminder_offsets:[],auto_close_on_due:false,
    comments:[],subtasks:[],time_entries:[],occurrences:[],active_time_entry:null,
  };
  const requested:string[]=[];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async path=>{
    const raw=String(path);
    requested.push(raw);
    if(raw==='/api/spaces')return Response.json({spaces:[{id:'s1',name:'開発室',can_write:true}]});
    if(raw==='/api/users/me/settings')return Response.json({settings:{}});
    if(raw.startsWith('/api/project-board'))return Response.json({generated_at:'2026-12-15T09:00:00',spaces:[],projects:[],conflicts:[]});
    if(raw==='/api/tasks/t1?projection=panel')return Response.json(taskDetail);
    if(raw.startsWith('/api/tasks?'))return Response.json([taskDetail]);
    if(raw.startsWith('/api/task-occurrences?'))return Response.json([]);
    if(raw.startsWith('/api/reports/time?'))return Response.json({
      by_project:[{key:'p',label:'開発',seconds:3600,entries:1}],
      by_task:[{key:'t1',label:'設計レビュー',seconds:3600,entries:1,project_name:'開発'}],
      by_user:[],by_day:[],
      summary:{total_seconds:3600,entry_count:1,active_entries:0},
    });
    if(raw.startsWith('/api/time-entries?'))return Response.json([]);
    return Response.json({});
  }));
  const [route,setRoute]=createSignal<Route>({section:'projects',id:'p'});
  const navigate=vi.fn((section:Route['section'],id?:string,sub?:string)=>setRoute({section,...(id&&{id}),...(sub&&{sub})}));
  const ctx:Workspace={
    get route(){return route();},online:true,registerGuard:()=>()=>{},navigate,refreshProjects:vi.fn(),
    projects:[{id:'p',name:'開発',space_id:'s1',owner_id:'me',is_completed:false}],
    user:{id:'me',username:'qa',display_name:'QA',role:'user',auth_source:'local'},
  };
  render(()=><Projects ctx={ctx}/>);

  // タスクへの移動は共通の切り替えに集約する
  expect(screen.queryByRole('button',{name:'タスクを開く'})).toBeNull();
  expect(screen.queryByRole('button',{name:'カレンダー'})).toBeNull();
  expect(screen.queryByRole('button',{name:'作業レポート'})).toBeNull();
  expect(screen.queryByRole('button',{name:'タスク画面で開く'})).toBeNull();
  expect(screen.getByRole('button',{name:'ファイル画面で開く'})).toBeVisible();

  // 詳細の「•••」には「開く」が出ない
  const main=screen.getByRole('main');
  fireEvent.click(within(main).getByRole('button',{name:'プロジェクトの操作'}));flush();
  const detailMenu=screen.getByRole('dialog',{name:'プロジェクトの操作'});
  expect(within(detailMenu).queryByRole('menuitem',{name:'開く'})).toBeNull();
  expect(within(detailMenu).getByRole('menuitem',{name:'名前を変更'})).toBeVisible();
  fireEvent.keyDown(document,{key:'Escape'});flush();

  // 概要の集計からタスクを押してもURLが変わらずモーダルが開く
  fireEvent.click(await screen.findByRole('button',{name:/親タスク数.*1件/}));flush();
  fireEvent.click(screen.getByRole('button',{name:/設計レビュー/}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'p'});
  const progressDialog=await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(await within(progressDialog).findByRole('heading',{name:'設計レビュー'})).toBeVisible();
  fireEvent.click(within(progressDialog).getByRole('button',{name:'タスク詳細を閉じる'}));flush();

  // 予定タブ：URLは変わらず、表示範囲ComboBoxは隠れ、月移動してもURLが変わらない
  const tabs=screen.getByRole('group',{name:'プロジェクト詳細'});
  fireEvent.click(within(tabs).getByRole('button',{name:'予定'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'p'});
  expect(screen.queryByRole('button',{name:/表示範囲/})).toBeNull();
  await screen.findByRole('button',{name:'次の月'});
  fireEvent.click(screen.getByRole('button',{name:'次の月'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'p'});
  expect(requested.some(url=>url.startsWith('/api/task-occurrences?') && url.includes('project_id=p'))).toBe(true);

  // 作業時間タブ：URLは変わらず、表示範囲ComboBoxは隠れ、タスクを押すとモーダルが開く
  fireEvent.click(within(tabs).getByRole('button',{name:'作業時間'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'p'});
  expect(screen.queryByRole('button',{name:/表示範囲/})).toBeNull();
  const taskInReport=await screen.findByRole('button',{name:'設計レビュー'});
  fireEvent.click(taskInReport);flush();
  expect(ctx.route).toEqual({section:'projects',id:'p'});
  const reportDialog=await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(await within(reportDialog).findByRole('heading',{name:'設計レビュー'})).toBeVisible();
  fireEvent.click(within(reportDialog).getByRole('button',{name:'タスク詳細を閉じる'}));flush();
  expect(navigate).not.toHaveBeenCalled();
});

test('すべてのスペースの行はボタンを入れ子にせず、行クリックで詳細を開き右クリックでメニューが出る',async()=>{
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async path=>{
    if(String(path)==='/api/spaces')return Response.json({spaces:[{id:'one',name:'開発',can_write:true}]});
    return Response.json({generated_at:'2026-12-15T09:00:00',spaces:[],projects:[],conflicts:[]});
  }));
  const [route,setRoute]=createSignal<Route>({section:'projects'});
  const ctx:Workspace={
    get route(){return route();},online:true,registerGuard:()=>()=>{},refreshProjects:vi.fn(),
    navigate:(section,id,sub)=>setRoute({section,...(id&&{id}),...(sub&&{sub})}),
    projects:[{id:'a',name:'設計',space_id:'one',owner_id:'me',is_completed:false}],
    user:{id:'me',username:'qa',display_name:'QA',role:'user',auth_source:'local'},
  };
  render(()=><Projects ctx={ctx}/>);
  const group=await screen.findByRole('region',{name:'開発'});
  const nameBtn=within(group).getByRole('button',{name:/設計/});
  const line=nameBtn.parentElement!;
  expect(nameBtn.parentElement?.closest('button')).toBeNull();
  // 右クリックでメニューが開き、メンバーを選ぶと詳細のメンバータブが開く
  fireEvent.contextMenu(line,{clientX:100,clientY:120});flush();
  const menu=screen.getByRole('dialog',{name:'設計 の操作'});
  fireEvent.click(within(menu).getByRole('menuitem',{name:'メンバー'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'a'});
  expect(await screen.findByRole('button',{name:'メンバー'})).toHaveAttribute('aria-pressed','true');
});
