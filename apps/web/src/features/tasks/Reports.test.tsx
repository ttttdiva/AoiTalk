import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../platform';
import { Calendar } from './Calendar';
import { calendarSlots, shiftAppointment } from './CalendarWeek';
import { ReportEditor, durationSeconds, editDraft } from './ReportEditor';
import { Reports, reportQuery } from './Reports';
import { daySegments, instant, placement, type ReportEntry } from './reportTime';
import { addDays, monday, today, type Occurrence, type Project, type Workspace } from './model';

const project:Project = {id:'p', name:'開発', owner_id:'usr', space_id:'s', is_completed:false};
const actor = {id:'usr',role:'user',username:'test',display_name:'テスト',auth_source:'local'};
const entry:ReportEntry = {
  id:'e',project_id:'p',project_name:'開発',task_id:'t',task_title:'設計',duration_seconds:3600,
  user_id:'usr',display_name:'テスト',username:'test',note:'確認',
  started_at:'2026-12-15T10:00:21',ended_at:'2026-12-15T11:00:21',
};
const task={id:'t',project_id:'p',project_name:'開発',title:'設計',status:'open',priority:'normal',
  start_at:'2026-12-15T10:00:00',end_at:'2026-12-15T11:00:00',all_day:false,updated_at:'version'};
const slot:Occurrence = {...task,id:'occ',task_id:'t',source_kind:'recurrence',is_generated:false};
const report={by_project:[],by_task:[],by_day:[],by_user:[],summary:{total_seconds:3600,entry_count:1,active_entries:0}};
const ok=(value:unknown)=>Response.json(value);
const button=(name:string|RegExp)=>screen.getByRole('button',{name});
const click=(name:string|RegExp)=>{fireEvent.click(button(name));flush();};
function key(el:Element,key:string,props:Record<string,unknown>={}) {
  fireEvent.keyDown(el,{key,...props});flush();
}
type Stub=(url:URL,init:RequestInit)=>Response|undefined|Promise<Response>;
function mount(page:'calendar'|'reports'|'edit'|'create',stub?:Stub,projects:Project[]=[project],edited:ReportEntry=entry) {
  const [route,setRoute] = createSignal<Route>({section:page,id:'2026-12-15',sub:'p'});
  const ctx:Workspace={projects,user:actor,registerGuard:()=>()=>{},refreshProjects:()=>{},online:true,
    get route(){return route();},projectId:'p',navigate(section,id,sub) {
      setRoute({section,...(id&&{id}),...(sub&&{sub})});
    }};
  const calls:{url:URL;method:string;body:Record<string,unknown>}[]=[];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(raw,init={})=>{
    const url=new URL(String(raw),location.origin);
    const body=init.body?JSON.parse(String(init.body)):{};
    calls.push({url,method:init.method??'GET',body});
    const result=stub?.(url,init);
    if (result) return result;
    switch(url.pathname) {
      case '/api/users/me/settings': return ok({settings:body});
      case '/api/spaces': return ok({spaces:[{id:'s',name:'開発室'}]});
      case '/api/tasks': return ok([task]);
      case '/api/tasks/t': return ok({...task,occurrences:[]});
      case '/api/task-occurrences': return ok([]);
      case '/api/reports/time': return ok(report);
      case '/api/time-entries': return ok([{...entry,started_at:monday(today())+'T10:00:00',ended_at:monday(today())+'T11:00:00'}]);
      default:return ok({});
    }
  }));
  const closed=vi.fn();
  if (page==='calendar') render(()=><Calendar ctx={ctx}/>);
  else if (page==='reports') render(()=><Reports ctx={ctx}/>);
  else render(()=><ReportEditor ctx={ctx} scope="p" draft={page==='edit'?editDraft(edited):{start:Date.parse(entry.started_at),end:Date.parse(entry.ended_at!)}}
    saved={vi.fn()} close={closed}/>);
  return {ctx,calls,closed,writes:()=>calls.filter(c=>c.method!=='GET' && !c.url.pathname.includes('/settings'))};
}
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});

