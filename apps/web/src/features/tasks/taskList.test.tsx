import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { parseFlexibleTaskDate } from '../../../../../shared/task-date-parser';
import type { Route, WorkspaceUser } from '../../platform';
import { matchesRules } from './FilterRules';
import { layoutFrom } from './TaskLayout';
import { singleAppointment, type TaskDetail } from './model';
import { indexAgenda } from './Calendar';
import { pageSize } from './data';
import Screen from './index';
import { taskViewRoute } from './taskViewRoute';

const user:WorkspaceUser = {id:'me',username:'tester',display_name:'担当',role:'user',auth_source:'local'};
const version = '2026-12-01T01:00:00.123456Z';
const one:TaskDetail = {
  id:'t1',title:'下書き',description:'全文です',priority:'low',status:'open',project_id:'p1',
  project_name:'企画',start_at:'2026-12-01T08:05:20',end_at:'2026-12-15T20:00:12',
  all_day:false,updated_at:version,estimated_hours:null,notifications_enabled:true,reminder_offsets:[10],
  auto_close_on_due:false,comments:[],subtasks:[],time_entries:[],occurrences:[],active_time_entry:null,
  tags:[{id:'tag',name:'資料'}],tracked_seconds:98,
};
const two = {...one,id:'t2',title:'実装',updated_at:'2026-12-02T01:00:00.123456Z'};
const three = {...one,id:'t3',title:'報告'};
const rows = [one,two,three];
const project = {id:'p1',name:'企画',owner_id:'me',space_id:'sp',is_completed:false};
const other = {...project,id:'p2',name:'テスト'};
const reply = (body:unknown,code=200) => Response.json(body,{status:code});
const byButton = (name:string) => screen.getByRole('button',{name});
function click(name:string) { fireEvent.click(byButton(name));flush(); }
function press(element:Element,key:string,init:KeyboardEventInit={}) {
  fireEvent.keyDown(element,{key,...init});flush();
}
function row(title:string) { return screen.getByText(title).closest('button')!; }
type Stub = (url:URL,init:RequestInit)=>Response|undefined|Promise<Response|undefined>;
function mock(stub?:Stub, counts?:Stub) {
  const calls = vi.fn<typeof fetch>(async (path,init) => {
    const url = new URL(String(path),location.origin);
    if (url.pathname === '/api/tasks' && url.searchParams.get('counts') === 'true') {
      return await counts?.(url,init ?? {}) ?? reply({projects:{p1:3},spaces:{sp:3},total:3});
    }
    const custom = await stub?.(url,init ?? {});
    if (custom) return custom;
    switch (url.pathname) {
      case '/api/projects': return reply({projects:[project,other]});
      case '/api/spaces': return reply({spaces:[{id:'sp',name:'作業'}]});
      case '/api/users/me/settings': return reply({settings:init?.body ? JSON.parse(String(init.body)) : {}});
      case '/api/tasks': return reply(rows.map(task => ({...task,description:undefined,description_excerpt:'省略'})));
      case '/api/projects/p1/tags': return reply(one.tags);
    }
    if (url.pathname.startsWith('/api/tasks/operations/')) {
      const data = JSON.parse(String(init?.body));
      const result = {id:data.task_id || 'new',updated_at:'2026-12-15T02:04:05.000000Z',deletion_batch_id:'batch'};
      return reply({action:data.action,result,operation_id:url.pathname.split('/').at(-1),committed:true});
    }
    const task = rows.find(item => url.pathname === '/api/tasks/' + item.id);
    if (task) return reply(task);
    throw new Error('Unexpected path ' + url.pathname);
  });
  vi.stubGlobal('fetch',calls);
  const go = vi.fn();
  const refreshScopes = vi.fn();
  const guards = new Set<() => boolean>();
  render(() => {
    const [route,setRoute] = createSignal<Route>({section:'tasks'});
    go.mockImplementation((section:string,id?:string,sub?:string) => {
      if ([...guards].every(guard=>guard())) setRoute({section,...(id && {id}),...(sub && {sub})});
    });
    return <Screen online user={user} navigate={go} refreshScopes={refreshScopes} route={route()} registerGuard={guard => {
      guards.add(guard);return () => {guards.delete(guard);};
    }}/>;
  });
  const puts = () => calls.mock.calls.filter(([,args]) => args?.method === 'PUT')
    .map(([url,args]) => ({url,body:JSON.parse(String(args?.body))}));
  const requests = (projection:string) => calls.mock.calls.map(([path])=>new URL(String(path),location.origin))
    .filter(url=>url.pathname==='/api/tasks' && (url.searchParams.has('counts')?'counts':url.searchParams.get('projection'))===projection)
    .map(url=>url.searchParams);
  return {calls,puts,go,refreshScopes,requests};
}
afterEach(() => {
  vi.restoreAllMocks();vi.unstubAllGlobals();localStorage.clear();
});

test('4画面の切り替えでプロジェクトと一覧の検索・絞り込みを維持する',async()=>{
  const {go,requests,calls}=mock(url=>{
    if (url.pathname==='/api/task-occurrences') return reply([]);
    if (url.pathname==='/api/project-board') return reply({spaces:[],projects:[],conflicts:[]});
    if (url.pathname==='/api/reports/time') return reply({by_project:[],by_task:[],by_day:[],by_user:[],
      summary:{total_seconds:0,entry_count:0,active_entries:0}});
  });
  await screen.findByText(one.title);
  go('tasks',undefined,project.id);flush();
  fireEvent.click(screen.getByTitle('フィルタ'));flush();
  fireEvent.click(screen.getByLabelText('自分が担当のタスクのみ'));flush();
  fireEvent.click(screen.getByLabelText('期限超過のみ'));flush();
  const search=screen.getByLabelText('タスク・タグ・プロジェクトを検索');
  fireEvent.input(search,{target:{value:'下書き'}});flush();
  let route: Route = {section:'tasks',sub:project.id};
  function visit(section:string) {
    route=taskViewRoute(route,section,[project])!;
    go(section,route.id,route.sub);flush();
    expect(section==='projects' ? route.id : route.sub).toBe(project.id);
  }
  visit('calendar');
  click('週');
  visit('projects');
  visit('reports');
  click('今日');
  visit('calendar');
  expect(byButton('週')).toHaveAttribute('aria-pressed','true');
  visit('reports');
  expect(byButton('今日')).toHaveAttribute('aria-pressed','true');
  visit('tasks');
  await screen.findByText(one.title);
  expect(screen.getByLabelText('タスク・タグ・プロジェクトを検索')).toHaveValue('下書き');
  expect(screen.getByTitle('フィルタ')).toHaveTextContent('絞り込み（2）');
  expect(Object.fromEntries(requests('compact').at(-1)!)).toMatchObject({
    project_id:project.id,assignee_id:user.id,overdue:'true',search:'下書き',
  });
  for (const path of ['/api/task-occurrences?','/api/reports/time?']) {
    expect(calls.mock.calls.some(([url])=>String(url).startsWith(path) && String(url).includes('project_id=p1'))).toBe(true);
  }
});

test('タスク内の移動で日付・タスクID・参照専用の範囲を通常のプロジェクトにしない',()=>{
  expect(taskViewRoute({section:'tasks',id:'task',sub:'space:s'},'projects')).toEqual({section:'projects',sub:'space:s'});
  expect(taskViewRoute({section:'calendar',id:'2026-12-30',sub:'p1'},'tasks')).toEqual({section:'tasks',sub:'p1'});
  expect(taskViewRoute({section:'projects',id:'p1'},'reports',[{...project,is_participating:false}])).toEqual({section:'reports'});
  expect(taskViewRoute({section:'reports',sub:'browse:project:p1'},'tasks')).toEqual({section:'tasks'});
  expect(taskViewRoute({section:'chat'},'tasks')).toBeUndefined();
  expect(taskViewRoute({section:'projects',id:'p1'},'docs')).toBeUndefined();
});

