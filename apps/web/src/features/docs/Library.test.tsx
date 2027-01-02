import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush, Show } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { invalidateRequests, type Route, type ScreenProps } from '../../platform';
import Memories from '../memories';
import Screen from './index';

const user = {id:'reader', username:'reader', display_name:'閲覧者', role:'user', auth_source:'local'};
function mount(initial:Route) {
  const [route, setRoute] = createSignal(initial);
  const [online, setOnline] = createSignal(true);
  const props:ScreenProps = {
    user, get route(){return route();}, get online(){return online();},
    registerGuard:()=>()=>{},
    navigate:(section,id,sub)=>setRoute({section,...(id&&{id}),...(sub&&{sub})}),
  };
  render(()=><Show when={route().section==='memories'} fallback={<Screen {...props}/>}>
    <Memories {...props}/>
  </Show>);
  return {route,setOnline};
}
function query(text:string) {
  fireEvent.input(screen.getByRole('searchbox'),{target:{value:text}});
  fireEvent.click(screen.getByRole('button',{name:'検索'}));
  flush();
}
afterEach(()=>{
  invalidateRequests();
  vi.unstubAllGlobals();
});

test('議事録は2種類をまとめ、同じ項目を重ねずに開く',async()=>{
  const caller=vi.fn(async(raw:string)=>{
    const url=new URL(raw,location.origin);
    const row = {id:'note',title:'開発会議',parent_title:'4月'};
    return Response.json({results:url.searchParams.get('tag')==='meeting'?[row,{id:'two',title:'会議メモ'}]:[row]});
  });
  vi.stubGlobal('fetch',caller);
  const {route}=mount({section:'docs',sub:'minutes'});
  await screen.findByText('会議メモ');
  expect(screen.getAllByText('開発会議')).toHaveLength(1);
  fireEvent.click(screen.getByRole('button',{name:'検索'}));flush();
  expect(screen.getByRole('searchbox')).toHaveFocus();
  expect(caller.mock.calls.map(([url])=>new URL(url,location.origin).searchParams.get('tag'))).toEqual(['meeting_minutes','meeting']);
  query('開発');
  await screen.findByText('開発会議');
  expect(caller.mock.calls.slice(-2).every(([url])=>new URL(url,location.origin).searchParams.get('q')==='開発')).toBe(true);
  fireEvent.click(screen.getByText('開発会議'));
  flush();
  expect(route()).toEqual({section:'docs',id:'note'});
});

test('クリップは失敗後の再試行・再接続・絞り込みに対応し、検索語を記憶へ渡す',async()=>{
  const caller=vi.fn(async(raw:string)=>{
    if(raw.includes('/workspace/memories')) return Response.json({items:[],has_more:false});
    return Response.json({jobs:[
      {job_id:'one',actor_user_id:user.id,status:'succeeded',result:{open_node_id:'note',open_node_title:'ＡＢＣ資料'}},
      {job_id:'two',actor_user_id:user.id,status:'failed',error:{message:'添付を読めません'}},
    ]});
  }).mockResolvedValueOnce(Response.json({}, {status:500}));
  vi.stubGlobal('fetch',caller);
  const {setOnline}=mount({section:'docs',sub:'clips'});
  fireEvent.click(await screen.findByText('再試行'));
  await screen.findByText('添付を読めません');
  query('abc');
  expect(screen.queryByText('添付を読めません')).toBeNull();
  expect(screen.getByText('ＡＢＣ資料')).toBeVisible();
  setOnline(false);flush();
  expect(screen.queryByRole('button',{name:'一覧を更新'})).toBeNull();
  setOnline(true);flush();
  await waitFor(()=>expect(caller).toHaveBeenCalledTimes(3));
  fireEvent.click(screen.getByRole('link',{name:'記憶'}));flush();
  await screen.findByText('表示範囲に一致する項目がありません。');
  expect(screen.getByRole('searchbox')).toHaveValue('abc');
  expect(caller.mock.calls.at(-1)?.[0]).toContain('q=abc');
});

test('項目から記憶も検索し、検索語と項目IDを渡す。別のログインには残さない',async()=>{
  const memory={id:'first',title:'旅のメモ',body:'京都の路地',status:'saved',source:'user',updated_at:'',version:1};
  vi.stubGlobal('fetch',vi.fn(async(raw:string)=>{
    const url=new URL(raw,location.origin);
    if(url.pathname==='/api/docs/browse')return Response.json({parent:null,nodes:[],has_children_ids:[],ancestors:[],next_cursor:null});
    if(url.pathname==='/api/docs/search')return Response.json({results:[{id:'walk',title:'京都散策'}]});
    if(url.pathname.endsWith('/memories'))return Response.json({items:[memory],has_more:false});
    return Response.json({});
  }));
  const {route}=mount({section:'docs'});
  query('京都');
  await screen.findByText('京都散策');
  fireEvent.click(await screen.findByText('旅のメモ'));
  flush();
  expect(route()).toEqual({section:'memories',id:'first'});
  expect(screen.getByRole('searchbox')).toHaveValue('京都');
  invalidateRequests();
  fireEvent.click(screen.getByRole('link',{name:'項目'}));flush();
  expect(screen.getByRole('searchbox')).toHaveValue('');
});

test('切り替えは矢印で移動し、変換中の送信を無視して検索語を消せる',async()=>{
  const caller=vi.fn(async()=>Response.json({results:[]}));
  vi.stubGlobal('fetch',caller);
  mount({section:'docs',sub:'minutes'});
  await screen.findByText('議事録はまだありません。');
  fireEvent.keyDown(screen.getByRole('link',{name:'議事録'}),{key:'ArrowRight'});
  expect(screen.getByRole('link',{name:'クリップ'})).toHaveFocus();
  const field=screen.getByRole('searchbox');
  fireEvent.compositionStart(field);
  fireEvent.input(field,{target:{value:'あ'}});
  fireEvent.submit(field.closest('form')!);flush();
  expect(caller).toHaveBeenCalledTimes(2);
  fireEvent.compositionEnd(field);
  fireEvent.submit(field.closest('form')!);flush();
  await screen.findByText('一致する議事録がありません。');
  fireEvent.keyDown(field,{key:'Escape'});flush();
  await screen.findByText('議事録はまだありません。');
  expect(field).toHaveValue('');
});
