import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import QuickTask from '../../shell/QuickTask';
import { Tasks } from './Tasks';
import { defaultTaskProject } from './model';
import type { Workspace } from './model';

const ok = (value:unknown) => Response.json(value);
async function create(scope='p',extra:Workspace['projects']=[]) {
  const bodies:unknown[] = [];
  const recurrenceWrites:unknown[] = [];
  const caller = vi.fn<typeof fetch>(async (raw,init) => {
    const path = new URL(String(raw),location.origin).pathname;
    if (path === '/api/users/me/settings') return ok({settings:{}});
    if (path === '/api/spaces') return ok({spaces:[{id:'a',name:'社内'},{id:'b',name:'外部'}]});
    if (path === '/api/tasks') return ok([]);
    if (path.endsWith('/assignee-candidates')) return ok({members:[]});
    if (path.endsWith('/tags')) return ok([{id:'red',name:'要確認',color:'#ff0088'}]);
    if (path.endsWith('/recurrence') && init?.method === 'PUT') {
      recurrenceWrites.push(JSON.parse(String(init.body)));
      return ok({task_id:'new',rrule:'FREQ=WEEKLY;BYDAY=TU',updated_at:'v1'});
    }
    if (path.startsWith('/api/tasks/operations/')) {
      const body = JSON.parse(String(init?.body));
      bodies.push(body);
      const id = body?.payload?.parent_task_id ? 'sub-1' : 'new';
      return ok({committed:true,operation_id:path.split('/').at(-1),action:'create',result:{id}});
    }
    return Response.json({detail:path},{status:500});
  });
  vi.stubGlobal('fetch',caller);
  const ctx:Workspace = {
    user:{id:'me',username:'user',display_name:'担当者',role:'user',auth_source:'local'},
    route:{section:'tasks',sub:scope},online:true,navigate:vi.fn(),projectId:'q',
    projects:[{id:'p',name:'開発',space_id:'a',owner_id:'me',is_completed:false},
      {id:'q',name:'設計',space_id:'b',owner_id:'me',is_completed:false},...extra],
    refreshProjects:vi.fn(),registerGuard:() => () => {},
  };
  render(() => <Tasks ctx={ctx}/>);
  fireEvent.click(await screen.findByRole('button',{name:'タスクを作成'}));
  const editor = within(await screen.findByRole('dialog',{name:'タスクを作成'}));
  await waitFor(() => expect(caller.mock.calls.some(([u]) => String(u).endsWith('/tags'))).toBe(true));
  await new Promise(resolve => setTimeout(resolve, 0));
  flush();
  const title = editor.getByLabelText('タスク名');
  const input = (value:string) => { fireEvent.input(title,{target:{value}}); flush(); };
  return {ctx,caller,editor,title,bodies,recurrenceWrites,input};
}

afterEach(() => vi.unstubAllGlobals());

test('ヘッダーから作成する場合もスペース内の選択済みプロジェクトを優先する',async () => {
  const projects = ['first','selected'].map(id => ({id,name:id,space_id:'sp',owner_id:'me',is_completed:false}));
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async raw => {
    const path = new URL(String(raw),location.origin).pathname;
    if (path === '/api/projects') return ok({projects});
    if (path.endsWith('/assignee-candidates')) return ok({members:[]});
    return ok([]);
  }));
  render(() => <QuickTask projectId="selected" close={vi.fn()} screen={{
    user:{id:'me',username:'user',display_name:'担当者',role:'user',auth_source:'local'},
    route:{section:'tasks',sub:'space:sp'},online:true,navigate:vi.fn(),registerGuard:() => () => {},
  }}/>);
  expect(await screen.findByRole('button',{name:'プロジェクト'})).toHaveTextContent('selected');
});

