import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Notifications from '../settings/Notifications';
import { createWork } from '../work/store';
import { NotificationsContent } from './index';

const id = '64c27871-2c1f-4124-a528-a9d20acaa625';
const notice = { id, notification_type:'chat_ask', title:'返事がいる', message:'質問の本文',
  status:'delivered', read_at:null, created_at:'2026-12-30T00:00:00Z' };
const label = '返事がいる時に知らせる';
function view(profile = 'personal'): ScreenProps {
  return {
    route:{section:'notifications'}, online:true, navigate:vi.fn(), registerGuard:()=>()=>{},
    capabilities:{profile,features:{autonomous_agent_runtime:true}},
  };
}
afterEach(() => { vi.unstubAllGlobals(); });

test('通知の一覧は質問をまとめ、「今日」で返事をする', async () => {
  const props = view();
  const close = vi.fn();
  vi.stubGlobal('fetch',vi.fn(async () => Response.json([notice,{...notice,id:'other'}])));
  render(() => <NotificationsContent {...props} mode="popup" onClose={close}/>);
  const open = await screen.findByRole('button',{name:'返事がいる 2件を「今日」で確認'});
  expect(screen.queryByText(notice.message)).toBeNull();
  fireEvent.click(open);
  expect(props.navigate).toHaveBeenCalledWith('today',undefined,undefined);
  expect(close).toHaveBeenCalledWith(false);
});

test('別の端末で返事が済むと通知からも消える', async ({onTestFinished}) => {
  const work = createWork();
  onTestFinished(work.dispose);
  vi.stubGlobal('fetch',vi.fn(async () => Response.json([notice])));
  render(() => <NotificationsContent {...view()} work={work}/>);
  const ask = {id,version:1,state:'open' as const,chat_id:id,question:'質問',place:'chat' as const,
    at:notice.created_at,chat_title:'仕事',kind:'text' as const,handle:'担当',about:'',can_reopen:false};
  work.apply({type:'chat.ask',ask});
  const link = await screen.findByRole('button',{name:/「今日」で確認/});
  work.apply({type:'chat.ask',ask:{...ask,version:2,state:'answered'}});
  flush();
  expect(link).not.toBeInTheDocument();
});

test('通知の直接リンクでは取得した種別を確認して「今日」に進む', async () => {
  const props = view();
  vi.stubGlobal('fetch',vi.fn(async () => Response.json([notice])));
  render(() => <NotificationsContent {...props} route={{section:'notifications',id}}/>);
  await waitFor(() => expect(props.navigate).toHaveBeenCalledWith('today',undefined,undefined));
});

test('チャット番号がある通知は元のタスクではなく仕事のチャットを開く', async () => {
  const props = view();
  vi.stubGlobal('fetch',vi.fn(async () => Response.json([{
    ...notice,notification_type:'update',task_id:'task',payload:{chat_id:id},
  }])));
  render(() => <NotificationsContent {...props}/>);
  fireEvent.click(await screen.findByRole('button',{name:'チャットを開く'}));
  expect(props.navigate).toHaveBeenCalledWith('work',id,undefined);
});

test('返事の通知を読めなければ再試行でき、保存失敗を明示する', async () => {
  let first = true;
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    if (url === '/api/users/me/settings') {
      if (first) {
        first = false;
        return Response.json({detail:'取得失敗'},{status:503});
      }
      if (init.method === 'PATCH') return Response.json({detail:'通知の変更に失敗しました。'},{status:422});
      return Response.json({settings:{chat_ask_notifications:false}});
    }
    return Response.json({task_notifications_default_enabled:true,task_notification_minutes_before:15});
  }));
  render(() => <Notifications screen={view()}/>);
  fireEvent.click(await screen.findByRole('button',{name:'返事の通知の設定を再試行'}));
  const toggle = await screen.findByRole('switch',{name:label});
  expect(toggle).toHaveAttribute('aria-checked','false');
  fireEvent.click(toggle);
  expect(await screen.findByText('通知の変更に失敗しました。')).toBeInTheDocument();
  expect(toggle).toHaveAttribute('aria-checked','true');
});

test('返事の通知だけを変更し、ほかの通知設定を上書きしない', async () => {
  const writes:unknown[] = [];
  vi.stubGlobal('fetch',vi.fn(async (url:string,init:RequestInit) => {
    if (url === '/api/users/me/settings') {
      const patch = init.method === 'PATCH' ? JSON.parse(String(init.body)) : {};
      if (init.method === 'PATCH') writes.push(patch);
      return Response.json({settings:{...patch,other:true}});
    }
    return Response.json({task_notifications_default_enabled:true,task_notification_minutes_before:15});
  }));
  render(() => <Notifications screen={view()}/>);
  const toggle = await screen.findByRole('switch',{name:label});
  expect(toggle).toHaveAttribute('aria-checked','true');
  fireEvent.click(toggle);
  await waitFor(() => expect(writes).toEqual([{chat_ask_notifications:false}]));
  expect(toggle).toHaveAttribute('aria-checked','false');
});

test('会社版では返事の通知を取得・表示しない', async () => {
  const fetch = vi.fn(async () => Response.json({task_notifications_default_enabled:true,task_notification_minutes_before:15}));
  vi.stubGlobal('fetch',fetch);
  render(() => <Notifications screen={view('enterprise')}/>);
  await screen.findByRole('spinbutton');
  expect(fetch).toHaveBeenCalledOnce();
  expect(screen.queryByRole('switch',{name:label})).toBeNull();
});
