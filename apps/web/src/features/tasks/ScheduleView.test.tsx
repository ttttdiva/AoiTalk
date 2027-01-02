import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Task, Workspace } from './model';
import ScheduleView, { timeline } from './ScheduleView';

const phase = {
  id:'design', project_id:'p', name:'設計', start_on:'2026-12-16', end_on:'2026-12-20',
  updated_at:'2026-12-14T16:58:00.123456+09:00', sort_order:0,
};
const board = {project_id:'p',phases:[phase],placements:[]};
const task: Task = {
  id:'t',title:'仕様決め',priority:'high', project_id:'p', project_name:'開発',
  status:'todo',updated_at:'2026-12-14T01:00:00Z',start_at:null,end_at:null,all_day:false,tracked_seconds:120,
};
const other = {...task,id:'u',project_id:'q',title:'別案件'};
const path = '/api/projects/p/schedule';
const reply = (data:unknown,status=200) => Response.json(data,{status});
const byName = (name:string|RegExp) => screen.getByRole('button',{name});
const click = (name:string|RegExp) => { fireEvent.click(byName(name)); flush(); };
const type = (name:string,value:string) => { fireEvent.input(screen.getByLabelText(name),{target:{value}}); flush(); };
const setRange = (from:string,to:string) => {
  click(/^工程開始日を変更/);
  const fromEl = screen.getByLabelText('工程開始日');
  fireEvent.input(fromEl,{target:{value:from}}); flush();
  fireEvent.keyDown(fromEl,{key:'Enter'}); flush();
  const toEl = screen.getByLabelText('工程終了日');
  fireEvent.input(toEl,{target:{value:to}}); flush();
  fireEvent.keyDown(toEl,{key:'Enter'}); flush();
};
const select = (value:string) => { fireEvent.change(screen.getByLabelText('配置先'),{target:{value}}); flush(); };

