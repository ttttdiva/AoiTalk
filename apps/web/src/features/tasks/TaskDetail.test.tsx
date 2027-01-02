import { mockUploadRequests } from '../../mockUploadRequests';
import { EditorView } from '@codemirror/view';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { createWork } from '../work/store';
import { TaskWindow } from './TaskDetail';
import { takeTaskDraft } from '../chat/handoff';
import type { Occurrence, TaskDetail, Workspace } from './model';

if (!Range.prototype.getClientRects) Object.defineProperty(Range.prototype,'getClientRects',{configurable:true,value:()=>[]});
if (!Range.prototype.getBoundingClientRect) Object.defineProperty(Range.prototype,'getBoundingClientRect',{configurable:true,value:()=>new DOMRect()});

const task:TaskDetail = {
  id:'t', title:'予定を見直す', description:'原稿', project_id:'p', project_name:'運用', status:'todo', priority:'high',
  updated_at:'2026-12-14T08:12:23.000023Z', start_at:null,end_at:null,all_day:false, estimated_hours:2,
  reminder_offsets:[15,42], notifications_enabled:true, auto_close_on_due:false, subtasks:[],comments:[],
  active_time_entry:null,time_entries:[],occurrences:[],
};
const ok = (value:unknown, status=200) => Response.json(value,{status});
function setup(stub?:(path:string, init:RequestInit)=>Response|Promise<Response>|undefined, readOnly = false, personal = false, showSchedule = false, detail = task, extra:Workspace['projects'] = [], delayed = false, occurrence?:Occurrence) {
  const caller = vi.fn<typeof fetch>(async (url,options) => {
    const path = String(url);
    const override = stub?.(path,options ?? {});
    if (override) return override;
    if (path === '/api/time-entries/active') return ok(null);
    if (path === '/api/tasks/t/attachments' || path === '/api/tasks/t/references' || path.startsWith('/api/task-dependencies?')) return ok([]);
    if (path.startsWith('/api/tasks/operations/')) return ok({
      committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:task.id},
    });
    return ok({},500);
  });
  vi.stubGlobal('fetch',caller);
  const navigate = vi.fn();
  const reload = vi.fn();
  const close = vi.fn();
  const guards = new Set<()=>boolean>();
  const ctx:Workspace = {
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    work: personal ? createWork('me') : undefined,
    route:{section:'tasks',id:task.id},online:true, navigate,refreshProjects:vi.fn(),
    capabilities:{profile:personal ? 'personal' : 'enterprise',features:{autonomous_agent_runtime:personal}},
    projects:[...(extra.some(p => p.id === 'p') ? [] : [{id:'p',owner_id:readOnly ? 'someone' : 'me',name:'運用',is_completed:false}]),...extra],
    registerGuard: guard => {guards.add(guard); return () => { guards.delete(guard); };},
  };
  let finish!:()=>void;
  render(() => {
    const [data,setData]=createSignal(delayed ? undefined : detail);
    finish=()=>setData(detail);
    return <TaskWindow showSchedule={showSchedule} occurrence={occurrence} ctx={ctx} id={detail.id}
      preview={{...detail,title:'一覧のタイトル',description_excerpt:'説明の抜粋'}} reload={reload} deleted={vi.fn()}
      request={{data,busy:()=>!data(),error:()=>'',reload}}
      close={() => {if ([...guards].every(g => g())) close();}}/>;
  });
  return {caller,close,navigate,reload,finish};
}
const click = (name:string) => { fireEvent.click(screen.getByRole('button',{name})); flush(); };
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function descriptionEditor() {
  return EditorView.findFromDOM(screen.getByLabelText('タスクの説明'))!;
}
function replaceDescription(insert:string) {
  const view=descriptionEditor();
  view.dispatch({changes:{from:0,to:view.state.doc.length,insert}});
  flush();
}

test('詳細と添付の取得中に短い読込表示を挟まず、同じダイアログで一覧の抜粋から編集可能な全文に切り替える',async()=>{
  const {finish}=setup(undefined,false,false,false,task,[],true);
  const modal=screen.getByRole('dialog',{name:'タスク詳細'});
  expect(modal).toHaveAttribute('aria-busy','true');
  expect(modal).toHaveTextContent('一覧のタイトル');
  expect(modal).toHaveTextContent('説明の抜粋');
  expect(modal).not.toHaveTextContent('読み込み中');
  expect(screen.queryByLabelText('説明を編集')).toBeNull();
  await screen.findByRole('progressbar',{name:'タスク詳細を取得中'});
  expect(modal).not.toHaveTextContent('読み込み中');
  finish();flush();
  expect(screen.queryByLabelText('タスク詳細を取得中')).toBeNull();
  expect(screen.getByRole('dialog',{name:'タスク詳細'})).toBe(modal);
  expect(modal).not.toHaveTextContent('読み込み中');
  expect(modal).not.toHaveTextContent('説明の抜粋');
  expect(modal).toHaveTextContent(task.title);
  (await screen.findByLabelText('タスクの説明')).focus();flush();
  expect(descriptionEditor().state.sliceDoc()).toBe(task.description);
  await screen.findByRole('button',{name:'ファイルを添付'});
});

test('詳細の案件名から所属で絞り込み、同名の移動先を確認してから保存する',async()=>{
  const project = {owner_id:'me',name:'企画',is_completed:false};
  const {caller,close} = setup(path=>path==='/api/spaces' ? ok({spaces:[
    {id:'a',name:'制作室'},{id:'b',name:'営業部'},
  ]}) : undefined,false,false,false,task,[
    {...project,id:'x',slug:'east',space_id:'a'},
    {...project,id:'y',slug:'west',space_id:'b'},
    {...project,id:'z',name:'参照のみ',is_participating:false},
  ]);
  const confirm=vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  const trigger=screen.getByRole('button',{name:'プロジェクトを変更'});
  expect(trigger).toHaveTextContent('運用');
  for(const accepted of [false,true]) {
    fireEvent.click(trigger);flush();
    await screen.findByRole('option',{name:'企画 · west · 営業部'});
    expect(screen.queryByRole('option',{name:/参照のみ/})).toBeNull();
    const input=screen.getByRole('combobox',{name:'プロジェクトを検索'});
    fireEvent.input(input,{target:{value:'営業部'}});flush();
    fireEvent.keyDown(input,{key:'Enter'});flush();
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('企画 · west'));
    if(!accepted) {
      expect(trigger).toHaveFocus();
      expect(caller.mock.calls.some(([,init])=>init?.method==='PUT')).toBe(false);
    }
  }
  const writes=()=>caller.mock.calls.filter(([,init])=>init?.method==='PUT');
  await waitFor(()=>expect(writes()).toHaveLength(1));
  expect(JSON.parse(String(writes()[0]?.[1]?.body)).changes).toEqual({project_id:'y'});
  expect(close).not.toHaveBeenCalled();
});

test('詳細のAlt+Sは計測の開始と停止を切り替え、入力中・変換中・リピートでは反応しない',async()=>{
  let active:{id:string;task_id:string;started_at:string}|null=null;
  const {caller} = setup((url,init)=>{
    if(url==='/api/time-entries/active')return ok(active);
    if(url==='/api/time-entries/start') {
      active={id:'timer',task_id:'t',started_at:new Date().toISOString()};
      return ok(active);
    }
    if(url==='/api/time-entries/stop') {
      expect(JSON.parse(String(init.body))).toEqual({time_entry_id:'timer'});
      active=null;
      return ok({});
    }
  });
  const heading=screen.getByRole('button',{name:task.title});
  await waitFor(()=>expect(screen.getByRole('button',{name:'計測を開始'})).toBeEnabled());
  const press=(target:Element,init:KeyboardEventInit={})=>{
    fireEvent.keyDown(target,{key:'s',altKey:true,...init});flush();
  };
  press(heading,{isComposing:true});
  press(heading,{repeat:true});
  press(screen.getByRole('textbox',{name:'コメント'}));
  expect(caller.mock.calls.some(([,init])=>init?.method==='POST')).toBe(false);
  press(heading);
  await screen.findByRole('button',{name:'計測を停止'});
  press(heading);
  await screen.findByRole('button',{name:'計測を開始'});
  expect(caller.mock.calls.filter(([,init])=>init?.method==='POST')).toHaveLength(2);
});

test('詳細の完了取り消しは入力欄のCtrl+Zを奪わず、完了確定の版から直前の状態を復元する',async()=>{
  const {caller,reload}=setup(path=>path.startsWith('/api/tasks/operations/') ?
    ok({committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:task.id,updated_at:'closed-version'}}) :
    undefined,false,false,false,{...task,status:'in_progress'});
  click('完了にする');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const title=screen.getByRole('button',{name:task.title});
  fireEvent.keyDown(screen.getByRole('textbox',{name:'コメント'}),{key:'z',ctrlKey:true});
  fireEvent.keyDown(title,{key:'z',ctrlKey:true,repeat:true});
  fireEvent.keyDown(title,{key:'z',ctrlKey:true,isComposing:true});
  flush();
  expect(caller.mock.calls.filter(([,init])=>init?.method==='PUT')).toHaveLength(1);
  fireEvent.keyDown(title,{key:'z',ctrlKey:true});
  await waitFor(()=>expect(reload).toHaveBeenCalledTimes(2));
  const writes=caller.mock.calls.filter(([,init])=>init?.method==='PUT').map(([,init])=>JSON.parse(String(init?.body)));
  expect(writes).toEqual([
    {action:'update',task_id:task.id,expected_updated_at:task.updated_at,changes:{status:'closed'}},
    {action:'update',task_id:task.id,expected_updated_at:'closed-version',changes:{status:'in_progress'}},
  ]);
});

test('HTTPでもタスクの依頼は確定時だけ送信し、再試行は同じ番号で二重押しも防ぐ',async()=>{
  vi.stubGlobal('crypto',{getRandomValues:crypto.getRandomValues.bind(crypto)});
  const result = Promise.withResolvers<Response>();
  const requests: Record<string, unknown>[] = [];
  const {navigate}=setup((path,init)=>{
    if (path === '/api/aoidots/chats/choices') return ok({members:[{id:'codex',label:'Codex'}],models:[]});
    if (path === '/api/aoidots/chats' && init.method === 'POST') {
      requests.push(JSON.parse(String(init.body)));
      return requests.length === 1 ? ok({detail:'送信失敗'},500) : result.promise;
    }
  },false,true);
  fireEvent.click(await screen.findByRole('button',{name:'チャットで頼む'})); flush();
  const input = await screen.findByLabelText(/追加の指示/);
  fireEvent.input(input,{target:{value:'原稿に沿ってください'}});
  fireEvent.change(await screen.findByRole('combobox',{name:'担当'}),{target:{value:'codex'}});
  expect(requests).toHaveLength(0);
  click('頼む');
  await screen.findByText(/送信失敗/);
  expect(input).toHaveValue('原稿に沿ってください');
  const send=screen.getByRole('button',{name:'頼む'});
  fireEvent.click(send);fireEvent.click(send);flush();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toEqual(requests[0]);
  expect(requests[1]).toMatchObject({task_id:'t',project_id:'p',text:'原稿に沿ってください',assignee:'codex',client_message_id:expect.any(String)});
  result.resolve(ok({id:'work-chat',task_id:'t',project_id:'p',members:[],updated_at:task.updated_at,status:'running'}));
  await waitFor(()=>expect(navigate).toHaveBeenCalledWith('work','work-chat'));
});

