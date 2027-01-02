import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import type { ChatRow } from './api';
import Board from './Board';
import { createView } from './overview/view';
import { boardExtras, groupChats, reorder } from './boardData';
import { createFake } from './fake';
import { createWork } from './store';

const day = new Date().toDateString();
const row = (i: number): ChatRow => ({
  id: String(i), local:false, card_id: 'card-' + i, priority: 0, title: '仕事' + i, status:'queued',
  created_at: new Date(1700000000000 + i).toISOString(), updated_at: new Date().toISOString(),
  asks:0, pinned:false, unread:false, line:'順番待ち', source:'screen',
});

test('500件の先頭・末尾を動かしても同じ優先度の他のカードを書き換えない', () => {
  const rows = Array.from({length:500}, (_, i) => row(i));
  for (const [a,b] of [[1,0],[499,0],[0,499],[498,499]] as const) {
    const changes = reorder(rows,a,b);
    expect(changes).toHaveLength(1);
    const updated = rows.map(r => r.id === changes[0]!.id ? {...r, priority:changes[0]!.priority} : r);
    expect(groupChats(updated,day,'').queued[b]?.id).toBe(String(a));
  }
});

test('昨日終わったものは更新されても戻さず、今日止めたものと失敗は残す', () => {
  const data: ChatRow[] = [
    {...row(0),status:'done',finished_at:'2020-01-01T00:00:00Z'},
    {...row(1),status:'failed',project_id:'p'},
    {...row(2),status:'cancelled'},
  ];
  expect(groupChats(data,day,'').finished).toHaveLength(2);
  expect(groupChats(data,day,'p').finished.map(v => v.id)).toEqual(['1']);
});

test('一覧では変更履歴を取得しない',async()=>{
  const {api}=createFake();
  const made=vi.spyOn(api,'made');
  await boardExtras(api,[row(0)],false,day,new AbortController().signal);
  expect(made).not.toHaveBeenCalled();
});

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
async function mount() {
  const {api} = createFake();
  const work = createWork('demo',api);
  const navigate = vi.fn();
  const calls = vi.fn<typeof fetch>(async (_url, init) => Response.json({
    can_update:true, max_concurrent:3, max_concurrent_limit:10, paused:false,
    ...(init?.body && JSON.parse(String(init.body))),
  }));
  vi.stubGlobal('fetch', calls);
  await work.reload();
  flush();
  const page = {work,navigate,online:true,route:{section:'board'}} as unknown as ScreenProps;
  render(() => <Board {...page} view={createView({screen:page})}/>);
  await screen.findByRole('button',{name:'一時停止'});
  return {work,navigate,api,calls};
}

test('回答を連打しても版つきで一度だけ送り、カードからチャットに移る', async () => {
  const {work,api,navigate} = await mount();
  const answer = vi.spyOn(api,'answer');
  const option = screen.getByRole('button',{name:'980円'});
  fireEvent.click(option);
  fireEvent.click(option);
  await waitFor(() => expect(screen.queryByText('980円')).toBeNull());
  expect(answer).toHaveBeenCalledExactlyOnceWith('ask-sale',{choice:'0',text:'',version:1});
  expect(navigate).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('議事録アプリの販売ページ'));
  expect(navigate).toHaveBeenCalledWith('work','sale');
  work.dispose();
});

test('返事が要るカードに回答待ちを出し、返事後や他の待ちには出さない', async () => {
  const {work} = await mount();
  const waiting = within(screen.getByRole('region',{name:'返事待ち'}));
  for (const card of waiting.getAllByRole('article')) expect(card).toHaveTextContent('回答待ち');
  expect(within(screen.getByRole('region',{name:'空き待ち'})).queryByText('回答待ち')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'980円'}));
  await waitFor(() => expect(waiting.getAllByRole('article')).toHaveLength(1));
  expect(waiting.getByText('回答待ち')).toBeVisible();
  const moved = within(screen.getByRole('region',{name:'動いている'}))
    .getByText('議事録アプリの販売ページ').closest('article');
  expect(moved).not.toHaveTextContent('回答待ち');
  work.dispose();
});

