import { spawn } from 'node:child_process';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import contract from '../../../../../tests/fixtures/task_past_unfinished.json';
import type { Route, WorkspaceUser } from '../../platform';
import Screen from './index';

const { actor, project, space, day, queries, answers } = contract;
const user:WorkspaceUser = {id:actor,username:'reader',display_name:'Reader',role:'user',auth_source:'local'};
type Exchange = { body:unknown; more:string|null };
type RequestName = 'first'|'second'|'month'|'slots'|'counts';

// An ordinary Web-only run replays the Python-verified contract. In integration
// mode send each actual UI request through the ASGI router over private pipes.
function apiBridge(python:string) {
  const child = spawn(python,['-B','-u','-m','tests.test_task_past_unfinished','--stdio'],{
    cwd:resolve(process.cwd(),'../..'), windowsHide:true, stdio:['pipe','pipe','inherit'],
  });
  const lines = createInterface({input:child.stdout})[Symbol.asyncIterator]();
  let failure:Error|undefined;
  child.on('error',error=>{failure=error;});
  return {
    async get(path:string):Promise<Exchange> {
      child.stdin.write(path+'\n');
      const line=await lines.next();
      if (line.done) throw failure ?? new Error('Task API stopped before returning '+path);
      return JSON.parse(line.value) as Exchange;
    },
    close() {
      child.stdin.end();
      if (child.exitCode === null) child.kill();
    },
  };
}

afterEach(()=>{
  vi.unstubAllGlobals();
  localStorage.clear();
});

test('同じ案件の過去の未完了タスクをAPIの次ページと月表示で照合する',async()=>{
  const python=process.env.AOITALK_TASK_API_PYTHON;
  const api=python ? apiBridge(python) : undefined;
  const requests=new Set<RequestName>();
  const errors:unknown[]=[];
  const byId=new Map(answers.mobile.body.map(row=>[row.id,row]));
  try {
    // Warm imports and seed the in-memory DB before the UI's request deadlines.
    if(api) expect(await api.get('/api/tasks?'+new URLSearchParams(queries.counts))).toEqual(answers.counts);
    vi.stubGlobal('fetch',async(raw:RequestInfo|URL)=>{
      const url=new URL(String(raw),location.origin);
      switch(url.pathname){
        case '/api/projects': return Response.json({projects:[{id:project,space_id:space,name:'Project',owner_id:actor,is_completed:false}]});
        case '/api/spaces': return Response.json({spaces:[{id:space,name:'Space'}]});
        case '/api/users/me/settings': return Response.json({settings:{}});
      }
      const q=url.searchParams;
      const name:RequestName=url.pathname==='/api/task-occurrences'?'slots':
        q.has('counts')?'counts':q.has('schedule_from')?'month':q.get('offset')==='0'?'first':'second';
      const page=answers[name];
      const saved='ids' in page ? {body:page.ids.map(id=>byId.get(id)),more:page.more} : page;
      try {
        expect(url.pathname).toBe(name==='slots'?'/api/task-occurrences':'/api/tasks');
        expect(Object.fromEntries(q)).toEqual(queries[name]);
        const response=api ? await api.get(url.pathname+url.search) : saved;
        expect(response).toEqual(saved);
        requests.add(name);
        return Response.json(response.body,{headers:response.more===null?{}:{'X-AoiTalk-Has-More':response.more}});
      } catch (error) {
        errors.push(error);
        throw error;
      }
    });
    const [route,setRoute]=createSignal<Route>({section:'tasks',sub:project});
    render(()=><Screen route={route()} online user={user} navigate={vi.fn()} registerGuard={()=>()=>{}}/>);
    await screen.findByText('New 0');
    expect(document.querySelectorAll('[data-task-row]')).toHaveLength(40);
    expect(screen.queryByText('Past')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'次へ'}));flush();
    await screen.findByText('Undated');
    const page=answers.second.ids.map(id=>byId.get(id)!);
    expect(page.map(row=>row.title)).toEqual(['Past','Held','Series','Undated']);
    expect(document.querySelectorAll('[data-task-row]')).toHaveLength(page.length);
    for(const row of page)expect(screen.getAllByText(row.title)).toHaveLength(1);
    expect(screen.getByRole('button',{name:'次へ'})).toBeDisabled();
    setRoute({section:'calendar',id:day,sub:project});flush();
    await waitFor(()=>expect(document.querySelectorAll('[data-event]')).toHaveLength(3));
    const cell=document.getElementById('schedule-day-'+day)!.parentElement!;
    const ids=Array.from(cell.querySelectorAll('[data-event]'),button=>button.getAttribute('data-event'));
    const slots=new Map(answers.slots.body.map(slot=>[slot.id,slot.task_id]));
    expect(ids.map(id=>slots.get(id!)??id).sort()).toEqual(page.filter(row=>row.effective_end_at).map(row=>row.id).sort());
    for(const name of ['Done','Future','Other','Undated'])expect(screen.queryByText(name)).toBeNull();
    expect(requests).toEqual(new Set(['first','counts','second','month','slots']));
  } finally {
    api?.close();

  }
  if(errors.length)throw errors[0];
},180_000);