test('randomUUIDのないHTTP環境でも開始日なしの期限を操作ID付きで保存する',async()=>{
  vi.stubGlobal('crypto',{getRandomValues:crypto.getRandomValues.bind(crypto)});
  const {caller,reload}=setup(path=>path.startsWith('/api/tasks/operations/') ?
    ok({committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:task.id,updated_at:'next'}}) :
    undefined);
  click('Due Dateを変更 未設定');
  const input=screen.getByLabelText('Due Date');
  fireEvent.input(input,{target:{value:'2027/03/21'}});flush();
  fireEvent.keyDown(input,{key:'Enter'});flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const writes=caller.mock.calls.filter(([,init])=>init?.method==='PUT');
  expect(writes).toHaveLength(1);
  expect(writes[0]?.[0]).toMatch(/^\/api\/tasks\/operations\/[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
  expect(JSON.parse(String(writes[0]?.[1]?.body))).toEqual({action:'update',task_id:task.id,
    expected_updated_at:task.updated_at,changes:{start_at:null,end_at:'2027-03-21',all_day:true}});
  fireEvent.keyDown(screen.getByRole('button',{name:task.title}),{key:'z',ctrlKey:true});
  await waitFor(()=>expect(reload).toHaveBeenCalledTimes(2));
  const undo=caller.mock.calls.filter(([,init])=>init?.method==='PUT')[1];
  expect(JSON.parse(String(undo?.[1]?.body))).toMatchObject({expected_updated_at:'next',
    changes:{start_at:null,end_at:null,all_day:false}});
});

test('タグのチェックを外して他のタグを残し、Escで選択欄だけを閉じる',async()=>{
  const tags=[{id:'keep',name:'残す'},{id:'remove',name:'外す'}];
  const {caller,reload,close}=setup(path=>path==='/api/projects/p/tags'?ok(tags):undefined,
    false,false,false,{...task,tags});
  click('タグを追加');
  const field=await screen.findByRole('button',{name:'外す'});
  expect(field).toHaveAttribute('aria-pressed','true');
  expect(screen.queryByRole('checkbox',{name:'外す'})).toBeNull();
  fireEvent.click(field);flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const write=caller.mock.calls.find(([,init])=>init?.method==='PUT');
  expect(JSON.parse(String(write?.[1]?.body)).changes).toEqual({tag_ids:['keep']});
  fireEvent.keyDown(field,{key:'Escape'});flush();
  expect(screen.queryByLabelText('タグを絞り込み')).toBeNull();
  expect(screen.getByTitle('タグを追加')).toHaveFocus();
  expect(close).not.toHaveBeenCalled();
});

test.each(['検証','新規タグ'])('詳細のタグ入力でEnterから「%s」を追加し、既存のタグは残す',async name=>{
  vi.stubGlobal('crypto',{getRandomValues:crypto.getRandomValues.bind(crypto)});
  const tags=[{id:'existing',name:'検証'}];
  const {caller,reload}=setup((path,init)=>{
    if (path!=='/api/projects/p/tags') return;
    if(init.method!=='POST') return ok(tags);
    const created={id:'added',name:JSON.parse(String(init.body)).name};
    tags.push(created);
    return ok(created);
  },false,false,false,{...task,tags:[{id:'kept',name:'既存'}]});
  fireEvent.click(screen.getByTitle('タグを追加'));flush();
  await screen.findByText('検証');
  const field=screen.getByLabelText('タグを絞り込み');
  fireEvent.input(field,{target:{value:' '+name+' '}});flush();
  fireEvent.keyDown(field,{key:'Enter',isComposing:true});
  fireEvent.keyDown(field,{key:'Enter',repeat:true});flush();
  expect(caller.mock.calls.filter(([,init])=>['POST','PUT'].includes(init?.method ?? ''))).toHaveLength(0);
  fireEvent.keyDown(field,{key:'Enter'});flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(field).toHaveValue('');
  const posts=caller.mock.calls.filter(([,init])=>init?.method==='POST');
  expect(posts).toHaveLength(name==='検証'?0:1);
  const write=caller.mock.calls.find(([,init])=>init?.method==='PUT');
  expect(JSON.parse(String(write?.[1]?.body)).changes).toEqual({tag_ids:['kept',name==='検証'?'existing':'added']});
});

test('一枚の詳細で属性、添付、子タスク、コメントを表示し、非定型の通知時刻を維持する', async () => {
  const {artifact} = await captureArtifact(async () => {
    const {caller,reload} = setup();
    const modal = screen.getByRole('dialog',{name:'タスク詳細'});
    expect(within(modal).getByRole('heading',{name:task.title})).toBeVisible();
    expect(within(modal).queryByRole('group',{name:'タスク内の移動'})).toBeNull();
    expect(within(modal).getAllByRole('tab').map(node => node.textContent?.trim())).toEqual(['コメント','依存関係','予定','作業記録','参照','変更履歴']);
    expect(within(modal).getByRole('tab',{name:'コメント'})).toHaveAttribute('aria-selected','true');
    expect(within(modal).queryByRole('button',{name:'編集'})).toBeNull();
    expect(within(modal).getByRole('button',{name:'タスクの優先度'})).toHaveTextContent('高');
    expect(screen.queryByText('Docsノート化')).toBeNull();
    expect(screen.queryByText('議事メモを開く')).toBeNull();
    expect(screen.queryByText('5分前')).toBeNull();
    click('リマインダーを編集');
    expect(screen.getByRole('button',{name:'15分前'})).toHaveAttribute('aria-pressed','true');
    await screen.findByRole('button',{name:'ファイルを添付'});
    click('5分前');
    await waitFor(() => expect(reload).toHaveBeenCalledOnce());
    const mutation = caller.mock.calls.filter(([,init])=> init?.method === 'PUT');
    expect(mutation).toHaveLength(1);
    expect(JSON.parse(String(mutation[0]?.[1]?.body))).toEqual({action:'update', task_id:'t',
      expected_updated_at:task.updated_at, changes:{reminder_offsets:[5,15,42]}});
  },{scenario:'task-detail-reminder'});
  expectNoDiagnostics(artifact);
});

test('直接編集はIME中のEnterを無視し、版の衝突時に入力を残す', async () => {
  const {caller,close} = setup(path => path.startsWith('/api/tasks/operations/') ?
    ok({detail:{code:'task_cas_stale'}},409) : undefined);
  click(task.title);
  const field = screen.getByLabelText('タスク名');
  fireEvent.input(field,{target:{value:'修正案'}});
  flush();
  fireEvent.keyDown(field,{key:'Enter',isComposing:true});
  expect(caller.mock.calls.some(([,init]) => init?.method === 'PUT')).toBe(false);
  fireEvent.keyDown(field,{key:'Enter'});
  await screen.findByText(/別の画面で更新/);
  expect(field).toHaveValue('修正案');
  vi.spyOn(window,'confirm').mockReturnValue(false);
  click('タスク詳細を閉じる');
  expect(close).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Escape'});
  flush();
  expect(screen.getByLabelText('タスク名')).toHaveValue('修正案');
  expect(close).not.toHaveBeenCalled();
});

test('コメントは改行を残してCtrl+Enterで1回だけ投稿し、保存されるまで原稿を保持する', async () => {
  const {caller,reload} = setup(path => path.endsWith('/comments') ? ok({id:'comment'}) : undefined);
  const field = screen.getByRole('textbox',{name:'コメント'});
  fireEvent.input(field,{target:{value:'1行目\n2行目'}});
  flush();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,isComposing:true});
  expect(field).toHaveValue('1行目\n2行目');
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,repeat:true});
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(field).toHaveValue('');
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
});

test('添付のドロップでは成功分を再送せず、権限失効で残りを停止する', async () => {
  mockUploadRequests();
  let count=0;
  setup((path,init) => {
    if (path.endsWith('/attachments') && init.method === 'POST') {
      expect(init.body).toBeInstanceOf(FormData);
      return ++count === 1 ? ok({id:'first'}) : ok({},403);
    }
  });
  const files = ['a.txt','b.txt','c.txt'].map(name => new File(['内容'],name));
  fireEvent.drop(screen.getByRole('dialog'),{dataTransfer:{files}});
  await screen.findByText(/一部の添付結果/);
  expect(count).toBe(2);
});

test('閲覧者は原稿の確認と添付の取得だけができ、外部の取得URLを採用しない', async () => {
  const {caller} = setup(path => path.endsWith('/attachments') ? ok([
    {id:'attachment',task_id:'t',display_name:'資料.pdf',size_bytes:100,created_at:task.updated_at,url:'https://bad.invalid'},
    {id:'wrong',task_id:'x',display_name:'別の添付.pdf'},
  ]) : undefined,true);
  const link = await screen.findByRole('link',{name:'資料.pdf'});
  expect(link).toHaveAttribute('href','/api/tasks/t/attachments/attachment');
  expect(screen.queryByText('別の添付.pdf')).toBeNull();
  expect(screen.queryByRole('button',{name:'編集'})).toBeNull();
  expect(screen.queryByRole('button',{name:'コメントを投稿'})).toBeNull();
  expect(screen.queryByRole('button',{name:'ファイルを添付'})).toBeNull();
  fireEvent.drop(screen.getByRole('dialog'),{dataTransfer:{files:[new File(['x'],'x.txt')]}});
  expect(caller.mock.calls.some(([,init]) => init?.method === 'POST')).toBe(false);
});

test('同じ案件の候補で依存関係を作成する', async () => {
  const {caller,reload} = setup((path,init) => {
    if (path.startsWith('/api/tasks?')) return ok([{...task,id:'before',title:'先に処理'},{...task,id:'other',project_id:'z',title:'他案件'}]);
    if (path === '/api/task-dependencies' && init.method === 'POST') return ok({id:'edge'});
  });
  // 件数表示のため詳細オープン時に1回だけGETし、タブ切替で二重取得しない
  await waitFor(() => expect(caller.mock.calls.filter(([url]) => String(url).startsWith('/api/task-dependencies?'))).toHaveLength(1));
  fireEvent.click(screen.getByRole('tab',{name:/依存関係/})); flush();
  expect(caller.mock.calls.filter(([url]) => String(url).startsWith('/api/task-dependencies?'))).toHaveLength(1);
  click('前提タスクを追加');
  await screen.findByRole('button',{name:'先に処理'});
  expect(screen.queryByRole('button',{name:'他案件'})).toBeNull();
  click('先に処理');
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const edge = caller.mock.calls.find(([url]) => url === '/api/task-dependencies');
  expect(JSON.parse(String(edge?.[1]?.body))).toEqual({task_id:'t',depends_on_task_id:'before',expected_updated_at:task.updated_at});
});

