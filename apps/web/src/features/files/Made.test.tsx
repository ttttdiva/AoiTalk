import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { ApiError } from '../../platform';
import { createFake } from '../work/fake';
import { madePages } from '../work/madePages';
import { side } from '../work/Side';
import { createWork } from '../work/store';
import MadeScreen from './Made';

afterEach(() => {vi.restoreAllMocks();});

test('同時刻の作成物を一覧と差分で、チャットを開かず最後の番号から読み継ぐ',async () => {
  const {api} = createFake();
  const first = (await api.made()).made.find(m=>m.kind==='screen')!;
  const items = Array.from({length:403},(_,i) => ({...first,id:String(i),
    at:i < 198 ? '2026-12-30T01:00:00.000002Z' : '2026-12-30T01:00:00.000001Z'}));
  const chats = vi.spyOn(api,'chats');
  const list = vi.spyOn(api,'made').mockImplementation(async query => {
    const start = query?.before ? Number(query.before) + 1 : 0;
    return {made:items.slice(start,start+200),more:items.length>start+200};
  });
  for (const kind of [undefined,'diff'] as const) {
    const found = [];
    for await (const page of madePages(api,new AbortController().signal,kind)) found.push(...page);
    expect(found.map(item => item.id)).toEqual(items.map(item => item.id));
    expect(list).toHaveBeenLastCalledWith({before:'399',limit:200,...(kind && {kind})});
  }
  expect(chats).not.toHaveBeenCalled();
});

test('続きの画像を含めて同名のチャットと担当で絞り、元のチャットの横に版を開く',async () => {
  const {api} = createFake();
  const first = (await api.made()).made.find(m=>m.kind==='screen')!;
  const image = {...first,id:'photo',kind:'image' as const,handle:'絵係',title:'海',chat_id:'other',at:'2020-01-01T00:00:00Z'};
  const list = vi.spyOn(api,'made').mockResolvedValueOnce({made:[first],more:true})
    .mockResolvedValueOnce({made:[image],more:false});
  const work = createWork('user',api);
  const navigate = vi.fn();
  const open = vi.spyOn(side,'open').mockImplementation(() => {});
  render(() => <MadeScreen work={work} online navigate={navigate}/>);
  await screen.findByText('海');
  expect(list).toHaveBeenLastCalledWith({before:first.id,limit:200});
  const pick = async (what:string,name:string) => {
    fireEvent.click(screen.getByRole('button',{name:what}));
    fireEvent.click(await screen.findByRole('option',{name}));
    flush();
  };
  await pick('チャット',first.chat_title+'・other');
  expect(screen.queryByText(first.title)).toBeNull();
  await pick('担当',first.handle);
  expect(screen.getByText('この条件に合う物はありません。')).toBeVisible();
  await pick('担当','すべての担当');
  fireEvent.click(screen.getByText('海'));
  expect(navigate).toHaveBeenCalledWith('work','other');
  expect(open).toHaveBeenCalledWith('image','photo');
  await pick('チャット','すべてのチャット');
  fireEvent.click(screen.getByText(first.title));
  expect(open).toHaveBeenCalledWith('page',first.id);
  work.dispose();
});

test('更新失敗中は前の内容を示し、再試行して権限が切れたら消す',async () => {
  const {api} = createFake();
  const work = createWork('user',api);
  const first = (await api.made()).made.find(m=>m.kind==='screen')!;
  render(() => <MadeScreen work={work} online navigate={vi.fn()}/>);
  await screen.findByText(first.title);
  vi.spyOn(api,'made').mockRejectedValueOnce(new ApiError(503,'読み込み失敗'))
    .mockRejectedValueOnce(new ApiError(403,'権限がありません。'))
    .mockResolvedValueOnce({made:[],more:false});
  await work.reconnect();
  flush();
  await screen.findByText('読み込み失敗');
  expect(screen.getByText(first.title)).toBeVisible();
  fireEvent.click(screen.getByText('再試行'));
  await screen.findByText('権限がありません。');
  expect(screen.queryByText(first.title)).toBeNull();
  fireEvent.click(screen.getByText('再試行'));
  await waitFor(() => expect(screen.getByText('まだ作った物はありません。')).toBeVisible());
  work.dispose();
});
