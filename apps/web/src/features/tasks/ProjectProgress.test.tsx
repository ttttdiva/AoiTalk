import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Workspace } from './model';
import { ProjectProgress } from './ProjectProgress';

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function mount(id = 'p') {
  const ctx: Workspace = {
    projects:['p','q','r'].map(name => ({id:name, name, is_completed:false, owner_id:'owner', is_participating:name!=='r'})),
    online:true, route:{section:'projects', id}, refreshProjects:vi.fn(), navigate:vi.fn(), registerGuard:()=>()=>{},
  };
  render(() => <ProjectProgress project={ctx.projects.find(p=>p.id===id)!} ctx={ctx}/>);
  return ctx;
}

test('参加中のプロジェクトは全ページを集計し、終日と繰り返しは当該回の期限で判断する', async () => {
  vi.spyOn(Date,'now').mockReturnValue(Date.parse('2026-04-05T00:30:00+09:00'));
  const task = {project_id:'p',status:'open',end_at:'2026-04-04T01:00:00'};
  const fetcher = vi.fn(async (path:string) => {
    const query = new URL(path, location.origin).searchParams;
    expect([query.get('project_id'),query.has('browse_project_id')]).toEqual(['p',false]);
    expect(query.get('timing')).toBe('true');
    expect(query.get('filter_fields')).toBe('true');
    if (query.get('offset')==='0') return Response.json([
      {...task,id:'a',title:'当日の終日',all_day:true,end_at:'2026-04-05T00:00:00'},
      {...task,id:'b',title:'子',parent_task_id:'a'},
      {...task,id:'c',title:'次回待ち',effective_status:'waiting_next_occurrence'},
      {...task,id:'d',title:'完了した回',effective_status:'closed'},
      {...task,id:'e',title:'今回の期限',effective_end_at:'2026-04-05T01:00:00'},
    ], {headers:{'x-aoitalk-has-more':'true'}});
    expect(query.get('offset')).toBe('5');
    return Response.json([
      {...task,id:'f',title:'日をまたいだ終日',all_day:true},
      {...task,id:'g',title:'中止',status:'cancelled'},
      {...task,id:'h',title:'別の案件',project_id:'q',status:'closed'},
      {...task,id:'i',title:'直前',status:'closed',effective_status:'in_progress',effective_end_at:'2026-04-05T00:29:59'},
    ]);
  });
  vi.stubGlobal('fetch',fetcher);
  const ctx = mount();
  const late = await screen.findByRole('button',{name:/遅延.*2件/});
  expect(screen.getByText('親タスクの完了 1/7')).toBeVisible();
  expect(screen.queryByText('別の案件')).toBeNull();
  fireEvent.click(late); flush();
  fireEvent.click(screen.getByText('直前')); flush();
  expect(ctx.navigate).toHaveBeenCalledWith('tasks','i','p');
  expect(screen.getByText('日をまたいだ終日')).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

test('選択中の参照先は専用の読み取り範囲でのみ集計する', async () => {
  vi.stubGlobal('fetch',vi.fn(async (path:string) => Response.json(
    path.includes('browse_project_id=r') ? [{id:'t',project_id:'r',title:'参照',status:'closed'}] : []
  )));
  mount('r');
  fireEvent.click(await screen.findByRole('button',{name:/親タスク数.*1件/})); flush();
  expect(screen.getByRole('button',{name:/参照/})).toBeDisabled();
  expect(vi.mocked(fetch).mock.calls.every(([path]) => !new URL(String(path),location.origin).searchParams.has('project_id'))).toBe(true);
});

test('後続ページの取得失敗では一部だけの集計やゼロ件を表示しない', async () => {
  vi.stubGlobal('fetch',vi.fn(async (path:string) => path.includes('offset=0')
    ? Response.json([{id:'a',project_id:'p',status:'closed'}],{headers:{'x-aoitalk-has-more':'true'}})
    : Response.json({detail:'中断'},{status:500})));
  mount();
  await screen.findByRole('alert');
  expect(screen.queryByText('タスクなし')).toBeNull();
  expect(screen.queryByText(/親タスクの完了/)).toBeNull();
});
