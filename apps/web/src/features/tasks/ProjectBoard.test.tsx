import { EditorView } from '@codemirror/view';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../platform';
import type { Board, Conflict } from './boardData';
import type { Workspace } from './model';
import { Projects } from './Projects';

const task = (task_id:string, title:string, more:object = {}) => ({task_id,title,status:'todo',start_at:null,end_at:null,all_day:false,
  idle_days:null,card:null,...more});
const entry = (id:string, space_id:string, more:object = {}) => ({id,space_id,purpose:{text:'',source:'none'},focus_source:'auto',
  updated_at:'2026-04-01T00:00:00Z',progress:{done:1,total:4,waiting:0,due_7d:1},next:[],schedule:[],...more});
const clash = (key:string, summary:string, more:object = {}) => ({key,fingerprint:'f-'+key,kind:'work_time',level:'act',cross_space:false,
  date:'2026-04-03',summary,files:[],files_pending:false,dismissed:false,members:[
    {project_id:'a',task_id:'t1',card_id:null,title:'配線図を直す',note:null},
    {project_id:'b',task_id:'t2',card_id:null,title:'現地を確かめる',note:null}],...more});
function board():Board {
  return {
    generated_at:'2026-04-02T09:30:00',
    spaces:[{id:'s1',name:'駅前',color:'#3366cc',project_count:3,conflict_count:2},{id:'s2',name:'港',color:null,project_count:1,conflict_count:0}],
    projects:[
      entry('a','s1',{purpose:{text:'配線を1つにまとめる',source:'manual'},
        next:[task('t1','配線図を直す',{status:'in_progress',end_at:'2026-04-03T18:00:00'}),task('t3','材料を頼む')],
        schedule:[{date:'2026-04-03',task_ids:['t1'],timed:true}]}),
      entry('b','s1',{purpose:{text:'入口を広げる',source:'description'},next:[task('t2','現地を確かめる',{end_at:'2026-04-03T17:00:00'})]}),
      entry('c','s1'), entry('d','s2'),
    ],
    conflicts:[clash('k1','4/3 10:00〜12:00 に2件'),clash('k2','許可を待っている',{kind:'waiting',level:'warn',date:null})],
  } as unknown as Board;
}
type Handler = (path:string, init:RequestInit)=>unknown;
function open(options:{handler?:Handler; route?:Route; online?:boolean; role?:string; homeless?:boolean} = {}) {
  const calls:{path:string; body:Record<string,unknown>}[] = [];
  const current = board();
  vi.stubGlobal('fetch',vi.fn(async (path:string, init:RequestInit = {}) => {
    if (init.method && init.method !== 'GET') calls.push({path,body:JSON.parse(String(init.body))});
    const special = await options.handler?.(path,init);
    if (special !== undefined) return special instanceof Response ? special : Response.json(special);
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',color:'#3366cc',can_write:true},{id:'s2',name:'港',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(current);
    if (init.method === 'PATCH' && path.startsWith('/api/projects/')) return Response.json({success:true,project:{id:path.split('/').at(-1)}});
    if (init.method === 'PATCH' && path.startsWith('/api/spaces/')) return Response.json({success:true,space:{id:path.split('/').at(-1)}});
    return Response.json({});
  }));
  const [route,setRoute] = createSignal<Route>(options.route ?? {section:'projects',sub:'space:s1'});
  const guards = new Set<()=>boolean>();
  const project = (id:string,name:string,space_id:string) => ({id,name,space_id,owner_id:'me',is_completed:false,current_user_role:options.role ?? 'owner'});
  const ctx = {
    get route() { return route(); }, online:options.online ?? true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:(guard:()=>boolean) => { guards.add(guard); return () => { guards.delete(guard); }; },
    navigate:vi.fn((section:string,id?:string,sub?:string) => setRoute({section,...(id&&{id}),...(sub&&{sub})} as Route)),
    projects:[project('a','配線','s1'),project('b','入口','s1'),project('c','看板',options.homeless ? null as never : 's1'),project('d','桟橋','s2')]
      .map(row => options.role ? {...row,owner_id:'other'} : row),
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);
  return {ctx,calls,current};
}
const row = (name:string) => screen.findByRole('group',{name});
const goal = (name:string) => screen.findByRole<HTMLTextAreaElement>('textbox',{name:name+'の目的'});
const sent = (calls:{path:string; body:Record<string,unknown>}[], path:string) => calls.filter(call => call.path === path).map(call => call.body);
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('スペースの案件ごとに目的と直近を並べ、別のスペースへ切り替えられる',async () => {
  const {ctx} = open();
  expect(await goal('配線')).toHaveValue('配線を1つにまとめる');
  const first = await row('配線');
  expect(within(first).getByTitle('進行中：配線図を直す')).toBeVisible();
  expect(within(first).getByText('材料を頼む')).toBeVisible();
  expect(await goal('看板')).toHaveAttribute('placeholder','プロジェクトの目的');
  expect(within(await row('看板')).getByText('次にやることが決まっていません')).toBeVisible();
  expect(within(await row('入口')).queryByText('説明文から自動で表示')).toBeNull();
  expect(await goal('入口')).not.toHaveAttribute('title');
  expect(screen.queryByRole('group',{name:'桟橋'})).toBeNull();
  fireEvent.click(within(screen.getByRole('navigation',{name:'スペース'})).getByRole('button',{name:/港/}));flush();
  expect(ctx.route).toEqual({section:'projects',sub:'space:s2'});
  expect(await row('桟橋')).toBeVisible();
  expect(screen.queryByRole('group',{name:'配線'})).toBeNull();
});

test('バッティングの番号は見出し・作業・一覧で一致し、選ぶと関係する案件が強調されてEscで戻る',async () => {
  open();
  const panel = await screen.findByRole('complementary',{name:'バッティング'});
  const item = await within(panel).findByRole('button',{name:/4\/3 10:00〜12:00 に2件/});
  const mark = item.firstElementChild!.textContent;
  const head = screen.getByRole('button',{name:/^バッティング1：/});
  expect(head.textContent).toBe(mark);
  expect(within(await row('配線')).getByTitle('進行中：配線図を直す').querySelector('[data-level]')?.textContent).toBe(mark);
  fireEvent.click(item);flush();
  expect(head).toHaveAttribute('aria-pressed','true');
  expect(await row('配線')).toHaveAttribute('data-hit','true');
  expect(await row('入口')).toHaveAttribute('data-hit','true');
  expect(await row('看板')).not.toHaveAttribute('data-hit');
  fireEvent.keyDown(window,{key:'Escape'});flush();
  expect(head).toHaveAttribute('aria-pressed','false');
  expect(await row('配線')).not.toHaveAttribute('data-hit');
});

test('目的は離れたときに保存し、変えていなければ送らない',async () => {
  const {calls} = open();
  const field = await goal('入口');
  field.focus();flush();field.blur();flush();
  await Promise.resolve();
  expect(calls).toEqual([]);
  field.focus();
  fireEvent.input(field,{target:{value:'入口を\n広げて段差をなくす'}});flush();
  field.blur();flush();
  await waitFor(() => expect(sent(calls,'/api/projects/b')).toEqual([{project_metadata:{purpose:'入口を 広げて段差をなくす'}}]));
  field.focus();
  fireEvent.input(field,{target:{value:''}});flush();
  field.blur();flush();
  await waitFor(() => expect(sent(calls,'/api/projects/b')).toHaveLength(2));
  expect(sent(calls,'/api/projects/b')[1]).toEqual({project_metadata:{purpose:null}});
});

test('変換中のEnterでは確定せず、Escで元の目的に戻す',async () => {
  const {calls} = open();
  const field = await goal('配線');
  field.focus();flush();
  fireEvent.compositionStart(field);
  fireEvent.input(field,{target:{value:'はいせん'}});
  fireEvent.keyDown(field,{key:'Enter',isComposing:true,keyCode:229});flush();
  expect(field).toHaveFocus();
  expect(calls).toEqual([]);
  fireEvent.compositionEnd(field);
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(field).toHaveValue('配線を1つにまとめる');
  field.blur();flush();
  await new Promise(done => setTimeout(done,20));
  expect(sent(calls,'/api/projects/a').every(body => (body.project_metadata as {purpose:string}).purpose !== 'はいせん')).toBe(true);
});