test('前提タスクの候補は同じスペースの別プロジェクトまで広げ、別プロジェクトの相手へ移動できる', async () => {
  const mine = {id:'p',name:'開発',owner_id:'me',space_id:'s',is_completed:false};
  const {navigate} = setup((path) => {
    if (path.startsWith('/api/tasks?')) {
      expect(new URL(path,location.origin).searchParams.get('space_id')).toBe('s');
      return ok([{...task,id:'near',project_id:'q',project_name:'隣の案件',title:'先に承認'},
        {...task,id:'far',project_id:'z',project_name:'よその案件',title:'無関係'}]);
    }
    if (path.startsWith('/api/task-dependencies?')) return ok([
      {id:'e1',task_id:'t',depends_on_task_id:'other',task_title:task.title,depends_on_task_title:'許可を出す',
        task_project_id:'p',depends_on_task_project_id:'q',depends_on_task_project_name:'隣の案件'},
      {id:'e2',task_id:'secret',depends_on_task_id:'t',task_title:'閲覧権限のないタスク',depends_on_task_title:task.title,
        task_project_id:null,task_project_name:null,depends_on_task_project_id:'p'},
    ]);
  },false,false,false,task,[mine,{...mine,id:'q',name:'隣の案件',owner_id:'other'},{...mine,id:'z',name:'よその案件',space_id:'y'}]);
  fireEvent.click(screen.getByRole('tab',{name:/依存関係/})); flush();
  await screen.findByText('隣の案件');
  expect(screen.getByRole('button',{name:'閲覧権限のないタスク'})).toBeDisabled();
  click('許可を出す');
  expect(navigate).toHaveBeenCalledWith('tasks','other','q');
  click('前提タスクを追加');
  await screen.findByRole('button',{name:'先に承認（隣の案件）'});
  expect(screen.queryByText(/無関係/)).toBeNull();
});

test('チャットで開くは会話と参照を一度だけ用意し、途中失敗を再開して本人だけが下書きを取得する', async () => {
  let rename = 0;
  const {caller,navigate} = setup((url,init) => {
    if (url.startsWith('/api/conversations/client/')) return ok({session:{id:'chat',project_id:'p'}});
    if (url === '/api/conversations/chat') return ++rename === 1 ? ok({},503) : ok({success:true});
    if (url.endsWith('/references') && init.method === 'POST') return ok({id:'relation'});
  });
  click('チャットで開く');
  await waitFor(() => expect(screen.getByRole('button',{name:'チャットで開く'})).toBeEnabled());
  expect(navigate).not.toHaveBeenCalled();
  click('チャットで開く');
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('chat','chat'));
  expect(caller.mock.calls.filter(([url]) => String(url).startsWith('/api/conversations/client/'))).toHaveLength(1);
  const writes = caller.mock.calls.filter(([,init]) => init?.method === 'POST');
  expect(writes).toHaveLength(1);
  expect(writes[0]?.[0]).toBe('/api/tasks/t/references');
  expect(JSON.parse(String(writes[0]?.[1]?.body))).toMatchObject({reference_type:'conversation_session',target_id:'chat'});
  expect(takeTaskDraft('other','chat')).toBeUndefined();
  expect(takeTaskDraft('me','chat')).toContain('予定を見直す');
  expect(takeTaskDraft('me','chat')).toBeUndefined();
});

test('エージェントの提案は承認時にサーバーの要求ID、承認範囲、版をそのまま送る', async () => {
  const proposal = {
    id:'verified',task_id:'t',session_id:'chat',agent_run_id:'run',plan_id:'plan',revision:7,
    plan_digest:'plan-hash', action_digest:'action-hash',material_action_preview_digest:'preview-hash',
    status:'pending', title:'確認用',summary:'変更予定',plan_text:'説明',
  };
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(true);
  const {caller,reload} = setup(path => {
    if (path.startsWith('/api/task-proposals?')) return ok({success:true,proposals:[proposal]});
    if (path === '/api/tasks/t/agent-proposals/verified/decision') return ok({success:true,proposal_id:'verified',action:'approve'});
  },false,true);
  const proposalTitle = await screen.findByText(/提案.*確認用/);
  fireEvent.click(proposalTitle);
  click('承認');
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(confirm).toHaveBeenCalledOnce();
  const decision = caller.mock.calls.find(([url]) => String(url).endsWith('/decision'));
  expect(JSON.parse(String(decision?.[1]?.body))).toEqual({
    action:'approve',request_id:'verified',session_id:'chat',agent_run_id:'run',plan_id:'plan',
    revision:7,plan_digest:'plan-hash',action_digest:'action-hash',material_action_preview_digest:'preview-hash',
  });
});

test('一覧から予定へ直行し、メニューのDキーは確認なしで削除を書き込む', async () => {
  const {caller} = setup(undefined,false,false,true);
  const scheduleTab = screen.getByRole('tab',{name:'予定'});
  expect(scheduleTab).toHaveAttribute('aria-selected','true');
  expect(screen.getByRole('tabpanel',{name:'予定'})).toBeVisible();
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(false);
  const menu = screen.getByLabelText('タスクのその他の操作');
  fireEvent.click(menu);
  fireEvent.keyDown(menu,{key:'d',isComposing:true});
  expect(confirm).not.toHaveBeenCalled();
  expect(caller.mock.calls.some(([,init]) => init?.method === 'PUT')).toBe(false);
  fireEvent.keyDown(menu,{key:'d'});
  expect(confirm).not.toHaveBeenCalled();
  await waitFor(() => expect(caller.mock.calls.some(([,init]) => init?.method === 'PUT')).toBe(true));
});


test('担当者を直接選択しても現在非表示の既存担当者のIDを消さず案件と版を維持する',async () => {
  const {caller,reload} = setup(path => path === '/api/projects/p/assignee-candidates' ?
    ok({members:[{user_id:'person',username:'候補者'}]}) : undefined,false,false,false,
    {...task,assignees:[{user_id:'existing',username:'担当中'}]});
  fireEvent.click(screen.getByTitle('担当者を編集'));
  const option = await screen.findByLabelText('候補者');
  fireEvent.click(option);
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const write = caller.mock.calls.find(([,init]) => init?.method === 'PUT');
  expect(JSON.parse(String(write?.[1]?.body))).toEqual({action:'update',task_id:'t',expected_updated_at:task.updated_at,
    changes:{assignee_ids:['existing','person']}});
});

test('タイトル編集開始時は既存文字列を選択せず末尾から日付コマンドを補完できる', async () => {
  const {caller} = setup();
  fireEvent.click(screen.getByTitle('タスク名を編集'));
  flush();
  const field = screen.getByLabelText('タスク名') as HTMLInputElement;
  await waitFor(() => expect(field).toHaveFocus());
  expect(field.selectionStart).toBe(task.title.length);
  expect(field.selectionEnd).toBe(task.title.length);
  fireEvent.input(field,{target:{value:field.value + ' /sd tom'}});
  flush();
  fireEvent.keyDown(field,{key:'Tab'});
  flush();
  expect(field.value.toLowerCase()).toMatch(/\/start tomorrow\s*$/);
  expect(field.value.startsWith(task.title + ' ')).toBe(true);
  expect(caller.mock.calls.some(([,init])=>init?.method==='PUT')).toBe(false);
});

test('タイトルとスラッシュ指定は同じ版で一度だけ更新する',async () => {
  const {caller,reload} = setup();
  click(task.title);
  const field = screen.getByLabelText('タスク名');
  fireEvent.input(field,{target:{value:'次の予定 /priority urgent'}});
  flush();
  fireEvent.keyDown(field,{key:'Enter'});
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const writes = caller.mock.calls.filter(([,init]) => init?.method === 'PUT');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0]?.[1]?.body))).toEqual({action:'update',task_id:'t',expected_updated_at:task.updated_at,
    changes:{title:'次の予定',priority:'urgent'}});
});

test('既存タイトルはIME中のEnterを無視し、Escで候補のみ閉じてから補完を確定できる',async () => {
  const {caller,reload} = setup(path=>path.startsWith('/api/tasks/operations/') ?
    ok({committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:'t',updated_at:'next'}}) : undefined);
  click(task.title);
  const field = screen.getByLabelText('タスク名');
  fireEvent.input(field,{target:{value:'既存 /pr'}}); flush();
  expect(screen.getByRole('option',{name:/優先度設定/})).toBeVisible();
  fireEvent.keyDown(field,{key:'Enter',isComposing:true}); flush();
  expect(field).toHaveValue('既存 /pr');
  fireEvent.keyDown(field,{key:'Escape'}); flush();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(screen.getByLabelText('タスク名')).toHaveValue('既存 /pr');
  fireEvent.input(field,{target:{value:'既存 /pri'}}); flush();
  fireEvent.keyDown(field,{key:'Tab'}); flush();
  expect(field).toHaveValue('既存 /priority ');
  expect(reload).not.toHaveBeenCalled();
  fireEvent.input(field,{target:{value:'既存 /priority u'}}); flush();
  fireEvent.keyDown(field,{key:'Enter'}); flush();
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(field).toHaveValue('既存');
  expect(field).toHaveFocus();
  const writes = caller.mock.calls.filter(([,init]) => init?.method === 'PUT');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0]?.[1]?.body)).changes).toEqual({title:'既存',priority:'urgent'});
  fireEvent.keyDown(field,{key:'ArrowDown'}); flush();
  expect(screen.getByLabelText('タスクの説明')).toHaveFocus();
});


test('説明に画像を貼り付けるとサーバーのファイル名と本人タスクの正規URLが挿入され、閉じる際に保存する', async () => {
  mockUploadRequests();
  const {caller,close} = setup((url,init) => url === '/api/tasks/t/attachments' && init.method === 'POST' ?
    ok({task_id:'t',id:'file',display_name:'資料.png',url:'https://example.invalid'}) : undefined);
  await screen.findByLabelText('タスクの説明');
  const editor=descriptionEditor();
  editor.focus();
  editor.dispatch({selection:{anchor:2}});
  const field=editor.contentDOM;
  const file = new File(['image'],'original.png',{type:'image/png'});
  fireEvent.paste(field,{clipboardData:{items:[{kind:'file',type:'image/png',getAsFile:()=>file}]}});
  await waitFor(() => expect(editor.state.sliceDoc()).toBe('原稿![資料.png](/api/tasks/t/attachments/file)'));
  click('タスク詳細を閉じる');
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'PUT')).toHaveLength(1);
});

test('作業記録と参照のタブを切り替えても入力が残り、別のモーダルを開かない',async () => {
  setup(path => path.endsWith('/references') ? ok([]) : undefined);
  const openTab = (name:string) => {
    fireEvent.click(screen.getByRole('tab',{name:new RegExp(name)}));
    flush();
  };
  openTab('作業記録');
  click('作業時間を記録');
  fireEvent.input(screen.getByLabelText('メモ'),{target:{value:'入力中'}});
  openTab('参照');
  click('参照を追加');
  fireEvent.input(screen.getByLabelText('参照先を検索'),{target:{value:'引継ぎ'}});
  openTab('作業記録');
  expect(screen.getByLabelText('メモ')).toHaveValue('入力中');
  openTab('参照');
  expect(screen.getByLabelText('参照先を検索')).toHaveValue('引継ぎ');
  expect(screen.getAllByRole('dialog')).toHaveLength(1);
});

