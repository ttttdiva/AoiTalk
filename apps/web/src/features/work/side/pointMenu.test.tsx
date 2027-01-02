import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { ApiError } from '../../../platform';
import { createFake } from '../fake';
import { pointAt, PointMenu, stopPointing, pointEnabled } from '../point';
import { createWork } from '../store';
import { visibleText } from './picture';

afterEach(()=>{
  stopPointing();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

function setup() {
  const {api}=createFake();
  const work=createWork('demo',api);
  const navigate=vi.fn(()=>true);
  const view=render(()=><PointMenu work={work} navigate={navigate} route={{section:'work',id:'other'}}/>);
  return {api,navigate,work,view};
}

test('差分を作ったチャットに送り、失敗時の文と再送番号を保つ',async()=>{
  const {api,work}=setup();
  const say=vi.spyOn(api,'say').mockRejectedValueOnce(new ApiError(503,'再接続してください'));
  const ref={kind:'diff',made_id:'menu',label:'変更後',line:19,side:'new',path:'src/ClipMenu.tsx',quote:'top: clientY'} as const;
  pointAt(ref);flush();
  const input=await screen.findByLabelText('頼むこと');
  fireEvent.input(input,{target:{value:'位置を直して'}});
  const form=input.closest('form')!;
  fireEvent.submit(form);
  fireEvent.submit(form);
  expect(await screen.findByRole('alert')).toHaveTextContent('再接続してください');
  expect(input).toHaveValue('位置を直して');
  expect(say).toHaveBeenCalledTimes(1);
  fireEvent.submit(form);
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());
  expect(say.mock.calls[1]).toEqual(say.mock.calls[0]);
  expect(say.mock.calls[1]).toEqual(['clip',expect.objectContaining({text:'位置を直して',refs:[ref]})]);
  work.dispose();
});

test('画面の依頼は入力中の文も表示先も変えず、実際に動いた担当を示す',async()=>{
  const {work,api,navigate,view}=setup();
  const start=vi.spyOn(api,'start');
  work.chat('new').setDraft({text:'書きかけ'});
  pointAt({kind:'screen',own:true,label:'設定',source:'apps/web/src/Shell.tsx:1:2'});
  flush();
  const input=await screen.findByLabelText('頼むこと');
  expect(fireEvent.keyDown(input,{key:'Enter',isComposing:true})).toBe(false);
  expect(start).not.toHaveBeenCalled();
  fireEvent.submit(input.closest('form')!);
  expect(await screen.findByRole('status')).toHaveTextContent('Codex が始めました');
  expect(start.mock.calls[0]?.[0].refs?.[0]).toMatchObject({own:true,quote:'設定'});
  expect(work.chat('new').draft().text).toBe('書きかけ');
  expect(navigate).not.toHaveBeenCalled();
  view.unmount();flush();
  expect(pointEnabled()).toBe(false);
  work.dispose();
});

test('指す時だけ対応表を読み、親のソース位置と窓の大きさを持つ',async()=>{
  const {work,api}=setup();
  const fetcher=vi.fn(async()=>Response.json({'1':{path:'apps/web/src/Test.tsx',components:{'4:3':'Test'}}}));
  vi.stubGlobal('fetch',fetcher);
  const start=vi.spyOn(api,'start');
  const view=render(()=><button data-source="1:4:3" aria-label="対象"><span>項目</span></button>);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.keyDown(window,{altKey:true,shiftKey:true,key:'E'});
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.queryByRole('status')).toBeNull();
  fireEvent.keyDown(window,{altKey:true,shiftKey:true,key:'F'});
  fireEvent.keyDown(window,{altKey:true,shiftKey:true,key:'F'});
  expect(screen.queryByRole('status')).toBeNull();
  fireEvent.keyDown(window,{altKey:true,shiftKey:true,key:'F'});
  fireEvent.pointerMove(screen.getByText('項目'));
  fireEvent.keyDown(window,{key:'ArrowUp'});
  fireEvent.keyDown(window,{key:'Enter'});
  const input=await screen.findByLabelText('頼むこと');
  fireEvent.submit(input.closest('form')!);
  await waitFor(()=>expect(start).toHaveBeenCalledTimes(1));
  expect(start.mock.calls[0]?.[0].refs?.[0]).toMatchObject({
    source:'apps/web/src/Test.tsx:4:3',component:'Test',window:[innerWidth,innerHeight],quote:'対象',
  });
  view.unmount();
  work.dispose();
});

test('入力値、非公開の項目と隠れた欄を引用しない',()=>{
  const root=document.createElement('div');
  document.body.append(root);
  root.innerHTML='<span>見出し</span><textarea>下書き</textarea><div data-private>私用</div><div hidden>非表示</div>';
  vi.spyOn(Element.prototype,'getClientRects').mockReturnValue({length:1} as DOMRectList);
  const text=visibleText(root);
  root.remove();
  expect(text).toBe('見出し');
});
