import { EditorView } from '@codemirror/view';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route, WorkspaceUser } from '../../platform';
import { taskOperation } from './data';
import { allowed, duration, occursOn, scheduleDisplay, shiftMonth, type Occurrence, type Project, type TaskDetail } from './model';
import Screen from './index';
import { taskViewRoute } from './taskViewRoute';
import { indexAgenda } from './Calendar';

const user: WorkspaceUser = {id: 'me', username: 'me', display_name: '田中', role: 'user', auth_source: 'local'};
const project: Project = {id: 'p1', owner_id: 'me', name: '開発', is_completed: false};
if (!Range.prototype.getClientRects) Object.defineProperty(Range.prototype,'getClientRects',{configurable:true,value:()=>[]});
if (!Range.prototype.getBoundingClientRect) Object.defineProperty(Range.prototype,'getBoundingClientRect',{configurable:true,value:()=>new DOMRect()});

const task: TaskDetail = {
  id: 't1', title: '設計レビュー', description: '議題を確認', priority: 'high', project_id: project.id,
  project_name: project.name, status: 'todo', effective_status: 'waiting_next_occurrence',
  start_at: '2026-12-14T09:10:33', end_at: '2026-12-14T10:20:45', all_day: false,
  updated_at: '2026-12-13T04:05:06.123456Z', estimated_hours: 1.25, tags: [], assignees: [],
  recurrence: {next_occurrence_at:'2026-12-14T09:10:33'},
  notifications_enabled: true, reminder_offsets: [5,15], auto_close_on_due: false, subtasks: [],
  comments: [], occurrences: [], time_entries: [], active_time_entry: null,
  recurrence_rule: { rrule: 'FREQ=WEEKLY;INTERVAL=3;BYDAY=MO', timezone: 'Asia/Tokyo',
    skip_weekend: false, skip_holiday: false, skip_mode: 'shift_forward' },
};
const slot: Occurrence = {
  id: 'o1', task_id: 't1', title: task.title, project_id: 'p1', project_name: project.name,
  start_at: task.start_at, end_at: task.end_at, all_day: false, original_start_at: '2026-12-12T09:10:33',
  status: 'todo', source_kind: 'ro:20261212T091033000', is_generated: false,
};
const ok = (value: unknown, status = 200) => Response.json(value, { status });
const button = (name: string | RegExp) => screen.getByRole('button', { name });
const click = (name: string | RegExp) => {fireEvent.click(button(name)); flush();};
const change = (name: string, value: string) => {
  fireEvent.input(screen.getByLabelText(name), {target: {value}});
  flush();
};
type Stub = (url: URL, init: RequestInit) => Response | Promise<Response> | undefined;
function mount(route: Route, stub?: Stub) {
  const calls = vi.fn<typeof fetch>(async (raw, init) => {
    const url = new URL(String(raw), location.origin);
    const reply = stub?.(url, init ?? {});
    if (reply) return reply;
    switch (url.pathname) {
      case '/api/users/me/settings': return ok({settings:{}});
      case '/api/projects': return ok({projects: [project]});
      case '/api/spaces': return ok({spaces: []});
      case '/api/tasks': return ok([task]);
      case '/api/tasks/t1': return ok(task);
      case '/api/tasks/t1/attachments': return ok([]);
      case '/api/projects/p1/assignee-candidates': return ok({members: []});
      case '/api/projects/p1/tags': return ok([]);
      case '/api/task-occurrences': return ok([slot]);
      default: return ok({detail: '予期しないリクエスト ' + url.pathname}, 500);
    }
  });
  vi.stubGlobal('fetch', calls);
  const guards = new Set<() => boolean>();
  const navigate = vi.fn<(section: string, id?: string, sub?: string) => void>();
  render(() => {
    const [current, setCurrent] = createSignal(route);
    navigate.mockImplementation((section, id, sub) => {
      if ([...guards].every(g => g())) setCurrent({ section, ...(id && { id }), ...(sub && { sub }) });
    });
    return <Screen route={current()} online user={user} navigate={navigate}
      registerGuard={fn => {guards.add(fn); return () => { guards.delete(fn); };}} />;
  });
  return {calls, navigate};
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('作成・更新は操作ID付きで送信し、未変更の日時・繰り返し規則は送らない', async () => {
  const bodies: unknown[] = [];
  const {artifact} = await captureArtifact(async () => {
    let edited = task;
    mount({section:'tasks'}, (url, init) => {
      if (url.pathname === '/api/tasks/t1') return ok(edited);
      if (url.pathname.startsWith('/api/tasks/operations/')) {
        const body = JSON.parse(String(init.body));
        bodies.push(body);
        edited = {...edited, ...body.changes};
        return ok({committed: true, operation_id: url.pathname.split('/').at(-1), action: body.action, result: {id:'t1'}});
      }
    });
    await screen.findByText('次回待ち');
    fireEvent.click(document.querySelector('[data-task-row]')!);flush();
    await screen.findByRole('heading', {name: task.title});
    expect(screen.queryByRole('button',{name:'編集'})).toBeNull();
    fireEvent.click(await screen.findByTitle('タスク名を編集'));flush();
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    change('タスク名', '会議日程の確認');
    fireEvent.keyDown(screen.getByLabelText('タスク名'),{key:'Enter',ctrlKey:true});flush();
    await screen.findByRole('heading', {name: '会議日程の確認'});
    expect(bodies[0]).toEqual({action:'update', task_id:'t1', expected_updated_at:task.updated_at, changes:{title:'会議日程の確認'}});
    click('タスクを作成');
    change('タスク名', '明日の訪問');
    click('作成');
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]).toMatchObject({action:'create', payload:{title:'明日の訪問',project_id:'p1',status:'open'}});
  }, {scenario:'task-edit-and-create'});
  expectNoDiagnostics(artifact);
});