test('別の作業記録を編集・削除する前に入力中の記録を保存または取り消す',async () => {
  const entries = ['a','b'].map(id=>({id,task_id:'t',task_title:task.title,project_id:'p',project_name:'運用',
    user_id:'me',display_name:null,username:null,started_at:'2026-12-10T00:00:00Z',ended_at:'2026-12-10T01:00:00Z',
    duration_seconds:3600,note:id}));
  setup(undefined,false,false,false,{...task,time_entries:entries});
  fireEvent.click(screen.getByRole('tab',{name:/作業記録/})); flush();
  const records = within(screen.getByRole('tabpanel',{name:/作業記録/}));
  const buttons = await records.findAllByRole('button',{name:'編集'});
  fireEvent.click(buttons[0]!); flush();
  fireEvent.input(records.getByLabelText('メモ'),{target:{value:'変更中'}});
  expect(buttons[1]).toBeDisabled();
  expect(records.getAllByRole('button',{name:'削除'})[1]).toBeDisabled();
  expect(records.getByLabelText('メモ')).toHaveValue('変更中');
});

test.each([['「調査」をこのタスクから外す',['b']]] as const)(
  '%s は割当だけを更新し、タグ定義は変更しない',async (label,ids)=>{
    const {caller,reload}=setup(undefined,false,false,false,{...task,tags:[{id:'a',name:'調査'},{id:'b',name:'公開'}]});
    expect(screen.getByRole('button',{name:'タグを追加'})).toHaveTextContent('');
    click(label);
    await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
    const writes=caller.mock.calls.filter(([,init])=>init?.method && init.method!=='GET');
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0]?.[1]?.body))).toEqual({action:'update',task_id:'t',
      expected_updated_at:task.updated_at,changes:{tag_ids:ids}});
  });

test('詳細で任意の通知時刻を追加する際も既存の非定型時刻を保つ',async()=>{
  const {caller,reload}=setup();
  click('リマインダーを編集');
  fireEvent.input(screen.getByLabelText('通知時刻（分前）'),{target:{value:'27'}});
  click('追加');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const write=caller.mock.calls.find(([,init])=>init?.method==='PUT');
  expect(JSON.parse(String(write?.[1]?.body)).changes).toEqual({reminder_offsets:[15,27,42]});
});

test('見積工数は操作行を出さず、余白に移ると一度だけ保存する',async()=>{
  const {caller,reload}=setup((url,init)=>init.method==='PUT' ? savedTaskReceipt(url):undefined);
  fireEvent.click(screen.getByTitle('見積工数を編集'));flush();
  const field=screen.getByLabelText('見積の時間数');
  expect(screen.queryByRole('button',{name:/^(保存|キャンセル)$/})).toBeNull();
  fireEvent.input(field,{target:{value:'1.5'}});flush();
  field.blur();flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const writes=caller.mock.calls.filter(([,init])=>init?.method==='PUT');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0]?.[1]?.body)).changes).toEqual({estimated_hours:1.5});
});

test.each(['タスク名を編集','見積工数を編集'])('%s をEscapeで取り消したら再生成された値に戻る',async title=>{
  const {caller}=setup();
  const trigger=screen.getByTitle(title);
  trigger.focus();
  fireEvent.click(trigger);flush();
  const field=document.querySelector('[data-inline-edit]')!;
  await waitFor(()=>expect(field).toHaveFocus());
  fireEvent.keyDown(field,{key:'Escape'});flush();
  await waitFor(()=>expect(screen.getByTitle(title)).toHaveFocus());
  expect(caller.mock.calls.some(([,init])=>init?.method==='PUT')).toBe(false);
});

test.each([true,false])('未完了の子を含めるか明示してから完了する（承諾 %s）',async accept=>{
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(accept);
  const {caller,reload}=setup(undefined,false,false,false,{...task,subtasks:[{...task,id:'child'}]});
  click('完了にする');
  expect(confirm).toHaveBeenCalledOnce();
  if (accept) await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const writes=caller.mock.calls.filter(([,init])=>init?.method==='PUT');
  expect(writes).toHaveLength(accept?1:0);
  if (accept) expect(JSON.parse(String(writes[0]?.[1]?.body)).changes).toEqual({status:'closed',close_incomplete_subtasks:true});
});

test('説明は同じ本文上で編集し、見出しや強調、リンクのMarkdown原文を維持する',async()=>{
  const description='## 項目\n\n[見本](https://example.com)\n\n**本文**';
  const {caller}=setup((url,init)=>init.method==='PUT'?savedTaskReceipt(url):undefined,false,false,false,{...task,description});
  await screen.findByLabelText('タスクの説明');
  const editor=descriptionEditor();
  const heading=screen.getByRole('heading',{name:'項目'});
  const link=screen.getByRole('link',{name:'見本'});
  expect(link).toHaveAttribute('href','https://example.com');
  const open=vi.spyOn(window,'open').mockReturnValue(null);
  fireEvent.click(link);
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(link,{ctrlKey:true});
  expect(open).toHaveBeenCalledWith('https://example.com/','_blank','noopener,noreferrer');
  open.mockRestore();
  expect(screen.getByText('本文').tagName).toBe('STRONG');
  expect(screen.queryByText('説明を編集')).toBeNull();
  expect(screen.queryByTitle('説明を編集')).toBeNull();
  editor.focus();
  fireEvent.click(heading);flush();
  expect(screen.getByRole('heading',{name:'項目'})).toBe(heading);
  expect(descriptionEditor()).toBe(editor);
  expect(textPatches(caller)).toHaveLength(0);
  editor.dispatch({selection:{anchor:4}});
  editor.dispatch(editor.state.replaceSelection('新'));
  flush();
  expect(editor.state.selection.main.head).toBe(5);
  expect(screen.getByRole('heading',{name:'項新目'})).toBeVisible();
  fireEvent.keyDown(editor.contentDOM,{key:'Enter',ctrlKey:true});flush();
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(1));
  expect(textPatches(caller)[0].changes).toEqual({description:description.replace('項目','項新目')});
  expect(descriptionEditor()).toBe(editor);
});

test('説明の表とコードは原文を保ち、表の表示とコードのコピーを利用できる',async()=>{
  const description='| 名称 | 数 |\n| --- | --- |\n| 本 | 2 |\n\n~~~ts\nconst n=2;\n~~~';
  setup(undefined,false,false,false,{...task,description});
  expect(await screen.findByRole('table')).toHaveTextContent('名称');
  expect(screen.getByRole('button',{name:'コードをコピー'})).toBeVisible();
  expect(descriptionEditor().state.sliceDoc()).toBe(description);
});

test('空の説明にも同じ編集欄で入力できる',async()=>{
  setup(undefined,false,false,false,{...task,description:''});
  await screen.findByLabelText('タスクの説明');
  const editor=descriptionEditor();
  editor.focus();
  expect(editor.contentDOM).toHaveFocus();
  replaceDescription('追記');
  expect(editor.state.sliceDoc()).toBe('追記');
});

const savedTaskReceipt = (path:string, updated_at='2026-12-14T08:12:24.010001Z') =>
  ok({committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:task.id,updated_at}});
const textPatches = (caller:ReturnType<typeof setup>['caller']) =>
  caller.mock.calls.filter(([,request]) => request?.method === 'PUT').map(([,request]) => JSON.parse(String(request?.body)));

test('タイトルと説明は閲覧時の同じ領域を維持し、操作行なしで変更だけを保存する',async()=>{
  const {caller}=setup((url,init)=>init.method==='PUT' ? savedTaskReceipt(url):undefined);
  const modal=screen.getByRole('dialog',{name:'タスク詳細'});
  const title=modal.querySelector('[data-detail-text="title"]');
  const desc=modal.querySelector('[data-detail-text="description"]');
  const scroll=title!.parentElement!.parentElement!;
  scroll.scrollTop=86;
  fireEvent.click(screen.getByTitle('タスク名を編集'));flush();
  const field=screen.getByLabelText('タスク名');
  expect(modal.querySelector('[data-detail-text="title"]')).toBe(title);
  expect(field).toHaveFocus();
  expect(scroll.scrollTop).toBe(86);
  expect(textPatches(caller)).toHaveLength(0);
  expect(screen.queryByRole('button',{name:/^(保存|キャンセル)$/})).toBeNull();
  fireEvent.input(field,{target:{value:'変更したタイトル'}});flush();
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(1),{timeout:2200});
  expect(textPatches(caller)[0].changes).toEqual({title:'変更したタイトル'});
  (await screen.findByLabelText('タスクの説明')).focus();flush();
  const body=await screen.findByLabelText('タスクの説明',{}, {timeout:2200});
  expect(modal.querySelector('[data-detail-text="description"]')).toBe(desc);
  expect(body).toHaveFocus();
  expect(scroll.scrollTop).toBe(86);
  expect(screen.queryByRole('button',{name:/^(保存|キャンセル)$/})).toBeNull();
  replaceDescription('保存する新しい説明');
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(2),{timeout:2200});
  expect(textPatches(caller)[1]).toMatchObject({
    expected_updated_at:'2026-12-14T08:12:24.010001Z',changes:{description:'保存する新しい説明'},
  });
});

test('タイトル保存中も説明で改行し、画像を挿入してから新しい版で保存する',async()=>{
  mockUploadRequests();
  let release!:()=>void;
  let writes=0;
  const {caller}=setup((url,init)=>{
    if (init.method==='POST' && url.endsWith('/attachments')) return ok({task_id:'t',id:'file',display_name:'図.png'});
    if (init.method!=='PUT') return undefined;
    return ++writes===1 ? new Promise<Response>(resolve=>{release=()=>resolve(savedTaskReceipt(url));}) :
      savedTaskReceipt(url,'2026-12-14T08:12:25.010001Z');
  });
  const body=await screen.findByLabelText('タスクの説明');
  const view=descriptionEditor();
  expect(fireEvent.keyDown(body,{key:'Escape'})).toBe(true);
  fireEvent.click(screen.getByTitle('タスク名を編集'));flush();
  fireEvent.input(screen.getByLabelText('タスク名'),{target:{value:'別のタイトル'}});flush();
  view.focus();flush();
  await waitFor(()=>expect(writes).toBe(1));
  view.dispatch({selection:{anchor:2}});
  fireEvent.keyDown(body,{key:'Enter'});flush();
  expect(view.state.sliceDoc()).toBe('原稿\n');
  const image=new File(['image'],'original.png',{type:'image/png'});
  fireEvent.paste(body,{clipboardData:{items:[{kind:'file',type:'image/png',getAsFile:()=>image}]}});
  const inserted='原稿\n![図.png](/api/tasks/t/attachments/file)';
  await waitFor(()=>expect(view.state.sliceDoc()).toBe(inserted));
  release();
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(2),{timeout:2600});
  expect(textPatches(caller)[1]).toMatchObject({
    expected_updated_at:'2026-12-14T08:12:24.010001Z',changes:{description:inserted},
  });
});

test('IME変換中は自動保存せず、確定後に一度だけ本文を保存する',async()=>{
  const {caller}=setup((url,init)=>init.method==='PUT' ? savedTaskReceipt(url):undefined);
  (await screen.findByLabelText('タスクの説明')).focus();flush();
  const body=screen.getByLabelText('タスクの説明');
  fireEvent.compositionStart(body);
  replaceDescription('かんじ');
  fireEvent.keyDown(body,{key:'Enter',isComposing:true,keyCode:229});
  await new Promise(resolve=>setTimeout(resolve,700));
  expect(textPatches(caller)).toHaveLength(0);
  replaceDescription('漢字');
  fireEvent.compositionEnd(body);
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(1),{timeout:2200});
  expect(textPatches(caller)[0].changes).toEqual({description:'漢字'});
});

