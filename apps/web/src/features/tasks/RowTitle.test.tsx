import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from './index';

afterEach(()=>vi.unstubAllGlobals());
const task={id:'t1',project_id:'p',title:'資料作成',priority:'medium',updated_at:'2026-12-11T12:13:14Z',
  tags:[],status:'open',description:'',subtasks:[],comments:[],time_entries:[],assignees:[],occurrences:[]};
async function mount(conflict=false) {
  const writes:unknown[]=[];
  const navigate=vi.fn();
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (raw,init)=>{
    const path=new URL(String(raw),location.origin).pathname;
    if (path.startsWith('/api/tasks/operations/') && init?.method==='PUT') {
      const body=JSON.parse(String(init.body));
      writes.push(body);
      if (conflict) return Response.json({detail:'競合'},{status:409});
      return Response.json({committed:true,operation_id:path.split('/').at(-1),action:body.action,result:task});
    }
    if (path==='/api/tasks') return Response.json([task]);
    if (path==='/api/projects') return Response.json({projects:[{id:'p',name:'開発',owner_id:'me',is_completed:false}]});
    if (path==='/api/spaces') return Response.json({spaces:[]});
    if (path==='/api/users/me/settings') return Response.json({settings:{}});
    if (path==='/api/time-entries/active') return Response.json(null);
    return Response.json([]);
  }));
  render(()=><Screen route={{section:'tasks'}} online navigate={navigate} registerGuard={()=>()=>{}}
    user={{id:'me',username:'me',display_name:'確認',role:'user',auth_source:'local'}}/>);
  const label=await screen.findByText(task.title);
  const row=label.closest<HTMLButtonElement>('[data-task-row]')!;
  const cell=row.closest<HTMLElement>('[role=cell]')!;
  const line=cell.closest<HTMLElement>('[role=row]')!;
  return {row,label,cell,line,navigate,writes};
}
function complete(input:HTMLElement,text:string) {
  fireEvent.input(input,{target:{value:text+' /d f'}});flush();
  for (const extra of [{isComposing:true},{keyCode:229},{repeat:true}]) {
    fireEvent.keyDown(input,{key:'Tab',...extra});flush();
    expect(input).toHaveValue(text+' /d f');
  }
  fireEvent.keyDown(input,{key:'Tab'});flush();
  expect(input).toHaveValue(text+' /due Friday ');
}

test('タイトル、名前欄と他列の余白、行端を1回クリックすると同じ詳細を1回だけ開く',async()=>{
  const {row,label,cell,line,navigate,writes}=await mount();
  for (const target of [label,row,cell,line.lastElementChild!,line]) {
    navigate.mockClear();
    fireEvent.click(target,{detail:1});flush();
    expect(navigate).toHaveBeenCalledExactlyOnceWith('tasks',task.id,undefined);
    expect(screen.queryByLabelText('タスク名を編集')).toBeNull();
    expect(row).toHaveFocus();
  }
  expect(writes).toHaveLength(0);
});

test('明示的な名前編集とF2、Escの復帰先を維持し、選択・編集では詳細を開かない',async()=>{
  const {row,cell,navigate,writes}=await mount();
  fireEvent.click(cell,{ctrlKey:true});flush();
  expect(screen.getByLabelText(task.title+' を選択')).toBeChecked();
  expect(screen.queryByLabelText('タスク名を編集')).toBeNull();
  fireEvent.click(screen.getByLabelText(task.title+' を選択').closest('label')!);flush();
  expect(screen.getByLabelText(task.title+' を選択')).not.toBeChecked();
  fireEvent.click(screen.getByRole('button',{name:task.title+' の名前を編集'}).querySelector('svg')!);flush();
  const field=await screen.findByLabelText('タスク名を編集');
  fireEvent.click(field);flush();
  fireEvent.click(field.closest('form')!);flush();
  expect(field).toHaveFocus();
  expect(field).toHaveValue(task.title);
  fireEvent.keyDown(field,{key:'Escape'});flush();
  await waitFor(()=>expect(row).toHaveFocus());
  fireEvent.keyDown(row,{key:'F2'});flush();
  expect(screen.getByLabelText('タスク名を編集')).toBeVisible();
  fireEvent.keyDown(screen.getByLabelText('タスク名を編集'),{key:'Escape'});flush();
  expect(navigate).not.toHaveBeenCalled();
  expect(writes).toHaveLength(0);
});

test('明示的な名前編集で期限を補完し、元の更新版を送信。競合時は原稿を残す',async()=>{
  const {writes}=await mount(true);
  fireEvent.click(screen.getByRole('button',{name:task.title+' の名前を編集'}));flush();
  const field=await screen.findByLabelText('タスク名を編集');
  complete(field,'変更');
  fireEvent.submit(field.closest('form')!);flush();
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(writes[0]).toEqual({action:'update',task_id:task.id,expected_updated_at:task.updated_at,
    changes:{title:'変更',all_day:true,end_at:expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/)}});
  await waitFor(()=>expect(field).toBeEnabled());
  expect(field).toHaveValue('変更 /due Friday ');
});
