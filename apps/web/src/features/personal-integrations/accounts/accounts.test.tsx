import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { sessionExpired, type ScreenProps, type WorkspaceUser } from '../../../platform';
import type { TaskDetail, Workspace } from '../../tasks/model';
import ConnectedAccounts, {AccountService} from '../ConnectedAccounts';
import { authorization } from '../oauth';
import { relayDriveReturn } from '../drive-return';
import TaskCalendar from './TaskCalendar';
import { eventTemplate, eventLink } from './task-event';

const user:WorkspaceUser = {id:'owner-a',username:'a',display_name:'本人',role:'user',auth_source:'local'};
const calendar = {
  configured:true,connected:true,email:'calendar@example.invalid',calendar_id:'primary',
  default_action:'create_event',default_event_reminder_minutes:10,
};
const app = (sub='calendar'):ScreenProps => ({
  user,capabilities:{profile:'personal',features:{}},route:{section:'settings',id:'connections',sub},
  online:true,navigate:vi.fn(),registerGuard:()=>()=>{},
});
const task:TaskDetail = {
  id:'task',title:'見積もりを確認',priority:'medium',project_id:'prj',project_name:'取引先',
  status:'todo',updated_at:'2026-12-10T10:00:00',all_day:false,
  start_at:'2026-12-13T12:00:00',end_at:'2026-12-13T13:45:00',description:'秘密の資料',estimated_hours:null,
  reminder_offsets:[10],notifications_enabled:true,auto_close_on_due:false,
  comments:[],subtasks:[],time_entries:[],occurrences:[],active_time_entry:null,
};

const reply=(data:unknown,status=200)=>Response.json(data,{status});
type Handle=(path:string,method:string,body:unknown)=>Response|Promise<Response>|undefined;
function api(handler:Handle, current=()=>user.id) {
  const calls:string[]=[];
  const fetchData=vi.fn<typeof fetch>(async(raw,options)=>{
    const path=new URL(String(raw),location.origin).pathname;
    const method=options?.method || 'GET';
    const body=typeof options?.body==='string'?JSON.parse(options.body):undefined;
    calls.push(method+' '+path);
    expect(options?.credentials).toBe('same-origin');
    if (path==='/at/api/v2/session') return reply({authenticated:true,user:{id:current()}});
    return handler(path,method,body) ?? reply({detail:'no fixture'},500);
  });
  vi.stubGlobal('fetch',fetchData);
  return calls;
}
const button=(name:string)=>screen.getByRole('button',{name});
async function click(name:string) {
  await waitFor(()=>expect(button(name)).toBeEnabled());
  fireEvent.click(button(name));flush();
}
function oauthUrl(callback:string,base='https://accounts.google.com/o/oauth2/v2/auth') {
  const query=new URLSearchParams({client_id:'checked-client',response_type:'code',state:'health-drive.example',redirect_uri:callback});
  return base+'?'+query;
}
function popup() {
  const child = {closed:false,location:{replace:vi.fn()},close:vi.fn()};
  vi.spyOn(window,'open').mockReturnValue(child as unknown as Window);
  return child;
}
function send(source:unknown,origin:string,success:boolean) {
  const event=new MessageEvent('message',{origin,data:{source:'aoitalk-google-calendar',success,email:'untrusted@example.invalid'}});
  Object.defineProperty(event,'source',{value:source});
  window.dispatchEvent(event);
  flush();
}

beforeEach(()=>{history.replaceState(null,'','/at/#/settings/connections/calendar');});
afterEach(()=>{
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null,'','/');
});