test('保存に失敗した目的は消さず、再試行で送り直す',async () => {
  let broken = true;
  const {calls} = open({handler:(path,init) => init.method === 'PATCH' && path === '/api/projects/a' && broken ?
    Response.json({detail:'保存できませんでした'},{status:500}) : undefined});
  const field = await goal('配線');
  field.focus();
  fireEvent.input(field,{target:{value:'配線を隠す'}});flush();
  field.blur();flush();
  const retry = await within(await row('配線')).findByRole('button',{name:'再試行'});
  expect(field).toHaveValue('配線を隠す');
  broken = false;
  fireEvent.click(retry);flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toHaveLength(2));
  await waitFor(() => expect(within(screen.getByRole('group',{name:'配線'})).queryByRole('alert')).toBeNull());
});

test('管理できない案件の目的は文章で表示し、書き換えの入口を出さない',async () => {
  open({role:'viewer'});
  const target = await row('配線');
  expect(await within(target).findByText('配線を1つにまとめる')).toBeVisible();
  expect(within(target).queryByRole('textbox')).toBeNull();
  expect(within(target).queryByRole('button',{name:/直近を選び直す/})).toBeNull();
  expect(within(await row('看板')).queryByRole('textbox')).toBeNull();
  expect(target).toHaveTextContent('読み取り専用');
});

test('次にやることをその場で書くとタスクになる',async () => {
  const {calls} = open({handler:(path,init) => path.startsWith('/api/tasks/operations') && init.method === 'PUT' ?
    {committed:true,action:'create',operation_id:path.split('/').at(-1),result:{id:'new'}} : undefined});
  const field = await within(await row('看板')).findByRole('textbox',{name:'看板の次にやること'});
  fireEvent.input(field,{target:{value:'寸法を測る'}});flush();
  fireEvent.keyDown(field,{key:'Enter',isComposing:true,keyCode:229});flush();
  expect(calls).toEqual([]);
  fireEvent.keyDown(field,{key:'Enter'});flush();
  await waitFor(() => expect(calls).toHaveLength(1));
  expect(calls[0]!.body).toMatchObject({action:'create',payload:{project_id:'c',title:'寸法を測る',status:'open'}});
});

test('直近として見せるタスクを選び直せる',async () => {
  const {calls} = open({handler:path => path.startsWith('/api/tasks?') ? {tasks:[],page:{}} : undefined});
  fireEvent.click(await screen.findByRole('button',{name:'配線の直近を選び直す'}));flush();
  const choice = await screen.findByRole('menuitemradio',{name:'自動で選ぶ'});
  expect(choice).toHaveAttribute('aria-checked','true');
  fireEvent.click(choice);flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toEqual([{project_metadata:{focus_task_id:null}}]));
});

test('問題なしにしたバッティングは消え、元に戻せる',async () => {
  const {calls,current} = open({handler:(path,init) => {
    if (path !== '/api/users/me/settings' || init.method !== 'PATCH') return;
    const {dismissed} = JSON.parse(String(init.body)).project_board as {dismissed:Record<string,string|null>};
    current.conflicts = current.conflicts.map((item:Conflict) => item.key in dismissed ? {...item,dismissed:dismissed[item.key] === item.fingerprint} : item);
    return {};
  }});
  fireEvent.click(await screen.findByRole('button',{name:'バッティング1の操作'}));flush();
  fireEvent.click(screen.getByRole('menuitem',{name:'問題なしにする'}));flush();
  expect(screen.queryByText('4/3 10:00〜12:00 に2件')).toBeNull();
  fireEvent.click(await screen.findByRole('button',{name:'元に戻す'}));flush();
  expect(await screen.findByText('4/3 10:00〜12:00 に2件')).toBeVisible();
  await waitFor(() => expect(sent(calls,'/api/users/me/settings')).toEqual([
    {project_board:{dismissed:{k1:'f-k1'}}},{project_board:{dismissed:{k1:null}}}]));
});

test('状況を取得できなくても案件の一覧は使え、再試行で表示する',async () => {
  let broken = true;
  const {ctx} = open({handler:path => path.startsWith('/api/project-board') && broken ? Response.json({detail:'停止中'},{status:503}) : undefined});
  await screen.findByRole('alert');
  expect(screen.getByText('バッティングを確認できていません。')).toBeVisible();
  expect(await goal('看板')).toHaveAttribute('placeholder','目的を確認できませんでした');
  expect(await goal('看板')).toHaveAttribute('readonly');
  expect(within(await row('配線')).getByRole('button',{name:'配線'})).toBeEnabled();
  broken = false;
  fireEvent.click(screen.getByRole('button',{name:'再試行'}));flush();
  await waitFor(() => expect(screen.getByRole('textbox',{name:'配線の目的'})).toHaveValue('配線を1つにまとめる'));
  expect(screen.queryByRole('alert')).toBeNull();
  fireEvent.click(within(await row('配線')).getByRole('button',{name:'配線'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'a'});
});

test('検索は目的と作業名にも当たり、オフラインでは編集を止める',async () => {
  open({online:false});
  expect(await goal('配線')).toHaveAttribute('readonly');
  fireEvent.input(screen.getByRole('searchbox',{name:'プロジェクトを検索'}),{target:{value:'材料'}});flush();
  expect(screen.getAllByRole('group').map(item => item.getAttribute('aria-label'))).toEqual(['配線']);
});

test('保存した後や送信中にEscで戻すと、サーバーの目的も元に戻る',async () => {
  let release = () => {};
  const {calls} = open({handler:(path,init) => {
    if (init.method !== 'PATCH' || path !== '/api/projects/a' || !String(init.body).includes('送信中')) return;
    return new Promise(done => { release = () => done({success:true,project:{id:'a'}}); });
  }});
  const purposes = () => sent(calls,'/api/projects/a').map(body => (body.project_metadata as {purpose:string}).purpose);
  const field = await goal('配線');
  field.focus();
  fireEvent.input(field,{target:{value:'配線を隠す'}});flush();
  await waitFor(() => expect(within(screen.getByRole('group',{name:'配線'})).getByText('保存済み')).toBeVisible(),{timeout:2000});
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(field).toHaveValue('配線を1つにまとめる');
  await waitFor(() => expect(purposes()).toEqual(['配線を隠す','配線を1つにまとめる']));
  await waitFor(() => expect(within(screen.getByRole('group',{name:'配線'})).getByText('保存済み')).toBeVisible());
  fireEvent.input(field,{target:{value:'送信中の目的'}});flush();
  await waitFor(() => expect(purposes()).toHaveLength(3),{timeout:2000});
  fireEvent.keyDown(field,{key:'Escape'});flush();
  release();
  await waitFor(() => expect(purposes().at(-1)).toBe('配線を1つにまとめる'));
});

test.each([[400,'長すぎます',1],[403,'権限がありません',1]])('保存が%iで断られた後にEscで戻すと、エラーも離脱の確認も残らない',async (status,detail,count) => {
  const {calls} = open({handler:(path,init) => init.method === 'PATCH' && path === '/api/projects/a' ? Response.json({detail},{status}) : undefined});
  const field = await goal('配線');
  field.focus();
  fireEvent.input(field,{target:{value:'配線を隠す'}});flush();
  const group = within(screen.getByRole('group',{name:'配線'}));
  expect(await group.findByRole('alert',{},{timeout:2000})).toBeVisible();
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(field).toHaveValue('配線を1つにまとめる');
  await waitFor(() => expect(group.queryByRole('alert')).toBeNull());
  const confirm = vi.spyOn(window,'confirm');
  field.blur();flush();
  await new Promise(done => setTimeout(done,20));
  expect(calls).toHaveLength(count);
  expect(confirm).not.toHaveBeenCalled();
});

test('次にやることを追加すると、できた作業の行へフォーカスが移り、失敗しても入力欄に残る',async () => {
  let broken = true;
  const view:{current?:Board} = {};
  const {current} = open({handler:(path,init) => {
    if (!path.startsWith('/api/tasks/operations') || init.method !== 'PUT') return;
    if (broken) return Response.json({detail:'追加できませんでした'},{status:400});
    view.current!.projects = view.current!.projects.map(item => item.id === 'c' ? {...item,next:[task('new','寸法を測る')]} as never : item);
    return {committed:true,action:'create',operation_id:path.split('/').at(-1),result:{id:'new'}};
  }});
  view.current = current;
  const target = await row('看板');
  const field = await within(target).findByRole('textbox',{name:'看板の次にやること'});
  field.focus();
  fireEvent.input(field,{target:{value:'寸法を測る'}});flush();
  fireEvent.keyDown(field,{key:'Enter'});flush();
  expect(await within(target).findByRole('alert')).toBeVisible();
  expect(field).toHaveFocus();
  broken = false;
  fireEvent.keyDown(field,{key:'Enter'});flush();
  await waitFor(() => expect(within(target).getByTitle('オープン：寸法を測る')).toHaveFocus());
});

test('未所属のプロジェクトに作業を足すと、一覧を取り直してそのプロジェクトを開く',async () => {
  const {ctx} = open({route:{section:'projects',sub:'space:none'},handler:(path,init) => {
    if (path.startsWith('/api/project-board')) return {...board(),projects:[entry('c',null as never)],conflicts:[]};
    if (path.startsWith('/api/tasks/operations') && init.method === 'PUT')
      return {committed:true,action:'create',operation_id:path.split('/').at(-1),result:{id:'new'}};
  },homeless:true});
  const field = await within(await row('看板')).findByRole('textbox',{name:'看板の次にやること'});
  fireEvent.input(field,{target:{value:'寸法を測る'}});flush();
  fireEvent.keyDown(field,{key:'Enter'});flush();
  await waitFor(() => expect(ctx.route).toEqual({section:'projects',id:'c'}));
  expect(ctx.refreshProjects).toHaveBeenCalled();
});

test('直近を選び直した後も、選んだボタンにフォーカスが残る',async () => {
  const {calls} = open({handler:path => path.startsWith('/api/tasks?') ? {tasks:[],page:{}} : undefined});
  const button = await screen.findByRole('button',{name:'配線の直近を選び直す'});
  fireEvent.click(button);flush();
  fireEvent.click(await screen.findByRole('menuitemradio',{name:'材料を頼む'}));flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toEqual([{project_metadata:{focus_task_id:'t3'}}]));
  expect(button).toHaveFocus();
  expect(button).toBeEnabled();
});