test('集計範囲、日付境界、日跨ぎの計測をローカル時刻で扱う',()=>{
  const params=new URLSearchParams(reportQuery({from:'2026-12-14',to:'2026-12-20'},'space:s'));
  expect(params.get('space_id')).toBe('s');
  expect(params.get('date_from')).toBe(new Date(2026,11,14).toISOString());
  expect(params.get('date_to')).toBe(new Date(2026,11,20,23,59,59,999).toISOString());
  const evening={...entry,started_at:'2026-12-14T23:30:00',ended_at:'2026-12-15T00:00:00'};
  const overnight={...evening,id:'second',ended_at:'2026-12-15T00:20:00'};
  const before=daySegments('2026-12-14',[evening,overnight],0);
  const after=daySegments('2026-12-15',[evening,overnight],0);
  expect(before).toHaveLength(2);
  expect(before[0]).toMatchObject({columns:2,from:1410,to:1440});
  expect(after).toHaveLength(1);
  expect(after[0]).toMatchObject({columns:1,from:0,to:20,first:false,last:true});
});

test('15分スナップ、逆方向ドラッグ、終了24時、移動時の秒と開始・終了の片側変更',()=>{
  const day='2026-12-15';
  expect(instant(day,1440)).toBe(Date.parse('2026-12-16T00:00:00'));
  expect(placement({kind:'create',day,grab:1440},day,1416)).toEqual({start:instant(day,1410),end:instant(day,1440)});
  expect(placement({kind:'create',day,grab:600},day,604)).toBeUndefined();
  expect(placement({kind:'move',entry,day,grab:630},'2026-12-16',720)).toEqual({
    start:Date.parse('2026-12-16T11:30:00'),end:Date.parse('2026-12-16T12:30:00')});
  expect(placement({kind:'start',entry,day,grab:600},day,450)).toEqual({start:instant(day,450),end:Date.parse(entry.ended_at!)});
  expect(placement({kind:'end',entry,day,grab:660},day,810)).toEqual({start:Date.parse(entry.started_at),end:instant(day,810)});
  expect(durationSeconds('1:45:30')).toBe(6330);
  expect(durationSeconds('90')).toBe(5400);
  expect(durationSeconds('0:60')).toBeUndefined();
});

test('週予定では重なりを分け、終日を除き、日をまたぐ予定を日別に切り分ける',()=>{
  const adjacent={...slot,id:'second',start_at:'2026-12-15T11:00:00',end_at:'2026-12-16T01:15:00'};
  const overlap={...slot,id:'third',start_at:'2026-12-15T10:30:00'};
  const parts=calendarSlots('2026-12-15',[slot,adjacent,overlap,{...slot,all_day:true}]);
  expect(parts.map(p=>p.columns)).toEqual([2,2,1]);
  expect(parts[2]).toMatchObject({from:660,to:1440});
  expect(calendarSlots('2026-12-16',[adjacent])[0]).toMatchObject({from:0,to:75});
  expect(shiftAppointment(slot,90,false)).toMatchObject({start:'2026-12-15T11:30:00',end:'2026-12-15T12:30:00'});
  expect(shiftAppointment(slot,-90,true)).toBeUndefined();
  expect(shiftAppointment(slot,30,true)).toMatchObject({start:slot.start_at,end:'2026-12-15T11:30:00'});
});

test('左右キーは日付セル上でもカレンダーの月・週だけを移動し、上下キー・入力・変換中では動かない',async()=>{
  const {ctx}=mount('calendar');
  await screen.findByRole('button',{name:/開発 · 設計/});
  const dayBtn=button(/^2026\/12\/15 .*件$/);
  expect(dayBtn).not.toHaveAttribute('tabindex');
  dayBtn.focus();
  key(dayBtn,'ArrowUp');
  key(dayBtn,'ArrowDown');
  expect(ctx.route.id).toBe('2026-12-15');
  expect(document.activeElement).toBe(dayBtn);
  key(dayBtn,'ArrowRight');
  expect(ctx.route.id).toBe('2027-01-15');
  key(document.body,'ArrowLeft');
  expect(ctx.route.id).toBe('2026-12-15');
  click('週');
  key(document.body,'ArrowLeft');
  expect(ctx.route.id).toBe('2026-12-08');
  key(document.body,'ArrowLeft',{isComposing:true});
  key(document.body,'ArrowLeft',{keyCode:229});
  key(document.body,'ArrowRight',{altKey:true});
  key(document.body,'ArrowRight',{ctrlKey:true});
  key(document.body,'ArrowRight',{metaKey:true});
  key(document.body,'ArrowRight',{shiftKey:true});
  click(/^表示日を変更/);
  key(screen.getByLabelText('表示日'),'ArrowRight');
  key(screen.getByLabelText('表示日'),'Escape');
  expect(ctx.route.id).toBe('2026-12-08');
  key(button(/^2026\/12\/08 .*件$/),'ArrowRight');
  expect(ctx.route.id).toBe('2026-12-15');
  key(button(/^2026\/12\/15 .*件$/),'ArrowUp');
  key(button(/^2026\/12\/15 .*件$/),'ArrowDown');
  expect(ctx.route.id).toBe('2026-12-15');
});