test('競合時は入力内容を維持して二重送信しない', async () => {
  const {calls} = mount({section:'tasks', id:'t1'}, url => {
    if (url.pathname.includes('/operations/')) return ok({detail:{code:'task_cas_stale'}},409);
  });
  await screen.findByRole('heading',{name:task.title});
  const editor=EditorView.findFromDOM(await screen.findByLabelText('タスクの説明'))!;
  editor.focus();
  editor.dispatch({changes:{from:0,to:editor.state.doc.length,insert:'最初の行\n未保存の詳細'}});flush();
  fireEvent.keyDown(screen.getByLabelText('タスクの説明'),{key:'Enter',ctrlKey:true});flush();
  await screen.findByText(/別の画面で更新/);
  expect(editor.state.sliceDoc()).toBe('最初の行\n未保存の詳細');
  expect(calls.mock.calls.filter(([,opts]) => opts?.method === 'PUT')).toHaveLength(1);
});

test('受理結果が不明な場合は操作IDで照合してから同じ内容を再送する', async () => {
  const requests: {url:string; body?: BodyInit | null | undefined}[] = [];
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (url, init) => {
    requests.push({url:String(url),body:init?.body});
    if (requests.length === 1) throw new TypeError('offline');
    if (!init?.body) return ok({detail:{code:'not_observed'}},404);
    return ok({committed:true, action:'create',operation_id:String(url).split('/').at(-1),result:{id:'saved'}});
  }));
  const save = taskOperation();
  const op = {action:'create' as const, payload:{title:'初回'}};
  await expect(save(op)).rejects.toMatchObject({code:'unconfirmed'});
  await expect(save({...op,payload:{title:'変更'}})).rejects.toMatchObject({code:'unconfirmed'});
  await expect(save(op)).resolves.toEqual({id:'saved'});
  expect(requests).toHaveLength(4);
  expect(new Set(requests.map(row => row.url)).size).toBe(1);
  expect(requests[0]?.body).toBe(requests[3]?.body);
});

test('閲覧者は編集・削除・AoiDots着手ができず、ACLの不正値も拒否する', async () => {
  const p: Project = {...project,owner_id:'someone', membership:{user_id:'me',role:'admin',permissions:{read:true}}};
  mount({section:'tasks',id:'t1'}, url => {
    if (url.pathname === '/api/projects') return ok({projects:[p]});
  });
  await screen.findByText('読み取り専用');
  expect(screen.queryByRole('button',{name:'編集'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'AoiDotsで着手'})).not.toBeInTheDocument();
  expect(button('タスクを作成')).toBeDisabled();
  expect(allowed({...p,membership:{user_id:'me',role:'member',permissions:{write:true,unexpected:true}}},user)).toBe(false);
});