test('一覧の操作列から工程表を開き、入力途中の工程を保護して一覧に戻る',async()=>{
  const {go} = mock(url => {
    if (url.pathname === '/api/projects/p1/schedule') return reply({project_id:'p1',phases:[],placements:[]});
  });
  await screen.findByText(one.title);
  go('tasks',undefined,'p1'); flush();
  await screen.findByText(one.title);
  expect(screen.queryByRole('button',{name:'リスト'})).toBeNull();
  click('工程表');
  const name = await screen.findByLabelText('工程名');
  await waitFor(() => expect(name).toBeEnabled());
  fireEvent.input(name,{target:{value:'調整'}}); flush();
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  click('工程表');
  expect(name).toHaveValue('調整');
  expect(byButton('工程表')).toHaveAttribute('aria-pressed','true');
  click('工程表');
  expect(confirm).toHaveBeenCalledTimes(2);
  await screen.findByRole('table',{name:'タスク'});
  expect(byButton('工程表')).toHaveAttribute('aria-pressed','false');
});

test('一覧の開始日・期限は表示中の完了状態に従って強調を解除する',async()=>{
  mock(url=>url.pathname==='/api/tasks' ? reply([
    {...one,status:'closed'}, {...two,effective_status:'closed'}, {...three,status:'closed',effective_status:'open'},
  ].map(item=>({...item,start_at:'2000-01-01',end_at:'2000-01-02',all_day:true}))) : undefined);
  await screen.findByText(three.title);
  for (const item of rows) {
    const dates = row(item.title).closest('[role=row]')!.querySelectorAll('[data-task-date]');
    expect(dates).toHaveLength(2);
    for (const cell of dates) expect(cell.getAttribute('data-tone')).toBe(item===three ? 'overdue' : null);
  }
});

test('権限を待つ間に一覧を並列取得し、失敗時には行や操作を公開しない', async () => {
  let finish!: (reply:Response)=>void;
  const pending = new Promise<Response>(resolve => { finish=resolve; });
  const {calls} = mock(url => {
    if (url.pathname === '/api/projects') return pending;
    if (url.pathname === '/api/users/me/settings') return reply({settings:{tasks_view_preferences:{version:2,viewMode:'list'}}});
  });
  await waitFor(()=>expect(calls.mock.calls.some(([url])=>String(url).startsWith('/api/tasks?'))).toBe(true));
  expect(screen.queryByText(one.title)).toBeNull();
  expect(screen.getByRole('status')).toHaveTextContent('読み込み中');
  press(document.body,'F3');
  finish(reply({detail:'閲覧権限なし'},403));
  expect(await screen.findByRole('alert')).toHaveTextContent('閲覧権限なし');
  expect(screen.queryByText(one.title)).toBeNull();
  expect(screen.queryByRole('search')).toBeNull();
  expect(calls.mock.calls.some(([,init])=>init?.method==='PATCH')).toBe(false);
});

test('一覧の列、スペース開閉、フィルタ条件、列幅の保存と版移行', async () => {
  const {artifact} = await captureArtifact(async () => {
    // Widths saved to the account by another PC must not apply here: this
    // browser starts automatic and only remembers its own manual drags.
    const {calls} = mock((url,init) => url.pathname === '/api/users/me/settings' && !init.body
      ? reply({settings:{tasks_view_preferences:{version:3,viewMode:'list',
          columnWidths:{taskName:4096,start:480,due:480},taskNameWidthFixed:true}}}) : undefined);
    await screen.findByText('下書き');
    const grid = screen.getByRole('table',{name:'タスク'});
    expect(grid.style.getPropertyValue('--task-columns')).toContain('minmax(224px, 1fr)');
    expect(grid.style.getPropertyValue('--task-columns')).toContain('fit-content(22rem)');
    expect(grid.style.getPropertyValue('--task-columns')).toContain('minmax(208px, 212px)');
    expect(grid.style.getPropertyValue('--task-width')).toBe('920px');
    expect(grid.closest('[data-table-min]')).toHaveAttribute('data-table-min','920');
    expect(screen.getAllByRole('columnheader').map(h => h.textContent).filter(Boolean))
      .toEqual(['Task Name','Project','Start Date','Due Date','Time Tracked']);
    expect(screen.getByRole('button',{name:'工程表'})).toHaveAttribute('aria-pressed','false');
    click('作業のプロジェクトを格納');
    expect(screen.queryByRole('button',{name:/^企画(?: |$)/})).toBeNull();
    click('作業のプロジェクトを展開');
    fireEvent.click(screen.getByTitle('表示列'));
    fireEvent.click(screen.getByLabelText('Priority'));
    flush();
    expect(screen.getByRole('columnheader',{name:'Priority'})).toBeVisible();
    press(screen.getByRole('separator',{name:'Task Name の列幅'}),'ArrowRight');
    // The manual width is remembered on this browser only, never sent to the
    // account, and the account copy left by another PC is cleared.
    expect(JSON.parse(localStorage.getItem('tasks-column-widths:me') || 'null')).toEqual({project:96,exact:['project']});
    await waitFor(() => {
      const patches = calls.mock.calls.filter(([,options]) => options?.method === 'PATCH');
      expect(JSON.parse(String(patches.at(-1)?.[1]?.body))).toMatchObject({
        tasks_view_preferences:{version:3,viewMode:'list',columns:{priority:true},columnWidths:null,taskNameWidthFixed:false},
      });
    });
    // The title absorbs spare space. There is no track past the last cell.
    const template = screen.getByRole('table',{name:'タスク'}).style.getPropertyValue('--task-columns');
    expect(template).toContain('24px 24px 24px minmax(224px, 1fr) 96px');
    expect(template).toMatch(/minmax\(96px, 124px\)$/);
    expect(screen.queryByRole('separator',{name:'Time Tracked の列幅'})).toBeNull();
    expect(template).not.toContain('4096');
    fireEvent.click(screen.getByTitle('フィルタ'));
    expect(screen.queryByRole('button',{name:'絞り込む'})).toBeNull();
    expect(screen.queryByText('詳細条件')).toBeNull();
    expect(screen.queryByRole('button',{name:'タスクの状態'})).toBeNull();
    expect(screen.queryByRole('button',{name:'優先度で絞り込み'})).toBeNull();
    expect(screen.queryByText('予定の開始日')).toBeNull();
    expect(screen.queryByText('予定の終了日')).toBeNull();
    expect(screen.queryByText('期限がこの日まで')).toBeNull();
    click('条件を追加');
    fireEvent.click(screen.getByRole('option',{name:'優先度'}));flush();
    click('値 1');
    fireEvent.click(screen.getByRole('option',{name:'高'}));flush();
    await waitFor(() => expect(calls.mock.calls.some(([url]) => String(url).includes('priority=high') &&
      !String(url).includes('due_before=') && !String(url).includes('schedule_from=') &&
      String(url).includes('hide_future=true') && String(url).includes('unfinished=true') &&
      String(url).includes('timing=true'))).toBe(true));
    // The server merges nested objects, so a reset must send null (not {}) to drop saved widths/columns.
    fireEvent.click(screen.getByTitle('表示列'));
    fireEvent.click(screen.getByRole('button',{name:'列幅と表示を初期化'}));
    expect(localStorage.getItem('tasks-column-widths:me')).toBeNull();
    await waitFor(() => {
      const patches = calls.mock.calls.filter(([,options]) => options?.method === 'PATCH');
      expect(JSON.parse(String(patches.at(-1)?.[1]?.body)).tasks_view_preferences)
        .toMatchObject({columns:null,columnWidths:null,taskNameWidthFixed:false});
    });
  }, {scenario:'task-column-options'});
  expectNoDiagnostics(artifact);
  expect(layoutFrom({version:2,viewMode:'timeline',columns:{due:false}})).toMatchObject({viewMode:'schedule',columns:{due:false}});
  expect(layoutFrom({version:3,viewMode:'list',columnWidths:{due:99999}})?.columnWidths.due).toBe(480);
  expect(layoutFrom({version:3,viewMode:'list',columnWidths:{start:136,due:136}})?.columnWidths).toEqual({start:208,due:208});
});