test('人数と一時停止は別々に保存し、通信失敗時は前の値を保持する', async () => {
  const {calls,work} = await mount();
  const select = screen.getByLabelText('同時に動ける担当の人数');
  fireEvent.change(select,{target:{value:'5'}}); flush();
  await waitFor(() => { expect(select).toBeEnabled(); expect(select).toHaveValue('5'); });
  expect(JSON.parse(String(calls.mock.calls.at(-1)?.[1]?.body))).toEqual({max_concurrent:5});
  calls.mockRejectedValueOnce(new Error('接続できません'));
  fireEvent.click(screen.getByRole('button',{name:'一時停止'}));
  await screen.findByRole('alert');
  expect(select).toHaveValue('5');
  fireEvent.click(screen.getByRole('button',{name:'一時停止'}));
  await screen.findByRole('button',{name:'再開'});
  expect(JSON.parse(String(calls.mock.calls.at(-1)?.[1]?.body))).toEqual({paused:true});
  const paused = within(screen.getByRole('region',{name:'一時停止中'}));
  for (const card of paused.getAllByRole('article')) expect(card).toHaveTextContent('一時停止中');
  expect(paused.queryByText(/まで待機/)).toBeNull();
  const resume=screen.getByRole('button',{name:'再開'});
  const before=calls.mock.calls.length;
  fireEvent.click(resume);
  fireEvent.click(resume);
  await screen.findByRole('region',{name:'空き待ち'});
  expect(calls.mock.calls.length).toBe(before+1);
  expect(JSON.parse(String(calls.mock.calls.at(-1)?.[1]?.body))).toEqual({paused:false});
  work.dispose();
});

test('読めない行だけ操作を外し、止めた行の説明を重ねない',async()=>{
  const {work}=await mount();
  work.apply({type:'chat.changed',chat:{...row(0),unavailable:true}});
  work.apply({type:'chat.changed',chat:{...row(1),status:'cancelled',line:'停止しました'}});
  flush();
  expect(screen.getByText('この会話は開けません').closest('article')?.querySelector('button')).toBeNull();
  expect(screen.queryByText('停止しました')).toBeNull();
  expect(screen.getByText('止めた')).toBeVisible();
  work.dispose();
});

test('空き待ちの上下操作と失敗後の再試行', async () => {
  const {work,api} = await mount();
  work.apply({type:'chat.changed',chat:row(0)});
  flush();
  const queue = within(screen.getByRole('region',{name:'空き待ち'}));
  const down = () => fireEvent.keyDown(queue.getByText('仕事0').closest('article')!, {altKey:true,key:'ArrowDown'});
  const patch = vi.spyOn(api,'patch').mockRejectedValueOnce(new Error('更新失敗'));
  down();
  await screen.findByRole('alert');
  expect(patch).toHaveBeenCalledTimes(1);
  work.apply({type:'chat.changed',chat:row(0)});
  flush();
  down();
  await waitFor(() => expect(queue.getAllByRole('article')[1]).toHaveTextContent('仕事0'));
  work.dispose();
});

test('チャット一覧へ戻る操作はカンバンの見出しと重ねない', async () => {
  const {navigate,work} = await mount();
  expect(screen.queryByRole('heading',{name:'カンバン'})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'チャット一覧へ戻る'}));
  expect(navigate).toHaveBeenCalledExactlyOnceWith('work');
  work.dispose();
});

test('同時刻に並ぶ仕事の続きはチャット番号で取得し、返事待ちも残す',async()=>{
  const {api}=createFake();
  const first=row(0), second={...row(1),updated_at:first.updated_at,status:'blocked' as const};
  const chats=vi.spyOn(api,'chats').mockResolvedValue({chats:[second],more:false});
  const result=await boardExtras(api,[first],true,day,new AbortController().signal);
  expect(chats).toHaveBeenCalledWith({before:first.id,limit:300});
  expect(result.older.get(second.id)).toEqual(second);
});