test('カレンダーで移動済みの回を変更すると正本の初回時刻と範囲が送信される', async () => {
  let changes: unknown;
  const {artifact} = await captureArtifact(async () => {
    mount({section:'calendar',id:'2026-12-14',sub:'p1'}, (url, init) => {
      if (url.pathname === '/api/task-occurrences/o1') {
        changes = JSON.parse(String(init.body));
        return ok(slot);
      }
    });
    fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 設計レビュー/}))[0]!);
    const startBtn = await screen.findByRole('button',{name:/^Start Dateを変更 2026\/12\/14 09:10/});
    fireEvent.click(startBtn);flush();
    await screen.findByRole('button',{name:'適用'});
    change('Start Date', '2026/12/14 09:30');
    click('日程の変更範囲');
    fireEvent.click(screen.getByRole('option',{name:'この回と以降の予定'}));flush();
    click('適用');
    await waitFor(() => expect(changes).toMatchObject({mode:'future',start_at:'2026-12-14T09:30',end_at:slot.end_at,original_start_at:slot.original_start_at}));
  }, {scenario:'move-occurrence'});
  expectNoDiagnostics(artifact);
});

const second:Occurrence = {...slot,id:'o2',title:'第2回',status:'review',updated_at:'occurrence-v2',
  start_at:'2026-12-15T09:10:33',end_at:'2026-12-15T10:20:45',original_start_at:'2026-12-15T09:10:33'};
const series = {...task,effective_status:'todo',recurrence:{current_occurrence_start_at:slot.start_at},
  occurrences:[slot,second]};

async function openSecond(latest:TaskDetail=series) {
  const writes:{path:string;method:string;body:unknown}[]=[];
  const {calls} = mount({section:'calendar',id:'2026-12-15',sub:'p1'},(url,init)=>{
    if (init.method && init.method !== 'GET') {
      writes.push({path:url.pathname,method:init.method,body:JSON.parse(String(init.body))});
      return ok(second);
    }
    if(url.pathname==='/api/task-occurrences') return ok([slot,second]);
    if(url.pathname==='/api/tasks/t1') return ok(url.searchParams.has('projection') ? series : latest);
  });
  fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 第2回/}))[0]!);
  const status=await screen.findByLabelText('タスクのステータス');
  expect(status).toHaveTextContent('レビュー中');
  return {status,writes,calls};
}

test.each(['詳細','コマンド'])('カレンダーの%sで選択した第2回だけを変更し、第1回・系列には書き込まない',async mode=>{
  const {status,writes,calls}=await openSecond();
  if(mode==='コマンド') {
    fireEvent.keyDown(screen.getByRole('dialog',{name:'タスク詳細'}),{key:'/'});flush();
    change('コマンド','/status done');
    click('適用');
  } else {
    fireEvent.click(status);flush();
    fireEvent.click(screen.getByRole('option',{name:'オープン'}));flush();
  }
  await waitFor(()=>expect(writes).toEqual([{path:'/api/task-occurrences/o2',method:'PATCH',
    body:{status:mode==='コマンド'?'closed':'open'}}]));
  expect(calls.mock.calls.some(([url,init])=>url==='/api/tasks/t1' && init?.cache==='no-store')).toBe(true);
});

test.each([
  ['削除',[]],
  ['同時刻の別ID',[{...second,id:'o3'}]],
  ['別タスク',[{...second,task_id:'t2'}]],
  ['移動済み',[{...second,start_at:slot.start_at}]],
  ['更新済み',[{...second,updated_at:'other'}]],
  ['更新版なし',[{...second,updated_at:''}]],
  ['除外済み',[{...second,source_kind:'recurrence_skip'}]],
] as const)('第2回が%sなら第1回にも系列にもフォールバックしない',async (_,current)=>{
  const {status,writes}=await openSecond({...series,occurrences:[slot,...current]});
  fireEvent.click(status);flush();
  fireEvent.click(screen.getByRole('option',{name:'完了'}));flush();
  await screen.findByText(/別の画面で更新/);
  expect(writes).toHaveLength(0);
});