test('OAuth destinations require an exact provider, redirect origin, path and one state',()=>{
  const origin=location.origin;
  const callback=origin+'/at/api/google-calendar/oauth/callback';
  expect(authorization('calendar',oauthUrl(callback)).origin).toBe(origin);
  expect(authorization('drive',oauthUrl(callback)).origin).toBe(origin);
  const webex=oauthUrl(origin+'/at/api/webex/oauth/callback','https://webexapis.com/v1/authorize');
  expect(authorization('webex',webex,origin).origin).toBe(origin);
  expect(()=>authorization('webex',webex,'https://attacker.invalid')).toThrow();
  for(const url of [
    oauthUrl('https://attacker.invalid/at/api/google-calendar/oauth/callback'),
    oauthUrl(origin+'/api/google-calendar/oauth/callback'),oauthUrl(callback+'?target=elsewhere'),
    oauthUrl(callback,'https://accounts.google.com.evil.invalid/o/oauth2/v2/auth'),
    oauthUrl(callback,'https://name@accounts.google.com/o/oauth2/v2/auth'),
    oauthUrl(callback,'javascript:alert(1)'),oauthUrl(callback)+'&state=other',oauthUrl(callback)+'#code=other',
  ]) expect(()=>authorization('calendar',url)).toThrow();
});

test('the Drive return removes credentials before routing and does not complete without its original popup',()=>{
  const fetcher=vi.fn();vi.stubGlobal('fetch',fetcher);
  history.replaceState(null,'','/at/settings?health_drive=complete#state=health-drive.hidden&code=private&error=');
  expect(relayDriveReturn()).toBe(false);
  expect(location.hash).toBe('#/settings/connections/drive');
  expect(location.href).not.toMatch(/hidden|private|health_drive/);
  expect(fetcher).not.toHaveBeenCalled();
});

test('calendar drafts preserve wall times and exclude private details by default',()=>{
  const draft=new URL(eventTemplate(task,false)!);
  expect(draft.searchParams.get('dates')).toBe('20261213T120000/20261213T134500');
  expect(draft.searchParams.get('ctz')).toBe('Asia/Tokyo');
  expect(draft.searchParams.has('details')).toBe(false);
  expect(new URL(eventTemplate(task,true)!).searchParams.get('details')).toContain(task.description);
  const nextYear = {...task,start_at:null,end_at:'2026-12-31',all_day:true};
  expect(new URL(eventTemplate(nextYear,false)!).searchParams.get('dates')).toBe('20261231/20270101');
  expect(eventTemplate({...nextYear,end_at:null},false)).toBeUndefined();
  expect(eventTemplate({...nextYear,end_at:'2026-02-31'},false)).toBeUndefined();
  expect(eventLink('https://calendar.google.com/calendar/event?eid=ok')).toBeDefined();
  for(const url of ['javascript:alert(1)','https://calendar.google.com.attacker.invalid/calendar/event',
      'https://user@calendar.google.com/calendar/event','https://www.google.com/url?q=other']) expect(eventLink(url)).toBeUndefined();
});

test('non-personal or unauthenticated screens issue no provider requests',()=>{
  const calls=api(()=>undefined);
  const fixture=app();
  fixture.capabilities={profile:'enterprise',features:{}};
  render(()=> <ConnectedAccounts screen={fixture}/>);
  const {user:_user,...anonymous}=app();
  render(()=> <ConnectedAccounts screen={anonymous}/>);
  expect(calls).toEqual([]);
  expect(screen.queryByRole('button',{name:'Google Drive'})).not.toBeInTheDocument();
});

const personal = test.skipIf(import.meta.env.VITE_AOITALK_PROFILE === 'enterprise');

personal('calendar changes are conditional on the same authenticated owner',async()=>{
  let actor=user.id;
  const calls=api((_path,method)=>method==='GET'?reply(calendar):undefined,()=>actor);
  render(()=> <AccountService service="calendar" screen={app()}/>);
  await screen.findByText(/calendar@example.invalid/);
  await waitFor(()=>expect(screen.getByLabelText('既定の通知（分前）')).toBeEnabled());
  fireEvent.input(screen.getByLabelText('既定の通知（分前）'),{target:{value:'5'}});flush();
  actor='different';
  fireEvent.blur(screen.getByLabelText('既定の通知（分前）'));
  await waitFor(()=>expect(screen.queryByText(/calendar@example.invalid/)).not.toBeInTheDocument());
  expect(calls.some(item=>item.startsWith('PATCH'))).toBe(false);
});