test('ProjectとStart Dateの境界だけが動き、両列の幅を保存して自動幅に戻せる',async()=>{
  mock();
  await screen.findByText('下書き');
  const grid = screen.getByRole('table',{name:'タスク'});
  const template = () => grid.style.getPropertyValue('--task-columns');
  const handle = screen.getByRole('separator',{name:'Project の列幅'});
  const widths = [24,24,24,560,140,212,212,124];
  within(grid).getAllByRole('columnheader').forEach((cell,i) =>
    vi.spyOn(cell,'getBoundingClientRect').mockReturnValue(new DOMRect(0,0,widths[i],32)));
  handle.setPointerCapture = vi.fn();
  const down = () => fireEvent.pointerDown(handle,{pointerId:1,button:0,clientX:700});
  down();
  fireEvent.pointerMove(handle,{pointerId:1,clientX:750});flush();
  expect(template()).toContain('minmax(224px, 1fr) 190px 162px minmax(208px, 212px)');
  expect(grid.style.getPropertyValue('--task-width')).toBe('952px');
  expect(localStorage.getItem('tasks-column-widths:me')).toBeNull();
  fireEvent.pointerCancel(handle,{pointerId:1});flush();
  expect(template()).toContain('minmax(224px, 1fr) fit-content(22rem)');
  expect(grid.style.getPropertyValue('--task-width')).toBe('920px');
  down();
  fireEvent.pointerUp(handle,{pointerId:1,clientX:680});flush();
  expect(template()).toContain('minmax(224px, 1fr) 120px 232px minmax(208px, 212px)');
  expect(JSON.parse(localStorage.getItem('tasks-column-widths:me')!)).toEqual({project:120,start:232,exact:['project','start']});
  fireEvent.dblClick(handle);flush();
  expect(template()).toContain('minmax(224px, 1fr) fit-content(22rem)');
  expect(localStorage.getItem('tasks-column-widths:me')).toBeNull();
});

test('以前の固定幅で右端に空きがあっても、タスク名で埋めて他の列幅を保持する',async()=>{
  localStorage.setItem('tasks-column-widths:me',JSON.stringify({
    taskName:480,project:180,start:191,due:212,time:124,exact:['taskName','project','start','due','time'],
  }));
  mock();
  await screen.findByText('下書き');
  const grid=screen.getByRole('table',{name:'タスク'});
  const tracks=()=>grid.style.getPropertyValue('--task-columns');
  expect(tracks()).toBe('24px 24px 24px minmax(224px, 1fr) 180px 191px 212px 124px');
  press(screen.getByRole('separator',{name:'Due Date の列幅'}),'ArrowLeft');
  expect(tracks()).toBe('24px 24px 24px minmax(224px, 1fr) 180px 191px 196px 140px');
  fireEvent.click(screen.getByTitle('表示列'));
  fireEvent.click(screen.getByRole('checkbox',{name:'Time Tracked'}));flush();
  expect(tracks()).toBe('24px 24px 24px minmax(224px, 1fr) 180px 191px 196px');
  expect(screen.queryByRole('separator',{name:'Due Date の列幅'})).toBeNull();
});

test('以前の列幅の合計が画面を超えていても、ドラッグ量すべてを対象列に加える',async()=>{
  const key='tasks-column-widths:me';
  localStorage.setItem(key,JSON.stringify({taskName:900,project:460,start:410,due:400,time:210}));
  mock();
  await screen.findByText('下書き');
  const grid=screen.getByRole('table',{name:'タスク'});
  const widths=[24,24,24,264,151,247,247,135];
  within(grid).getAllByRole('columnheader').forEach((cell,i) =>
    vi.spyOn(cell,'getBoundingClientRect').mockReturnValue(new DOMRect(0,0,widths[i],32)));
  const handle=screen.getByRole('separator',{name:'Project の列幅'});
  handle.setPointerCapture=vi.fn();
  fireEvent.pointerDown(handle,{button:0,pointerId:2,clientX:810});
  fireEvent.pointerMove(handle,{pointerId:2,clientX:890});flush();
  const tracks=()=>grid.style.getPropertyValue('--task-columns');
  expect(tracks()).toContain('minmax(224px, 1fr) 231px 167px');
  fireEvent.pointerUp(handle,{pointerId:2,clientX:890});flush();
  expect(tracks()).toContain('minmax(224px, 1fr) 231px 167px');
  expect(JSON.parse(localStorage.getItem(key)!)).toMatchObject({project:231,start:167,exact:['project','start']});
  fireEvent.click(screen.getByTitle('表示列'));
  fireEvent.click(screen.getByLabelText('Priority'));flush();
  expect(tracks()).toContain('minmax(224px, 1fr) 231px 167px');
});

test('localStorage に狭い start/due 列幅が残っていても最小幅 208px に丸めて描画する',async()=>{
  localStorage.setItem('tasks-column-widths:me', JSON.stringify({start:136,due:136}));
  mock();
  await screen.findByText('下書き');
  const grid = screen.getByRole('table',{name:'タスク'});
  const template = grid.style.getPropertyValue('--task-columns');
  expect(template).toContain('minmax(208px, 208px)');
  expect(template).not.toContain('136px');
});

test('Priority と Assignee の最小幅と表示列に応じた表の閾値段階を揃える',async()=>{
  localStorage.setItem('tasks-column-widths:me', JSON.stringify({priority:60,assignee:70}));
  const {go} = mock();
  await screen.findByText('下書き');
  const grid = screen.getByRole('table',{name:'タスク'});
  const surface = grid.closest('[data-table-min]')!;
  expect(grid.style.getPropertyValue('--task-width')).toBe('920px');
  expect(surface).toHaveAttribute('data-table-min','920');

  fireEvent.click(screen.getByTitle('表示列'));
  fireEvent.click(screen.getByRole('checkbox',{name:'Priority'}));
  flush();
  expect(grid.style.getPropertyValue('--task-columns')).toContain('minmax(80px, 80px)');
  expect(grid.style.getPropertyValue('--task-width')).toBe('1000px');
  expect(surface).toHaveAttribute('data-table-min','1000');

  fireEvent.click(screen.getByRole('checkbox',{name:'Assignee'}));
  flush();
  expect(grid.style.getPropertyValue('--task-columns')).toContain('minmax(96px, 96px)');
  expect(grid.style.getPropertyValue('--task-width')).toBe('1096px');
  expect(surface).toHaveAttribute('data-table-min','1096');

  fireEvent.click(screen.getByRole('checkbox',{name:'Priority'}));
  flush();
  expect(grid.style.getPropertyValue('--task-width')).toBe('1016px');
  expect(surface).toHaveAttribute('data-table-min','1016');

  // Project 列が出ない単一プロジェクト表示でも最小合計に合わせて段階を選ぶ
  fireEvent.click(screen.getByRole('checkbox',{name:'Priority'}));
  flush();
  go('tasks', undefined, 'p1');
  flush();
  await waitFor(() => {
    const currentGrid = screen.getByRole('table',{name:'タスク'});
    expect(currentGrid.style.getPropertyValue('--task-width')).toBe('1000px');
    expect(surface).toHaveAttribute('data-table-min','1000');
  });
});

test('行のプロジェクト名から移動先を検索し、キャンセルと確定のどちらでも詳細を開かない',async()=>{
  const {go,puts}=mock(url => {
    if (url.pathname==='/api/projects') return reply({projects:[project,other,
      {...other,id:'p3',name:'閲覧専用',owner_id:'other'},{...other,id:'p4',name:'終了',is_completed:true},
      {...other,id:'p5',name:'未参加',is_participating:false}]});
  });
  const confirm=vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  await screen.findByText(one.title);
  const trigger=within(row(one.title).closest('[role=row]')!).getByRole('button',{name:'プロジェクト移動'});
  expect(trigger).toHaveTextContent('企画');
  fireEvent.click(trigger);flush();
  const list=screen.getByRole('listbox',{name:'プロジェクト移動の候補'});
  expect(within(list).getAllByRole('option').map(node=>node.getAttribute('aria-label'))).toEqual(['企画 · 作業','テスト · 作業']);
  fireEvent.click(within(list).getByRole('option',{name:'テスト · 作業'}));flush();
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('「テスト」'));
  expect(puts()).toHaveLength(0);
  expect(trigger).toHaveTextContent('企画');
  expect(trigger).toHaveFocus();
  fireEvent.click(trigger);flush();
  const search=screen.getByRole('combobox',{name:'移動先のプロジェクトを検索'});
  fireEvent.input(search,{target:{value:'テス'}});flush();
  press(search,'Enter');
  await waitFor(()=>expect(puts()).toHaveLength(1));
  expect(puts()[0]?.body).toEqual({action:'update',task_id:one.id,expected_updated_at:version,changes:{project_id:other.id}});
  expect(go).not.toHaveBeenCalled();
});