function mount(response:(url:string,init:RequestInit)=>Promise<Response>|Response,initial='p',owner='me',rows=[task,other]) {
  const calls = vi.fn<typeof fetch>(async (url,init) => response(String(url),init ?? {}));
  vi.stubGlobal('fetch',calls);
  const open = vi.fn();
  const reload = vi.fn();
  const [project,change] = createSignal(initial);
  const ctx: Workspace = {
    user:{id:'me',username:'test',display_name:'QA',auth_source:'local',role:'user'},
    projects:['p','q'].map(id => ({id,name:'案件'+id,owner_id:owner,is_completed:false})),
    get route() { return {section:'tasks',sub:project()}; },
    online:true, registerGuard:() => () => {}, navigate:vi.fn(),refreshProjects:vi.fn(),
  };
  render(() => <ScheduleView ctx={ctx} tasks={rows} open={open} reload={reload}/>);
  return {calls,open,reload,switchTo:(id:string)=>{ change(id); flush(); }};
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('工程の位置は現地日付の両端を含め、同日でもカードの横幅を確保する', () => {
  const input = [{...phase,start_on:'2026-12-31',end_on:'2026-12-31'}];
  const layout = timeline(input,1);
  expect(layout.bounds.get('design')?.left).toBeCloseTo(1280*14/29);
  expect(layout.bounds.get('design')?.width).toBe(260);
  expect(layout.ticks.map(item => item.label)).toContain('2027/01');
});

test('未選択の状態では全案件の予定を取得しない。閲覧者は自分の対象案件だけ閲覧する', async () => {
  const result = mount(() => reply(board),'','another');
  expect(result.calls).not.toHaveBeenCalled();
  click('工程表のプロジェクト');
  fireEvent.click(screen.getByRole('option',{name:'案件p'}));flush();
  await screen.findByText('仕様決め');
  expect(screen.queryByText('別案件')).toBeNull();
  expect(byName('工程を追加')).toBeDisabled();
  expect(byName('設計を編集')).toBeDisabled();
  expect(byName('設計を削除')).toBeDisabled();
  fireEvent.click(screen.getByText('仕様決め'));
  expect(result.open).toHaveBeenCalledWith('t');
  expect(result.calls).toHaveBeenCalledTimes(1);
});

test('工程作成・版付き更新・削除はタスク本体を変更しない', async () => {
  const {artifact} = await captureArtifact(async () => {
    const written: Array<[string,string,unknown]> = [];
    mount((url,init) => {
      if (!init.method || init.method === 'GET') return reply({...board,phases:[]});
      const body = typeof init.body === 'string' ? JSON.parse(init.body) : undefined;
      written.push([init.method,url,body]);
      return reply(init.method === 'DELETE' ? {success:true} : {...phase,...body});
    });
    await screen.findByText(/工程がありません/);
    type('工程名','調査'); setRange('2026-12-19','2026-12-10');
    expect(screen.getByRole('alert')).toHaveTextContent('終了日');
    expect(written).toEqual([]);
    const toEl = screen.getByLabelText('工程終了日');
    fireEvent.input(toEl,{target:{value:'2026-12-25'}}); flush();
    fireEvent.keyDown(toEl,{key:'Enter'}); flush();
    click('工程を追加');
    await screen.findByRole('button',{name:'調査を編集'});
    click('調査を編集'); type('工程名','確認');
    click('変更を保存');
    await screen.findByRole('button',{name:'確認を削除'});
    vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    click('確認を削除');
    expect(written).toHaveLength(2);
    click('確認を削除');
    await screen.findByText(/工程がありません/);
    expect(written.map(([method,url])=>[method,url])).toEqual([
      ['POST',path],
      ['PATCH',path+'/phases/design?expected_updated_at='+encodeURIComponent(phase.updated_at)],
      ['DELETE',path+'/phases/design?expected_updated_at='+encodeURIComponent(phase.updated_at)],
    ]);
  },{scenario:'schedule-phase-mutations'});
  expectNoDiagnostics(artifact);
});

test('工程への配置・未配置へ戻す・競合・ドラッグを対象プロジェクトの配置APIだけへ送る', async () => {
  const writes:string[] = [];
  const placement = {task_id:'t',phase_id:'design',x_ratio:.2,y:60,updated_at:'v2'};
  const {calls} = mount((url,init) => {
    if (init.method === 'PUT' || init.method === 'DELETE') {
      writes.push(url);
      if (writes.length === 1) return reply({detail:'競合しています。'},409);
      return reply(init.method === 'PUT' ? placement : {success:true});
    }
    return reply(board);
  });
  await screen.findByText('仕様決め');
  click('仕様決め の配置先を選択');
  select('design');
  await screen.findByText('競合しています。');
  expect(screen.getByLabelText('配置先')).toHaveValue('');
  const unplaced = screen.getByTestId('task-schedule-unplaced');
  const lane = screen.getByTestId('schedule-phase-design');
  const transfer = {setData:vi.fn(),getData:()=>'t',effectAllowed:''};
  fireEvent.dragStart(within(unplaced).getByTestId('schedule-task-t'),{dataTransfer:transfer});
  fireEvent.drop(lane,{dataTransfer:transfer,clientX:45,clientY:30});
  flush();
  await waitFor(() => expect(screen.getByLabelText('配置先')).toBeEnabled());
  await within(lane).findByText('仕様決め');
  expect(transfer.setData).toHaveBeenCalledWith('text/task-id','t');
  select('');
  await within(unplaced).findByText('仕様決め');
  expect(writes).toEqual(['new','new','v2'].map(v=>path+'/placements/t?expected_updated_at='+v));
  expect(calls.mock.calls.some(([url])=>String(url).startsWith('/api/tasks/'))).toBe(false);
});

test('工程切替でA→B→Aの初回GETを破棄する', async () => {
  const stale = Promise.withResolvers<Response>();
  let first = true;
  const {switchTo} = mount(url => {
    if (first) { first=false; return stale.promise; }
    return url === path ? reply(board) : reply({project_id:'q',phases:[],placements:[]});
  });
  await screen.findByRole('status');
  switchTo('q');
  await screen.findByText('別案件');
  switchTo('p');
  await screen.findByText('仕様決め');
  stale.resolve(reply({...board,phases:[{...phase,name:'古い工程'}]}));
  await stale.promise;
  flush();
  expect(byName('設計を編集')).toBeVisible();
  expect(screen.queryByText('古い工程')).toBeNull();
  expect(screen.queryByText('別案件')).toBeNull();
});
test('未配置棚は大量の行をまとめて描画せず、展開後はキーボードでも末尾へ移動できる', async () => {
  const items = Array.from({length:200}, (_,i) => ({...task,id:'row'+i,title:'作業'+i}));
  const {calls} = mount(() => reply(board),'p','me',items);
  await screen.findByText('作業0');
  const shelf = within(screen.getByTestId('task-schedule-unplaced'));
  expect(shelf.getAllByTestId(/^schedule-task-/)).toHaveLength(8);
  fireEvent.click(shelf.getByRole('button',{name:/展開/}));
  flush();
  expect(shelf.getAllByTestId(/^schedule-task-/).length).toBeLessThan(20);
  fireEvent.keyDown(shelf.getByTestId('schedule-task-row0'),{key:'End'});
  await waitFor(() => expect(shelf.getByTestId('schedule-task-row199')).toHaveFocus());
  const last = shelf.getByTestId('schedule-task-row199').closest<HTMLElement>('[data-shelf-row]')!;
  expect(last.style.top).toBe(199 * 56 + 'px');
  expect(last.parentElement!.style.height).toBe(200 * 56 + 'px');
  fireEvent.keyDown(shelf.getByTestId('schedule-task-row199'),{key:'Home'});
  await waitFor(() => expect(shelf.getByTestId('schedule-task-row0')).toHaveFocus());
  expect(calls).toHaveBeenCalledTimes(1);
});

test('更新GETの応答が作成より遅くても追加した工程を失わない', async () => {
  const stale = Promise.withResolvers<Response>();
  let initial = true;
  const {calls} = mount((_url,init) => {
    if (init.method === 'POST') return reply(phase);
    if (initial) { initial=false; return reply({...board,phases:[]}); }
    return stale.promise;
  });
  await screen.findByText(/工程がありません/);
  fireEvent(document,new Event('visibilitychange'));flush();
  type('工程名','設計'); setRange(phase.start_on,phase.end_on);
  click('工程を追加');
  await screen.findByRole('button',{name:'設計を編集'});
  stale.resolve(reply({...board,phases:[]}));
  await stale.promise;
  flush();
  expect(byName('設計を編集')).toBeInTheDocument();
  expect(calls.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
});

test('A→B→A切替後に届く初回の工程作成結果を新しい画面へ反映しない', async () => {
  const stale = Promise.withResolvers<Response>();
  const {switchTo} = mount((url,init) => init.method === 'POST' ? stale.promise :
    reply({...board,project_id:url === path ? 'p' : 'q',phases:[]}));
  await screen.findByText(/工程がありません/);
  type('工程名','設計'); setRange(phase.start_on,phase.end_on);
  click('工程を追加');
  switchTo('q');
  await screen.findByText(other.title);
  switchTo('p');
  await screen.findByText(task.title);
  stale.resolve(reply(phase));
  await stale.promise;
  flush();
  expect(screen.queryByRole('button',{name:'設計を編集'})).toBeNull();
  expect(screen.getByText(/工程がありません/)).toBeVisible();
});