test('名前の保存中に元の名前へ書き直しても、後の入力が残る',async () => {
  let release = () => {};
  const {calls} = open({route:{section:'projects',id:'a'},handler:(path,init) => {
    if (init.method !== 'PATCH' || path !== '/api/projects/a' || !String(init.body).includes('配線の整理')) return;
    return new Promise(done => { release = () => done({success:true,project:{id:'a'}}); });
  }});
  const field = await screen.findByRole('textbox',{name:'プロジェクト名'});
  for (const name of ['配線の整理','配線']) {
    field.focus();
    fireEvent.input(field,{target:{value:name}});flush();
    fireEvent.keyDown(field,{key:'Enter'});flush();
    await waitFor(() => expect(calls).not.toHaveLength(0));
  }
  release();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toEqual([{name:'配線の整理'},{name:'配線'}]));
});

test('右クリックでプロジェクトのメニューが開き、名前・色・所属・完了を正しい先へ保存できる',async () => {
  const {calls} = open();
  const target = await row('配線');
  const openMenu = (name = '配線') => {
    fireEvent.contextMenu(target,{clientX:160,clientY:220});flush();
    return screen.getByRole('dialog',{name:name + ' の操作'});
  };

  // 名前変更：IME確定では送らず、Enterで保存し、元の行へフォーカスが戻る
  const menu1 = openMenu();
  expect(menu1).toHaveStyle({left:'160px',top:'220px'});
  fireEvent.click(within(menu1).getByRole('menuitem',{name:'名前を変更'}));flush();
  const nameInput = screen.getByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  fireEvent.input(nameInput,{target:{value:'配線リファクタ'}});flush();
  fireEvent.keyDown(nameInput,{key:'Enter',isComposing:true,keyCode:229});flush();
  expect(sent(calls,'/api/projects/a')).toEqual([]);
  fireEvent.submit(nameInput.closest('form')!);flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toEqual([{name:'配線リファクタ'}]));
  expect(target.contains(document.activeElement)).toBe(true);

  // 色変更
  const menu2 = openMenu('配線リファクタ');
  fireEvent.click(within(menu2).getByRole('menuitem',{name:'色を変更'}));flush();
  fireEvent.click(screen.getByRole('button',{name:'#2563EB'}));flush();
  fireEvent.click(screen.getByRole('button',{name:'色を保存'}));flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({project_metadata:{color:'#2563EB'}}));

  // 所属スペース変更
  const menu3 = openMenu('配線リファクタ');
  fireEvent.click(within(menu3).getByRole('menuitem',{name:'所属スペースを変更'}));flush();
  fireEvent.click(screen.getByRole('button',{name:/所属スペース/}));flush();
  fireEvent.click(screen.getByRole('option',{name:'港'}));flush();
  fireEvent.click(screen.getByRole('button',{name:'保存'}));flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({space_id:'s2'}));

  // 完了済みにする
  const menu4 = openMenu('配線リファクタ');
  fireEvent.click(within(menu4).getByRole('menuitemcheckbox',{name:'完了済みにする'}));flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({is_completed:true}));
});

test('権限の無いプロジェクトでは変更の項目が出ず、入力欄の右クリックは横取りしない',async () => {
  open({role:'viewer'});
  const target = await row('配線');
  fireEvent.contextMenu(target,{clientX:120,clientY:140});flush();
  const menu = screen.getByRole('dialog',{name:'配線 の操作'});
  expect(within(menu).getByRole('menuitem',{name:'開く'})).toBeVisible();
  for (const label of ['名前を変更','色を変更','所属スペースを変更','別名を変更','メンバー','参加申請を受け付ける','完了済みにする','プロジェクトを削除']) {
    expect(within(menu).queryByText(label)).toBeNull();
  }
  fireEvent.keyDown(document,{key:'Escape'});flush();
  expect(screen.queryByRole('dialog',{name:'配線 の操作'})).toBeNull();
});

test('目的や次にやることの入力欄の上では右クリックを横取りしない',async () => {
  open();
  const goalField = await goal('配線');
  const event1 = new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:100,clientY:100});
  goalField.dispatchEvent(event1);flush();
  expect(event1.defaultPrevented).toBe(false);
  expect(screen.queryByRole('dialog',{name:'配線 の操作'})).toBeNull();

  const addField = await within(await row('看板')).findByRole('textbox',{name:'看板の次にやること'});
  const event2 = new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:100,clientY:100});
  addField.dispatchEvent(event2);flush();
  expect(event2.defaultPrevented).toBe(false);
  expect(screen.queryByRole('dialog',{name:'看板 の操作'})).toBeNull();
});

