import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Task, Workspace } from './model';
import { createWork } from '../work/store';
import { createFake } from '../work/fake';
import { ProjectChats, TaskChats } from './ProjectChats';
import { createTaskIndicators, IndicatorNotice, TaskIndicators } from './TaskExecution';

const ctx:Workspace = {
  route:{section:'tasks'}, online:true, navigate:vi.fn(), registerGuard:() => () => {}, refreshProjects:vi.fn(),
  capabilities:{profile:'personal',features:{autonomous_agent_runtime:true}},
  projects:[{id:'p',owner_id:'me',name:'開発',is_completed:false}],
  user:{id:'me',username:'me',display_name:'本人',role:'user',auth_source:'local'},
};
const task: Task = {
  id:'00000000-0000-4000-8000-000000000001',project_id:'p',project_name:'開発',
  title:'設計',updated_at:'2026-11-10T00:00:00Z',status:'todo',priority:'high',start_at:null,end_at:null,all_day:false,
};
const child = {...task,id:'00000000-0000-4000-8000-000000000002',parent_task_id:task.id,status:'closed'};
const chat = {id:'clip',local:false,card_id:'card',task_id:task.id,project_id:'p',title:'図面',status:'running',created_at:task.updated_at,updated_at:task.updated_at,
  members:[{handle:'Codex',state:'running',logo:''}],asks:0,unread:false,pinned:false,priority:0,line:'図面を確認中',source:'screen'} as const;
async function workspace() {
  const {api}=createFake();
  vi.spyOn(api,'chats').mockResolvedValue({chats:[{...chat,members:[...chat.members]}],more:false});
  const work=createWork('me',api);
  await work.reload();
  flush();
  return {...ctx,work};
}

afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

test('一覧内の承認待ちとチャットの状態を分離し、非参加・画面外の提案や次回待ちの子を加算しない', async () => {
  const fetcher = vi.fn<typeof fetch>(async () => {
    return Response.json({success:true,proposals:[
      {task_id:task.id,status:'pending'},{task_id:task.id,status:'approved'},
      {task_id:child.id,status:'pending'},{task_id:child.id,status:'pending'},
      {task_id:'outside',status:'pending'},
    ]});
  });
  vi.stubGlobal('fetch',fetcher);
  const personal = await workspace();
  const [enabled,setEnabled] = createSignal(true);
  const recurring = {...child,id:'00000000-0000-4000-8000-000000000003',effective_status:'waiting_next_occurrence'};
  const hidden = {...task,id:'00000000-0000-4000-8000-000000000004',project_id:'other'};
  const tasks = [task,child,recurring,hidden];
  render(() => {
    const source = createTaskIndicators(() => enabled() ? personal : {...ctx,capabilities:{profile:'enterprise',features:{}}}, () => tasks);
    return <><TaskIndicators task={task} source={source}/><IndicatorNotice source={source}/></>;
  });
  expect(await screen.findByText('進行中')).toBeVisible();
  expect(await screen.findByText('子の承認待ち 2')).toBeVisible();
  expect(screen.getByText('承認待ち 1')).toBeVisible();
  expect(screen.getByText('子 1/2')).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
  const ids = [task.id,child.id,recurring.id];
  expect(fetcher).toHaveBeenCalledWith('/api/task-proposals?task_ids=' + ids.join(','),expect.anything());
  setEnabled(false);
  flush();
  expect(screen.queryByText('進行中')).toBeNull();
  expect(screen.queryByText(/承認待ち/)).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

test('タスクの状態と最後の発言を表示し、行から仕事のチャットを開く', async () => {
  const personal = await workspace();
  const messages = vi.spyOn(personal.work.api,'messages').mockRejectedValueOnce(new Error('切断')).mockResolvedValue({
    messages:[{id:'say',handle:'Codex',kind:'say',text:'試作しました',at:task.updated_at,logo:'',by:'c',can_withdraw:false}],
    more_before:true,more_after:false,
  });
  render(() => <TaskChats ctx={personal} task={task}/>);
  expect(await screen.findByText('進行中')).toBeVisible();
  fireEvent.click(await screen.findByRole('button',{name:'再試行'}));
  fireEvent.click(await screen.findByText(/試作しました/));
  expect(messages).toHaveBeenCalledWith('clip',{limit:1});
  expect(ctx.navigate).toHaveBeenCalledWith('work','clip');
});

test('選択プロジェクトのチャットだけを表示し、会社版には出さない', async () => {
  const personal = await workspace();
  const [project,select] = createSignal('p');
  const [enabled,setEnabled] = createSignal(true);
  const projects = [...ctx.projects,{...ctx.projects[0]!,id:'other'}];
  render(() => <ProjectChats ctx={{...personal,projects,...(!enabled() && {capabilities:{profile:'enterprise',features:{}}})}} projectId={project()}/>);
  expect(await screen.findByText('図面')).toBeVisible();
  select('other');flush();
  expect(screen.queryByText('図面')).toBeNull();
  expect(screen.getByText('チャットはありません。')).toBeVisible();
  setEnabled(false);flush();
  expect(screen.queryByText('チャット')).toBeNull();
});

test('チャットだけが失敗した時は提案を残して再取得する', async () => {
  const personal = await workspace();
  vi.mocked(personal.work.api.chats).mockRejectedValueOnce(new Error('切断'));
  await personal.work.reload();
  vi.stubGlobal('fetch',vi.fn(async () => Response.json({proposals:[{task_id:task.id,status:'pending'}]})));
  render(() => {
    const source = createTaskIndicators(() => personal, () => [task]);
    return <><TaskIndicators task={task} source={source}/><IndicatorNotice source={source}/></>;
  });
  expect(await screen.findByText('承認待ち 1')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'再試行'}));
  await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
});

test('完了したチャットは一覧の表示から外し、失敗したチャットは残す', async () => {
  const personal = await workspace();
  vi.mocked(personal.work.api.chats).mockResolvedValue({more:false,chats:[
    {...chat,members:[],status:'done'},{...chat,members:[],id:'other',task_id:child.id,status:'failed'},
  ]});
  await personal.work.reload();
  vi.stubGlobal('fetch',vi.fn(async () => Response.json({proposals:[]})));
  render(() => {
    const source = createTaskIndicators(() => personal, () => [task,child]);
    return <><TaskIndicators task={task} source={source}/><TaskIndicators task={child} source={source}/></>;
  });
  expect(await screen.findByText('失敗')).toBeVisible();
  expect(screen.queryByText('完了')).toBeNull();
});

test('プロジェクトの続きを取得しても表示中の行は残し、重なるチャットは重複させない', async () => {
  const personal = await workspace();
  const first = {...chat,members:[]};
  const next = {...first,id:'previous',status:'done' as const,title:'過去の依頼'};
  vi.mocked(personal.work.api.chats)
    .mockResolvedValueOnce({more:true,chats:[first]})
    .mockResolvedValueOnce({more:true,chats:[first]})
    .mockResolvedValueOnce({more:false,chats:[next]});
  await personal.work.reload();
  render(() => <ProjectChats ctx={personal} projectId="p"/>);
  fireEvent.click(await screen.findByRole('button',{name:'さらに表示'}));
  expect(await screen.findByText('過去の依頼')).toBeVisible();
  expect(screen.getAllByText('図面')).toHaveLength(1);
  expect(personal.work.api.chats).toHaveBeenLastCalledWith({project_id:'p',before:first.updated_at});
  expect(screen.queryByText('さらに表示')).toBeNull();
});