test('一覧全体ではヘッダーの選択を優先し、範囲・権限外の作成先は使わない',async () => {
  const {ctx,editor,bodies,input} = await create('');
  expect(editor.getByRole('button',{name:'プロジェクト'})).toHaveTextContent('設計');
  expect(defaultTaskProject(ctx,'space:a')?.id).toBe('p');
  expect(defaultTaskProject(ctx,'space:b')?.id).toBe('q');
  expect(defaultTaskProject({...ctx,projects:ctx.projects.map(p=>({...p,is_completed:true}))},'')).toBeUndefined();
  expect(defaultTaskProject({...ctx,user:{...ctx.user!,id:'other'}},'')).toBeUndefined();
  input('新規タスク');
  fireEvent.click(editor.getByRole('button',{name:'作成'}));
  await waitFor(() => expect(bodies[0]).toMatchObject({payload:{project_id:'q'}}));
});

test('タイトルの複数指定を一度で作成し、一覧を維持して明示操作でのみ詳細を開く', async () => {
  const {ctx,caller,editor,bodies,input} = await create();
  input('設計案 /start 2026-12-20 /due 2026-12-21 /priority high /status wip /t 要確認');
  fireEvent.click(editor.getByRole('button',{name:'作成'}));
  const open = await screen.findByRole('button',{name:'開く'});
  expect(bodies).toEqual([{action:'create',payload:expect.objectContaining({
    title:'設計案',project_id:'p',start_at:'2026-12-20',end_at:'2026-12-21',
    all_day:true,status:'in_progress',priority:'high',tag_ids:['red'],
  })}]);
  expect(bodies[0]).not.toHaveProperty('payload.notifications_enabled');
  expect(ctx.navigate).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(caller.mock.calls.some(([url]) => String(url).includes('/api/tasks/new'))).toBe(false);
  fireEvent.click(open);
  expect(ctx.navigate).toHaveBeenCalledWith('tasks','new','p');
});

test('作成前の候補選択とEnterは下書きだけに反映し、IMEとURLを保つ', async () => {
  const {editor,title,bodies,input} = await create();
  input('https://example.org/p/1 /priority h');
  fireEvent.keyDown(title,{key:'Enter',isComposing:true});
  flush();
  expect(title).toHaveValue('https://example.org/p/1 /priority h');
  fireEvent.keyDown(title,{key:'Tab'});
  flush();
  expect(title).toHaveValue('https://example.org/p/1');
  expect(editor.getByRole('button',{name:'タスクの優先度'})).toHaveTextContent('高');
  input('https://example.org/p/1 /status w');
  fireEvent.keyDown(title,{key:'Enter'});
  flush();
  expect(title).toHaveValue('https://example.org/p/1');
  expect(editor.getByRole('button',{name:'タスクのステータス'})).toHaveTextContent('進行中');
  expect(bodies).toHaveLength(0);
  input('https://example.org/p/1 /m 設計');
  fireEvent.blur(title);
  flush();
  expect(editor.getByRole('button',{name:'プロジェクト'})).toHaveTextContent('設計');
  fireEvent.click(editor.getByRole('button',{name:'作成'}));
  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).toMatchObject({payload:{title:'https://example.org/p/1',project_id:'q',priority:'high'}});
});

test('タイトルのコマンド選択と日付キーワード補完を入力位置で行う',async () => {
  const {title,bodies,input,editor} = await create();
  input('検証 /');
  expect(editor.getAllByRole('option').filter(el=>el.hasAttribute('data-choice'))).toHaveLength(6);
  fireEvent.keyDown(title,{key:'ArrowDown'}); flush();
  fireEvent.keyDown(title,{key:'Tab'}); flush();
  expect(title).toHaveValue('検証 /start ');
  input('検証 /d tom');
  expect(editor.getByText(/Due Dateを設定 →/)).toBeVisible();
  fireEvent.keyDown(title,{key:'Tab'}); flush();
  expect(title).toHaveValue('検証 /due Tomorrow ');
  fireEvent.keyDown(title,{key:'Enter'}); flush();
  expect(title).toHaveValue('検証');
  expect(editor.getByRole('button',{name:/Due Dateを変更/})).not.toHaveAccessibleName(/未設定/);
  expect(bodies).toHaveLength(0);
});