test('スペースのメニューから名前を変更でき、書き込み不可・未所属ではできる操作だけが出る',async () => {
  const {calls} = open({
    homeless:true,
    handler:path => path === '/api/spaces'
      ? {spaces:[{id:'s1',name:'駅前',color:'#3366cc',can_write:true},{id:'s2',name:'港',can_write:false}]}
      : undefined,
  });
  const rail = screen.getByRole('navigation',{name:'スペース'});
  const s1Btn = await within(rail).findByRole('button',{name:/駅前/});
  const s1Row = s1Btn.parentElement!;
  fireEvent.contextMenu(s1Row,{clientX:40,clientY:80});flush();
  const s1Menu = screen.getByRole('dialog',{name:'駅前 の操作'});
  fireEvent.click(within(s1Menu).getByRole('menuitem',{name:'名前を変更'}));flush();
  const input = screen.getByRole<HTMLInputElement>('textbox',{name:'スペース名'});
  fireEvent.input(input,{target:{value:'駅前エリア'}});flush();
  fireEvent.keyDown(input,{key:'Enter',isComposing:true,keyCode:229});flush();
  expect(sent(calls,'/api/spaces/s1')).toEqual([]);
  fireEvent.submit(input.closest('form')!);flush();
  await waitFor(() => expect(sent(calls,'/api/spaces/s1')).toEqual([{name:'駅前エリア'}]));
  expect(s1Row.contains(document.activeElement)).toBe(true);

  // 書き込み不可スペースでは変更項目が出ず、タグ管理だけが出る
  const s2Btn = within(rail).getByRole('button',{name:/港/});
  fireEvent.contextMenu(s2Btn.parentElement!,{clientX:40,clientY:120});flush();
  const s2Menu = screen.getByRole('dialog',{name:'港 の操作'});
  expect(within(s2Menu).getByRole('menuitem',{name:'タグを管理'})).toBeVisible();
  expect(within(s2Menu).queryByText('名前を変更')).toBeNull();
  expect(within(s2Menu).queryByText('色を変更')).toBeNull();
  expect(within(s2Menu).queryByText('このスペースにプロジェクトを追加')).toBeNull();
  fireEvent.keyDown(document,{key:'Escape'});flush();

  // 未所属には「プロジェクトを追加」だけが出る
  const noneBtn = within(rail).getByRole('button',{name:/未所属/});
  fireEvent.contextMenu(noneBtn.parentElement!,{clientX:40,clientY:160});flush();
  const noneMenu = screen.getByRole('dialog',{name:'未所属 の操作'});
  expect(within(noneMenu).getByRole('menuitem',{name:'プロジェクトを追加'})).toBeVisible();
  expect(within(noneMenu).queryByText('名前を変更')).toBeNull();
  expect(within(noneMenu).queryByText('タグを管理')).toBeNull();
  fireEvent.keyDown(document,{key:'Escape'});flush();

  // 「このスペースにプロジェクトを追加」で所属スペースが選ばれた作成ダイアログが開く
  fireEvent.contextMenu(s1Row,{clientX:40,clientY:80});flush();
  fireEvent.click(within(screen.getByRole('dialog',{name:'駅前 の操作'})).getByRole('menuitem',{name:'このスペースにプロジェクトを追加'}));flush();
  const createDialog = screen.getByRole('dialog',{name:'プロジェクトを作成'});
  expect(within(createDialog).getByRole('button',{name:/所属スペース/})).toHaveTextContent('駅前');
});

test('盤面とバッティング一覧のタスクを押してもURLが変わらずモーダルが開き、保存で盤面を読み直して閉じるとフォーカスが戻る',async () => {
  let boardFetches = 0;
  let status = 'in_progress';
  const {ctx} = open({handler:(path,init) => {
    if (path.startsWith('/api/project-board')) { boardFetches++; return undefined; }
    if (path === '/api/tasks/t1?projection=panel') return {
      id:'t1',title:'配線図を直す',status,priority:'medium',project_id:'a',project_name:'配線',
      start_at:null,end_at:'2026-04-03T18:00:00',all_day:false,updated_at:'v1',description:'',estimated_hours:null,
      notifications_enabled:false,reminder_offsets:[],auto_close_on_due:false,comments:[],subtasks:[],time_entries:[],
      occurrences:[],active_time_entry:null,
    };
    if (path.startsWith('/api/tasks/operations') && init.method === 'PUT') {
      status = 'closed';
      return {committed:true,action:'update',operation_id:path.split('/').at(-1),result:{id:'t1'}};
    }
    return undefined;
  }});

  // 盤面の直近タスクをクリック
  const taskBtn = await within(await row('配線')).findByTitle('進行中：配線図を直す');
  taskBtn.focus();
  fireEvent.click(taskBtn);flush();
  expect(ctx.route).toEqual({section:'projects',sub:'space:s1'});
  const dialog = await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(await within(dialog).findByRole('heading',{name:'配線図を直す'})).toBeVisible();
  const statusBtn = await within(dialog).findByRole('button',{name:/タスクのステータス/});
  const before = boardFetches;
  // モーダル内で完了にすると盤面を再読み込みする
  fireEvent.click(statusBtn);flush();
  fireEvent.click(screen.getByRole('option',{name:'完了'}));flush();
  await waitFor(() => expect(boardFetches).toBeGreaterThan(before));
  // 閉じると元のタスクボタンへフォーカスが戻る
  fireEvent.click(within(dialog).getByRole('button',{name:'タスク詳細を閉じる'}));flush();
  expect(screen.queryByRole('dialog',{name:'タスク詳細'})).toBeNull();
  expect(taskBtn).toHaveFocus();

  // バッティング一覧のタスク名ボタン（入れ子なし）を押してもURLが変わらずモーダルが開く
  const panel = screen.getByRole('complementary',{name:'バッティング'});
  const conflictTaskBtn = within(panel).getAllByRole('button',{name:'配線図を直す'})[0]!;
  expect(conflictTaskBtn.parentElement?.closest('button')).toBeNull();
  conflictTaskBtn.focus();
  fireEvent.click(conflictTaskBtn);flush();
  expect(ctx.route).toEqual({section:'projects',sub:'space:s1'});
  const dialog2 = await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(await within(dialog2).findByRole('heading',{name:'配線図を直す'})).toBeVisible();
  fireEvent.click(within(dialog2).getByRole('button',{name:'タスク詳細を閉じる'}));flush();
  expect(conflictTaskBtn).toHaveFocus();
});

test('すべてのスペースに列見出し・進捗・期限（7日以内含む）を出し、見出しの4指標が右の一覧と一致する',async () => {
  const full = board();
  full.projects[0]!.progress = {done:8,total:11,waiting:2,due_7d:3};
  full.projects[1]!.progress = {done:0,total:0,waiting:0,due_7d:0};
  full.conflicts = [
    clash('k1','4/3 10:00〜12:00 に2件'),
    clash('k2','許可を待っている',{kind:'waiting',level:'warn',date:null,cross_space:true,members:[
      {project_id:'a',task_id:'t1',card_id:null,title:'配線図を直す',note:null},
      {project_id:'d',task_id:'t9',card_id:null,title:'桟橋の確認',note:null},
    ]}),
    clash('k3','無視済み',{dismissed:true}),
  ] as unknown as Conflict[];
  open({route:{section:'projects'},handler:path => path.startsWith('/api/project-board') ? full : undefined});
  const boardArea = await screen.findByRole('region',{name:'駅前'});
  const allBoard = screen.getByRole('region',{name:'すべてのスペース'});
  for (const label of ['プロジェクト','目的','直近でやること','Due Date','バッティング']) {
    expect(within(allBoard).getAllByText(label).length).toBeGreaterThan(0);
  }
  const lineA = within(boardArea).getByRole('button',{name:'配線'}).closest('div')!.parentElement!;
  expect(lineA).toHaveTextContent('完了 8/11');
  expect(lineA).toHaveTextContent('7日以内 3件');
  const lineB = within(boardArea).getByRole('button',{name:'入口'}).closest('div')!.parentElement!;
  expect(lineB).toHaveTextContent('タスクなし');
  expect(lineB).not.toHaveTextContent('7日以内');

  // 見出しの4つが揃い、バッティング数は右の一覧の表示件数（dismissed 除外で2件）と一致
  const main = screen.getByRole('main',{name:'プロジェクトの一覧'});
  const facts = main.querySelector('[class*="facts"]')!;
  expect(facts).toHaveTextContent('進行中 4');
  expect(facts).toHaveTextContent('7日以内のDue Date 5');
  expect(facts).toHaveTextContent('待ち 2');
  expect(facts).toHaveTextContent('バッティング 2');

  // 問題なしにすると見出しのバッティング数も右の一覧と一致して1に減る
  fireEvent.click(screen.getByRole('button',{name:'バッティング1の操作'}));flush();
  fireEvent.click(screen.getByRole('menuitem',{name:'問題なしにする'}));flush();
  expect(facts).toHaveTextContent('バッティング 1');

  // スペース1つの画面でも4つが揃い、cross_space を含む右の一覧と一致する
  fireEvent.click(within(screen.getByRole('navigation',{name:'スペース'})).getByRole('button',{name:/駅前/}));flush();
  await waitFor(() => {
    const spaceFacts = screen.getByRole('main',{name:'プロジェクトの一覧'}).querySelector('[class*="facts"]')!;
    expect(spaceFacts).toHaveTextContent('進行中 3');
    expect(spaceFacts).toHaveTextContent('7日以内のDue Date 4');
    expect(spaceFacts).toHaveTextContent('待ち 2');
    expect(spaceFacts).toHaveTextContent('バッティング 2');
  });
});