test('繰り返しの編集タイトルに /status を付けても系列の状態を変更しない',async()=>{
  const {writes}=await openSecond();
  fireEvent.click(await screen.findByTitle('タスク名を編集'));flush();
  change('タスク名','第2回 /status closed');
  fireEvent.keyDown(screen.getByLabelText('タスク名'),{key:'Enter'});flush();
  await screen.findByText('繰り返しの状態はステータス欄で変更してください。');
  expect(screen.getByLabelText('タスク名')).toHaveValue('第2回 /status closed');
  expect(writes).toHaveLength(0);
});

test('予定の日付境界・スキップ・スラッシュ表示を揃える', () => {
  expect(shiftMonth('2024-01-31',1)).toBe('2024-02-29');
  expect(occursOn({...slot,source_kind:'recurrence_skip'},'2026-12-14')).toBe(false);
  expect(occursOn({...slot,end_at:'2026-12-15T00:00:00'},'2026-12-15')).toBe(false);
  expect(scheduleDisplay('2026-12-14T09:10:33', false)).toBe('2026/12/14 09:10');
  expect(scheduleDisplay('2026-12-14T09:10:33', true)).toBe('2026/12/14');
});

test('時間集計はAPIの結果を表示し、明細の取得は選択したときだけ行う', async () => {
  const {artifact} = await captureArtifact(async () => {
    const {calls} = mount({section:'reports',sub:'p1'}, url => {
      if (url.pathname === '/api/reports/time') return ok({summary:{total_seconds:3650,entry_count:1,active_entries:0},
        by_project:[{key:'p1',label:'開発',seconds:3650,entries:1}],by_day:[],by_task:[],by_user:[]});
      if (url.pathname === '/api/time-entries') return ok([]);
    });
    await screen.findByRole('table');
    expect(within(screen.getByRole('table')).getByText(duration(3650))).toBeInTheDocument();
    expect(calls.mock.calls.some(([url]) => String(url).startsWith('/api/time-entries?'))).toBe(false);
    click('記録一覧');
    await screen.findByText('作業記録はありません。');
    expect(calls.mock.calls.some(([url]) => String(url).startsWith('/api/time-entries?project_id=p1'))).toBe(true);
  }, {scenario:'report-detail'});
  expectNoDiagnostics(artifact);
});

test('単発の予定は同じタスクの古い複製を除外し取得時の版で更新する', async () => {
  const single = {...task, recurrence:null, recurrence_rule:null};
  let sent: unknown;
  mount({section:'calendar',id:'2026-12-14',sub:'p1'}, (url, init) => {
    if (url.pathname === '/api/tasks') return ok([single]);
    if (url.pathname.startsWith('/api/tasks/operations/')) {
      sent = JSON.parse(String(init.body));
      return ok({committed:true, operation_id:url.pathname.split('/').at(-1), action:'update',result:{id:'t1'}});
    }
  });
  fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 設計レビュー/}))[0]!);
  const startBtn = await screen.findByRole('button',{name:/^Start Dateを変更 2026\/12\/14 09:10/});
  fireEvent.click(startBtn);flush();
  await screen.findByRole('button',{name:'適用'});
  expect(screen.queryByLabelText('日程の変更範囲')).not.toBeInTheDocument();
  change('Start Date','2026/12/14 09:25');
  click('適用');
  await waitFor(() => expect(sent).toMatchObject({
    task_id:task.id, expected_updated_at:task.updated_at, changes:{start_at:'2026-12-14T09:25'},
  }));
});

test('権限付きプロジェクトからメンバー・Docs・絞り込んだタスクへ移動できる', async () => {
  const {artifact} = await captureArtifact(async () => {
    const {calls,navigate} = mount({section:'projects',id:'p1'}, url => {
      if (url.pathname.endsWith('/members')) return ok({members:[{user_id:'me',user:{display_name:'田中'}}]});
      if (url.pathname.endsWith('/knowledge')) return ok({canonical:[{node_id:'n',title:'設計メモ'}],related:[]});
    });
    await screen.findByRole('button',{name:'メンバー'});
    click('メンバー');
    await screen.findByText('田中');
    click('Docs');
    await screen.findByText('設計メモ');
    const next = taskViewRoute({section:'projects',id:'p1'},'tasks',[project])!;
    navigate(next.section,next.id,next.sub);flush();
    await screen.findByText('次回待ち');
    expect(calls.mock.calls.some(([url])=>String(url).startsWith('/api/tasks?project_id=p1&projection=compact'))).toBe(true);
  },{scenario:'project-navigation'});
  expectNoDiagnostics(artifact);
});