personal('calendar callback only wakes the current owner after origin and source match',async()=>{
  const child=popup();
  let reads=0;
  api(path=>{
    if (path.endsWith('/settings')) return reply({...calendar,connected:++reads>1});
    if (path.endsWith('/connect')) return reply({authorization_url:oauthUrl(location.origin+'/at/api/google-calendar/oauth/callback')});
  });
  render(()=> <AccountService service="calendar" screen={app()}/>);
  await click('Google カレンダーに接続');
  await waitFor(()=>expect(child.location.replace).toHaveBeenCalledOnce());
  send({},location.origin,true);
  send(child,'https://elsewhere.invalid',true);
  expect(child.close).not.toHaveBeenCalled();expect(reads).toBe(1);
  send(child,location.origin,true);
  await screen.findByText('接続を確認しました。');
  expect(reads).toBe(2);
  expect(screen.getByText(/calendar@example.invalid/)).toBeInTheDocument();
  expect(screen.queryByText(/untrusted/)).not.toBeInTheDocument();
  expect(child.close).toHaveBeenCalledOnce();
});

personal('logout closes pending OAuth and ignores a late provider signal',async()=>{
  const child=popup();
  const calls=api(path=>path.endsWith('/connect') ?
    reply({authorization_url:oauthUrl(location.origin+'/at/api/google-calendar/oauth/callback')}):reply(calendar));
  render(()=> <AccountService service="calendar" screen={app()}/>);
  await screen.findByText(/calendar@example.invalid/);
  await click('再接続');
  await waitFor(()=>expect(child.location.replace).toHaveBeenCalledOnce());
  window.dispatchEvent(new Event(sessionExpired));flush();
  send(child,location.origin,true);
  await waitFor(()=>expect(child.close).toHaveBeenCalledOnce());
  expect(screen.queryByText(/calendar@example.invalid/)).not.toBeInTheDocument();
  expect(calls.filter(row=>row.endsWith('/settings'))).toHaveLength(1);
});

personal('switching accounts aborts a pending read without exposing an old email',async()=>{
  let release!:(response:Response)=>void;
  const [actor,setActor]=createSignal('first');
  const delayed=new Promise<Response>(done=>{release=done;});
  let reads=0;
  let current='first';
  api(()=>++reads===1?delayed:reply({...calendar,email:'new@example.invalid'}),()=>current);
  render(()=> <AccountService service="calendar" screen={{...app(),user:{...user,id:actor()}}}/>);
  await waitFor(()=>expect(reads).toBe(1));
  current='second';setActor(current);flush();
  await screen.findByText(/new@example.invalid/);
  release(reply(calendar));await delayed;flush();
  expect(screen.queryByText(/calendar@example.invalid/)).not.toBeInTheDocument();
});

personal('Webex selection is explicit and bounded and writes only the chosen room IDs',async()=>{
  const rooms=[{id:'1',title:'社内'},{id:'2',title:'研究'}];
  let saved:unknown;
  api((path,method,body)=>{
    if(path.endsWith('/settings'))return reply({configured:true,connected:true,selected_room_ids:[],max_selected_spaces:1});
    if(method==='PUT'){saved=body;return reply({spaces:rooms.slice(0,1)});}
    return reply({spaces:rooms});
  });
  render(()=> <AccountService service="webex" screen={app('webex')}/>);
  await screen.findByText('スペース一覧を取得');
  await click('スペース一覧を取得');
  fireEvent.click(await screen.findByLabelText('社内'));flush();
  expect(screen.getByLabelText('研究')).toBeDisabled();
  await waitFor(()=>expect(saved).toEqual({room_ids:['1']}));
  expect(await screen.findByText('✓')).toBeVisible();
});

