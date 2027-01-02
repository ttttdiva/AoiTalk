import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { render, screen } from '@solidjs/testing-library';
import { covered, Front, hasModel3d, readReaction } from './Front';

const hime = { name:'鳴花ヒメ', slug:'meika_hime', id:'h' };
const state = { version:1, session_id:'s', character_id:'h', generation:1, branch_id:'a', emotion:'happiness', strength:.55 };
beforeEach(()=>{vi.stubGlobal('ResizeObserver',class{observe(){} disconnect(){}})});
afterEach(()=>vi.unstubAllGlobals());

test('同じ世代でも枝ごとに正面の反応を取得する',async()=>{
  const request = vi.fn(async (url:string)=>url.endsWith('/character-engine')
    ? Response.json({characters:[hime]}) : Response.json({...state,branch_id:branch}));
  let branch='a';
  vi.stubGlobal('fetch',request);
  const {signal}=new AbortController();
  expect(await readReaction('s',signal)).toEqual(state);
  branch='b';
  expect(await readReaction('s',signal)).toEqual({...state,branch_id:'b'});
  expect(request.mock.calls[3]?.[0]).toMatch(/conversations\/s\/character-engine\/h\/companion$/);
});

test.each([{version:2},{session_id:'other'},{character_id:'other'}])('対象外の反応を渡さない %o',async change=>{
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(Response.json({characters:[hime]}))
    .mockResolvedValueOnce(Response.json({...state,...change})));
  expect(await readReaction('s',new AbortController().signal)).toBeNull();
});

test('同一のヒメ候補が複数なら話者を推測しない',async()=>{
  const request=vi.fn().mockResolvedValueOnce(Response.json({characters:[hime,{...hime,id:'other'}]}));
  vi.stubGlobal('fetch',request);
  await expect(readReaction('s',new AbortController().signal)).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});

test('正面の枠から届いたタッチだけを順に記録する',async()=>{
  const request = vi.fn(async (url:string, _init?:RequestInit)=>url.endsWith('/character-engine')
    ? Response.json({characters:[hime]}) : Response.json({recorded:true}));
  vi.stubGlobal('fetch',request);
  const view=render(()=>Front({session:'s'}));
  const frame=screen.getByTitle('正面ホーム') as HTMLIFrameElement;
  const send=(source:Window|null,data:object)=>window.dispatchEvent(new MessageEvent('message',{source,data}));
  await new Promise(resolve=>setTimeout(resolve));
  send(window,{type:'companion-touch',part:'head',reaction:'accept'});
  send(frame.contentWindow,{type:'companion-say',part:'head',reaction:'accept'});
  send(frame.contentWindow,{type:'companion-touch',part:'head',reaction:'accept',extra:'x'});
  send(frame.contentWindow,{type:'companion-touch',part:'hand',reaction:'accept'});
  await vi.waitFor(()=>expect(request).toHaveBeenCalledTimes(4));
  expect(request.mock.calls[1]?.[0]).toMatch(/conversations\/s\/character-engine\/h\/touch$/);
  expect([1,3].map(i=>JSON.parse(String(request.mock.calls[i]?.[1]?.body))))
    .toEqual([{part:'head',reaction:'accept'},{part:'hand',reaction:'accept'}]);
  view.unmount();
  send(frame.contentWindow,{type:'companion-touch',part:'head',reaction:'accept'});
  await new Promise(resolve=>setTimeout(resolve));
  expect(request).toHaveBeenCalledTimes(4);
});

test('正面モデルは本番配布物のfront配下を読む',()=>{
  render(()=>Front({session:'offline'}));
  const frame=screen.getByTitle('正面ホーム') as HTMLIFrameElement;
  expect(frame.getAttribute('src')).toMatch(/\/front\/index\.html$/);
  // sandbox を付けると SameSite の cookie が送られず、ゲート越しではスクリプトが 401 になる。
  expect(frame.hasAttribute('sandbox')).toBe(false);
});