test('月移動中は読み込み中バナーを出さず、連続移動で最終月を表示し、訪問済みの月はキャッシュで即表示する',async()=>{
  const pending=new Map<string, { resolver: ReturnType<typeof Promise.withResolvers<Response>>; signal: AbortSignal | undefined }>();
  const deferred=(key:string, signal?: AbortSignal)=>{
    const resolver=Promise.withResolvers<Response>();
    pending.set(key,{resolver,signal});
    return resolver.promise;
  };
  const febTask={...task,id:'t-feb',title:'二月の予定',start_at:'2027-02-10T10:00:00',end_at:'2027-02-10T11:00:00'};
  const janTask={...task,id:'t-jan',title:'一月の予定',start_at:'2027-01-10T10:00:00',end_at:'2027-01-10T11:00:00'};
  let holdNext=false;
  const {ctx}=mount('calendar',(url,init)=>{
    const from=url.searchParams.get('schedule_from') ?? url.searchParams.get('start_from') ?? '';
    if (holdNext && (url.pathname==='/api/tasks' || url.pathname==='/api/task-occurrences')) {
      return deferred(url.pathname+'|'+from, init?.signal ?? undefined);
    }
    if (url.pathname==='/api/tasks' && from.startsWith('2026-11')) return ok([task]);
    if (url.pathname==='/api/task-occurrences') return ok([]);
  });
  await screen.findByRole('button',{name:/開発 · 設計/});
  expect(screen.queryByText(/読み込み中/)).toBeNull();

  holdNext=true;
  key(document.body,'ArrowRight');
  expect(ctx.route.id).toBe('2027-01-15');
  expect(screen.queryByText(/読み込み中/)).toBeNull();

  // 連続で次の月へ移動しても読み込み中表示が出ず、先に送った1月の応答より2月が優先される
  click('次の月');
  expect(ctx.route.id).toBe('2027-02-15');
  expect(screen.queryByText(/読み込み中/)).toBeNull();

  const janTasksKey=[...pending.keys()].find(k=>k.startsWith('/api/tasks|2026-12'));
  const janOccKey=[...pending.keys()].find(k=>k.startsWith('/api/task-occurrences|2026-12'));
  const febTasksKey=[...pending.keys()].find(k=>k.startsWith('/api/tasks|2027-01'));
  const febOccKey=[...pending.keys()].find(k=>k.startsWith('/api/task-occurrences|2027-01'));
  expect(janTasksKey).toBeTruthy();
  expect(janOccKey).toBeTruthy();
  expect(febTasksKey).toBeTruthy();
  expect(febOccKey).toBeTruthy();
  expect(pending.get(janTasksKey!)!.signal?.aborted).toBe(true);
  expect(pending.get(janOccKey!)!.signal?.aborted).toBe(true);

  // 2月の応答を先に確定してから遅着した1月の応答を返しても、2月表示が上書きされない
  pending.get(febTasksKey!)!.resolver.resolve(ok([febTask]));
  pending.get(febOccKey!)!.resolver.resolve(ok([]));
  await screen.findByRole('button',{name:/開発 · 二月の予定/});
  pending.get(janTasksKey!)!.resolver.resolve(ok([janTask]));
  pending.get(janOccKey!)!.resolver.resolve(ok([]));
  await Promise.resolve();
  flush();
  expect(screen.getByRole('button',{name:/開発 · 二月の予定/})).toBeVisible();
  expect(screen.queryByRole('button',{name:/開発 · 一月の予定/})).toBeNull();

  // 訪問済みの12月へ戻ると、応答待ち中でもキャッシュから即座に予定が表示される
  click('前の月');
  click('前の月');
  expect(ctx.route.id).toBe('2026-12-15');
  expect(screen.queryByText(/読み込み中/)).toBeNull();
  expect(screen.getByRole('button',{name:/開発 · 設計/})).toBeVisible();
});