test('保存中にさらに書いた文字を保持し、直前の受領版からだけ次を自動保存する',async()=>{
  let release!:()=>void;
  let writes=0;
  const {caller}=setup((url,init)=>{
    if(init.method!=='PUT')return undefined;
    return ++writes===1 ? new Promise<Response>(resolve=>{release=()=>resolve(savedTaskReceipt(url));})
      : savedTaskReceipt(url,'2026-12-14T08:12:25.010001Z');
  });
  (await screen.findByLabelText('タスクの説明')).focus();flush();
  const body=screen.getByLabelText('タスクの説明');
  replaceDescription('初回');
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(1),{timeout:2200});
  replaceDescription('後から追加した入力');
  expect(body).toHaveTextContent('後から追加した入力');
  release();
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(2),{timeout:2600});
  expect(textPatches(caller)[1]).toMatchObject({
    expected_updated_at:'2026-12-14T08:12:24.010001Z',changes:{description:'後から追加した入力'},
  });
  expect(body).toHaveTextContent('後から追加した入力');
});

test('自動保存が失敗しても閉じず、未保存のタイトルと対象欄を保持する',async()=>{
  const {caller,close}=setup((url,init)=>init.method==='PUT' ? ok({detail:'同期に失敗'},409):undefined);
  fireEvent.click(screen.getByTitle('タスク名を編集'));flush();
  const field=screen.getByLabelText('タスク名');
  fireEvent.input(field,{target:{value:'失敗しても残すタイトル'}});flush();
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(1),{timeout:2200});
  await screen.findByRole('alert');
  expect(field).toHaveValue('失敗しても残すタイトル');
  click('タスク詳細を閉じる');
  await waitFor(()=>expect(textPatches(caller)).toHaveLength(2),{timeout:2200});
  expect(close).not.toHaveBeenCalled();
  expect(field).toHaveValue('失敗しても残すタイトル');
});

test('詳細モーダルのステータス・優先度プルダウンに一覧と同じキーが表示され、単一キー操作が親ショートカットへ漏れずに反映される',async()=>{
  const ops:{action?:string; changes?:Record<string,unknown>}[] = [];
  setup((path,init)=>{
    if (path.startsWith('/api/tasks/operations/') && init.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as {action?:string; changes?:Record<string,unknown>};
      ops.push(body);
      return ok({
        committed:true, operation_id:path.split('/').at(-1), action:body.action ?? 'update',
        result:{...task,...body.changes,updated_at:'2026-12-14T08:12:25.000000Z'},
      });
    }
    return undefined;
  });

  // ステータスプルダウンに一覧と同じキー（T/O/S/B/H/R/C/X）が表示される
  const statusBtn = screen.getByRole('button',{name:'タスクのステータス'});
  fireEvent.click(statusBtn); flush();
  const statusList = screen.getByRole('listbox',{name:'タスクのステータス'});
  for (const [label,shortcut] of [
    ['オープン','O'], ['進行中','S'], ['保留要因あり','B'],
    ['保留中','H'], ['レビュー中','R'], ['完了','C'], ['キャンセル','X'],
  ] as const) {
    const opt = within(statusList).getByRole('option',{name:label});
    expect(opt).toHaveAttribute('aria-keyshortcuts',shortcut);
    expect(opt.querySelector('kbd')).toHaveTextContent(shortcut);
  }

  // C キー押下で完了に更新して閉じ、親モーダルの C（複製）が誤発火しない
  fireEvent.keyDown(statusList,{key:'c'}); flush();
  await waitFor(()=>expect(ops).toHaveLength(1));
  expect(ops[0]).toMatchObject({action:'update', changes:{status:'closed'}});
  expect(screen.queryByRole('listbox',{name:'タスクのステータス'})).toBeNull();
  expect(ops.some(op => op.action === 'create')).toBe(false);

  // 優先度プルダウンにも一覧と同じキー（U/H/M/L/N）が表示され、単一キー押下で更新して閉じる
  const priorityBtn = screen.getByRole('button',{name:'タスクの優先度'});
  await waitFor(()=>expect(priorityBtn).toBeEnabled());
  fireEvent.click(priorityBtn); flush();
  const priorityList = screen.getByRole('listbox',{name:'タスクの優先度'});
  for (const [label,shortcut] of [
    ['緊急','U'], ['高','H'], ['通常','M'], ['低','L'], ['なし','N'],
  ] as const) {
    const opt = within(priorityList).getByRole('option',{name:label});
    expect(opt).toHaveAttribute('aria-keyshortcuts',shortcut);
    expect(opt.querySelector('kbd')).toHaveTextContent(shortcut);
  }
  fireEvent.keyDown(priorityList,{key:'u'}); flush();
  await waitFor(()=>expect(ops).toHaveLength(2));
  expect(ops[1]).toMatchObject({action:'update', changes:{priority:'urgent'}});
  expect(screen.queryByRole('listbox',{name:'タスクの優先度'})).toBeNull();
});

test.each([
  {label:'両方設定済み',start_at:'2026-11-28',end_at:'2026-11-28',all_day:true,
    startText:'2026/11/28',dueText:'2026/11/28',startFilled:'yes',dueFilled:'yes'},
  {label:'開始のみ設定済み',start_at:'2026-11-28T09:00:00',end_at:null,all_day:false,
    startText:'2026/11/28 09:00',dueText:'Due Date',startFilled:'yes',dueFilled:'no'},
  {label:'期限のみ設定済み',start_at:null,end_at:'2026-11-28T18:30:00',all_day:false,
    startText:'Start Date',dueText:'2026/11/28 18:30',startFilled:'no',dueFilled:'yes'},
  {label:'両方未設定',start_at:null,end_at:null,all_day:false,
    startText:'Start Date',dueText:'Due Date',startFilled:'no',dueFilled:'no'},
])('通常タスク詳細モーダルの日時欄は設定済みで値のみ・未設定でプレースホルダーを表示する（$label）',({
  start_at,end_at,all_day,startText,dueText,startFilled,dueFilled,
})=>{
  setup(undefined,false,false,false,{...task,start_at,end_at,all_day});
  const attrs=screen.getByLabelText('タスクの属性');
  const startButton=within(attrs).getByRole('button',{name:/^Start Dateを変更/});
  const dueButton=within(attrs).getByRole('button',{name:/^Due Dateを変更/});
  const pair=startButton.closest('[data-date-pair]')!;
  expect(pair.querySelector('svg, [data-task-repeat]')).toBeNull();
  expect(startButton).toHaveTextContent(new RegExp('^'+startText.replaceAll('/','\\/')+'$'));
  expect(dueButton).toHaveTextContent(new RegExp('^'+dueText.replaceAll('/','\\/')+'$'));
  expect(startButton.closest('[data-task-date="start_at"]')).toHaveAttribute('data-filled',startFilled);
  expect(dueButton.closest('[data-task-date="end_at"]')).toHaveAttribute('data-filled',dueFilled);
});

test('詳細の日時欄は編集中もアイコンを表示せず、カレンダーから繰り返しを設定できる',async()=>{
  setup(path=>path==='/api/tasks/t/recurrence'?ok(null):undefined);
  click('Start Dateを変更 未設定');
  const start=screen.getByPlaceholderText('Start Date');
  expect(screen.getByPlaceholderText('Due Date')).toBeVisible();
  expect(start.closest('[data-date-pair]')!.querySelector('svg')).toBeNull();
  click('繰り返しを設定');
  expect(await screen.findByRole('group',{name:'繰り返しを選択'})).toBeVisible();
});

test('occurrence経路のタスク詳細も通常経路と同一のTaskDatePairとメニュー内予定削除を使う',async()=>{
  const occ1:Occurrence={
    id:'occ-1',task_id:'t',title:task.title,project_id:'p',project_name:'運用',
    start_at:'2026-12-15T09:00:00',end_at:'2026-12-15T10:30:00',all_day:false,
    original_start_at:'2026-12-15T09:00:00',status:'todo',source_kind:'recurrence',is_generated:false,
    updated_at:'2026-12-14T09:00:00Z',
  };
  const occ2:Occurrence={
    id:'occ-2',task_id:'t',title:task.title,project_id:'p',project_name:'運用',
    start_at:'2026-12-22T09:00:00',end_at:'2026-12-22T10:30:00',all_day:false,
    original_start_at:'2026-12-22T09:00:00',status:'open',source_kind:'recurrence',is_generated:false,
    updated_at:'2026-12-14T09:00:00Z',
  };
  const recurringDetail:TaskDetail={
    ...task,
    start_at:occ1.start_at,end_at:occ1.end_at,
    recurrence:{current_occurrence_start_at:occ1.start_at},
    recurrence_rule:{rrule:'FREQ=WEEKLY;BYDAY=TU',timezone:'Asia/Tokyo',skip_weekend:false,skip_holiday:false,skip_mode:'shift_forward'},
    occurrences:[occ1,occ2],
  };
  setup(undefined,false,false,true,recurringDetail,[],false,occ1);
  expect(screen.getByRole('button',{name:'完了にする'})).toBeVisible();
  // 上部日時欄は通常経路と同じく日時の値のみを表示する
  expect(screen.getByRole('button',{name:'Start Dateを変更 2026/12/15 09:00'})).toHaveTextContent(/^2026\/12\/15 09:00$/);
  expect(screen.getByRole('button',{name:'Due Dateを変更 2026/12/15 10:30'})).toHaveTextContent(/^2026\/12\/15 10:30$/);
  expect(screen.queryByRole('button',{name:/^系列の繰り返しを変更/})).toBeNull();
  expect(screen.queryByRole('button',{name:'予定を保存'})).toBeNull();

  // 下部「予定」タブも TaskDatePair で他の発生回を値のみで表示する
  const scheduleSection = screen.getByRole('tabpanel',{name:/予定/});
  const occ2Start = within(scheduleSection).getByRole('button',{name:'Start Dateを変更 2026/12/22 09:00'});
  const occ2Due = within(scheduleSection).getByRole('button',{name:'Due Dateを変更 2026/12/22 10:30'});
  expect(occ2Start).toBeVisible();
  expect(occ2Due).toBeVisible();
  expect(occ2Start).toHaveTextContent(/^2026\/12\/22 09:00$/);
  expect(occ2Due).toHaveTextContent(/^2026\/12\/22 10:30$/);
  expect(within(scheduleSection).getByRole('button',{name:'予定を削除'})).toBeVisible();

  // ヘッダー「...」メニューから「この予定を削除」で CancelOccurrence を開ける
  fireEvent.click(screen.getByLabelText('タスクのその他の操作'));flush();
  click('この予定を削除');
  const cancelDialog = screen.getByRole('dialog',{name:'繰り返し予定の削除'});
  expect(cancelDialog).toBeVisible();
  expect(within(cancelDialog).getByText(/2026\/12\/15 09:00/)).toBeVisible();
});