test('正面のスクリプトが届かなければ読み直し、だめなら読み込み中のまま止めずに知らせる',async()=>{
  vi.useFakeTimers();
  try {
    const view=render(()=>Front({session:'offline'}));
    await vi.advanceTimersByTimeAsync(0);
    const frame=screen.getByTitle('正面ホーム') as HTMLIFrameElement;
    const arrive=async()=>{frame.dispatchEvent(new Event('load'));await vi.advanceTimersByTimeAsync(1600)};
    await arrive();await arrive();
    expect(screen.queryByRole('alert')).toBeNull();
    await arrive();
    expect(screen.getByRole('alert').textContent).toContain('読み込めませんでした');
    screen.getByRole('button',{name:'再読み込み'}).click();
    await vi.advanceTimersByTimeAsync(0);
    expect(screen.queryByRole('alert')).toBeNull();
    const post=vi.spyOn(frame.contentWindow!,'postMessage');
    Object.assign(frame.contentWindow!,{himeModel:{}});
    await arrive();
    expect(post.mock.calls.map(([data])=>(data as {type:string}).type)).toContain('companion-layout');
    expect(screen.queryByRole('alert')).toBeNull();
    view.unmount();
  } finally {vi.useRealTimers()}
});

test('3Dモデルは同じ受け渡しで front3d 配下を読み、タッチを同じAPIへ送る',async()=>{
  const request = vi.fn(async (url:string)=>url.endsWith('/character-engine')
    ? Response.json({characters:[hime]}) : Response.json({recorded:true}));
  vi.stubGlobal('fetch',request);
  render(()=>Front({session:'s',page:'front3d'}));
  const frame=screen.getByTitle('3Dモデル') as HTMLIFrameElement;
  expect(frame.getAttribute('src')).toMatch(/\/front3d\/index\.html$/);
  await new Promise(resolve=>setTimeout(resolve));
  window.dispatchEvent(new MessageEvent('message',{source:frame.contentWindow,data:{type:'companion-touch',part:'horn',reaction:'accept'}}));
  await vi.waitFor(()=>expect(request).toHaveBeenCalledTimes(2));
  expect(request.mock.calls[1]?.[0]).toMatch(/\/h\/touch$/);
});

test.each([
  [()=>Promise.resolve(new Response('<script src="model.js?v=1"></script>')),['108','112','113','aoi']],
  [()=>Promise.resolve(new Response('<div id="app"></div>')),[]],
  [()=>Promise.resolve(new Response('model.js',{status:404})),[]],
  [()=>Promise.reject(new Error('offline')),[]],
])('3Dモデルを配っていない環境を見分ける %#',async(answer,expected)=>{
  vi.stubGlobal('fetch',vi.fn(answer));
  expect(await hasModel3d()).toEqual(expected);
});

test('112モデルは front3d112 配下を読む',()=>{
  render(()=>Front({session:'offline',page:'front3d112'}));
  const frame=screen.getByTitle('3Dモデル（112）') as HTMLIFrameElement;
  // 背景を透かせないので、部屋の地の色を渡す。
  expect(frame.getAttribute('src')).toMatch(/\/front3d112\/index\.html\?bg=[0-9a-f]{6}$/);
});

test('113モデルは front3d113 配下を埋め込み表示で読む',()=>{
  render(()=>Front({session:'offline',page:'front3d113'}));
  const frame=screen.getByTitle('3Dモデル（113）') as HTMLIFrameElement;
  expect(frame.getAttribute('src')).toMatch(/\/front3d113\/index\.html\?embed&view=full$/);
});

test('琴葉葵モデルは front3db 配下を読む',()=>{
  render(()=>Front({session:'offline',page:'front3db'}));
  const frame=screen.getByTitle('3Dモデル（琴葉葵）') as HTMLIFrameElement;
  expect(frame.getAttribute('src')).toMatch(/\/front3db\/index\.html$/);
});

test('部屋の操作バーが重なる分だけモデルの表示範囲を空ける',()=>{
  document.body.innerHTML='<section><i></i><header></header><nav></nav><aside></aside></section>';
  const place=(name:string,left:number,top:number,right:number,bottom:number)=>{
    const node=document.querySelector<HTMLElement>(name)!;
    node.getBoundingClientRect=()=>({left,top,right,bottom} as DOMRect);
    return node;
  };
  const frame=place('i',0,100,900,900);
  place('header',12,112,400,160);place('nav',200,820,700,886);
  const side=place('aside',880,168,1220,814);
  expect(covered(frame)).toEqual({top:60,bottom:80});
  place('aside',8,560,892,832);
  expect(covered(frame)).toEqual({top:60,bottom:340});
  // 右端の縦の道具列は横に立つだけなので、下を空けない。
  place('nav',820,20,890,420);side.remove();
  expect(covered(frame)).toEqual({top:60,bottom:0});
  place('nav',200,820,700,886);
  place('i',300,300,600,800);
  expect(covered(frame)).toEqual({top:0,bottom:0});
});