test('/api/spaces に無いスペースの参照プロジェクトを「共有」として出し、参照件数と押せないタスクの案内も示す',async () => {
  const sharedBoard = {
    ...board(),
    projects:[
      ...board().projects,
      entry('ext1','other-space',{next:[task('tx','共有タスク')]}),
      entry('homeless1',null as never),
    ],
  };
  const [route,setRoute] = createSignal<Route>({section:'projects'});
  vi.stubGlobal('fetch',vi.fn(async (path:string) => {
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(sharedBoard);
    return Response.json({});
  }));
  const ctx = {
    get route() { return route(); }, online:true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:() => () => {},
    navigate:vi.fn((section:string,id?:string,sub?:string) => setRoute({section,...(id&&{id}),...(sub&&{sub})} as Route)),
    projects:[
      {id:'a',name:'配線',space_id:'s1',owner_id:'me',is_completed:false,is_participating:true},
      {id:'homeless1',name:'メモ',space_id:null,owner_id:'other',is_completed:false,is_participating:false},
      {id:'ext1',name:'他部署案件',space_id:'other-space',owner_id:'other',is_completed:false,is_participating:false},
      {id:'ext2',name:'終わった共有',space_id:'other-space',owner_id:'other',is_completed:true,is_participating:false},
    ],
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);
  await screen.findByRole('region',{name:'駅前'});
  const rail = screen.getByRole('navigation',{name:'スペース'});
  // 参照を表示していない時は0件の「共有」行を出さない
  expect(within(rail).queryByRole('button',{name:/共有/})).toBeNull();

  // 参照を表示すると「共有」が末尾に出て、未所属とは混ざらない
  fireEvent.click(screen.getByRole('button',{name:'参加していないプロジェクト 3件を表示'}));flush();
  expect(within(rail).getByRole('button',{name:/共有/})).toBeVisible();
  const sharedGroup = await screen.findByRole('region',{name:'共有'});
  expect(sharedGroup).toHaveTextContent('他部署案件');
  expect(sharedGroup).not.toHaveTextContent('メモ');
  expect(screen.getByRole('region',{name:'未所属'})).toHaveTextContent('メモ');
  // 参照表示時は見出しに未完了の参照件数「参照 2」が出る
  const facts = screen.getByRole('main',{name:'プロジェクトの一覧'}).querySelector('[class*="facts"]')!;
  expect(facts).toHaveTextContent('参照 2');

  // 共有スペースを開くと押せないタスクに案内ツールチップが付く
  fireEvent.click(within(rail).getByRole('button',{name:/共有/}));flush();
  const extRow = await row('他部署案件');
  expect(await within(extRow).findByTitle('参加していないプロジェクトのタスクは開けません')).toBeDisabled();

  // 存在しないスペースIDのエラー判定は壊さない
  setRoute({section:'projects',sub:'space:missing-space'});flush();
  expect(await screen.findByText('スペースを表示できません。')).toBeVisible();
});

test('バッティングが多い時は番号を2つ＋残りにまとめ、重なり図の「ほか1」で9件目へフォーカスが移る',async () => {
  const many = board();
  many.conflicts = Array.from({length:9},(_,i) => clash(`k${i+1}`,`競合${i+1}`,{
    level:i === 3 ? 'act' : 'warn',
    members:[
      {project_id:'a',task_id:'t1',card_id:null,title:'配線図を直す',note:null},
      {project_id:'b',task_id:'t2',card_id:null,title:'現地を確かめる',note:null},
    ],
  })) as unknown as Conflict[];
  open({handler:path => path.startsWith('/api/project-board') ? many : undefined});
  const taskBtn = await within(await row('配線')).findByTitle('進行中：配線図を直す');
  // 番号は2つ＋「+7」にまとまり、act（4番）が先に出る
  const badges = Array.from(taskBtn.querySelectorAll('[data-level]')).map(el => el.textContent);
  expect(badges).toEqual(['4','1']);
  const moreBadge = within(taskBtn).getByText('+7');
  expect(moreBadge.getAttribute('title')).toContain('4 作業時間が重なる：競合4');
  expect(moreBadge.getAttribute('title')).toContain('9 作業時間が重なる：競合9');

  // 重なり図の「ほか1」を押すと右の一覧の9件目へフォーカスが移る
  const moreBtn = screen.getByRole('button',{name:/ほか1件のバッティングを一覧で見る/});
  fireEvent.click(moreBtn);flush();
  await waitFor(() => {
    const ninth = screen.getByRole('button',{name:/競合9/});
    expect(ninth).toHaveFocus();
  });

  // すべてのスペースの行でも同様に2つ＋「+7」にまとまり、act（4番）が先に出る
  fireEvent.click(within(screen.getByRole('navigation',{name:'スペース'})).getByRole('button',{name:/すべてのスペース/}));flush();
  const allGroup = await screen.findByRole('region',{name:'駅前'});
  await waitFor(() => {
    const lineA = within(allGroup).getByRole('button',{name:'配線'}).parentElement!.parentElement!;
    const lineBadges = Array.from(lineA.querySelectorAll('[data-level]')).map(el => el.textContent);
    expect(lineBadges).toEqual(['4','1']);
    expect(within(lineA).getByText('+7').getAttribute('title')).toContain('4 作業時間が重なる：競合4');
  });
});

test('詳細のバッティング欄は盤面と同じ番号を使い、相手プロジェクト・タスク開閉と操作メニューが動く',async () => {
  const multi = board();
  multi.conflicts = [
    clash('k1','aとcの衝突',{members:[
      {project_id:'a',task_id:'t1',card_id:null,title:'配線図を直す',note:null},
      {project_id:'c',task_id:'t9',card_id:null,title:'看板確認',note:null},
    ]}),
    clash('k2','aとbの衝突',{level:'warn',date:'2026-04-04',members:[
      {project_id:'a',task_id:'t1',card_id:null,title:'配線図を直す',note:null},
      {project_id:'b',task_id:'t2',card_id:null,title:'現地を確かめる',note:null},
    ]}),
  ] as unknown as Conflict[];
  const {ctx,calls} = open({
    route:{section:'projects',id:'b'},
    handler:(path,init) => {
      if (path.startsWith('/api/project-board')) return multi;
      if (path === '/api/tasks/t1?projection=panel') return {
        id:'t1',title:'配線図を直す',status:'in_progress',priority:'medium',project_id:'a',project_name:'配線',
        start_at:null,end_at:null,all_day:false,updated_at:'v1',description:'',estimated_hours:null,
        notifications_enabled:false,reminder_offsets:[],auto_close_on_due:false,comments:[],subtasks:[],
        time_entries:[],occurrences:[],active_time_entry:null,
      };
      if (path === '/api/users/me/settings' && init.method === 'PATCH') return {};
      return undefined;
    },
  });
  await waitFor(async () => expect(await goal('入口')).toHaveValue('入口を広げる'));
  expect(screen.queryByText('説明文から自動で表示')).toBeNull();
  // 盤面で2番のバッティングが詳細でも2番のまま（1に振り直されない）
  const conflictTitle = await screen.findByText('aとbの衝突');
  const article = conflictTitle.closest('article')!;
  expect(article.querySelector('[data-level]')?.textContent).toBe('2');
  // 相手のプロジェクト名とタスク名が出て、タスクを押すとその場でモーダルが開く
  expect(article).toHaveTextContent('配線');
  fireEvent.click(within(article).getByRole('button',{name:'配線図を直す'}));flush();
  expect(ctx.route).toEqual({section:'projects',id:'b'});
  const modal = await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(await within(modal).findByRole('heading',{name:'配線図を直す'})).toBeVisible();
  fireEvent.click(within(modal).getByRole('button',{name:'タスク詳細を閉じる'}));flush();

  // ••• メニューにカレンダー画面で開く・相手プロジェクトを開く・問題なしにするがある
  fireEvent.click(within(article).getByRole('button',{name:'バッティング2の操作'}));flush();
  const menu = screen.getByRole('dialog',{name:'バッティング2の操作'});
  expect(within(menu).getByRole('menuitem',{name:'カレンダー画面で開く'})).toBeVisible();
  expect(within(menu).getByRole('menuitem',{name:'配線 を開く'})).toBeVisible();
  expect(within(menu).queryByRole('menuitem',{name:'入口 を開く'})).toBeNull();
  fireEvent.click(within(menu).getByRole('menuitem',{name:'問題なしにする'}));flush();
  await waitFor(() => expect(sent(calls,'/api/users/me/settings')).toEqual([{project_board:{dismissed:{k2:'f-k2'}}}]));
});