test('同名プロジェクトは曖昧なまま確定せず、別名とスペースを使って明示選択できる',async () => {
  const {title,input,bodies,editor} = await create('p',[
    {id:'q2',name:'設計',aliases:['Design'],space_id:'a',owner_id:'me',is_completed:false},
  ]);
  input('事前準備 /m 設');
  await editor.findByRole('option',{name:/社内 \/ 設計/});
  fireEvent.keyDown(title,{key:'Enter'}); flush();
  expect(title).toHaveValue('事前準備 /m 設');
  fireEvent.keyDown(title,{key:'ArrowDown'}); flush();
  fireEvent.keyDown(title,{key:'Tab'}); flush();
  expect(editor.getByRole('button',{name:'プロジェクト'})).toHaveTextContent('設計');
  expect(editor.getByRole('button',{name:'プロジェクト'})).toHaveValue('q2');
  expect(title).toHaveValue('事前準備');
  input('事前準備 /m des');
  expect(editor.getByRole('option',{name:/Design/})).toBeVisible();
  expect(bodies).toHaveLength(0);
});

test('タグ候補は現在の色と選択状態を示し、クリックで切り替わる',async () => {
  const {title,input,bodies,editor} = await create();
  input('写真 /t ');
  const tag = editor.getByRole('option',{name:'要確認'});
  expect(tag.querySelector('i')).toHaveStyle({backgroundColor:'#ff0088'});
  fireEvent.mouseDown(tag); fireEvent.click(tag); flush();
  expect(title).toHaveValue('写真');
  input('写真 /t ');
  expect(editor.getByRole('option',{name:/要確認.*✓/})).toBeVisible();
  fireEvent.keyDown(title,{key:'Escape'}); flush();
  expect(title).toHaveValue('写真 /t ');
  expect(editor.queryByRole('listbox')).toBeNull();
  expect(bodies).toHaveLength(0);
});

test('不正な日付はタイトルと下書きを保持し、作成しない',async () => {
  const {editor,title,bodies,input} = await create();
  input('確認 /due 不明');
  fireEvent.click(editor.getByRole('button',{name:'作成'}));
  await screen.findByText('日付を確認してください。');
  expect(title).toHaveValue('確認 /due 不明');
  expect(bodies).toHaveLength(0);
});

test('作成時のリマインダーは既存タスク詳細と同じ部品で編集して反映する',async () => {
  const {editor,bodies,input} = await create();
  input('通知予定');
  fireEvent.click(editor.getByRole('button',{name:'リマインダーを編集'})); flush();
  const group = within(screen.getByRole('group',{name:'リマインダーの設定'}));
  fireEvent.click(group.getByRole('button',{name:'5分前'})); flush();
  const customInput = group.getByLabelText('通知時刻（分前）') as HTMLInputElement;
  customInput.value = '17';
  fireEvent.input(customInput,{target:{value:'17'}});
  fireEvent.submit(customInput.closest('form')!); flush();
  fireEvent.click(editor.getByRole('button',{name:'作成'}));
  await waitFor(() => expect(bodies[0]).toMatchObject({payload:{reminder_offsets:[5,17]}}));
});

test('作成属性を直接選択しても送信せず、変更した作成先と各値をまとめて保存する',async () => {
  const {editor,bodies,input} = await create();
  input('予定を立てる');
  for (const [label,name] of [
    ['プロジェクト','設計'],['タスクのステータス','進行中'],['タスクの優先度','緊急'],
  ] as const) {
    const trigger = editor.getByRole('button',{name:label});
    fireEvent.click(trigger); flush();
    fireEvent.click(editor.getByRole('option',{name:label==='プロジェクト' ? '設計 · 外部' : name})); flush();
    expect(trigger).toHaveTextContent(name);
    expect(trigger).toHaveFocus();
  }
  fireEvent.click(editor.getByRole('button',{name:'リマインダーを編集'})); flush();
  const group = within(screen.getByRole('group',{name:'リマインダーの設定'}));
  fireEvent.click(group.getByRole('button',{name:'このタスクは通知しない'})); flush();
  expect(bodies).toHaveLength(0);
  fireEvent.click(editor.getByRole('button',{name:'作成'})); flush();
  await waitFor(() => expect(bodies).toEqual([{action:'create',payload:{
    title:'予定を立てる',project_id:'q',status:'in_progress',priority:'urgent',notifications_enabled:false,
  }}]));
});