test.each([
  {label:'両方設定済み',start_at:'2026-11-28',end_at:'2026-11-28',all_day:true,
    startText:'2026/11/28',dueText:'2026/11/28',startFilled:'yes',dueFilled:'yes'},
  {label:'開始のみ設定済み',start_at:'2026-11-28T09:00:00',end_at:null,all_day:false,
    startText:'2026/11/28 09:00',dueText:'Due Date',startFilled:'yes',dueFilled:'no'},
  {label:'期限のみ設定済み',start_at:null,end_at:'2026-11-28T18:30:00',all_day:false,
    startText:'Start Date',dueText:'2026/11/28 18:30',startFilled:'no',dueFilled:'yes'},
  {label:'両方未設定',start_at:null,end_at:null,all_day:false,
    startText:'Start Date',dueText:'Due Date',startFilled:'no',dueFilled:'no'},
])('occurrence経路の日時欄も通常経路と同じ4パターンで表示する（$label）',({
  start_at,end_at,all_day,startText,dueText,startFilled,dueFilled,
})=>{
  const occ:Occurrence={
    id:'occ-case',task_id:'t',title:task.title,project_id:'p',project_name:'運用',
    start_at,end_at,all_day,original_start_at:start_at,status:'open',source_kind:'task',is_generated:false,
    updated_at:'2026-12-14T09:00:00Z',
  };
  setup(undefined,false,false,false,{...task,start_at,end_at,all_day,occurrences:[occ]},[],false,occ);
  const attrs=screen.getByLabelText('タスクの属性');
  const startButton=within(attrs).getByRole('button',{name:/^Start Dateを変更/});
  const dueButton=within(attrs).getByRole('button',{name:/^Due Dateを変更/});
  expect(startButton).toHaveTextContent(new RegExp('^'+startText.replaceAll('/','\\/')+'$'));
  expect(dueButton).toHaveTextContent(new RegExp('^'+dueText.replaceAll('/','\\/')+'$'));
  expect(startButton.closest('[data-task-date="start_at"]')).toHaveAttribute('data-filled',startFilled);
  expect(dueButton.closest('[data-task-date="end_at"]')).toHaveAttribute('data-filled',dueFilled);
});

test('サブタスクはその場でEnter連続追加でき、IME・Esc・失敗保持・書きかけ確認と詳細作成画面遷移が働く', async () => {
  let failNext = false;
  const {caller,reload,close} = setup((path,init) => {
    if (path.startsWith('/api/tasks/operations/') && init.method === 'PUT') {
      if (failNext) return ok({detail:'保存失敗'},500);
      return ok({committed:true,operation_id:path.split('/').at(-1),action:'create',result:{id:'child-new'}});
    }
    return undefined;
  });
  click('サブタスクを追加');
  const input = screen.getByLabelText('サブタスク名');
  expect(input).toHaveFocus();
  fireEvent.input(input,{target:{value:'最初の子'}}); flush();
  // IME変換中のEnterでは送信しない
  fireEvent.keyDown(input,{key:'Enter',isComposing:true}); flush();
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'PUT')).toHaveLength(0);
  // 確定Enterで追加し、入力欄をクリアして続けて入力可能
  fireEvent.keyDown(input,{key:'Enter'}); flush();
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(input).toHaveValue('');
  const firstBody = JSON.parse(String(caller.mock.calls.find(([,init]) => init?.method === 'PUT')?.[1]?.body));
  expect(firstBody).toEqual({
    action:'create',
    payload:{project_id:'p',parent_task_id:'t',title:'最初の子',status:'open',priority:'medium'},
  });
  // 失敗時は未保存の行として残す
  failNext = true;
  fireEvent.input(input,{target:{value:'失敗した子'}}); flush();
  fireEvent.keyDown(input,{key:'Enter'}); flush();
  await screen.findByRole('alert');
  expect(input).toHaveValue('');
  expect(screen.getByLabelText('未保存のサブタスク')).toHaveTextContent('失敗した子');
  expect(screen.getByRole('button',{name:'失敗した子 を再試行'})).toBeVisible();
  expect(screen.getByRole('button',{name:'失敗した子 を取り消し'})).toBeVisible();
  click('失敗した子 を取り消し');
  expect(screen.queryByLabelText('未保存のサブタスク')).toBeNull();
  // ダイアログのEsc（cancel）ではまず入力欄だけ閉じる（data-cancel-form）
  const modal = screen.getByRole('dialog', {name:'タスク詳細'});
  modal.dispatchEvent(new Event('cancel', {cancelable:true})); flush();
  expect(screen.queryByLabelText('サブタスク名')).toBeNull();
  expect(close).not.toHaveBeenCalled();
  // Escでもダイアログを閉じず入力欄だけを閉じる
  click('サブタスクを追加');
  const input2 = screen.getByLabelText('サブタスク名');
  fireEvent.input(input2,{target:{value:'書きかけ'}}); flush();
  fireEvent.keyDown(input2,{key:'Escape'}); flush();
  expect(screen.queryByLabelText('サブタスク名')).toBeNull();
  expect(close).not.toHaveBeenCalled();
  // 詳しい画面を開くボタンでサブタスク作成フォームへ切り替えられる
  click('サブタスクを追加');
  click('詳しい画面でサブタスクを作成');
  expect(screen.getByPlaceholderText('サブタスク名を入力…')).toBeVisible();
});

test('サブタスクの丸いチェックで完了とオープンを切り替え、繰り返しや対象外状態は表示のみにする', async () => {
  const {caller,reload} = setup(path => path.startsWith('/api/tasks/operations/')
    ? ok({committed:true,operation_id:path.split('/').at(-1),action:'update',result:{id:'c1',updated_at:'v2'}}) : undefined,
  false,false,false,{
    ...task,
    subtasks:[
      {...task,id:'c1',title:'通常の子',status:'open'},
      {...task,id:'c2',title:'完了の子',status:'closed'},
      {...task,id:'c3',title:'繰り返しの子',status:'open',has_recurrence:true},
      {...task,id:'c4',title:'中止の子',status:'cancelled'},
    ],
  });
  const section = screen.getByRole('region',{name:'サブタスク'});
  expect(within(section).getByText('1/4')).toBeVisible();
  expect(within(section).queryByRole('button',{name:/繰り返しの子 を/})).toBeNull();
  expect(within(section).queryByRole('button',{name:/中止の子 を/})).toBeNull();
  fireEvent.click(within(section).getByRole('button',{name:'通常の子 を完了にする'})); flush();
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const write = caller.mock.calls.find(([,init]) => init?.method === 'PUT');
  expect(JSON.parse(String(write?.[1]?.body))).toMatchObject({action:'update',task_id:'c1',changes:{status:'closed'}});
});

test('タブは左右矢印・Home・Endで移動でき、合計時間クリックで作業記録タブへ移る', () => {
  setup(undefined,false,false,false,{
    ...task,
    time_entries:[{
      id:'te1',task_id:'t',task_title:task.title,project_id:'p',project_name:'運用',
      user_id:'me',display_name:'本人',username:'user',
      started_at:'2026-12-10T00:00:00Z',ended_at:'2026-12-10T01:30:00Z',duration_seconds:5400,note:'調査',
    }],
  });
  const commentsTab = screen.getByRole('tab',{name:'コメント'});
  commentsTab.focus();
  fireEvent.keyDown(commentsTab,{key:'ArrowRight'}); flush();
  expect(screen.getByRole('tab',{name:'依存関係'})).toHaveAttribute('aria-selected','true');
  expect(screen.getByRole('tab',{name:'依存関係'})).toHaveFocus();
  fireEvent.keyDown(screen.getByRole('tab',{name:'依存関係'}),{key:'End'}); flush();
  expect(screen.getByRole('tab',{name:'変更履歴'})).toHaveAttribute('aria-selected','true');
  fireEvent.keyDown(screen.getByRole('tab',{name:'変更履歴'}),{key:'Home'}); flush();
  expect(commentsTab).toHaveAttribute('aria-selected','true');
  // 合計時間クリックで作業記録タブへ
  fireEvent.click(screen.getByRole('button',{name:'1:30:00'})); flush();
  expect(screen.getByRole('tab',{name:/作業記録/})).toHaveAttribute('aria-selected','true');
  expect(screen.getByRole('tabpanel',{name:/作業記録/})).toBeVisible();
});

test('依存関係は前提と後続のプラスで向きが決まり、解除アイコンボタンで解除できる', async () => {
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(true);
  const {caller,reload} = setup((path,init) => {
    if (path.startsWith('/api/task-dependencies?')) return ok([
      {id:'e-before',task_id:'t',depends_on_task_id:'prev',task_title:task.title,depends_on_task_title:'前提A',
        task_project_id:'p',depends_on_task_project_id:'p'},
    ]);
    if (path.startsWith('/api/tasks?')) return ok([
      {...task,id:'next-1',title:'後続B',updated_at:'next-v1'},
    ]);
    if (path === '/api/task-dependencies' && init.method === 'POST') return ok({id:'e-after'});
    if (path === '/api/task-dependencies/e-before' && init.method === 'DELETE') return ok({ok:true});
  });
  fireEvent.click(screen.getByRole('tab',{name:/依存関係/})); flush();
  await screen.findByRole('button',{name:'前提A'});
  // 後続のプラスから追加すると task_id=candidate, depends_on_task_id=current になる
  click('後続タスクを追加');
  await screen.findByRole('button',{name:'後続B'});
  click('後続B');
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const postCall = caller.mock.calls.find(([url,init]) => url === '/api/task-dependencies' && init?.method === 'POST');
  expect(JSON.parse(String(postCall?.[1]?.body))).toEqual({
    task_id:'next-1',depends_on_task_id:'t',expected_updated_at:'next-v1',
  });
  // 解除アイコンボタンでDELETE
  click('前提A の依存関係を解除');
  expect(confirm).toHaveBeenCalledOnce();
  await waitFor(() => expect(caller.mock.calls.some(([url,init]) => url === '/api/task-dependencies/e-before' && init?.method === 'DELETE')).toBe(true));
});

test('変更履歴は生のJSONや内部キーを出さず日本語で表示し、移動先がないページ送りボタンは出さない', async () => {
  setup(path => path.includes('section=activities') ? ok({
    items:[
      {id:'a1',created_at:'2026-12-14T09:00:00Z',activity_type:'task_updated',display_name:'山田',
        payload_excerpt:JSON.stringify({previous_status:'open',status:'closed',priority:'high'})},
      {id:'a2',created_at:'2026-12-14T08:30:00Z',activity_type:'job_progress',display_name:null,
        payload_excerpt:JSON.stringify({message:'テストを実行中'})},
      {id:'a3',created_at:'2026-12-14T08:00:00Z',activity_type:'unknown_internal_event',display_name:'佐藤',
        payload_excerpt:'{"raw_secret":123}'},
    ],
    has_more:false,
  }) : undefined);
  fireEvent.click(screen.getByRole('tab',{name:'変更履歴'})); flush();
  const panel = screen.getByRole('tabpanel',{name:'変更履歴'});
  await within(panel).findByText(/ステータスを オープン → 完了/);
  expect(within(panel).getByText(/優先度を 高 に変更/)).toBeVisible();
  expect(within(panel).getByText('テストを実行中')).toBeVisible();
  expect(within(panel).getByText('変更')).toBeVisible();
  expect(panel.textContent).not.toContain('履歴を記録');
  expect(panel.textContent).not.toContain('task_updated');
  expect(panel.textContent).not.toContain('unknown_internal_event');
  expect(panel.textContent).not.toContain('raw_secret');
  expect(within(panel).queryByRole('button',{name:'新しい履歴'})).toBeNull();
  expect(within(panel).queryByRole('button',{name:'古い履歴'})).toBeNull();
});