test('右クリックメニューは inset:auto と margin:0 を入れた上でポインタ位置に出て端で収まる',async () => {
  open();
  const targetRow = await row('配線');
  const innerWidth = window.innerWidth;
  const innerHeight = window.innerHeight;
  fireEvent.contextMenu(targetRow,{clientX:364,clientY:220});flush();
  const dialog = screen.getByRole('dialog',{name:'配線 の操作'}) as HTMLDialogElement;
  expect(dialog.style.right).toBe('auto');
  expect(dialog.style.bottom).toBe('auto');
  expect(dialog.style.margin).toBe('0px');
  expect(dialog.style.left).toBe('364px');
  expect(dialog.style.top).toBe('220px');

  // 画面の右端・下端では内側に収まる
  vi.spyOn(dialog,'getBoundingClientRect').mockReturnValue({
    width:240,height:300,top:0,left:0,right:240,bottom:300,x:0,y:0,toJSON:() => ({}),
  });
  fireEvent.contextMenu(targetRow,{clientX:innerWidth - 10,clientY:innerHeight - 10});flush();
  expect(parseFloat(dialog.style.left)).toBeLessThanOrEqual(innerWidth - 240 - 8);
  expect(parseFloat(dialog.style.top)).toBeLessThanOrEqual(innerHeight - 300 - 8);
});

test('Shift+F10 でプロジェクト名から開いたメニューを Esc で閉じると元のプロジェクト名へフォーカスが戻る',async () => {
  open();
  const targetRow = await row('配線');
  const nameButton = within(targetRow).getByRole('button',{name:'配線'});
  nameButton.focus();
  expect(nameButton).toHaveFocus();
  fireEvent.keyDown(targetRow,{key:'F10',shiftKey:true});flush();
  const dialog = screen.getByRole('dialog',{name:'配線 の操作'});
  expect(dialog).toBeVisible();
  fireEvent.keyDown(document,{key:'Escape'});flush();
  expect(nameButton).toHaveFocus();
});

test('詳細の目的・説明の保存表示は見出しの横に出て、盤面では浮かせてエラーと再試行は隠さない',async () => {
  let failNext = false;
  let resolveSave: (() => void) | undefined;
  open({
    route:{section:'projects',id:'b'},
    handler:(path,init) => {
      if (init.method === 'PATCH' && path === '/api/projects/b') {
        if (failNext) return Response.json({detail:'保存失敗'},{status:400});
        return new Promise<Response>(resolve => {
          resolveSave = () => resolve(Response.json({success:true,project:{id:'b'}}));
        });
      }
      return undefined;
    },
  });
  const purposeHead = await screen.findByRole('heading',{level:3,name:'目的'});
  expect(purposeHead.parentElement).not.toHaveTextContent('説明文から自動で表示');

  // 目的を保存すると見出し「目的」の横に「保存中」「保存済み」が出る
  const purposeInput = await goal('入口');
  fireEvent.focus(purposeInput);
  fireEvent.input(purposeInput,{target:{value:'新しい目的'}});
  fireEvent.blur(purposeInput);flush();
  const savingStatus = await within(purposeHead.parentElement!).findByRole('status');
  expect(savingStatus).toHaveTextContent('保存中');
  resolveSave?.();
  await waitFor(() => expect(within(purposeHead.parentElement!).getByRole('status')).toHaveTextContent('保存済み'));

  // エラー時は見出しではなく入力の下にエラーと「再試行」が出る
  failNext = true;
  fireEvent.focus(purposeInput);
  fireEvent.input(purposeInput,{target:{value:'失敗する目的'}});
  fireEvent.blur(purposeInput);flush();
  const alert = await within(purposeInput.parentElement!).findByRole('alert');
  expect(alert).toHaveTextContent('保存失敗');
  expect(within(alert).getByRole('button',{name:'再試行'})).toBeVisible();
  expect(purposeHead.parentElement).not.toContainElement(alert);
});

test('狭い幅（860px以下）では見出し横の•••を出さず、検索横の•••にスペース操作をまとめて重複しない',async () => {
  const listeners = new Set<() => void>();
  const matches = true;
  vi.stubGlobal('matchMedia',vi.fn((query:string) => ({
    matches: query.includes('860px') ? matches : false,
    media: query,
    addEventListener:(_:string, fn:() => void) => listeners.add(fn),
    removeEventListener:(_:string, fn:() => void) => listeners.delete(fn),
  })));
  const {ctx} = open();
  await row('配線');
  // 狭い幅では見出し横の「駅前 の操作」ボタンは出ない
  const main = screen.getByRole('main',{name:'プロジェクトの一覧'});
  expect(within(main).queryByTitle('駅前 の操作')).toBeNull();
  const toolsMenuBtn = screen.getByTitle('並び順とスペースの操作');
  fireEvent.click(toolsMenuBtn);flush();
  const menu = screen.getByRole('dialog',{name:'並び順とスペースの操作'});
  expect(within(menu).getByRole('menuitem',{name:'名前を変更'})).toBeVisible();
  expect(within(menu).getByRole('menuitem',{name:'色を変更'})).toBeVisible();
  expect(within(menu).getByRole('menuitem',{name:'このスペースにプロジェクトを追加'})).toBeVisible();
  expect(within(menu).getByRole('menuitem',{name:'タグを管理'})).toBeVisible();
  expect(within(menu).getByRole('menuitem',{name:'スペースとタグを管理'})).toBeVisible();
  fireEvent.keyDown(document,{key:'Escape'});flush();

  // 「すべてのスペース」では「スペースとタグを管理」が重複しない
  ctx.navigate('projects');flush();
  fireEvent.click(screen.getByTitle('並び順とスペースの操作'));flush();
  const allMenu = screen.getByRole('dialog',{name:'並び順とスペースの操作'});
  expect(within(allMenu).getAllByRole('menuitem',{name:'スペースとタグを管理'})).toHaveLength(1);
  expect(within(allMenu).getByRole('menuitem',{name:'プロジェクトを追加'})).toBeVisible();
});