test('複数コピーは省略されていない本文を使い、応答不明時も同じ操作IDと確定した直前の版で残りを再開', async () => {
  let firstWrite = true;
  const {puts} = mock((url,init) => {
    if (!url.pathname.includes('/operations/')) return;
    if (!init.body) return reply({detail:{code:'not_observed'}},404);
    if (firstWrite && JSON.parse(String(init.body)).payload.title === two.title) {
      firstWrite=false;return reply({},503);
    }
  });
  await screen.findByText('下書き');
  fireEvent.click(screen.getByLabelText('下書き を選択'));flush();
  fireEvent.click(screen.getByLabelText('実装 を選択'));
  flush();
  row(one.title).focus();
  press(row(one.title),'c',{ctrlKey:true});
  row(three.title).focus();
  press(row(three.title),'v',{ctrlKey:true});
  await screen.findByText(/反映済み 1件、残り 1件/);
  expect(puts()).toHaveLength(2);
  expect(puts()[0]?.body).toMatchObject({action:'create',insert_after:{task_id:'t3',expected_updated_at:version},
    payload:{title:'下書き',description:'全文です',tag_ids:['tag'],project_id:'p1'}});
  expect(puts()[1]?.body).toMatchObject({action:'create',insert_after:{task_id:'new',expected_updated_at:'2026-12-15T02:04:05.000000Z'}});
  expect(screen.queryByText('残りを中止')).toBeNull();
  click('結果を確認して続行');
  await screen.findByText('2件を複製しました。');
  expect(puts()).toHaveLength(3);
  expect(puts()[2]).toEqual(puts()[1]);
});

test('選択と同じ状態の指定は通知せず、連続変更では行を維持して最新の通知だけを表示する',async()=>{
  let status = 'open';
  const {puts} = mock(url => url.pathname === '/api/tasks' ? reply([{...one,status}]) : undefined);
  await screen.findByText(one.title);
  const original = row(one.title);
  const check = screen.getByLabelText('下書き を選択');
  fireEvent.click(check);flush();
  expect(screen.queryByRole('status')).toBeNull();
  fireEvent.click(check);flush();
  click('ステータス変更');
  expect(byButton('オープン')).toHaveFocus();
  expect(byButton('オープン')).toHaveAttribute('aria-pressed','true');
  click('オープン');
  expect(puts()).toHaveLength(0);
  expect(screen.queryByText(/変更しました/)).toBeNull();
  for (const [value,label] of [['in_progress','進行中'],['review','レビュー中']] as const) {
    click('ステータス変更');
    expect(byButton(label)).toHaveAttribute('data-status',value);
    status = value;
    click(label);
    await waitFor(()=>expect(byButton('ステータス変更')).toHaveAttribute('data-status',value));
    expect(row(one.title)).toBe(original);
    await waitFor(()=>expect(screen.getAllByText('「下書き」を変更しました。')).toHaveLength(1));
  }
  press(original,'z',{ctrlKey:true});
  await waitFor(()=>expect(puts()[2]?.body.changes).toEqual({status:'in_progress'}));
});

test('右クリックのP→HとCtrl+Zは変更した版だけを対象にし、Shift+F10で再表示できる', async () => {
  const {puts} = mock();
  await screen.findByText(one.title);
  fireEvent.contextMenu(row(one.title));flush();
  const menu = screen.getByRole('dialog',{name:'下書き の操作'});
  expect(menu).toHaveAttribute('aria-modal','false');
  press(menu,'P');
  expect(within(menu).getByRole('button',{name:'低'})).toHaveFocus();
  press(menu,'h');
  await screen.findByText('「下書き」を変更しました。');
  expect(puts()[0]?.body).toEqual({action:'update',task_id:'t1',expected_updated_at:version,changes:{priority:'high'}});
  press(window.document.body,'z',{ctrlKey:true});
  await waitFor(() => expect(puts()).toHaveLength(2));
  expect(puts()[1]?.body).toMatchObject({task_id:'t1',expected_updated_at:'2026-12-15T02:04:05.000000Z',changes:{priority:'low'}});
  await screen.findByText('「下書き」を元に戻しました。');
  row(one.title).focus();
  press(row(one.title),'F10',{shiftKey:true});
  expect(screen.getByRole('dialog',{name:'下書き の操作'})).toBeVisible();
});

test('一括削除で親と選択した子を二重削除せず、取り消しは削除バッチを指定する', async () => {
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false);
  const {puts} = mock(url => url.pathname === '/api/tasks' ? reply([one,{...two,parent_task_id:one.id}]) : undefined);
  await screen.findByText(one.title);
  fireEvent.click(screen.getByLabelText('全選択'));flush();
  click('選択を削除');
  expect(puts()).toHaveLength(0);
  confirm.mockReturnValue(true);
  click('選択を削除');
  await screen.findByText('「下書き」を削除しました。');
  expect(puts()).toHaveLength(1);
  click('元に戻す（Ctrl＋Z）');
  await waitFor(() => expect(puts()[1]?.body).toEqual({action:'restore',task_id:'t1',deletion_batch_id:'batch'}));
});

test('タスク詳細で完了した直後は、詳細を閉じても一覧で元の状態を取り消せる',async()=>{
  const {puts} = mock(url=>url.pathname==='/api/tasks/t1' ? reply({...one,status:'in_progress'}) :
    url.pathname==='/api/time-entries/active' ? reply(null) :
    url.pathname.endsWith('/attachments') ? reply([]) : undefined);
  await screen.findByText(one.title);
  fireEvent.click(row(one.title));flush();
  fireEvent.click(await screen.findByRole('button',{name:'完了にする'}));flush();
  await screen.findByRole('button',{name:'元に戻す（Ctrl＋Z）'});
  expect(puts()[0]?.body.changes).toEqual({status:'closed'});
  fireEvent.click(screen.getByLabelText('タスク詳細を閉じる'));flush();
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());
  press(row(one.title),'z',{ctrlKey:true});
  await waitFor(()=>expect(puts()[1]?.body).toEqual({action:'update',task_id:one.id,
    expected_updated_at:'2026-12-15T02:04:05.000000Z',changes:{status:'in_progress'}}));
});

test('完了を保存している間も一覧の見た目を保ち、結果は次の行へ進んでから自動で消える通知で伝える',async()=>{
  const write = Promise.withResolvers<void>();
  let closed = false;
  mock(async (url,init) => {
    if (url.pathname.includes('/operations/') && init.body) { await write.promise;closed = true;return; }
    if (url.pathname === '/api/tasks') return reply(closed ? [one,three] : rows);
  });
  await screen.findByText(two.title);
  const kept = [row(one.title),row(three.title)];
  const line = row(two.title).closest<HTMLElement>('[role=row]')!;
  const controls = () => screen.getAllByRole('button').filter(button => button.closest('[role=row]'));
  const before = controls();
  fireEvent.click(within(line).getByRole('button',{name:'ステータス変更'}));flush();
  click('完了');
  // The choice shows at once, and no row loses or disables a button while it is saved.
  expect(within(line).getByRole('button',{name:'ステータス変更'})).toHaveAttribute('data-status','closed');
  expect(controls()).toEqual(before);
  for (const button of before) expect(button).toBeEnabled();
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  try {
    write.resolve();
    await vi.waitFor(() => { flush();expect(screen.queryByText(two.title)).toBeNull(); });
    expect([row(one.title),row(three.title)]).toEqual(kept);
    expect(row(three.title).closest('[role=row]')).toHaveAttribute('data-focused','yes');
    expect(screen.getByText('「実装」を完了にしました。')).toBeVisible();
    expect(byButton('元に戻す（Ctrl＋Z）')).toBeVisible();
    vi.advanceTimersByTime(10000);flush();
    expect(screen.queryByText('「実装」を完了にしました。')).toBeNull();
  } finally { vi.useRealTimers(); }
});