test('コメントの下書きは参照タブの切替後も保持し、閲覧不可の参照先は表示しない', async () => {
  mount({section:'tasks', id:'t1'}, url => {
    if (url.pathname.endsWith('/references')) return ok([
      { id:'private',reference_type:'url',display_name:'非公開の名前',exists:false,open:{url:'https://example.org'}},
      { id:'unsafe',reference_type:'url',display_name:'不正なリンク',exists:true,open:{url:'javascript:void(0)'}},
    ]);
  });
  await screen.findByRole('heading',{name:task.title});
  fireEvent.input(screen.getByRole('textbox',{name:'コメント'}),{target:{value:'下書き'}}); flush();
  fireEvent.click(screen.getByRole('tab',{name:/参照/})); flush();
  await screen.findAllByTitle('参照先を表示できません');
  expect(screen.queryByText('非公開の名前')).not.toBeInTheDocument();
  expect(screen.queryByRole('link')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab',{name:/コメント/})); flush();
  expect(screen.getByRole('textbox',{name:'コメント'})).toHaveValue('下書き');
});

test('作業時間の開始・停止は実行中の記録IDを使う', async () => {
  let active: {id:string; task_id:string;task_title:string;started_at:string} | null = null;
  let stop: unknown;
  mount({section:'tasks', id:'t1'}, (url, init) => {
    if (url.pathname.endsWith('/time-entries/active')) return ok(active);
    if (url.pathname.endsWith('/time-entries/start')) {
      active={id:'e1',task_id:'t1',task_title:task.title,started_at:new Date().toISOString()};
      return ok(active);
    }
    if (url.pathname.endsWith('/time-entries/stop')) {
      stop=JSON.parse(String(init.body));
      active=null;
      return ok({});
    }
  });
  await screen.findByRole('heading',{name:task.title});
  fireEvent.click(screen.getByRole('tab',{name:/作業記録/})); flush();
  await waitFor(() => expect(button('計測を開始')).toBeEnabled());
  click('計測を開始');
  await waitFor(() => expect(button('計測を停止')).toBeEnabled());
  click('計測を停止');
  await waitFor(() => expect(stop).toEqual({time_entry_id:'e1'}));
});

test('表示月をまたぐ予定、深夜終了、終日、繰り返し除外、単発予定の重複を正本どおり表示する',()=>{
  const days = ['2026-12-13','2026-12-14','2026-12-15'];
  const single = {...slot,source_kind:'task',task_id:'only',id:'one'};
  const rows = [
    {...slot, task_id:'only', id:'mirror'},
    {...slot,id:'before',start_at:'2026-12-11T17:00:00',end_at:'2026-12-14T00:00:00'},
    {...slot,id:'all',all_day:true,start_at:'2026-12-13T00:00:00',end_at:'2026-12-14T00:00:00'},
    {...slot,id:'skip',source_kind:'recurrence_skip'},
    {...slot,id:'after',start_at:'2026-12-15T19:00:00',end_at:'2026-12-16T15:00:00'},
    {...slot,id:'future',start_at:'2026-12-26T19:00:00',end_at:'2026-12-26T20:00:00'},
  ];
  const result = indexAgenda(days,new Map([[single.task_id,single]]),rows);
  expect(result.get(days[0]!)?.map(row => row.id)).toEqual(['before','all']);
  expect(result.get(days[1]!)?.map(row => row.id)).toEqual(['all','one']);
  expect(result.get(days[2]!)?.map(row => row.id)).toEqual(['after']);
});

test.each(['single','future'])('予定の削除は移動前の時刻・対象版・明示した範囲だけを送る %s', async mode => {
  const version = '2026-12-01T10:00:00.123456';
  const writes: unknown[] = [];
  mount({section:'calendar',id:'2026-12-14',sub:'p1'}, (url, init) => {
    if (url.pathname === '/api/task-occurrences') return ok([{...slot,updated_at:version}]);
    if (init.method === 'POST') {
      const data = JSON.parse(String(init.body));
      writes.push([url.pathname,data]);
      return ok({...data,occurrence_id:'o1'});
    }
  });
  fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 設計レビュー/}))[0]!);
  const openCancel = async () => {
    fireEvent.click(await screen.findByLabelText('タスクのその他の操作'));flush();
    click('この予定を削除');
  };
  await openCancel();
  expect(button('削除する範囲')).toHaveTextContent('今回だけ');
  click('キャンセル');
  expect(writes).toEqual([]);
  await openCancel();
  click('削除する範囲');
  fireEvent.click(screen.getByRole('option',{name:mode==='future'?'今回以降':'今回だけ'}));
  flush();
  click(mode === 'future' ? '今回以降を削除' : '今回だけ削除');
  await waitFor(() => expect(writes).toEqual([['/api/task-occurrences/o1/cancel',{
    task_id:'t1',mode,original_start_at:slot.original_start_at,expected_updated_at:version,
  }]]));
});