test('下書きのある状態で route を別プロジェクトへ変えると次の欄に残らず、送信先は元のidだけになる',async () => {
  const calls:{path:string; body:Record<string,unknown>}[] = [];
  const current = board();
  vi.stubGlobal('fetch',vi.fn(async (path:string, init:RequestInit = {}) => {
    if (init.method && init.method !== 'GET') calls.push({path,body:JSON.parse(String(init.body))});
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',color:'#3366cc',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(current);
    if (init.method === 'PATCH' && path.startsWith('/api/projects/')) return Response.json({success:true,project:{id:path.split('/').at(-1)}});
    return Response.json({});
  }));
  const [route,setRoute] = createSignal<Route>({section:'projects',id:'a'});
  const ctx = {
    get route() { return route(); }, online:true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:() => () => {},
    navigate:vi.fn((section:string,id?:string,sub?:string) => setRoute({section,...(id&&{id}),...(sub&&{sub})} as Route)),
    projects:[
      {id:'a',name:'配線',description:'配線の説明',space_id:'s1',owner_id:'me',is_completed:false},
      {id:'b',name:'入口',description:'入口の説明',space_id:'s1',owner_id:'me',is_completed:false},
    ],
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);

  // 目的・名前・説明が描画されるのを待つ
  const purposeA = await goal('配線');
  await waitFor(() => expect(purposeA).toHaveValue('配線を1つにまとめる'));
  const nameA = screen.getByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  const descElA = await screen.findByLabelText('プロジェクトの説明');
  const descViewA = EditorView.findFromDOM(descElA)!;
  expect(nameA).toHaveValue('配線');
  expect(descViewA.state.sliceDoc()).toBe('配線の説明');

  // 3つすべてに下書きを入力し、blur や保存完了を待たずに route をプロジェクト b へ切り替える
  purposeA.focus();
  fireEvent.input(purposeA,{target:{value:'Aの下書き目的'}});flush();
  nameA.focus();
  fireEvent.input(nameA,{target:{value:'Aの下書き名前'}});flush();
  fireEvent.focus(descViewA.contentDOM);
  descViewA.dispatch({changes:{from:0,to:descViewA.state.doc.length,insert:'Aの下書き説明'}});flush();

  setRoute({section:'projects',id:'b'});flush();

  // プロジェクト b の欄に A の下書きが残っていないこと
  const purposeB = await goal('入口');
  const nameB = screen.getByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  expect(purposeB).toHaveValue('入口を広げる');
  expect(nameB).toHaveValue('入口');
  await waitFor(() => {
    const viewB = EditorView.findFromDOM(screen.getByLabelText('プロジェクトの説明'));
    expect(viewB?.state.sliceDoc()).toBe('入口の説明');
  });

  // 元の id ('a') だけに送られ、次の id ('b') へは1回も送られないこと
  await waitFor(() => {
    const sentA = sent(calls,'/api/projects/a');
    expect(sentA.some(body => (body.project_metadata as {purpose?:string}|undefined)?.purpose === 'Aの下書き目的')).toBe(true);
    expect(sentA.some(body => body.name === 'Aの下書き名前')).toBe(true);
    expect(sentA.some(body => body.description === 'Aの下書き説明')).toBe(true);
  });
  await new Promise(done => setTimeout(done,300));
  expect(sent(calls,'/api/projects/b')).toEqual([]);
});