test('コマンドはローカル時刻を保ち、元のスラッシュ省略記法を受け付ける',async () => {
  const base = new Date(2026,11,31,12,30);
  expect(parseFlexibleTaskDate('tomorrow 08:01',base)?.value).toBe('2027-01-01T08:01');
  expect(parseFlexibleTaskDate('3 days',base)?.dateOnly).toBe(true);
  expect(parseFlexibleTaskDate('2026-02-29',base)).toBeNull();
  expect(parseFlexibleTaskDate('next monday',base)?.value).toBe('2027-01-04T00:00');
  const {puts} = mock();
  await screen.findByText(one.title);
  row(one.title).focus();
  press(row(one.title),'/');
  const dialog = screen.getByRole('form',{name:'タスクコマンド'});
  fireEvent.input(within(dialog).getByLabelText('コマンド'),{target:{value:'/status wip /priority high /d 2026-12-23 18:00'}});
  flush();
  click('適用');
  await waitFor(() => expect(puts()[0]?.body.changes).toEqual({status:'in_progress',priority:'high',all_day:false,end_at:'2026-12-23T18:00'}));
});

test('行のコマンド欄はコマンドと値を順に選択し、候補表示だけでは実行しない',async () => {
  const {puts} = mock();
  await screen.findByText(one.title);
  row(one.title).focus();
  press(row(one.title),'/');
  const input = screen.getByLabelText('コマンド');
  fireEvent.input(input,{target:{value:'/pr'}}); flush();
  press(input,'Tab');
  expect(input).toHaveValue('/priority ');
  expect(screen.getByRole('option',{name:/urgent/})).toBeVisible();
  press(input,'Enter');
  expect(puts()).toHaveLength(0);
  press(input,'ArrowDown'); press(input,'Enter');
  await waitFor(() => expect(puts()[0]?.body.changes).toEqual({priority:'high'}));
  expect(puts()).toHaveLength(1);
});

test('子タスクのタイトル補完は親と同じ案件を維持し、追加時に属性を保存する',async () => {
  const {puts} = mock();
  await screen.findByText(one.title);
  fireEvent.click(within(row(one.title).closest('[role=row]')!).getByTitle('サブタスクを追加')); flush();
  const input = screen.getByLabelText('サブタスク名');
  fireEvent.input(input,{target:{value:'子 /'}}); flush();
  expect(screen.queryByRole('option',{name:/プロジェクト移動/})).toBeNull();
  fireEvent.input(input,{target:{value:'子 /status w'}}); flush();
  press(input,'Tab');
  expect(input).toHaveValue('子 /status in_progress');
  expect(puts()).toHaveLength(0);
  fireEvent.submit(input.closest('form')!); flush();
  await waitFor(() => expect(puts()[0]?.body.payload).toEqual({
    project_id:one.project_id,parent_task_id:one.id,title:'子',status:'in_progress',
  }));
});

test('ANDとORの複合フィルタはページ境界を越えて有効日付と担当者・全タグを照合する', async () => {
  const {calls,requests} = mock(url => {
    if (url.pathname !== '/api/tasks' || !url.searchParams.has('filter_fields')) return;
    if (url.searchParams.get('offset') === '0') return Response.json([one,two],{headers:{'x-aoitalk-has-more':'true'}});
    return reply([{...three,tags:[{id:'2',name:'配信'}]}]);
  });
  await screen.findByText(one.title);
  fireEvent.click(screen.getByTitle('フィルタ'));flush();
  click('条件を追加');
  fireEvent.click(screen.getByRole('option',{name:'タグ'}));flush();
  // Adding an empty rule must neither trigger wide fetch nor increase the Filter count.
  expect(screen.getByTitle('フィルタ')).toHaveTextContent(/^絞り込み$/);
  expect(calls.mock.calls.some(([path]) => String(path).includes('limit=100'))).toBe(false);
  fireEvent.input(screen.getByLabelText('値 1'),{target:{value:'配信'}});flush();
  await screen.findByText(three.title);
  expect(screen.getByTitle('フィルタ')).toHaveTextContent('絞り込み（1）');
  expect(screen.queryByText(one.title)).toBeNull();
  expect(calls.mock.calls.some(([path]) => String(path).includes('offset=2'))).toBe(true);
  click('条件を追加');
  fireEvent.click(screen.getByRole('option',{name:'タイトル'}));flush();
  fireEvent.input(screen.getByLabelText('値 2'),{target:{value:one.title}});flush();
  click('条件の組み合わせ');
  fireEvent.click(screen.getByRole('option',{name:'いずれかに一致（OR）'}));flush();
  await screen.findByText(one.title);
  expect(screen.queryByText(two.title)).toBeNull();
  expect(screen.getByText(three.title)).toBeVisible();
  const params=requests('counts').at(-1)!;
  expect(JSON.parse(params.get('rules')!)).toEqual({logic:'or',rules:[
    {field:'tag',op:'is',value:'配信'},{field:'title',op:'contains',value:one.title},
  ]});
  expect(params.get('day')).toMatch(/^\d{4}-\d{2}-\d{2}$/);
});

test('日付フィルタは以降・以前が当日を含み共通SingleDateFieldで即時適用される', async () => {
  const {requests} = mock(url => {
    if (url.pathname !== '/api/tasks' || !url.searchParams.has('filter_fields')) return;
    return reply([
      {...one,effective_end_at:'2026-12-20T00:00:00'},
      {...two,effective_end_at:'2026-12-25T00:00:00'},
    ]);
  });
  await screen.findByText(one.title);
  fireEvent.click(screen.getByTitle('フィルタ'));flush();
  click('条件を追加');
  fireEvent.click(screen.getByRole('option',{name:'Due Date'}));flush();
  expect(screen.getByRole('button',{name:'比較 1'})).toHaveTextContent('以前');
  expect(document.querySelector('input[type="date"]')).toBeNull();
  expect(document.querySelector('select')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'値 1を変更 未設定'}));flush();
  const input = screen.getByRole('textbox',{name:'値 1'});
  fireEvent.input(input,{target:{value:'2026/12/20'}});flush();
  press(input,'Enter');flush();
  await waitFor(() => {
    expect(screen.getByText(one.title)).toBeVisible();
    expect(screen.queryByText(two.title)).toBeNull();
  });
  const params = requests('counts').at(-1)!;
  expect(JSON.parse(params.get('rules')!)).toEqual({logic:'and',rules:[{field:'end_at',op:'on_or_before',value:'2026-12-20'}]});
});

test('担当者と日付の条件は表示対象の発生日時を基準にし、以降・以前が当日を含む', () => {
  const item = {...one,effective_start_at:'2026-12-22T12:00:00',effective_end_at:'2026-12-25T09:00:00',assignees:[{display_name:'編集チーム'}]};
  expect(matchesRules(item,{logic:'and',rules:[
    {field:'start_at',op:'on',value:'2026-12-22'},{field:'assignee',op:'is',value:'編集チーム'},
    {field:'tag',op:'is_set',value:''},{field:'project',op:'is',value:'p1'},
  ]})).toBe(true);
  expect(matchesRules(item,{logic:'and',rules:[
    {field:'start_at',op:'on_or_after',value:'2026-12-22'},
    {field:'end_at',op:'on_or_before',value:'2026-12-25'},
  ]})).toBe(true);
  expect(matchesRules(item,{logic:'and',rules:[{field:'start_at',op:'on_or_after',value:'2026-12-23'}]})).toBe(false);
  expect(matchesRules(item,{logic:'and',rules:[{field:'end_at',op:'on_or_before',value:'2026-12-24'}]})).toBe(false);
  expect(matchesRules(item,{logic:'or',rules:[
    {field:'start_at',op:'on_or_before',value:'2026-12-15'},{field:'assignee',op:'is_not_set',value:''},
  ]})).toBe(false);
});

test('ステータスのみの条件は通常ページ送りのまま動作し、完了一致では完了済みも含める', async () => {
  const doneTask = {...three,id:'done-1',title:'完了済みタスク',status:'closed'};
  const {calls,requests} = mock(url => {
    if (url.pathname !== '/api/tasks' || !url.searchParams.has('filter_fields')) return;
    if (url.searchParams.get('status') === 'closed') return reply([doneTask]);
    if (url.searchParams.get('status') === 'in_progress') {
      return Response.json([two],{headers:{'x-aoitalk-has-more':'true'}});
    }
    return reply([one,two]);
  });
  await screen.findByText(one.title);
  fireEvent.click(screen.getByTitle('フィルタ'));flush();
  click('条件を追加');
  fireEvent.click(screen.getByRole('option',{name:'ステータス'}));flush();
  click('値 1');
  fireEvent.click(screen.getByRole('option',{name:'進行中'}));flush();
  await waitFor(() => {
    const compact = requests('compact').at(-1)!;
    expect(compact.get('status')).toBe('in_progress');
    expect(compact.get('limit')).toBe(String(pageSize));
    expect(compact.get('offset')).toBe('0');
    expect(compact.get('unfinished')).toBe('true');
  });
  expect(calls.mock.calls.some(([path]) => String(path).includes('limit=100'))).toBe(false);
  // Status = closed must omit unfinished=true for both list and counts.
  click('値 1');
  fireEvent.click(screen.getByRole('option',{name:'完了'}));flush();
  await screen.findByText(doneTask.title);
  const closedList = requests('compact').at(-1)!;
  expect(closedList.get('status')).toBe('closed');
  expect(closedList.has('unfinished')).toBe(false);
  const closedCounts = requests('counts').at(-1)!;
  expect(closedCounts.has('unfinished')).toBe(false);
  expect(JSON.parse(closedCounts.get('rules')!)).toEqual({logic:'and',rules:[{field:'status',op:'is',value:'closed'}]});
});