test('添付タイルは画像サムネイルと読込失敗時のアイコン戻し、サイズ表示と削除ボタンを備える', async () => {
  setup(path => path.endsWith('/attachments') ? ok([
    {id:'img1',task_id:'t',display_name:'図面.png',size_bytes:1536,created_at:task.updated_at},
    {id:'doc1',task_id:'t',display_name:'仕様書.pdf',size_bytes:2 * 1024 * 1024,created_at:task.updated_at},
  ]) : undefined);
  const img = await screen.findByRole('img',{name:'図面.png'});
  expect(img).toHaveAttribute('src','/api/tasks/t/attachments/img1');
  expect(screen.getByText('1.5 KB')).toBeVisible();
  expect(screen.getByText('PDF')).toBeVisible();
  expect(screen.getByText('2.0 MB')).toBeVisible();
  expect(screen.getByRole('button',{name:'図面.png の添付を削除'})).toBeInTheDocument();
  // 画像読み込み失敗時はアイコン表示へ戻す
  fireEvent.error(img); flush();
  expect(screen.queryByRole('img',{name:'図面.png'})).toBeNull();
  expect(screen.getByText('PNG')).toBeVisible();
});

test('閲覧専用で説明が空の時は説明欄ごと表示せず、親タスク名があればヘッダーに表示する', () => {
  setup(undefined,true,false,false,{...task,description:'',parent_task_id:'parent-1',parent_task_title:'親の計画'});
  expect(screen.queryByRole('region',{name:'説明'})).toBeNull();
  expect(screen.getByRole('button',{name:'親の計画'})).toBeVisible();
});

test('依存関係の検索は10文字続けて打っても最後の検索文字列で1回だけ通信する', async () => {
  const {caller} = setup(path => {
    if (path.startsWith('/api/tasks?')) return ok([{...task,id:'cand',title:'abcdefghij の候補'}]);
    return undefined;
  });
  fireEvent.click(screen.getByRole('tab',{name:/依存関係/})); flush();
  click('前提タスクを追加');
  const searchInput = await screen.findByLabelText('前提タスクを検索');
  await waitFor(() => expect(caller.mock.calls.filter(([url]) => String(url).startsWith('/api/tasks?'))).toHaveLength(1));

  const query = 'abcdefghij';
  for (let i = 1; i <= query.length; i++) {
    fireEvent.input(searchInput, {target:{value:query.slice(0, i)}});
    flush();
  }
  await waitFor(() => {
    const searchCalls = caller.mock.calls.filter(([url]) => String(url).startsWith('/api/tasks?') && String(url).includes('search='));
    expect(searchCalls).toHaveLength(1);
    expect(new URL(String(searchCalls[0]![0]), location.origin).searchParams.get('search')).toBe(query);
  }, {timeout: 1500});
  await new Promise(resolve => setTimeout(resolve, 350));
  const searchCalls = caller.mock.calls.filter(([url]) => String(url).startsWith('/api/tasks?') && String(url).includes('search='));
  expect(searchCalls).toHaveLength(1);
});