test('一覧の親子展開、範囲選択、計測開始は詳細を開かず、編集中の入力を奪わない', async () => {
  const child = {...task,id:'t2',title:'子の作業',parent_task_id:task.id};
  const last = {...task,id:'t3',title:'次の作業'};
  const {calls,navigate} = mount({section:'tasks'}, (url,init) => {
    if (url.pathname === '/api/tasks') return ok([task,child,last]);
    if (url.pathname === '/api/time-entries/active') return ok(null);
    if (url.pathname === '/api/time-entries/start') return ok(JSON.parse(String(init.body)));
  });
  const parent = await screen.findByText(task.title);
  const row = parent.closest('button')!;
  row.focus();
  const press = (key:string,options:KeyboardEventInit = {}) => {
    fireEvent.keyDown(document.activeElement!,{key,...options});
    flush();
  };
  press('ArrowLeft');
  expect(screen.queryByText(child.title)).toBeNull();
  press('ArrowRight');
  expect(screen.getByText(child.title)).toBeVisible();
  press('ArrowDown',{shiftKey:true});
  press(' ',{ctrlKey:true,code:'Space'});
  expect(screen.getByLabelText(task.title + ' を選択')).toBeChecked();
  expect(screen.getByLabelText(child.title + ' を選択')).toBeChecked();
  expect(screen.getByLabelText(last.title + ' を選択')).not.toBeChecked();
  press('Escape');
  expect(screen.getByLabelText(child.title + ' を選択')).not.toBeChecked();
  press('End');
  expect(screen.getByText(last.title).closest('button')).toHaveFocus();
  press('Home',{isComposing:true});
  expect(screen.getByText(last.title).closest('button')).toHaveFocus();
  press('s',{altKey:true});
  press('s',{altKey:true,repeat:true});
  await screen.findByText('「次の作業」を計測中です。');
  expect(calls.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
  expect(navigate).not.toHaveBeenCalled();
  screen.getByRole('searchbox').focus();
  press('ArrowDown');
  expect(screen.getByRole('searchbox')).toHaveFocus();
});

test('予定はタスク画面へ遷移せず色と名称を示し、詳細が遅くてもすぐ開き、閉じた後の応答は無視する',async()=>{
  const delayed=Promise.withResolvers<Response>();
  const {navigate,calls}=mount({section:'calendar',id:'2026-12-14',sub:'p1'},url=>{
    if(url.pathname==='/api/task-occurrences')return ok([{...slot,project_color:'#178957',tags:[{id:'x',name:'会議',color:'#cd7712'}]}]);
    if(url.pathname==='/api/tasks/t1')return delayed.promise;
  });
  const card=await screen.findByRole('button',{name:/開発 · 設計レビュー.*#会議/});
  expect(card.style.getPropertyValue('--project-color')).toBe('#178957');
  expect(within(card).getByText('#会議').style.getPropertyValue('--tag-color')).toBe('#cd7712');
  fireEvent.click(card);flush();
  const pending=await screen.findByRole('dialog',{name:'タスク詳細'});
  expect(pending).toHaveAttribute('aria-busy','true');
  expect(within(pending).getByText(task.title)).toBeVisible();
  expect(within(pending).queryByRole('button',{name:'編集'})).toBeNull();
  expect(navigate).not.toHaveBeenCalled();
  fireEvent.click(within(pending).getByLabelText('タスク詳細を閉じる'));flush();
  delayed.resolve(ok(task));await delayed.promise;flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(calls.mock.calls.some(([path])=>String(path)==='/api/tasks/t1?projection=panel')).toBe(true);
});

test('編集フォームは選択した回の日時を使い、期限変更で系列や初回を書き換えない',async()=>{
  const {writes}=await openSecond();
  fireEvent.click(screen.getByRole('button',{name:/^Due Dateを変更 2026\/12\/15 10:20/}));flush();
  expect(await screen.findByLabelText('Start Date')).toHaveValue('2026/12/15 09:10');
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/15 11:30'}});flush();
  click('適用');
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({method:'PATCH',path:'/api/task-occurrences/o2',
    body:{mode:'single',original_start_at:second.original_start_at,start_at:second.start_at,end_at:'2026-12-15T11:30'}});
});

test('選択した発生回の状態だけを変更しても日程や系列を上書きしない',async()=>{
  const {status,writes}=await openSecond();
  expect(status).toHaveTextContent('レビュー中');
  fireEvent.click(status);flush();
  fireEvent.click(screen.getByRole('option',{name:'進行中'}));flush();
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(writes[0]).toEqual({method:'PATCH',path:'/api/task-occurrences/o2',body:{status:'in_progress'}});
});

test('カレンダーから開いた通常タスクは日時保存後もモーダルを閉じずに新しい日時を表示する',async()=>{
  let currentTask:TaskDetail = {...task,recurrence:null,recurrence_rule:null,occurrences:[],
    start_at:'2026-12-14T09:00:00',end_at:'2026-12-14T10:00:00',all_day:false};
  const writes:unknown[] = [];
  mount({section:'calendar',id:'2026-12-14',sub:'p1'}, (url, init) => {
    if (url.pathname === '/api/task-occurrences') return ok([]);
    if (url.pathname === '/api/tasks') return ok([currentTask]);
    if (url.pathname === '/api/tasks/t1') return ok(currentTask);
    if (url.pathname.startsWith('/api/tasks/operations/')) {
      const body = JSON.parse(String(init.body));
      writes.push(body);
      currentTask = {...currentTask,start_at:'2026-12-14T09:30:00',updated_at:'2026-12-01T10:01:00Z'};
      return ok({operation_id:url.pathname.split('/').at(-1),committed:true,action:'update',result:{id:'t1',updated_at:currentTask.updated_at}});
    }
  });
  fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 設計レビュー/}))[0]!);
  const startBtn = await screen.findByRole('button',{name:/^Start Dateを変更 2026\/12\/14 09:00/});
  fireEvent.click(startBtn);flush();
  change('Start Date','2026/12/14 09:30');
  click('適用');
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(screen.getByRole('dialog',{name:'タスク詳細'})).toBeVisible();
  expect(await screen.findByRole('button',{name:/^Start Dateを変更 2026\/12\/14 09:30/})).toBeVisible();
});