test('Filter内の候補をEscで閉じてもFilterは開いたままで、次のEscでFilterが閉じる', async () => {
  mock();
  await screen.findByText(one.title);
  const summary = screen.getByTitle('フィルタ');
  const details = summary.closest('details')!;
  fireEvent.click(summary);flush();
  expect(details.open).toBe(true);
  // Esc on Choice popup closes only the Choice, keeping Filter open.
  click('条件を追加');
  const listbox = screen.getByRole('listbox',{name:'条件を追加'});
  press(listbox,'Escape');flush();
  expect(screen.queryByRole('listbox',{name:'条件を追加'})).toBeNull();
  expect(details.open).toBe(true);
  // Add 開始日 rule and press Esc inside SingleDateField.
  click('条件を追加');
  fireEvent.click(screen.getByRole('option',{name:'Start Date'}));flush();
  expect(screen.getByRole('button',{name:'比較 1'})).toHaveTextContent('以降');
  fireEvent.click(screen.getByRole('button',{name:'値 1を変更 未設定'}));flush();
  const dateInput = screen.getByRole('textbox',{name:'値 1'});
  press(dateInput,'Escape');flush();
  expect(screen.queryByRole('textbox',{name:'値 1'})).toBeNull();
  expect(details.open).toBe(true);
  // Next Esc closes Filter itself.
  press(summary,'Escape');flush();
  expect(details.open).toBe(false);
});

test('範囲選択の状態変更が競合した時は完了行を再送せず、残りの中止と再取得ができる', async () => {
  const {puts,requests} = mock((url,init) => {
    if (url.pathname.includes('/operations/') && init.body && JSON.parse(String(init.body)).task_id === 't2')
      return reply({detail:{code:'task_cas_stale'}},409);
  });
  await screen.findByText(one.title);
  fireEvent.click(screen.getByLabelText('全選択'));flush();
  click('一括ステータス変更');
  fireEvent.click(screen.getByRole('option',{name:'レビュー中'}));flush();
  await screen.findByText(/反映済み 1件、残り 2件/);
  expect(puts().map(row => row.body.task_id)).toEqual(['t1','t2']);
  expect(screen.queryByRole('button',{name:'再試行'})).toBeNull();
  click('一覧を更新');
  await waitFor(() => {
    expect(requests('compact')).toHaveLength(2);
    expect(requests('counts')).toHaveLength(2);
  });
  expect(puts()).toHaveLength(2);
});

test('読み取り専用とIMEで登録変更・切り取り・Deleteを起動しない',async () => {
  const {puts} = mock(url => {
    if (url.pathname === '/api/projects') return reply({projects:[{...project,owner_id:'other'}]});
  });
  await screen.findByText(one.title);
  row(one.title).focus();
  expect(screen.queryByTitle('タスク名を編集（F2）')).toBeNull();
  press(row(one.title),'F2');
  expect(screen.queryByLabelText('タスク名を編集')).toBeNull();
  press(row(one.title),'x',{ctrlKey:true});
  press(row(one.title),'Delete');
  press(row(one.title),'/',{isComposing:true});
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.contextMenu(row(one.title));flush();
  const menu = screen.getByRole('dialog',{name:'下書き の操作'});
  expect(within(menu).queryByRole('button',{name:'複製'})).toBeNull();
  expect(within(menu).queryByRole('button',{name:'削除'})).toBeNull();
  expect(puts()).toHaveLength(0);
});

test('行の空き領域でも複数選択と範囲選択ができ、右クリックで詳細に遷移しない',async () => {
  const {go,puts}=mock();
  await screen.findByText(one.title);
  const first = row(one.title).closest('[role=cell]')!;
  const last = row(three.title).closest('[role=row]')!;
  fireEvent.click(first,{metaKey:true});flush();
  expect(screen.getByLabelText(one.title+' を選択')).toBeChecked();
  fireEvent.click(last,{shiftKey:true});flush();
  for (const task of rows) expect(screen.getByLabelText(task.title+' を選択')).toBeChecked();
  expect(row(three.title)).toHaveFocus();
  fireEvent.contextMenu(first);flush();
  expect(screen.getByRole('dialog',{name:'下書き の操作'})).toBeVisible();
  expect(go).not.toHaveBeenCalled();
  expect(puts()).toHaveLength(0);
});

test('インライン追加のEscで下書きを破棄し、1件の親だけにサブタスクを作る',async () => {
  const {puts} = mock();
  await screen.findByText(one.title);
  const add = () => {
    const first = row(one.title).closest('[role="row"]') as HTMLElement;
    fireEvent.click(within(first).getByTitle('サブタスクを追加'));flush();
  };
  add();
  const input = screen.getByLabelText('サブタスク名');
  fireEvent.input(input,{target:{value:'親子関係を確認'}});flush();
  press(input,'Escape');
  expect(screen.queryByLabelText('サブタスク名')).toBeNull();
  expect(puts()).toHaveLength(0);
  add();
  fireEvent.input(screen.getByLabelText('サブタスク名'),{target:{value:'親子関係を確認'}});flush();
  click('追加');
  await waitFor(() => expect(puts()).toHaveLength(1));
  expect(puts()[0]?.body).toEqual({action:'create',payload:{title:'親子関係を確認',project_id:'p1',parent_task_id:'t1'}});
});

test('並べ替え・サブタスク化は選択とドロップ境界で分ける',async () => {
  const {puts} = mock();
  await screen.findByText(one.title);
  const source = row(one.title);
  const target = row(three.title).closest('[role="row"]') as HTMLElement;
  vi.spyOn(target,'getBoundingClientRect').mockReturnValue(new DOMRect(20,80,500,44));
  fireEvent.dragStart(source);flush();
  const event = new MouseEvent('drop',{bubbles:true,cancelable:true,clientX:40,clientY:85});
  fireEvent(target,event);flush();
  await waitFor(() => expect(puts()[0]?.body).toEqual({
    action:'update',task_id:'t1',expected_updated_at:version,changes:{},
    insert_before:{task_id:'t3',expected_updated_at:version},
  }));
});

test('案件の色は一覧の横で編集し、Escape・外側クリック・同じボタンで保存せず閉じる',async () => {
  const {calls} = mock();
  await screen.findByText(one.title);
  const opener=byButton('企画 の色を変更');
  const toggle=()=>{fireEvent.click(opener);flush();};
  toggle();
  const panel=screen.getByRole('dialog',{name:'企画 の色'});
  expect(panel).toHaveAttribute('aria-modal','false');
  expect(opener).toHaveAttribute('aria-expanded','true');
  click('#0F766E');
  press(panel,'Escape');
  expect(opener).toHaveFocus();
  expect(panel).not.toBeInTheDocument();
  toggle();
  expect(byButton('#0F766E')).toHaveAttribute('aria-pressed','false');
  fireEvent.pointerDown(document.body);flush();
  expect(opener).toHaveAttribute('aria-expanded','false');
  toggle();
  toggle();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(calls.mock.calls.some(([,init])=>init?.method==='PATCH')).toBe(false);
});