test('レポートの左右キーは今週を上限とし、編集中・入力中・他の期間では週を変更しない',async()=>{
  mount('reports');
  await screen.findByRole('table');
  const fromBtn=()=>button(/^集計開始日を変更/);
  const slash=(day:string)=>day.replaceAll('-','/');
  const mondayOfWeek=monday(today());
  key(document.body,'ArrowRight');
  expect(fromBtn()).toHaveTextContent(slash(mondayOfWeek));
  key(document.body,'ArrowLeft');
  expect(fromBtn()).toHaveTextContent(slash(addDays(mondayOfWeek,-7)));
  click(/^集計開始日を変更/);
  key(screen.getByLabelText('集計開始日'),'ArrowRight');
  key(screen.getByLabelText('集計開始日'),'Escape');
  expect(fromBtn()).toHaveTextContent(slash(addDays(mondayOfWeek,-7)));
  key(document.body,'ArrowRight');
  click('タイムライン');
  const block=await screen.findByRole('button',{name:/設計 · 開発/});
  fireEvent.click(block);flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('form',{name:'作業記録を編集'})).toBeVisible();
  key(document.body,'ArrowLeft');
  expect(fromBtn()).toHaveTextContent(slash(mondayOfWeek));
  click('キャンセル');
  click('今月');
  key(document.body,'ArrowLeft');
  expect(fromBtn()).toHaveTextContent(slash(today().slice(0,7)+'-01'));
});

test('タイムラインの右クリックは非モーダル。キーで元の時刻を保ち複製する',async()=>{
  const {writes}=mount('reports');
  click('タイムライン');
  const block=await screen.findByRole('button',{name:/設計 · 開発/});
  fireEvent.contextMenu(block);flush();
  const menu=screen.getByRole('dialog',{name:'作業記録の操作'});
  expect(menu).toHaveAttribute('aria-modal','false');
  key(menu,'u');
  await waitFor(()=>expect(writes()).toHaveLength(1));
  expect(writes()[0]?.url.pathname).toBe('/api/time-entries/log');
  expect(writes()[0]?.body).toMatchObject({task_id:'t',note:'確認',started_at:new Date(monday(today())+'T10:00:00').toISOString()});
});

test('他のプロジェクト参照では専用クエリだけを使い、タスク詳細でも更新操作を提供しない',async()=>{
  const {calls,writes}=mount('calendar',url=>{
    if (url.pathname==='/api/tasks') return ok([{...task,project_id:'other'}]);
    if (url.pathname==='/api/tasks/t') return ok({...task,project_id:'other',description:'共有された作業'});
  },[project,{...project,id:'other',name:'共有',is_participating:false}]);
  click('参照範囲');
  fireEvent.click(screen.getByRole('option',{name:/共有.*読み取り専用/}));flush();
  const row=await screen.findByRole('button',{name:/開発 · 設計/});
  expect(button('予定を作成')).toBeDisabled();
  fireEvent.contextMenu(row);flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  fireEvent.click(row);flush();
  expect(await screen.findByText('共有された作業')).toBeVisible();
  const reads=calls.filter(c=>c.url.searchParams.get('browse_project_id')==='other');
  expect(reads.some(c=>c.url.pathname==='/api/tasks/t')).toBe(true);
  expect(reads.every(c=>!c.url.searchParams.has('project_id') && !c.url.searchParams.has('space_id'))).toBe(true);
  expect(writes()).toHaveLength(0);
});

test('別の発生回が現在のタスクでも、右クリックした回にだけ状態を適用する',async()=>{
  const {writes}=mount('calendar',url=>{
    if (url.pathname==='/api/task-occurrences') return ok([slot]);
    if (url.pathname==='/api/tasks') return ok([]);
    if (url.pathname==='/api/tasks/t') return ok({...task,recurrence:{current_occurrence_start_at:'2026-12-01T10:00:00'}});
  });
  const row=await screen.findByRole('button',{name:/開発 · 設計/});
  fireEvent.contextMenu(row);flush();
  const menu=await screen.findByRole('dialog',{name:'設計 の操作'});
  key(menu,'s');
  key(menu,'c');
  await waitFor(()=>expect(writes()).toHaveLength(1));
  expect(writes()[0]).toMatchObject({method:'PATCH',body:{status:'closed'}});
  expect(writes()[0]?.url.pathname).toBe('/api/task-occurrences/occ');
});