test('カレンダーから開いた繰り返しの回は単回変更後もモーダルを閉じずに移動後の日時を表示する',async()=>{
  let currentDetail:TaskDetail = series;
  const writes:unknown[] = [];
  mount({section:'calendar',id:'2026-12-15',sub:'p1'}, (url, init) => {
    if (url.pathname === '/api/task-occurrences') return ok([slot,second]);
    if (url.pathname === '/api/tasks/t1') return ok(currentDetail);
    if (url.pathname === '/api/task-occurrences/o2' && init.method === 'PATCH') {
      const body = JSON.parse(String(init.body));
      writes.push(body);
      const moved:Occurrence = {
        ...second,id:'o2-override',source_kind:'ro:20261215T091033000',
        start_at:'2026-12-15T09:10:33',end_at:'2026-12-15T11:30:00',
      };
      currentDetail = {...series,occurrences:[slot,{...second,source_kind:'recurrence_skip'},moved]};
      return ok(moved);
    }
  });
  fireEvent.click((await screen.findAllByRole('button',{name:/開発 · 第2回/}))[0]!);
  fireEvent.click(await screen.findByRole('button',{name:/^Due Dateを変更 2026\/12\/15 10:20/}));flush();
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/15 11:30'}});flush();
  click('適用');
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(screen.getByRole('dialog',{name:'タスク詳細'})).toBeVisible();
  expect(await screen.findByRole('button',{name:/^Due Dateを変更 2026\/12\/15 11:30/})).toBeVisible();
});