test('色は案件のメタデータのうち色だけを変更し、別の管理者設定を送らない',async () => {
  const {calls,refreshScopes} = mock((url,init) => {
    if (url.pathname === '/api/projects/p1' && init.method === 'PATCH') return reply({success:true,project});
  });
  await screen.findByText(one.title);
  click('企画 の色を変更');
  click('#0F766E');
  click('色を保存');
  await waitFor(() => expect(refreshScopes).toHaveBeenCalledOnce());
  await waitFor(() => expect(calls.mock.calls.filter(([,init]) => init?.method === 'PATCH')
    .map(([url,init]) => [url,JSON.parse(String(init?.body))])).toEqual([
      ['/api/projects/p1',{project_metadata:{color:'#0F766E'}}],
    ]));
});

test('以前の設定は所有者が別人なら読まず、他人名義の設定をサーバーへ書かない', async () => {
  localStorage.setItem('tasks-view-preferences',JSON.stringify({
    version:3,viewMode:'schedule',columns:{priority:true},ownerUserId:'another',
  }));
  const {calls} = mock();
  await screen.findByText(one.title);
  expect(byButton('工程表')).toHaveAttribute('aria-pressed','false');
  expect(screen.queryByRole('columnheader',{name:'Priority'})).toBeNull();
  expect(calls.mock.calls.some(([,init]) => init?.method === 'PATCH')).toBe(false);
});

test('繰り返しの状態変更は発生回のみに行い、タスクの状態と規則を書き換えない',async () => {
  const upcoming = '2026-12-15T09:00:00';
  const recurring = {...one,recurrence:{next_occurrence_at:upcoming}};
  const {calls,puts} = mock((url,init) => {
    if (url.pathname === '/api/tasks') return reply([recurring]);
    if (url.pathname === '/api/tasks/t1') return reply({...recurring,occurrences:[
      {id:'cancelled',source_kind:'recurrence_skip',task_id:'t1',start_at:upcoming},
      {id:'next',task_id:'t1',source_kind:'recurrence',start_at:upcoming,status:'open',updated_at:version},
    ]});
    if (url.pathname === '/api/task-occurrences/next' && init.method === 'PATCH') return reply({});
  });
  await screen.findByText(one.title);
  click('ステータス変更');
  click('レビュー中');
  await screen.findByText('「下書き」を変更しました。');
  expect(calls.mock.calls.filter(([,init]) => init?.method === 'PATCH')
    .map(([url,init]) => [url,JSON.parse(String(init?.body))])).toEqual([
      ['/api/task-occurrences/next',{status:'review'}],
    ]);
  expect(puts()).toHaveLength(0);
});

test('クリップボードの切り取りは案件切替を越え、貼り付けが成立したあとだけ解除する',async () => {
  const {puts,go} = mock(url => {
    if (url.pathname !== '/api/tasks') return;
    return url.searchParams.get('project_id') === 'p2' ? reply([{...two,project_id:'p2',project_name:other.name}]) : reply([one]);
  });
  await screen.findByText(one.title);
  row(one.title).focus();
  press(row(one.title),'x',{ctrlKey:true});
  await screen.findByText(/1件を切り取りました。貼り付け先で/);
  go('tasks',undefined,'p2');flush();
  await screen.findByText(two.title);
  row(two.title).focus();
  press(row(two.title),'v',{ctrlKey:true});
  await screen.findByText('「下書き」を移動しました。');
  expect(puts()[0]?.body).toEqual({
    action:'update',task_id:'t1',expected_updated_at:version,changes:{project_id:'p2'},
    insert_after:{task_id:'t2',expected_updated_at:two.updated_at},
  });
  expect(screen.queryByText(/切り取りました/)).toBeNull();
});

test('スペースと案件の件数を一括取得し、折り畳みと作成後の更新でも0件と取得失敗を区別する',async()=>{
  let finish!: (response:Response)=>void;
  const pending=new Promise<Response>(resolve=>{finish=resolve;});
  const longName='検証用の長いプロジェクト名'.repeat(4);
  let next:Response|undefined;
  const {requests}=mock(url=>{
    if(url.pathname==='/api/projects')return reply({projects:[project,other,{...other,id:'p3',name:longName,space_id:'s2'}]});
    if(url.pathname==='/api/spaces')return reply({spaces:[{id:'sp',name:'作業'},{id:'s2',name:'保守'}]});
  },()=>next ?? pending);
  const sidebar=within(await screen.findByRole('complementary',{name:'タスクのプロジェクト'}));
  const count=(name:string)=>sidebar.getByTitle(name).querySelector('small');
  await waitFor(()=>expect(count('作業')).toHaveTextContent('…'));
  finish(reply({projects:{p1:3},spaces:{sp:3},total:3}));
  await waitFor(()=>expect(count('作業')).toHaveTextContent('3'));
  expect(count('企画')).toHaveTextContent('3');
  expect(count('テスト')).toHaveTextContent('0');
  expect(count('保守')).toHaveTextContent('0');
  expect(count(longName)).toHaveTextContent('0');
  click('作業のプロジェクトを格納');
  expect(count('作業')).toHaveTextContent('3');
  expect(sidebar.queryByTitle('企画')).toBeNull();
  click('作業のプロジェクトを展開');
  expect(requests('counts')).toHaveLength(1);
  next=reply({projects:{p1:3,p3:1},spaces:{sp:3,s2:1},total:4});
  window.dispatchEvent(new Event('aoitalk-task-created'));flush();
  await waitFor(()=>expect(count(longName)).toHaveTextContent('1'));
  expect(count('保守')).toHaveTextContent('1');
  next=reply({detail:'失敗'},500);
  window.dispatchEvent(new Event('aoitalk-task-created'));flush();
  await waitFor(()=>expect(count('保守')).toHaveTextContent('—'));
  expect(count('テスト')).toHaveAttribute('aria-label','件数を取得できません');
});

test('未所属のまとまりは該当がある時だけ出し、配下の合計を示して見出しは開閉だけにする',async()=>{
  const {go,requests}=mock(url=>url.pathname==='/api/projects' ? reply({projects:[
    project,{...other,id:'p3',name:'野良',space_id:null},{...other,id:'p4',name:'はぐれ',space_id:undefined},
    {...other,id:'p5',name:'預かり',space_id:'hidden'},
  ]}) : undefined,()=>reply({projects:{p1:3,p3:2,p5:4},spaces:{sp:3,hidden:4},total:9}));
  const sidebar=within(await screen.findByRole('complementary',{name:'タスクのプロジェクト'}));
  const heading=await waitFor(()=>sidebar.getByTitle('未所属'));
  await waitFor(()=>expect(heading.querySelector('small')).toHaveTextContent('2'));
  expect(sidebar.getByTitle('共有').querySelector('small')).toHaveTextContent('4');
  expect(sidebar.queryByTitle('プロジェクト')).toBeNull();
  const before=requests('counts').length;
  fireEvent.click(heading);flush();
  expect(heading).toHaveAttribute('aria-expanded','false');
  expect(sidebar.queryByTitle('野良')).toBeNull();
  expect(sidebar.queryByTitle('はぐれ')).toBeNull();
  expect(sidebar.getByTitle('企画')).toBeInTheDocument();
  fireEvent.click(heading);flush();
  expect(sidebar.getByTitle('野良')).toBeInTheDocument();
  expect(go).not.toHaveBeenCalled();
  expect(requests('counts')).toHaveLength(before);
});

test('すべてのプロジェクトがスペースに入っていれば未所属を出さない',async()=>{
  mock();
  const sidebar=within(await screen.findByRole('complementary',{name:'タスクのプロジェクト'}));
  await waitFor(()=>expect(sidebar.getByTitle('企画')).toBeInTheDocument());
  expect(sidebar.queryByTitle('未所属')).toBeNull();
  expect(sidebar.queryByTitle('共有')).toBeNull();
});

