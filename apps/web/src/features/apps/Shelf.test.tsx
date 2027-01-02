import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import { shortDateTime } from '../../shell/Read';
import Apps from './index';
import { Replies } from './review/Replies';

const screenFor = (profile='personal'):ScreenProps => ({
  online:true, route:{section:'apps'}, navigate:vi.fn(), registerGuard:()=>()=>{},
  user:{id:'me',username:'u',role:'user',auth_source:'local',display_name:'本人'},
  capabilities:{profile,features:{autonomous_agent_runtime:true}},
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

test('棚で返事待ち、失敗、次の実行を見分け、よく使う場所を本人の先頭に置く', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url:string) => Response.json(url === '/api/automations'
    ? {automations:[{enabled:true,next_run_at:'2027-01-01T00:00:00Z'}]}
    : [{id:'a',action_type:'media.publish_content',status:'failed'},
       {id:'b',action_type:'engagement.submit_application',status:'proposed'}])));
  const props = screenFor();
  const first = render(() => <Apps {...props}/>);
  expect(await screen.findByText('返事待ち 1件')).toBeVisible();
  expect(screen.getByText('失敗 1件')).toBeVisible();
  const button = screen.getByRole('button',{name:/自動化.*次は/});
  expect(screen.queryByText('モデルラボ')).toBeNull();
  button.focus();
  fireEvent.keyDown(button,{key:'ArrowDown'});
  expect(screen.getByText('自分のApp').closest('button')).toHaveFocus();
  fireEvent.click(button);
  expect(props.navigate).toHaveBeenCalledWith('settings','assignees','automation');
  first.unmount();
  render(() => <Apps {...props}/>);
  expect(screen.getAllByRole('button')[0]).toHaveTextContent('自動化');
});

test('年越しと月末の前後でも予定を現地の日付で示す', () => {
  const end = new Date(2026,11,31,23,59);
  expect(shortDateTime(new Date(2027,0,1,9).toISOString(),end)).toBe('明日 9:00');
  expect(shortDateTime(new Date(2026,11,30,12,5).toISOString(),end)).toBe('昨日 12:05');
  expect(shortDateTime(end.toISOString(),end)).toBe('23:59');
  expect(shortDateTime(new Date(2026,10,30,9).toISOString(),end)).toBe('11/30 9:00');
});

test('失敗があっても返事待ちと次の実行日時を同じ行に表示する',async () => {
  vi.stubGlobal('fetch',vi.fn(async (url:string) => Response.json(url === '/api/automations'
    ? {automations:[{enabled:true,next_run_at:'2027-01-01T00:00:00Z',last_run:{state:'failed'}}]}
    : [{id:'a',action_type:'media.publish_content',status:'failed'},
       {id:'b',action_type:'media.publish_content',status:'proposed'}])));
  render(() => <Apps {...screenFor()}/>);
  expect(await screen.findByRole('button',{name:/SNS.*返事待ち 1件.*失敗 1件/})).toBeVisible();
  expect(screen.getByRole('button',{name:/自動化.*失敗 1件.*次は/})).toBeVisible();
});

test('今日から100件目より後の確認へ直接移動し、回答済みは表示しない', async () => {
  const props = screenFor();
  const fetcher = vi.fn(async (url:string) => Response.json(url.endsWith('offset=100')
    ? [{id:'ok',title:'投稿の確認',status:'uncertain',action_type:'media.publish_content'}]
    : Array.from({length:100},(_,id)=>({id:String(id),status:'completed'}))));
  vi.stubGlobal('fetch',fetcher);
  render(() => <Replies {...props}/>);
  fireEvent.click(await screen.findByText('投稿の確認')); flush();
  expect(props.navigate).toHaveBeenCalledWith('confirm','act~ok');
  expect(screen.getAllByRole('button')).toHaveLength(1);
});

test('案件取得に失敗しても棚から移動でき、再試行で復帰する', async () => {
  let failed = true;
  vi.stubGlobal('fetch',vi.fn(async (url:string) => url === '/api/automations'
    ? Response.json({automations:[]}) : failed ? Response.json({}, {status:503}) : Response.json([])));
  render(() => <Apps {...screenFor()}/>);
  const retry = await screen.findByText('再試行');
  expect(screen.getByText('健康')).toBeVisible();
  failed = false;
  fireEvent.click(retry);
  await waitFor(() => expect(screen.queryByText('再試行')).toBeNull());
});

test('会社版は案件とSNSの確認を取得しない', () => {
  const fetcher=vi.fn();
  vi.stubGlobal('fetch',fetcher);
  render(() => <Replies {...screenFor('enterprise')}/>);
  flush();
  expect(fetcher).not.toHaveBeenCalled();
});
