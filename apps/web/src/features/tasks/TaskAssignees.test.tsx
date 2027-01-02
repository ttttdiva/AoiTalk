import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { TaskAssignees } from './TaskAssignees';
import { useCommand } from './data';
import type { TaskDetail, Workspace } from './model';

const agent = {id:'assignment',agent_id:'agent',task_id:'t',display_name:'実装担当',assignment_role:'owner',
  state:'active',active_from:null,active_until:null};
const external = {source:'dot',id:'worker',display_name:'外部担当'};

function setup(options:{readOnly?:boolean; manage?:boolean; malformed?:boolean; other?:boolean; lost?:boolean} = {}) {
  const ctx:Workspace = {
    route:{section:'tasks',id:'t'}, online:true, navigate:vi.fn(), registerGuard:() => () => {}, refreshProjects:vi.fn(),
    capabilities:{profile:'personal',features:{autonomous_agent_runtime:true}},
    projects:[{id:'p',owner_id:options.readOnly ? 'someone' : 'me',name:'開発',is_completed:false}],
    user:{id:'me',username:'me',display_name:'本人',role:'user',auth_source:'local'},
  };
  const task:TaskDetail & {metadata:Record<string,unknown>} = {
    id:'t',project_id:'p',project_name:'開発',title:'設計',updated_at:'2026-11-10T00:00:00Z',
    status:'todo',priority:'high',start_at:null,end_at:null,all_day:false,description:'',estimated_hours:null,
    notifications_enabled:false,reminder_offsets:[],auto_close_on_due:false,active_time_entry:null,
    subtasks:[],comments:[],time_entries:[],occurrences:[],assignees:[{user_id:'me',display_name:'本人'}],
    metadata:{unrelated:true,agent_assignees:options.malformed ? [{source:'unknown'}] : [external]},
  };
  const apply = vi.fn();
  const reload = vi.fn();
  let assigned = false;
  const fetcher = vi.fn<typeof fetch>(async path => {
    if (path === '/api/tasks/t/agent-assignees') return Response.json({
      can_manage:options.manage ?? true,task_id:options.other ? 'alien' : task.id,truncated:false,
      assignments:[{...agent,id:'future',agent_id:'future',display_name:'来月',active_from:'2099-01-01T00:00:00Z'},...(assigned ? [agent] : [])],
    });
    if (path === '/api/agents?task_candidates=true&limit=200') return Response.json({success:true,total:3,agents:[
      {id:'default',display_name:'AoiDots',state:'active',is_default_chat_agent:true},
      {id:'agent',display_name:'実装担当',state:'active'},{id:'old',display_name:'旧担当',state:'retired'},
    ]});
    if (path === '/api/agents/agent/task-assignments') {
      assigned = true;
      if (options.lost) throw new TypeError('reply lost');
      return Response.json({success:true});
    }
    if (path === '/api/agents/agent/task-assignments/assignment/revoke') {
      assigned = false;
      return Response.json({success:true});
    }
    throw new Error('Unexpected URL ' + path);
  });
  vi.stubGlobal('fetch',fetcher);
  render(() => {
    const command = useCommand(() => ctx);
    const [open,setOpen] = createSignal(false);
    return <TaskAssignees ctx={ctx} task={task} command={command} open={open()} setOpen={setOpen}
      disabled={false} apply={apply} reload={reload}><span>人間の候補</span></TaskAssignees>;
  });
  const open = () => { fireEvent.click(screen.getByTitle(options.readOnly ? '担当者を確認' : '担当者を編集')); flush(); };
  return {fetcher,apply,reload,open};
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function expandAgents() {
  fireEvent.click(screen.getByRole('button',{name:/^エージェント/}));
  flush();
}

test('開くたびにユーザーを先に表示し、エージェントの候補は展開時にだけ取得する', async () => {
  const {open,fetcher} = setup();
  open();
  expect(screen.getByText('人間の候補')).toBeVisible();
  expect(screen.getByRole('button',{name:/^エージェント/})).toHaveAttribute('aria-expanded','false');
  await waitFor(() => expect(screen.getByTitle('担当者を編集')).toHaveTextContent('外部担当'));
  expect(fetcher).toHaveBeenCalledOnce();
  expandAgents();
  await screen.findByRole('button',{name:/実装担当.*責任者にする/});
  expect(screen.queryByText('AoiDots')).toBeNull();
  fireEvent.keyDown(document,{key:'Escape'});
  flush();
  expect(screen.getByTitle('担当者を編集')).toHaveFocus();
  open();
  expect(screen.getByRole('button',{name:/^エージェント/})).toHaveAttribute('aria-expanded','false');
  expect(fetcher).toHaveBeenCalledTimes(2);
});

test('登録担当の候補・期間外・有効な担当を区別し、応答の消失後も割当を再送せず再照会する', async () => {
  const {fetcher,apply,open,reload} = setup({lost:true});
  await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  const trigger = screen.getByTitle('担当者を編集');
  expect(trigger).toHaveTextContent('本人、外部担当');
  open();
  expandAgents();
  expect(await screen.findByText(/来月.*有効期間外/)).toBeVisible();
  const assign = await screen.findByRole('button',{name:/実装担当.*責任者にする/});
  expect(screen.queryByText('旧担当')).toBeNull();
  expect(trigger).not.toHaveTextContent('実装担当');
  fireEvent.click(assign);
  await waitFor(() => expect(trigger).toHaveTextContent('本人、実装担当、外部担当'));
  expect(reload).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
  expect(fetcher).toHaveBeenCalledWith('/api/agents/agent/task-assignments',
    expect.objectContaining({method:'POST',body:JSON.stringify({task_id:'t',assignment_role:'owner'})}));
  expect(screen.queryByRole('button',{name:/実装担当.*責任者にする/})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'実装担当の責任者担当を外す'}));
  await waitFor(() => expect(trigger).not.toHaveTextContent('実装担当'));
  expect(fetcher).toHaveBeenCalledWith('/api/agents/agent/task-assignments/assignment/revoke',
    expect.objectContaining({method:'POST',body:'{}'}));
  expect(apply).not.toHaveBeenCalled();
});