personal('Drive does not preselect every folder or sync on save, and demands confirmation to delete history',async()=>{
  const drive={configured:true,connected:true,email:null,enabled:false,folder_ids:[],last_sync_at:null,imported_files:0,sync_status:'idle'};
  const calls=api((path,method,body)=>{
    if(path.endsWith('/folders'))return reply([{id:'a',name:'歩数'},{id:'b',name:'運動'}]);
    if(method==='PATCH')Object.assign(drive,body);
    return reply(drive);
  });
  vi.spyOn(window,'confirm').mockReturnValue(false);
  render(()=> <AccountService service="drive" screen={app('drive')}/>);
  await screen.findByText('フォルダ一覧を取得');await click('フォルダ一覧を取得');
  const steps=await screen.findByLabelText('歩数');
  expect(steps).not.toBeChecked();expect(screen.getByLabelText('運動')).not.toBeChecked();
  fireEvent.click(steps);flush();
  fireEvent.click(screen.getByLabelText('自動同期を有効にする'));flush();
  await waitFor(()=>expect([drive.folder_ids,drive.enabled]).toEqual([['a'],true]));
  fireEvent.input(screen.getByLabelText('フォルダを絞り込む'),{target:{value:'運'}});flush();
  fireEvent.click(screen.getByLabelText('運動'));flush();
  await waitFor(()=>expect(drive.folder_ids).toEqual(['a','b']));
  expect(screen.getByLabelText('フォルダを絞り込む')).toHaveValue('運');
  expect(screen.getByLabelText('運動')).toBeChecked();
  expect(calls.filter(row=>row.endsWith('/folders'))).toHaveLength(1);
  await click('取り込んだ健康データを削除して解除');
  expect(window.confirm).toHaveBeenCalledOnce();
  expect(calls.filter(row=>row.startsWith('POST'))).toHaveLength(0);
});

personal('provider errors are not reflected into the page',async()=>{
  api(()=>reply({detail:'provider-secret-value'},502));
  const {container}=render(()=> <AccountService service="drive" screen={app('drive')}/>);
  const alert=await screen.findByRole('alert');
  expect(alert).not.toHaveTextContent('provider-secret-value');
  expect(screen.getByText('取得エラー')).toBeVisible();
  expect(container.querySelector('[data-state="error"]')).toBeNull();
});

personal('unconfigured Webex explains OAuth requirement only once without an empty disclosure',async()=>{
  api(()=>reply({configured:false,connected:false,selected_room_ids:[],max_selected_spaces:5}));
  const {container}=render(()=> <AccountService service="webex" screen={app('webex')}/>);
  await screen.findByText('サーバー未設定');
  expect(screen.getAllByText(/サーバーのOAuth設定が必要/)).toHaveLength(1);
  expect(container.querySelector('details')).toBeNull();
});

personal('one explicit task confirmation creates one event and a malformed result never supplies a link',async()=>{
  const context:Workspace={...app(),projects:[],refreshProjects:vi.fn()};
  const calls=api(path=>{
    if (path.endsWith('/settings'))return reply(calendar);
    if (path.endsWith('/tasks/task'))return reply(task);
    if (path.endsWith('/google-calendar-event'))return reply({event_id:'id',calendar_id:'primary',html_link:'javascript:alert(1)'});
  });
  const confirmation=vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValue(true);
  render(()=> <TaskCalendar ctx={context} task={task}/>);
  await click('Google カレンダーに追加');
  const create=await screen.findByRole('button',{name:'予定を1件登録'});
  fireEvent.click(create);flush();
  expect(calls.filter(c=>c.endsWith('/google-calendar-event'))).toHaveLength(0);
  fireEvent.click(create);fireEvent.click(create);flush();
  await screen.findByText('予定を登録しました。');
  expect(calls.filter(c=>c.endsWith('/google-calendar-event'))).toHaveLength(1);
  expect(screen.queryByRole('link')).not.toBeInTheDocument();
  expect(confirmation).toHaveBeenCalled();
});