test('登録済みのリモート記録は見えても編集・削除・複製を出さない',async()=>{
  const {writes}=mount('reports',url=>url.pathname==='/api/time-entries' ? ok([{...entry,source:'remote',
    started_at:monday(today())+'T10:00:00',ended_at:monday(today())+'T11:00:00'}]) : undefined);
  click('記録一覧');
  await screen.findByText('確認');
  expect(screen.queryByRole('button',{name:'編集'})).toBeNull();
  expect(screen.queryByRole('button',{name:'削除'})).toBeNull();
  click('タイムライン');
  fireEvent.contextMenu(await screen.findByRole('button',{name:/設計 · 開発/}));flush();
  expect(within(screen.getByRole('menu')).getAllByRole('menuitem')).toHaveLength(1);
  expect(writes()).toHaveLength(0);
});

test('記録編集でメモのみ変更すると秒単位の時刻を送り直さない',async()=>{
  const {writes}=mount('edit');
  fireEvent.input(screen.getByLabelText('メモ'),{target:{value:'再確認'}});
  click('記録を保存');
  await waitFor(()=>expect(writes()[0]?.body).toEqual({note:'再確認'}));
});

test('作成後に時間記録だけが失敗しても新しいタスクを二重作成しない',async()=>{
  let logs=0;
  const {writes}=mount('create',(url,init)=>{
    if (url.pathname.startsWith('/api/tasks/operations/')) return ok({
      action:'create',operation_id:url.pathname.split('/').at(-1),committed:true,result:{id:'created'},
    });
    if (url.pathname==='/api/time-entries/log' && init.method==='POST') {
      if (!logs++) return Response.json({detail:'保存失敗'},{status:503});
      return ok({});
    }
  });
  fireEvent.input(screen.getByLabelText('タスク名'),{target:{value:'新しい記録'}});flush();
  click('タスクを作成して記録');
  await screen.findByText('タスク作成済み');
  await waitFor(()=>expect(button('記録を保存')).toBeEnabled());
  click('記録を保存');
  await waitFor(()=>expect(logs).toBe(2));
  expect(writes().filter(c=>c.method==='PUT')).toHaveLength(1);
  expect(writes().at(-1)?.body).toMatchObject({task_id:'created'});
});

test('旧週間表示の期間・予定枠を復元し、読み込んだだけでは表示設定を書き込まない',async()=>{
  const {calls}=mount('reports',url=>url.pathname==='/api/users/me/settings' ? ok({settings:{reports_view:{
    active_view:'timeline',period:'this_week',show_schedule_frames:true,week_offset:-2,
  }}}):undefined);
  await screen.findByRole('region',{name:'週間タイムライン'});
  const first=addDays(monday(today()),-14);
  expect(button(/^集計開始日を変更/)).toHaveTextContent(first.replaceAll('-','/'));
  expect(screen.getByLabelText('予定時間の枠を表示')).toBeChecked();
  await waitFor(()=>expect(calls.some(c=>c.url.searchParams.get('schedule_from')===first+'T00:00:00')).toBe(true));
  expect(calls.every(c=>c.method==='GET')).toBe(true);
});

test('右クリックMから記録ではなく関連タスクのプロジェクトを更新し、元の版を照合する',async()=>{
  const {writes}=mount('reports',(url,init)=>url.pathname.startsWith('/api/tasks/operations/') && init.method==='PUT' ?
    ok({operation_id:url.pathname.split('/').at(-1),action:'update',committed:true,result:{id:'t'}}) : undefined,
    [project,{...project,id:'q',name:'移動先'}]);
  click('タイムライン');
  const block=await screen.findByRole('button',{name:/設計 · 開発/});
  key(block,'F10',{shiftKey:true});
  key(screen.getByRole('menu'),'m');
  const button=await screen.findByRole('button',{name:'タスクを移動'});
  expect(button).toBeDisabled();
  click('移動先のプロジェクト');
  fireEvent.click(screen.getByRole('option',{name:/^移動先/}));flush();
  await waitFor(()=>expect(button).toBeEnabled());
  fireEvent.click(button);flush();
  await waitFor(()=>expect(writes()).toHaveLength(1));
  expect(writes()[0]?.body).toEqual({action:'update',task_id:'t',expected_updated_at:'version',changes:{project_id:'q'}});
});