test.each(['','下書き','顔連携の初期検証'])('一覧の末尾に追加欄を表示せず通常の作成画面を開く（検索 %s）',async query=>{
  const matches=rows.filter(task=>task.title.includes(query));
  const {requests}=mock(url=>url.pathname==='/api/tasks' && url.searchParams.has('search')
    ? reply(matches) : undefined,url=>url.searchParams.has('search')
      ? reply({projects:{p1:matches.length},spaces:{sp:matches.length},total:matches.length}) : undefined);
  await screen.findByText(two.title);
  if (query) {
    const field=screen.getByRole('searchbox');
    fireEvent.input(field,{target:{value:query}});
    fireEvent.submit(field.closest('form')!);flush();
    await waitFor(()=>expect(screen.queryByText(two.title)).toBeNull());
    await screen.findByText(query===one.title ? one.title : '該当するタスクはありません。');
  }
  const counts=requests('counts').at(-1)!;
  expect(counts.get('search')).toBe(query || null);
  expect(counts.get('unfinished')).toBe('true');
  expect(counts.get('hide_future')).toBe('true');
  expect(counts.get('limit')).toBe('1');
  for(const key of ['offset','project_id','space_id'])expect(counts.has(key)).toBe(false);
  await waitFor(()=>expect(screen.getByTitle('作業').querySelector('small')).toHaveTextContent(String(matches.length)));
  expect(screen.queryByRole('button',{name:/タスク名で追加/})).toBeNull();
  expect(screen.queryByLabelText('クイック追加のタスク名')).toBeNull();
  click('タスクを作成');
  const editor=within(await screen.findByRole('dialog',{name:'タスクを作成'}));
  expect(editor.getByLabelText('タスク名')).toBeEnabled();
});

test('先頭行から移動し、一覧の余白へフォーカスが外れても同じ行を操作できる', async () => {
  const {go} = mock();
  await screen.findByText(one.title);
  expect(row(one.title).tabIndex).toBe(0);
  expect(row(two.title).tabIndex).toBe(-1);
  render(() => <dialog role="menu" aria-label="アカウント操作"/>);
  press(document.body,'ArrowDown');
  expect(row(two.title)).toHaveFocus();
  row(two.title).blur();
  flush();
  expect(row(two.title).closest('[role=row]')).toHaveAttribute('data-focused','yes');
  const search = screen.getByRole('searchbox');
  search.focus();
  press(search,'Enter');
  expect(go).not.toHaveBeenCalled();
  search.blur();
  press(document.body,'Enter');
  expect(go.mock.calls.at(-1)?.[1]).toBe(two.id);
});

test('一覧の同名移動先を識別し、選択した案件名と識別子を確認する',async()=>{
  mock(url=>url.pathname==='/api/projects' ? reply({projects:[project,
    {...other,slug:'east'},{...other,id:'west-project',slug:'west'}]}) : undefined);
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false);
  await screen.findByText(one.title);
  const trigger=within(row(one.title).closest('[role=row]')!).getByRole('button',{name:'プロジェクト移動'});
  fireEvent.click(trigger);flush();
  expect(screen.getByRole('option',{name:'テスト · east · 作業'})).toBeVisible();
  fireEvent.click(screen.getByRole('option',{name:'テスト · west · 作業'}));flush();
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('「テスト · west」'));
});

test('過去日の単発・繰り返し・保留中は未完了一覧の次ページでも月表示と一致する',async()=>{
  const day='2026-12-02';
  const past={...one,id:'past',title:'過去の単発',start_at:day+'T09:00:00',end_at:day+'T10:00:00'};
  const held={...past,id:'hold',title:'過去の保留',status:'on_hold'};
  const closed={...past,id:'done',title:'同日の完了',status:'closed'};
  const future={...past,id:'later',title:'未来の開始',start_at:'2099-01-01T09:00:00',end_at:'2099-01-01T10:00:00'};
  const series={...future,id:'repeat',title:'過去の繰り返し',effective_status:'open',
    recurrence:{current_occurrence_start_at:past.start_at,current_occurrence_end_at:past.end_at},
    effective_start_at:past.start_at,effective_end_at:past.end_at};
  const undated={...one,id:'none',title:'期日なし',start_at:null,end_at:null};
  const foreign={...past,id:'outside',title:'別スペース',project_id:'outside-project'};
  const singles=[past,held,closed,series,undated].flatMap(task=>singleAppointment(task) ?? []);
  const slot={...singleAppointment(past)!,id:'slot',task_id:series.id,title:series.title,source_kind:'recurrence'};
  const agenda=indexAgenda([day],new Map(singles.map(item=>[item.task_id,item])),[slot]);
  const expected=agenda.get(day)!.filter(item=>item.status!=='closed').map(item=>item.title);
  expect(expected).toEqual([past.title,held.title,series.title]);

  const first=Array.from({length:pageSize},(_,i)=>({...undated,id:'item'+i,title:'先頭ページ'+i}));
  const {go,requests}=mock(url=>{
    if(url.pathname!=='/api/tasks' || !url.searchParams.has('project_id'))return;
    const params=url.searchParams;
    const items=[...first,past,held,series,closed,future,undated,foreign].filter(task=>
      task.project_id===params.get('project_id') &&
      (!params.has('unfinished') || task.status!=='closed') &&
      (!params.has('hide_future') || task!==future));
    const offset=Number(params.get('offset')),end=offset+Number(params.get('limit'));
    return Response.json(items.slice(offset,end),{headers:{'X-AoiTalk-Has-More':String(end<items.length)}});
  });
  await screen.findByText(one.title);
  go('tasks',undefined,project.id);flush();
  await screen.findByText('先頭ページ0');
  expect(screen.queryByText(past.title)).toBeNull();
  click('次へ');
  await screen.findByText(undated.title);
  for(const title of expected)expect(screen.getAllByText(title)).toHaveLength(1);
  for(const task of [closed,future,foreign])expect(screen.queryByText(task.title)).toBeNull();
  expect(byButton('次へ')).toBeDisabled();
  const pages=requests('compact').filter(params=>params.get('project_id')===project.id);
  expect(pages.map(params=>params.get('offset'))).toEqual(['0',String(pageSize)]);
  for(const params of pages){
    expect(Object.fromEntries(params)).toMatchObject({limit:String(pageSize),unfinished:'true',hide_future:'true'});
    for(const key of ['schedule_from','schedule_to','updated_before','due_before'])expect(params.has(key)).toBe(false);
  }
  click('前へ');
  await screen.findByText('先頭ページ0');
  expect(screen.queryByText(past.title)).toBeNull();
});

test('サブタスクは階層・ツリー線・子属性を表示し、折り畳みと再展開で切り替わる', async () => {
  const parent = {...one,id:'parent',title:'ふるさと納税',parent_task_id:null};
  const c1 = {...one,id:'c1',title:'控除上限確認',parent_task_id:'parent'};
  const g1 = {...one,id:'g1',title:'源泉徴収票確認',parent_task_id:'c1'};
  const c2 = {...one,id:'c2',title:'自治体選定',parent_task_id:'parent'};
  const c3 = {...one,id:'c3',title:'寄付申込',parent_task_id:'parent'};
  const c4 = {...one,id:'c4',title:'ワンストップ申請',parent_task_id:'parent'};
  mock(url => url.pathname === '/api/tasks' ? reply([parent,c1,g1,c2,c3,c4]) : undefined);
  await screen.findByText('ふるさと納税');
  const rowOf = (title:string) => screen.getByText(title).closest('[role="row"]')!;
  const pRow = rowOf('ふるさと納税');
  expect(pRow).toHaveAttribute('data-has-children','yes');
  expect(pRow).toHaveAttribute('data-expanded','yes');
  expect(pRow).not.toHaveAttribute('data-subtask');
  for (const title of ['控除上限確認','自治体選定','寄付申込','ワンストップ申請']) {
    const row = rowOf(title);
    expect(row).toHaveAttribute('data-subtask','yes');
    expect(row).toHaveAttribute('data-depth','1');
  }
  const c1Row = rowOf('控除上限確認');
  expect(c1Row.querySelector('[data-last="yes"]')).toBeNull();
  const g1Row = rowOf('源泉徴収票確認');
  expect(g1Row).toHaveAttribute('data-depth','2');
  expect(g1Row.querySelector('[data-line="yes"]')).not.toBeNull();
  expect(g1Row.querySelector('[data-last="yes"]')).not.toBeNull();
  expect(rowOf('ワンストップ申請').querySelector('[data-last="yes"]')).not.toBeNull();

  // 折り畳みと再展開
  click('ふるさと納税 のサブタスク');
  flush();
  expect(pRow).not.toHaveAttribute('data-expanded');
  expect(screen.queryByText('控除上限確認')).toBeNull();
  expect(screen.queryByText('源泉徴収票確認')).toBeNull();
  click('ふるさと納税 のサブタスク');
  flush();
  expect(pRow).toHaveAttribute('data-expanded','yes');
  expect(screen.getByText('控除上限確認')).toBeVisible();
  expect(screen.getByText('源泉徴収票確認')).toBeVisible();
});