test('プロジェクトのオブジェクトだけが新しくなっても、入力中の下書きとフォーカスとタブが残る',async () => {
  const current = board();
  vi.stubGlobal('fetch',vi.fn(async (path:string) => {
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(current);
    if (path === '/api/projects/a/knowledge') return Response.json({canonical:[],related:[]});
    return Response.json({});
  }));
  const [projects,setProjects] = createSignal([
    {id:'a',name:'配線',description:'配線の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
  ]);
  const ctx = {
    route:{section:'projects',id:'a'} as Route, online:true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:() => () => {},
    navigate:vi.fn(),
    get projects() { return projects(); },
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);

  const purposeInput = await goal('配線');
  purposeInput.focus();
  fireEvent.input(purposeInput,{target:{value:'編集途中の目的'}});flush();
  expect(purposeInput).toHaveFocus();

  // 同じ id の新しいオブジェクト配列に差し替える（60秒更新・再取得相当）
  setProjects([
    {id:'a',name:'配線',description:'配線の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-02T00:00:00Z'},
  ]);flush();

  const afterPurpose = screen.getByRole<HTMLTextAreaElement>('textbox',{name:'配線の目的'});
  expect(afterPurpose).toBe(purposeInput);
  expect(afterPurpose).toHaveValue('編集途中の目的');
  expect(afterPurpose).toHaveFocus();

  // タブを切り替えた後にプロジェクトオブジェクトが新しくなってもタブが戻らない
  fireEvent.click(screen.getByRole('button',{name:'Docs'}));flush();
  expect(screen.getByRole('button',{name:'Docs'})).toHaveAttribute('aria-pressed','true');
  setProjects([
    {id:'a',name:'配線',description:'配線の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-03T00:00:00Z'},
  ]);flush();
  expect(screen.getByRole('button',{name:'Docs'})).toHaveAttribute('aria-pressed','true');
});

test('名前と説明は保存成功後に読み直し前も新しい値を表示し、遅れた古い読み直しで戻らず、外部変更は反映される',async () => {
  const patchResolvers:(() => void)[] = [];
  const calls:{path:string; body:Record<string,unknown>}[] = [];
  const current = board();
  let holdFirstNamePatch = false;
  vi.stubGlobal('fetch',vi.fn(async (path:string, init:RequestInit = {}) => {
    if (init.method && init.method !== 'GET') {
      const body = JSON.parse(String(init.body));
      calls.push({path,body});
      if (init.method === 'PATCH' && path === '/api/projects/a') {
        if (holdFirstNamePatch && body.name === '配線1') {
          holdFirstNamePatch = false;
          return new Promise<Response>(resolve => {
            patchResolvers.push(() => resolve(Response.json({
              success:true,project:{id:'a',name:'配線1',description:'新しい説明',updated_at:'2026-04-02T00:00:01Z'},
            })));
          });
        }
        return Response.json({
          success:true,
          project:{id:'a',...(body.name !== undefined ? {name:body.name} : {}),...(body.description !== undefined ? {description:body.description} : {})},
        });
      }
    }
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(current);
    return Response.json({});
  }));
  const [route,setRoute] = createSignal<Route>({section:'projects',id:'a'});
  const [projects,setProjects] = createSignal([
    {id:'a',name:'配線',description:'元の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
    {id:'b',name:'入口',description:'入口の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
  ]);
  const ctx = {
    get route() { return route(); }, online:true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:() => () => {},
    navigate:vi.fn((section:string,id?:string,sub?:string) => setRoute({section,...(id&&{id}),...(sub&&{sub})} as Route)),
    get projects() { return projects(); },
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);

  // 1) 名前保存：読み直し(setProjects)が届く前も、見出しと左の欄が新しい値を出す
  const nameField = await screen.findByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  nameField.focus();
  fireEvent.input(nameField,{target:{value:'配線v2'}});flush();
  nameField.blur();flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({name:'配線v2'}));
  await waitFor(() => expect(screen.getByText('保存済み')).toBeVisible());
  expect(nameField).toHaveValue('配線v2');
  expect(within(screen.getByRole('navigation',{name:'プロジェクト'})).getByRole('button',{name:/配線v2/})).toBeVisible();

  // 2) 説明保存：読み直しが届く前も新しい値を維持する
  const descEl = await screen.findByLabelText('プロジェクトの説明');
  const descView = EditorView.findFromDOM(descEl)!;
  fireEvent.focus(descView.contentDOM);
  descView.dispatch({changes:{from:0,to:descView.state.doc.length,insert:'新しい説明'}});flush();
  fireEvent.blur(descView.contentDOM);flush();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({description:'新しい説明'}));
  await new Promise(done => setTimeout(done,20));
  expect(EditorView.findFromDOM(screen.getByLabelText('プロジェクトの説明'))?.state.sliceDoc()).toBe('新しい説明');

  // 3) 再現B：1回目の保存を遅らせ、その間に2回目を打って外す → 2回目が残り、遅れた1回目の読み直しで巻き戻らない
  holdFirstNamePatch = true;
  nameField.focus();
  fireEvent.input(nameField,{target:{value:'配線1'}});flush();
  nameField.blur();flush();
  await waitFor(() => expect(patchResolvers).toHaveLength(1));

  nameField.focus();
  fireEvent.input(nameField,{target:{value:'配線12'}});flush();
  nameField.blur();flush();

  // 1回目のPATCHを解決 → 続いて2回目のPATCHも完了する
  patchResolvers[0]!();
  await waitFor(() => expect(sent(calls,'/api/projects/a')).toContainEqual({name:'配線12'}));
  await new Promise(done => setTimeout(done,20));
  expect(nameField).toHaveValue('配線12');

  // 1回目の読み直し('配線1')が遅れて届いても '配線12' のまま巻き戻らない
  setProjects([
    {id:'a',name:'配線1',description:'元の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-02T00:00:01Z'},
    {id:'b',name:'入口',description:'入口の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
  ]);flush();
  expect(nameField).toHaveValue('配線12');
  expect(EditorView.findFromDOM(screen.getByLabelText('プロジェクトの説明'))?.state.sliceDoc()).toBe('新しい説明');

  // 盤面へ戻っても '配線12' が表示される（見出し・左の欄・盤面で同じ値）
  fireEvent.click(screen.getByRole('button',{name:'← 駅前'}));flush();
  expect(await row('配線12')).toBeVisible();

  // 詳細へ戻り、追いついた読み直し → その後の外部変更（他人の変更）が正しく反映される
  fireEvent.click(within(screen.getByRole('group',{name:'配線12'})).getByRole('button',{name:'配線12'}));flush();
  setProjects([
    {id:'a',name:'配線12',description:'新しい説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-02T00:00:02Z'},
    {id:'b',name:'入口',description:'入口の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
  ]);flush();
  setProjects([
    {id:'a',name:'他画面で変更した名前',description:'他画面で変更した説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-02T00:05:00Z'},
    {id:'b',name:'入口',description:'入口の説明',space_id:'s1',owner_id:'me',is_completed:false,updated_at:'2026-04-01T00:00:00Z'},
  ]);flush();
  expect(screen.getByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'})).toHaveValue('他画面で変更した名前');
  await waitFor(() => {
    expect(EditorView.findFromDOM(screen.getByLabelText('プロジェクトの説明'))?.state.sliceDoc()).toBe('他画面で変更した説明');
  });
});

test('詳細の見出しを右クリック・Shift+F10でメニューが開き、名前の入力欄の上ではブラウザ標準を残す',async () => {
  open({route:{section:'projects',id:'a'}});
  const nameInput = await screen.findByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  const jumpBtn = screen.getByRole('button',{name:'ファイル画面で開く'});
  const titleBar = jumpBtn.parentElement!.parentElement!;

  // 名前の入力欄の上での右クリックは横取りしない
  const inputCtx = new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:120,clientY:40});
  nameInput.dispatchEvent(inputCtx);flush();
  expect(inputCtx.defaultPrevented).toBe(false);
  expect(screen.queryByRole('dialog',{name:'プロジェクトの操作'})).toBeNull();

  // 見出しの右クリックでポインタ位置に ••• と同じメニューが出る（「開く」無し）
  fireEvent.contextMenu(titleBar,{clientX:240,clientY:110});flush();
  const menu = screen.getByRole('dialog',{name:'プロジェクトの操作'}) as HTMLDialogElement;
  expect(menu).toBeVisible();
  expect(menu.style.left).toBe('240px');
  expect(menu.style.top).toBe('110px');
  expect(within(menu).queryByRole('menuitem',{name:'開く'})).toBeNull();
  expect(within(menu).getByRole('menuitem',{name:'名前を変更'})).toBeVisible();
  fireEvent.keyDown(document,{key:'Escape'});flush();
  expect(screen.queryByRole('dialog',{name:'プロジェクトの操作'})).toBeNull();

  // 見出し内の Shift+F10 でも同じメニューが開き、Esc でフォーカスが戻る
  jumpBtn.focus();
  fireEvent.keyDown(titleBar,{key:'F10',shiftKey:true});flush();
  expect(screen.getByRole('dialog',{name:'プロジェクトの操作'})).toBeVisible();
  fireEvent.keyDown(document,{key:'Escape'});flush();
  expect(jumpBtn).toHaveFocus();
});

test('詳細の別タブの入力や小窓はプロジェクト切替後に残らず、保存失敗時は離脱確認が働く',async () => {
  const current = board();
  vi.stubGlobal('fetch',vi.fn(async (path:string, init:RequestInit = {}) => {
    if (init.method === 'PATCH' && path === '/api/projects/a') return Response.json({detail:'保存できませんでした'},{status:400});
    if (path === '/api/spaces') return Response.json({spaces:[{id:'s1',name:'駅前',can_write:true}]});
    if (path.startsWith('/api/project-board')) return Response.json(current);
    if (path.startsWith('/api/tasks?')) return Response.json([]);
    if (path.endsWith('/members')) return Response.json({members:[]});
    if (path.endsWith('/records')) return Response.json({tables:[]});
    return Response.json({});
  }));
  const [route,setRoute] = createSignal<Route>({section:'projects',id:'a'});
  const guards = new Set<() => boolean>();
  const ctx = {
    get route() { return route(); }, online:true, refreshProjects:vi.fn(),
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    registerGuard:(guard:() => boolean) => { guards.add(guard); return () => { guards.delete(guard); }; },
    navigate:vi.fn((section:string,id?:string,sub?:string) => {
      if (![...guards].every(guard => guard())) return;
      setRoute({section,...(id&&{id}),...(sub&&{sub})} as Route);
    }),
    projects:[
      {id:'a',name:'配線',space_id:'s1',owner_id:'me',is_completed:false},
      {id:'b',name:'入口',space_id:'s1',owner_id:'me',is_completed:false},
    ],
  } as unknown as Workspace;
  render(() => <Projects ctx={ctx}/>);

  // 保存失敗した名前のまま別プロジェクトへ移動しようとすると確認ダイアログが出る
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(false);
  const nameA = await screen.findByRole<HTMLInputElement>('textbox',{name:'プロジェクト名'});
  nameA.focus();
  fireEvent.input(nameA,{target:{value:'失敗する名前'}});flush();
  nameA.blur();flush();
  await screen.findByText(/保存できませんでした/);
  ctx.navigate('projects','b');flush();
  expect(confirm).toHaveBeenCalledWith('保存できていない入力があります。破棄して移動しますか？');
  expect(ctx.route).toEqual({section:'projects',id:'a'});

  // Esc で戻してエラーを解消したあと、メンバータブで小窓を開いた状態で別プロジェクトへ移ると小窓も残らない
  nameA.focus();
  fireEvent.keyDown(nameA,{key:'Escape'});flush();
  fireEvent.click(screen.getByRole('button',{name:'メンバー'}));flush();
  fireEvent.click(await screen.findByRole('button',{name:'メンバーを追加'}));flush();
  expect(screen.getByRole('dialog',{name:'メンバーを追加'})).toBeVisible();
  confirm.mockReturnValue(true);
  setRoute({section:'projects',id:'b'});flush();
  expect(screen.queryByRole('dialog',{name:'メンバーを追加'})).toBeNull();
  expect(screen.getByRole('button',{name:'概要'})).toHaveAttribute('aria-pressed','true');
});

test('盤面の行の操作ボタンは名前ではなくメタ行に置かれ、右クリック対象とキーボード順を保つ',async () => {
  open();
  const line = await row('配線');
  const nameBtn = within(line).getByRole('button',{name:'配線'});
  const menuBtn = within(line).getByRole('button',{name:'プロジェクトの操作'});
  const goalBox = within(line).getByRole('textbox',{name:'配線の目的'});
  const metaText = within(line).getByText(/完了 1\/4/);

  // 名前ボタンとは別のメタ行コンテナに配置される
  expect(menuBtn.parentElement).toBe(metaText.parentElement);
  expect(menuBtn.parentElement).not.toBe(nameBtn.parentElement);

  // キーボード移動順は 名前ボタン → ••• ボタン → 目的入力欄 のまま
  expect(nameBtn.compareDocumentPosition(menuBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(menuBtn.compareDocumentPosition(goalBox) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

  // 行のどこを右クリックしてもメニューが開く
  fireEvent.contextMenu(line,{clientX:160,clientY:90});flush();
  expect(screen.getByRole('dialog',{name:'配線 の操作'})).toBeVisible();
  expect(menuBtn).toHaveAttribute('aria-expanded','true');
  fireEvent.keyDown(document,{key:'Escape'});flush();
  expect(menuBtn).toHaveAttribute('aria-expanded','false');
});