test('外部担当は既存ラベルを残し担当専用のメタデータのみ更新する', async () => {
  const {open,apply,fetcher} = setup({manage:false});
  open();
  expandAgents();
  await screen.findByText(/来月.*有効期間外/);
  expect(fetcher).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText(/外部エージェントを追加/));
  fireEvent.input(screen.getByLabelText('エージェントID'),{target:{value:'next'}});
  fireEvent.input(screen.getByLabelText('表示名'),{target:{value:'追加担当'}});
  flush();
  fireEvent.click(screen.getByRole('button',{name:'担当を追加'}));
  expect(apply).toHaveBeenCalledWith({task_metadata:{agent_assignees:[external,{source:'dot',id:'next',display_name:'追加担当'}]}});
  fireEvent.click(screen.getByRole('button',{name:'外部担当を担当から外す'}));
  expect(apply).toHaveBeenLastCalledWith({task_metadata:{agent_assignees:[]}});
  fireEvent.keyDown(document,{key:'Escape'});
  flush();
  expect(screen.queryByRole('group',{name:'担当者の選択'})).toBeNull();
});

test.each([{readOnly:true},{other:true,malformed:true}])('読取専用または別タスクの割当で候補取得や更新を許さない %o', async options => {
  const {open,fetcher} = setup(options);
  open();
  expandAgents();
  if ('readOnly' in options) {
    await screen.findByText(/来月.*有効期間外/);
    expect(screen.queryByText('人間の候補')).toBeNull();
  } else await screen.findByText(/外の担当を読み取れない/);
  expect(fetcher).toHaveBeenCalledOnce();
  expect(screen.queryByLabelText('エージェントID')).toBeNull();
  expect(screen.queryByRole('button',{name:/担当を外す/})).toBeNull();
});
