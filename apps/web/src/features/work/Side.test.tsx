import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { createFake } from './fake';
import { side, Side } from './Side';
import { createWork } from './store';

afterEach(()=>{history.replaceState(null,'','/');});

test('行の修正で版が増えても、読んでいる差分を保ち、新しい版を選べる',async()=>{
  const {api}=createFake();
  const work=createWork('person',api);
  const diff=vi.spyOn(api,'diff');
  history.replaceState(null,'','#/work/clip?side=diff&item=menu');
  const view=render(()=><Side screen={{route:{section:'work',id:'clip'},work,online:true,
    navigate:vi.fn(),registerGuard:()=>()=>{}}}/>);
  await screen.findByRole('group',{name:'差分の行'});
  const chat=work.chat('clip');
  await chat.send({text:'直してください',refs:[{
    kind:'diff',label:'位置',made_id:'menu',path:'src/ClipMenu.tsx',side:'new',line:18,
  }]});
  await chat.reload();
  await screen.findByText('新しい版があります。');
  expect(diff).toHaveBeenCalledTimes(1);
  const next=await screen.findByRole('option',{name:'第3版'});
  fireEvent.change(screen.getByLabelText('表示する版'),{target:{value:next.getAttribute('value')}});
  await waitFor(()=>expect(diff).toHaveBeenLastCalledWith('menu-3',{since:2}));
  expect(screen.queryByText('新しい版があります。')).toBeNull();
  view.unmount();
  work.dispose();
});

test('会話の資料だけを切り替え、差分から作った画面を開いて元の操作へ戻る',async()=>{
  const {api}=createFake();
  const clip=await api.detail('clip');
  const diff=clip.made!.find(item=>item.kind==='diff')!;
  const page={...diff,kind:'screen' as const,key:'preview',id:'preview',title:'確認用',mime:'text/html'};
  api.detail=async()=>({...clip,made:[diff,page],task_id:'task'});
  api.messages=async()=>({messages:[],more_before:false,more_after:false});
  api.versions=async id=>({made:[id===page.id?page:diff],more:false});
  api.content=async()=>new Response('<p>画面の本文</p>');
  const work=createWork('person',api);
  const view=render(()=><>
    <button onClick={()=>side.open('diff',diff.id)}>確認する</button>
    <Side screen={{route:{section:'work',id:'clip'},work,online:true,navigate:vi.fn(),registerGuard:()=>()=>{}}}/>
  </>);
  const origin=screen.getByText('確認する');
  origin.focus();
  fireEvent.click(origin);
  const nav=within(await screen.findByRole('navigation',{name:'資料の切り替え'}));
  await screen.findByRole('group',{name:'差分の行'});
  expect(nav.getAllByRole('button').map(button=>button.textContent)).toEqual(['差分','画面','タスク']);
  expect(nav.getByText('差分')).toHaveFocus();
  fireEvent.keyDown(nav.getByText('差分'),{key:'ArrowRight'});
  expect(nav.getByText('画面')).toHaveFocus();
  fireEvent.click(nav.getByText('画面'));flush();
  expect(await screen.findByTitle(page.title)).toHaveAttribute('srcdoc',expect.stringContaining('画面の本文'));
  expect(nav.getByText('画面')).toHaveAttribute('aria-pressed','true');
  fireEvent.keyDown(window,{key:'Escape'});
  await waitFor(()=>expect(origin).toHaveFocus());
  expect(side.current()).toBeUndefined();
  view.unmount();
  work.dispose();
});

test('横で開いた版だけを戻し、やり直せる',async()=>{
  const {api}=createFake();
  const undo=vi.spyOn(api,'undo'),redo=vi.spyOn(api,'redo');
  const work=createWork('person',api);
  history.replaceState(null,'','#/work/clip?side=diff&item=menu');
  render(()=><Side screen={{route:{section:'work',id:'clip'},work,online:true,navigate:vi.fn(),registerGuard:()=>()=>{}}}/>);
  fireEvent.click(await screen.findByText('元に戻す'));
  const again=await screen.findByText('やり直す');
  await waitFor(()=>expect(again).toBeEnabled());
  fireEvent.click(again);
  await screen.findByText('元に戻す');
  expect(undo).toHaveBeenCalledExactlyOnceWith('menu');
  expect(redo).toHaveBeenCalledExactlyOnceWith('menu');
  work.dispose();
});