test('サブタスクのその場追加は保存中・再読み込み中もフォーカスを維持し、保存中の入力を消さず連続Enterを順に送る', async () => {
  const releases: (() => void)[] = [];
  const createdTitles: string[] = [];
  let detailSignal!: (next: TaskDetail) => void;
  let busySignal!: (busy: boolean) => void;
  const caller = vi.fn<typeof fetch>(async (url, options) => {
    const path = String(url);
    if (path === '/api/time-entries/active') return ok(null);
    if (path === '/api/tasks/t/attachments' || path === '/api/tasks/t/references' || path.startsWith('/api/task-dependencies?')) return ok([]);
    if (path.startsWith('/api/tasks/operations/') && options?.method === 'PUT') {
      const body = JSON.parse(String(options.body));
      createdTitles.push(body.payload.title);
      return new Promise<Response>(resolve => {
        releases.push(() => resolve(ok({
          committed:true, operation_id:path.split('/').at(-1), action:'create',
          result:{id:'child-' + createdTitles.length},
        })));
      });
    }
    return ok({}, 500);
  });
  vi.stubGlobal('fetch', caller);
  const reload = vi.fn(() => busySignal(true));
  const ctx:Workspace = {
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    route:{section:'tasks',id:task.id}, online:true, navigate:vi.fn(), refreshProjects:vi.fn(),
    capabilities:{profile:'enterprise',features:{}},
    projects:[{id:'p',owner_id:'me',name:'運用',is_completed:false}],
    registerGuard: () => () => {},
  };
  render(() => {
    const [data, setData] = createSignal<TaskDetail | undefined>(task);
    const [busy, setBusy] = createSignal(false);
    detailSignal = setData;
    busySignal = setBusy;
    return <TaskWindow ctx={ctx} id={task.id} preview={task} reload={reload} deleted={vi.fn()}
      request={{data, busy, error:()=>'', reload}} close={vi.fn()}/>;
  });

  click('サブタスクを追加');
  const input = screen.getByLabelText('サブタスク名');
  expect(input).toHaveFocus();
  // 1件目を送信（まだ応答待ち）
  fireEvent.input(input, {target:{value:'1件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  expect(input).not.toBeDisabled();
  expect(input).toHaveFocus();
  expect(createdTitles).toEqual(['1件目']);

  // 保存中に2件目を入力してEnter → キューに入り入力欄が空になる
  fireEvent.input(input, {target:{value:'2件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  expect(input).toHaveFocus();

  // 保存中に3件目の途中まで打つ（まだEnterしない）
  fireEvent.input(input, {target:{value:'3件目の途中'}}); flush();
  // 1件目が完了しても入力中の「3件目の途中」は消えず、続けて2件目が送られる
  releases.shift()!();
  await waitFor(() => expect(createdTitles).toEqual(['1件目', '2件目']));
  expect(input).toHaveValue('3件目の途中');
  expect(input).toHaveFocus();

  // 2件目完了 → reloadが走って refreshing (busy=true) になってもフォーカスと入力が維持される
  releases.shift()!();
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(input).not.toBeDisabled();
  expect(input).toHaveFocus();
  expect(input).toHaveValue('3件目の途中');

  // refreshing 中でも3件目をそのままEnterで送信できる
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  await waitFor(() => expect(createdTitles).toEqual(['1件目', '2件目', '3件目の途中']));
  releases.shift()!();
  busySignal(false);
  detailSignal({...task, subtasks:[
    {...task, id:'child-1', title:'1件目', status:'open'},
    {...task, id:'child-2', title:'2件目', status:'open'},
    {...task, id:'child-3', title:'3件目の途中', status:'open'},
  ]});
  flush();
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
  expect(input).toHaveFocus();
});

test('3件続けて送って2件目が失敗すると2件目と3件目が未保存の行に残り、入力中の文字を消さず再試行で順に送る', async () => {
  const releases: (() => void)[] = [];
  const createdTitles: string[] = [];
  let failSecond = true;
  const {caller,reload} = setup((path, init) => {
    if (path.startsWith('/api/tasks/operations/') && init.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      const title = body.payload.title as string;
      createdTitles.push(title);
      if (title === '1件目') {
        return new Promise<Response>(resolve => {
          releases.push(() => resolve(ok({
            committed:true, operation_id:path.split('/').at(-1), action:'create',
            result:{id:'child-1'},
          })));
        });
      }
      if (title === '2件目' && failSecond) {
        failSecond = false;
        return ok({detail:'保存失敗'}, 400);
      }
      return ok({
        committed:true, operation_id:path.split('/').at(-1), action:'create',
        result:{id:'child-' + createdTitles.length},
      });
    }
    return undefined;
  });
  click('サブタスクを追加');
  const input = screen.getByLabelText('サブタスク名');
  expect(input).toHaveAttribute('placeholder', 'サブタスク名…');
  fireEvent.input(input, {target:{value:'1件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  fireEvent.input(input, {target:{value:'2件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  fireEvent.input(input, {target:{value:'3件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  // 送信中に入力欄へ次の文字を打っておく
  fireEvent.input(input, {target:{value:'入力中の4件目'}}); flush();
  releases.shift()!();
  await screen.findByRole('alert');
  expect(createdTitles).toEqual(['1件目', '2件目']);
  expect(input).toHaveValue('入力中の4件目');
  const pending = screen.getByLabelText('未保存のサブタスク');
  expect(pending).toHaveTextContent('2件目');
  expect(pending).toHaveTextContent('3件目');
  // 2件目を再試行すると2件目・3件目が順に作成され、未保存行が消える
  click('2件目 を再試行');
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
  expect(screen.queryByLabelText('未保存のサブタスク')).toBeNull();
  expect(createdTitles).toEqual(['1件目', '2件目', '2件目', '3件目']);
  expect(input).toHaveValue('入力中の4件目');
  expect(caller).toHaveBeenCalled();
});

test('3件続けて送って2件目が失敗した後に2件目を取り消すと、3件目が1回だけ送られて行が無くなる', async () => {
  const releases: (() => void)[] = [];
  const createdTitles: string[] = [];
  const {reload} = setup((path, init) => {
    if (path.startsWith('/api/tasks/operations/') && init.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      const title = body.payload.title as string;
      createdTitles.push(title);
      if (title === '1件目') {
        return new Promise<Response>(resolve => {
          releases.push(() => resolve(ok({
            committed:true, operation_id:path.split('/').at(-1), action:'create',
            result:{id:'child-1'},
          })));
        });
      }
      if (title === '2件目') {
        return ok({detail:'保存失敗'}, 400);
      }
      return ok({
        committed:true, operation_id:path.split('/').at(-1), action:'create',
        result:{id:'child-3'},
      });
    }
    return undefined;
  });
  click('サブタスクを追加');
  const input = screen.getByLabelText('サブタスク名');
  fireEvent.input(input, {target:{value:'1件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  fireEvent.input(input, {target:{value:'2件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  fireEvent.input(input, {target:{value:'3件目'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  releases.shift()!();
  await screen.findByRole('alert');
  expect(createdTitles).toEqual(['1件目', '2件目']);
  const pending = screen.getByLabelText('未保存のサブタスク');
  expect(pending).toHaveTextContent('2件目');
  expect(pending).toHaveTextContent('3件目');
  click('2件目 を取り消し');
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(2));
  expect(createdTitles).toEqual(['1件目', '2件目', '3件目']);
  expect(screen.queryByLabelText('未保存のサブタスク')).toBeNull();
});

test('サブタスク作成がunconfirmedで失敗した後の再試行は同じoperation_idを使い二重に作らない', async () => {
  const putIds: string[] = [];
  const getIds: string[] = [];
  let committedOnServer = false;
  const {reload} = setup((path, init) => {
    if (path.startsWith('/api/tasks/operations/')) {
      const opId = path.split('/').at(-1)!;
      if (init.method === 'PUT') {
        putIds.push(opId);
        return ok({detail:'一時障害'}, 503);
      }
      getIds.push(opId);
      if (committedOnServer) {
        return ok({committed:true, operation_id:opId, action:'create', result:{id:'child-once'}});
      }
      return ok({code:'not_observed', detail:'未確認'}, 404);
    }
    return undefined;
  });
  click('サブタスクを追加');
  const input = screen.getByLabelText('サブタスク名');
  fireEvent.input(input, {target:{value:'確認待ちの子'}}); flush();
  fireEvent.keyDown(input, {key:'Enter'}); flush();
  await screen.findByRole('alert');
  expect(putIds).toHaveLength(1);
  expect(getIds).toEqual([putIds[0]]);
  expect(screen.getByLabelText('未保存のサブタスク')).toHaveTextContent('未確認');
  // サーバー側では確定していた状態にして再試行すると、GETで確定を確認しPUTを再送しない
  committedOnServer = true;
  click('確認待ちの子 を再試行');
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(screen.queryByLabelText('未保存のサブタスク')).toBeNull();
  expect(putIds).toHaveLength(1);
  expect(getIds).toEqual([putIds[0], putIds[0]]);
});

test('サブタスクの丸を押して更新・再読込された後もフォーカスがその丸に残る', async () => {
  let setDetail!: (next: TaskDetail) => void;
  let setBusy!: (b: boolean) => void;
  const caller = vi.fn<typeof fetch>(async (url, options) => {
    const path = String(url);
    if (path === '/api/time-entries/active') return ok(null);
    if (path === '/api/tasks/t/attachments' || path === '/api/tasks/t/references' || path.startsWith('/api/task-dependencies?')) return ok([]);
    if (path.startsWith('/api/tasks/operations/') && options?.method === 'PUT') {
      return ok({committed:true, operation_id:path.split('/').at(-1), action:'update', result:{id:'c1', updated_at:'v2'}});
    }
    return ok({}, 500);
  });
  vi.stubGlobal('fetch', caller);
  const initial: TaskDetail = {
    ...task,
    subtasks:[{...task, id:'c1', title:'確認項目', status:'open'}],
  };
  const ctx:Workspace = {
    user:{id:'me',role:'user',display_name:'本人',username:'user',auth_source:'local'},
    route:{section:'tasks',id:task.id}, online:true, navigate:vi.fn(), refreshProjects:vi.fn(),
    capabilities:{profile:'enterprise',features:{}},
    projects:[{id:'p',owner_id:'me',name:'運用',is_completed:false}],
    registerGuard: () => () => {},
  };
  const reload = vi.fn(() => {
    setBusy(true);
    setDetail({
      ...initial,
      updated_at:'v2',
      subtasks:[{...task, id:'c1', title:'確認項目', status:'closed', updated_at:'v2'}],
    });
    setBusy(false);
  });
  render(() => {
    const [data, setData] = createSignal<TaskDetail | undefined>(initial);
    const [busy, setBusyState] = createSignal(false);
    setDetail = setData;
    setBusy = setBusyState;
    return <TaskWindow ctx={ctx} id={task.id} preview={initial} reload={reload} deleted={vi.fn()}
      request={{data, busy, error:()=>'', reload}} close={vi.fn()}/>;
  });

  const circle = screen.getByRole('button', {name:'確認項目 を完了にする'});
  circle.focus();
  fireEvent.click(circle); flush();
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  const updatedCircle = screen.getByRole('button', {name:'確認項目 をオープンに戻す'});
  expect(updatedCircle).toBe(circle);
  expect(updatedCircle).toHaveFocus();
});

test('Escでは隠れたタブに書きかけのフォームがある時は閉じずにそのタブへ切り替えて取り消し確認を通す', async () => {
  const {close} = setup(path => path.endsWith('/references') ? ok([]) : undefined);
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  const pressEsc = () => {
    screen.getByRole('dialog', {name:'タスク詳細'}).dispatchEvent(new Event('cancel', {cancelable:true}));
    flush();
  };

  // 参照タブで書きかけを作ってコメントタブへ移動
  fireEvent.click(screen.getByRole('tab', {name:/参照/})); flush();
  click('参照を追加');
  fireEvent.input(screen.getByLabelText('参照先を検索'), {target:{value:'引継ぎメモ'}}); flush();
  fireEvent.click(screen.getByRole('tab', {name:/コメント/})); flush();
  expect(screen.getByRole('tab', {name:/コメント/})).toHaveAttribute('aria-selected', 'true');

  // 1回目のEsc：参照タブへ切り替わって確認が出て、キャンセルしたので書きかけが残る
  pressEsc();
  expect(screen.getByRole('tab', {name:/参照/})).toHaveAttribute('aria-selected', 'true');
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText('参照先を検索')).toHaveValue('引継ぎメモ');
  expect(close).not.toHaveBeenCalled();

  // 作業記録タブでも書きかけを作りコメントタブへ移動し、もう一度Esc
  fireEvent.click(screen.getByRole('tab', {name:/作業記録/})); flush();
  click('作業時間を記録');
  fireEvent.input(screen.getByLabelText('メモ'), {target:{value:'作業内容'}}); flush();
  fireEvent.click(screen.getByRole('tab', {name:/コメント/})); flush();

  // Esc：作業記録タブへ切り替わって確認が出て、承諾するとフォームが閉じる
  pressEsc();
  expect(screen.getByRole('tab', {name:/作業記録/})).toHaveAttribute('aria-selected', 'true');
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(screen.queryByLabelText('メモ')).toBeNull();
  expect(close).not.toHaveBeenCalled();

  // 依存関係タブで検索欄を開いてコメントタブへ移動してEsc：依存関係タブに切り替わって検索欄を閉じる
  confirm.mockReturnValue(true);
  // まず残っている参照フォームを閉じる
  pressEsc();
  expect(screen.getByRole('tab', {name:/参照/})).toHaveAttribute('aria-selected', 'true');
  expect(screen.queryByLabelText('参照先を検索')).toBeNull();

  fireEvent.click(screen.getByRole('tab', {name:/依存関係/})); flush();
  click('前提タスクを追加');
  const depInput = await screen.findByLabelText('前提タスクを検索');
  fireEvent.input(depInput, {target:{value:'前提候補'}}); flush();
  fireEvent.click(screen.getByRole('tab', {name:/コメント/})); flush();
  pressEsc();
  expect(screen.getByRole('tab', {name:/依存関係/})).toHaveAttribute('aria-selected', 'true');
  expect(screen.queryByLabelText('前提タスクを検索')).toBeNull();
  expect(close).not.toHaveBeenCalled();
});

test('添付プレビューの Object URL はアンマウント時に revokeObjectURL で解放される', async () => {
  const {AttachmentGrid} = await import('./TaskParts');
  const created: string[] = [];
  const revoked: string[] = [];
  const origCreate = URL.createObjectURL;
  const origRevoke = URL.revokeObjectURL;
  URL.createObjectURL = vi.fn(() => {
    const u = `blob:test-${created.length + 1}`;
    created.push(u);
    return u;
  });
  URL.revokeObjectURL = vi.fn((u: string) => { revoked.push(u); });
  try {
    const file = new File(['img'], 'sample.png', {type:'image/png'});
    const view = render(() => <AttachmentGrid
      items={[{key:'k1', name:'sample.png', sizeBytes:3, file, isImage:true}]}
      canAdd={false} canRemove={false} onAdd={() => {}}/>);
    flush();
    expect(created).toEqual(['blob:test-1']);
    expect(revoked).toEqual([]);
    view.unmount();
    flush();
    expect(revoked).toEqual(['blob:test-1']);
  } finally {
    URL.createObjectURL = origCreate;
    URL.revokeObjectURL = origRevoke;
  }
});

test('×ボタンは空の追加欄が開いていても1回で閉じ、書きかけや隠れたタブの下書きがあれば確認を1回だけ出す', async () => {
  // 空のサブタスク追加欄が開いている状態で×を1回押すとそのまま閉じる
  const first = setup(path => path.endsWith('/references') ? ok([]) : undefined);
  const confirm1 = vi.spyOn(window, 'confirm');
  click('サブタスクを追加');
  expect(screen.getByLabelText('サブタスク名')).toBeVisible();
  click('タスク詳細を閉じる');
  expect(confirm1).not.toHaveBeenCalled();
  expect(first.close).toHaveBeenCalledOnce();
  confirm1.mockRestore();

  // 隠れたタブ（参照）に書きかけがある状態で×を押すと確認を1回だけ出し、キャンセルで維持、了承で閉じる
  document.body.innerHTML = '';
  const second = setup(path => path.endsWith('/references') ? ok([]) : undefined);
  const confirm2 = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  fireEvent.click(screen.getByRole('tab', {name:/参照/})); flush();
  click('参照を追加');
  fireEvent.input(screen.getByLabelText('参照先を検索'), {target:{value:'引継ぎメモ'}}); flush();
  fireEvent.click(screen.getByRole('tab', {name:/コメント/})); flush();
  click('タスク詳細を閉じる');
  expect(confirm2).toHaveBeenCalledTimes(1);
  expect(second.close).not.toHaveBeenCalled();
  expect(screen.getByRole('tab', {name:/コメント/})).toHaveAttribute('aria-selected', 'true');
  click('タスク詳細を閉じる');
  expect(confirm2).toHaveBeenCalledTimes(2);
  expect(second.close).toHaveBeenCalledOnce();
});

test('タスク詳細を開いた直後は閉じるボタンではなくダイアログ本体に初期フォーカスが置かれる', () => {
  const trigger = document.createElement('button');
  trigger.textContent = '開く';
  document.body.appendChild(trigger);
  trigger.focus();
  expect(trigger).toHaveFocus();
  setup();
  const modal = screen.getByRole('dialog', {name:'タスク詳細'});
  expect(modal).toHaveAttribute('tabindex', '-1');
  expect(modal).toHaveFocus();
  expect(screen.getByRole('button', {name:'タスク詳細を閉じる'})).not.toHaveFocus();
  trigger.remove();
});

test('長い添付ファイル名は拡張子が残る構造で表示され、ホバー名に全名が含まれる', async () => {
  const {AttachmentGrid} = await import('./TaskParts');
  const fullName = 'very_long_quarterly_financial_report_2026_final.pdf';
  render(() => <AttachmentGrid
    items={[{key:'a1', name:fullName, sizeBytes:12345, isImage:false, metaTitle:'12 KB · 2026/12/28 17:30'}]}
    canAdd={false} canRemove={false} onAdd={() => {}}/>);
  flush();
  const stem = document.querySelector('[data-filename-stem]');
  const ext = document.querySelector('[data-filename-ext]');
  expect(stem).toHaveTextContent('very_long_quarterly_financial_report_2026_final');
  expect(ext).toHaveTextContent('.pdf');
  const holder = stem?.parentElement;
  expect(holder?.getAttribute('title')).toContain(fullName);
});

test('表示できない参照は権限のない詳細を出さず種類とホバー名で示す', async () => {
  setup(path => path.endsWith('/references') ? ok([
    {id:'r-docs', relation_type:'reference', reference_type:'docs_node', display_name:'非公開ドキュメント', exists:false, can_remove:false, open:{}},
    {id:'r-task', relation_type:'related', reference_type:'task', display_name:'参照先が見つかりません', exists:false, can_remove:false, open:{}},
  ]) : undefined);
  fireEvent.click(screen.getByRole('tab', {name:/参照/})); flush();
  const unavailable = await screen.findAllByTitle('参照先を表示できません');
  expect(unavailable).toHaveLength(2);
  expect(unavailable[0]).toHaveTextContent('Docs');
  expect(unavailable[1]).toHaveTextContent('タスク');
  expect(screen.queryByText('非公開ドキュメント')).not.toBeInTheDocument();
});