test('繰り返しとタグを既存詳細と同じ部品で設定して作成できる',async () => {
  const {editor,bodies,recurrenceWrites,input} = await create();
  input('毎週レビュー');
  fireEvent.click(editor.getByRole('button',{name:'タグを追加'})); flush();
  const tagBtn = await screen.findByRole('button',{name:'要確認'});
  fireEvent.click(tagBtn); flush();
  fireEvent.pointerDown(document.body); flush();
  fireEvent.click(editor.getByRole('button',{name:/^Start Dateを変更/})); flush();
  const startInput = screen.getByPlaceholderText('Start Date');
  fireEvent.input(startInput,{target:{value:'2026/12/15'}}); flush();
  const dueInput = screen.getByPlaceholderText('Due Date');
  fireEvent.input(dueInput,{target:{value:'2026/12/16'}}); flush();
  fireEvent.click(screen.getByRole('button',{name:'適用'})); flush();
  fireEvent.click(editor.getByRole('button',{name:/^Start Dateを変更/})); flush();
  fireEvent.click(screen.getByRole('button',{name:'繰り返しを設定'})); flush();
  await screen.findByRole('button',{name:'繰り返し頻度'});
  fireEvent.click(screen.getByRole('button',{name:'火'})); flush();
  fireEvent.click(screen.getByLabelText('祝日をスキップ（土日は含まない）')); flush();
  fireEvent.click(screen.getByRole('button',{name:'保存'})); flush();
  expect(bodies).toHaveLength(0);
  expect(editor.getByRole('button',{name:'系列の繰り返しを変更 毎週 火'})).toHaveTextContent('毎週 火');
  fireEvent.click(editor.getByRole('button',{name:'作成'})); flush();
  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).toMatchObject({action:'create',payload:{
    title:'毎週レビュー',project_id:'p',tag_ids:['red'],
    start_at:'2026-12-15',end_at:'2026-12-16',all_day:true,
    recurrence_rrule:'FREQ=WEEKLY;BYDAY=TU',
  }});
  await waitFor(() => expect(recurrenceWrites).toHaveLength(1));
  expect(recurrenceWrites[0]).toMatchObject({rrule:'FREQ=WEEKLY;BYDAY=TU',skip_holiday:true});
});

test('入力途中でキャンセルしても空タスクを作成しない',async () => {
  vi.spyOn(window,'confirm').mockReturnValue(true);
  const {editor,bodies,input} = await create();
  input('書きかけ');
  fireEvent.click(editor.getByRole('button',{name:'キャンセル'})); flush();
  expect(screen.queryByRole('dialog',{name:'タスクを作成'})).toBeNull();
  expect(bodies).toHaveLength(0);
});

test('作成画面でもサブタスクのその場追加と添付タイルが詳細と同じ形で動く',async () => {
  const {editor,bodies,input} = await create();
  input('親タスク');
  expect(editor.queryByRole('heading',{name:'説明'})).toBeNull();
  fireEvent.click(editor.getByRole('button',{name:'サブタスクを追加'})); flush();
  const subInput = editor.getByLabelText('サブタスク名');
  fireEvent.input(subInput,{target:{value:'子1'}}); flush();
  fireEvent.keyDown(subInput,{key:'Enter'}); flush();
  expect(editor.getByText('子1')).toBeVisible();
  expect(editor.getByRole('button',{name:'ファイルを添付'})).toBeVisible();
  fireEvent.click(editor.getByRole('button',{name:'作成'})); flush();
  await waitFor(() => expect(bodies).toHaveLength(2));
  expect(bodies[1]).toMatchObject({action:'create',payload:{parent_task_id:'new',title:'子1'}});
});