test('週間タイムラインで別プロジェクトの参照は一覧と集計を同じ範囲に絞り、編集導線を提供しない',async()=>{
  const {calls,writes}=mount('reports',undefined,[project,{...project,id:'other',name:'共有',is_participating:false}]);
  await screen.findByRole('table');
  click('参照範囲');
  fireEvent.click(screen.getByRole('option',{name:/共有.*読み取り専用/}));flush();
  click('タイムライン');
  const row=await screen.findByRole('button',{name:/設計 · 開発/});
  const scoped=calls.filter(c=>c.url.searchParams.get('browse_project_id')==='other');
  expect(scoped.some(c=>c.url.pathname==='/api/time-entries')).toBe(true);
  expect(scoped.some(c=>c.url.pathname==='/api/reports/time')).toBe(true);
  expect(screen.queryByRole('button',{name:'作業時間を記録'})).toBeNull();
  fireEvent.contextMenu(row);flush();
  expect(within(screen.getByRole('menu')).getAllByRole('menuitem')).toHaveLength(1);
  expect(writes()).toHaveLength(0);
});

test('週表示は保存日よりURLの日付を優先し、参照者に移動・時間指定作成を提供しない',async()=>{
  const {writes}=mount('calendar',url=>url.pathname==='/api/users/me/settings' ?
    ok({settings:{calendar_view:{current_view:'timeGridWeek',current_date:'2026-12-08'}}}) : undefined,
    [{...project,owner_id:'other'}]);
  const grid=await screen.findByRole('region',{name:'週の時間割'});
  const card=await within(grid).findByRole('button',{name:/開発 · 設計/});
  expect(card).not.toHaveAttribute('aria-haspopup');
  expect(card).toHaveAttribute('draggable','false');
  expect(within(grid).getByRole('button',{name:'2026/12/15 時間指定の予定を作成'})).toBeDisabled();
  fireEvent.contextMenu(card);flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(writes()).toHaveLength(0);
});

test('複数行の記録を時刻だけ変更するとメモを送信しない',async()=>{
  const {writes}=mount('edit',undefined,[project],{...entry,note:'  一行目\r\n二行目  '});
  expect(screen.getByLabelText('メモ')).toHaveValue('  一行目\n二行目  ');
  click(/^作業終了を変更/);
  const endEl=screen.getByLabelText('作業終了');
  fireEvent.input(endEl,{target:{value:'2026-12-15T12:00:21'}});flush();
  key(endEl,'Enter');
  click('記録を保存');
  await waitFor(()=>expect(writes()[0]?.body).toEqual({ended_at:new Date('2026-12-15T12:00:21').toISOString()}));
});

test('記録のメモの前後空白と改行を維持する',async()=>{
  const {writes}=mount('edit');
  fireEvent.input(screen.getByLabelText('メモ'),{target:{value:'  引継ぎ\n次回  '}});
  click('記録を保存');
  await waitFor(()=>expect(writes()[0]?.body).toEqual({note:'  引継ぎ\n次回  '}));
});

test('メモの変換中と改行では保存せず、Enterでメモだけを確定する',async()=>{
  const {writes}=mount('edit');
  const memo=screen.getByLabelText('メモ');
  fireEvent.input(memo,{target:{value:'修正済み'}});
  for(const extra of [{shiftKey:true},{isComposing:true},{repeat:true},{keyCode:229}])
    fireEvent.keyDown(memo,{key:'Enter',...extra});
  flush();
  expect(writes()).toHaveLength(0);
  fireEvent.keyDown(memo,{key:'Enter'});flush();
  await waitFor(()=>expect(writes()[0]?.body).toEqual({note:'修正済み'}));
});

test('期間見出しから週の開始曜日を2クリックで変更し、Escで見出しに戻る',async()=>{
  const {calls}=mount('calendar');
  await screen.findByRole('button',{name:/開発 · 設計/});
  const title=screen.getByLabelText('日付・表示設定 2026年12月');
  fireEvent.click(title);flush();
  await screen.findByRole('group',{name:'月から日付を選択'});
  expect(button('日曜')).toHaveAttribute('aria-pressed','true');
  click('月曜');
  expect(button('月曜')).toHaveAttribute('aria-pressed','true');
  await waitFor(()=>expect(calls.some(c=>c.method==='PATCH' &&
    (c.body.calendar_view as {start_monday?:boolean})?.start_monday)).toBe(true));
  key(button('月曜'),'Escape');
  expect(title).toHaveFocus();
  await waitFor(()=>expect(screen.queryByRole('group',{name:'月から日付を選択'})).toBeNull());
  click('リスト');
  click('リストの期間');
  fireEvent.click(screen.getByRole('option',{name:'月単位'}));flush();
  expect(button('リストの期間')).toHaveTextContent('月単位');
});
