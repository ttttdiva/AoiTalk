import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import { HeartPlate, heartOf, wordOf } from './Heart';

afterEach(()=>vi.unstubAllGlobals());
const hime = {id:'h',slug:'meika-hime',name:'鳴花ヒメ'};
const page = {online:true,user:{id:'u'}} as unknown as ScreenProps;
const vellium = (memory:string)=>({policy:{enabled:true,engine:'vellium'},projection:{vellium:{
  state:{emotions:{mood:.3},relationships:[{target:'user',effective:{affection:.66,trust:.72}}]},
  salient:[{key:'happiness',value:.6}],data:{memories:[{content:memory,pinned:false}]}}}});
const off = {policy:{enabled:false},projection:null};

function serve(states:Record<string,unknown>, conversations:object[] = []) {
  const calls = vi.fn(async (url:string)=>{
    if (url.endsWith('/character-engine')) return Response.json({characters:[hime]});
    if (url.endsWith('/api/characters')) return Response.json({character_options:[{...hime,character_type:'roleplay'}]});
    if (url.includes('/api/character-state-conversations')) return Response.json({character:hime,conversations});
    const state = states[url.split('/conversations/')[1]!.split('/')[0]!];
    return state?Response.json(state):new Response('{}',{status:500});
  });
  vi.stubGlobal('fetch',calls);
  return calls;
}
function mount(session?:string) {
  const open = vi.fn();
  render(()=><HeartPlate page={page} session={session} doing="" refresh={0} open={open}/>);flush();
  return open;
}

test('会話の状態から気持ち・関係・記憶を出し、押すと詳しい画面を開く',async()=>{
  serve({s:vellium('お茶の約束')});
  const open = mount('s');
  expect(await screen.findByText('お茶の約束')).toBeVisible();
  expect(screen.getByText('うれしい')).toBeVisible();
  expect(screen.getByText('66')).toBeVisible();
  expect(screen.getByText('72')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'ヒメの気持ちと記憶'}));
  expect(open).toHaveBeenCalledOnce();
});
test.each([undefined,'s'])('開いている会話に記録がなければ、記録中の会話から出して出どころを示す %s',async session=>{
  serve({s:off,old:vellium('海の話')},[{id:'s',title:'今',recording:false},{id:'old',title:'夏の海',recording:true}]);
  mount(session);
  expect(await screen.findByText('海の話')).toBeVisible();
  expect(screen.getByText('「夏の海」の会話から')).toBeVisible();
});
test('記録がないことと、読めなかったことを区別する。値は作らない',async()=>{
  serve({s:off});
  mount('s');
  expect(await screen.findByText('記録なし')).toBeVisible();
  expect(screen.getAllByText('—')).toHaveLength(2);
  expect(screen.queryByText('おだやか')).toBeNull();
});
test('読み込みの失敗は記録なしと言わない',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>new Response('{}',{status:500})));
  mount();
  await waitFor(()=>expect(screen.getByText('いまは読み込めませんでした。')).toBeVisible());
});
test('従来のエンジンの値は 0〜100 から読み替える',()=>{
  expect(heartOf({policy:{enabled:true},projection:{state:{emotions:{joy:20,sadness:70},mood:-40,
    relationships:{user:{affection:50,trust:-10}},memories:[{text:'古い',archived:true},{text:'今の',archived:false}]}}}))
    .toMatchObject({emotion:'sadness',strength:.7,mood:-.4,affection:.5,memory:'今の',memories:1});
  expect(wordOf('happiness',.1)).toBe('おだやか');
  expect(wordOf('unknown',.9)).toBe('おだやか');
});
