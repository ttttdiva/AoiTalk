import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import { createSignal, flush, untrack } from 'solid-js';
import Shell from './Shell';
import ScopePicker, { choices, type Picker } from './ScopePicker';
import { groupFor, hasContext, hasTabs } from './SubNav';
import { currentRoute, loginDestination } from './routes';
import type { Choice } from './projectChoice';

afterEach(()=>{
  vi.unstubAllGlobals();
  history.replaceState(null,'','/');
  localStorage.clear();
});

function mount(hash:string,personal=true) {
  history.replaceState(null,'','/?fake=1'+hash);
  return render(()=><Shell user={{id:'demo',username:'demo',display_name:'本人',auth_source:'local',role:'user'}}
    capabilities={{profile:personal?'personal':'enterprise',features:{autonomous_agent_runtime:personal}}}
    onLogout={vi.fn()} onPasswordChanged={vi.fn()}/>);
}

test('空の入口は今日、ログイン前の直リンクは対象を維持する',()=>{
  for(const next of [null,'','/','/at','/at/'])expect(loginDestination(next)).toEqual({section:'today'});
  expect(loginDestination('/at/#/work/clip')).toEqual({section:'work',id:'clip'});
  history.replaceState(null,'','/?fake=1');
  expect(currentRoute()).toEqual({section:'today'});
});

test('タスクとファイルは共通の切り替えを使い、Docsの検索欄と重ねない',()=>{
  for(const section of ['work','chat','board','desk'])expect(groupFor({section})).toBe('chat');
  for(const section of ['today','work','chat','board','desk','apps','settings','docs','meeting','clip','memories'])expect(hasTabs({section})).toBe(false);
  for(const section of ['calendar','reports','projects','tasks','files','photos','made'])
    expect(hasTabs({section})).toBe(true);
});

test('スペースとプロジェクトのヘッダーは会話、タスク、Docs、ファイルに共通で、部屋の別窓には出さない',()=>{
  for(const section of ['work','chat','tasks','calendar','projects','reports','docs','memories','files','photos','made'])
    expect(hasContext({section})).toBe(true);
  for(const section of ['today','desk','board','apps','settings','notifications'])expect(hasContext({section})).toBe(false);
  expect(hasContext({section:'chat',sub:'companion-window'})).toBe(false);
});

test('範囲を選べる画面だけに「すべて」を出し、すべてのスペースではプロジェクトをスペースごとに並べる',()=>{
  const row=(id:string,space_id:string)=>({id,name:id,space_id,owner_id:'u',is_completed:false});
  const groups=choices([{id:'a',name:'部内',can_write:true},{id:'b',name:'部外',can_write:true}],[row('p1','a'),row('p2','b')],{});
  const own={space:groups[0]!.space,project:groups[0]!.selected};
  const [mode,setMode]=createSignal<Picker>();
  const [ranges,setRanges]=createSignal(true);
  const [selected,setSelected]=createSignal<Choice>({...own,whole:true});
  render(()=><ScopePicker inline ranges={ranges()} anchor={document.body} mode={mode()} selected={selected()} groups={groups}
    busy={false} error="" choose={setSelected} show={setMode} reload={vi.fn()}/>);
  const names=()=>['スペース','プロジェクト'].map(name=>screen.getByRole('button',{name}).textContent);
  expect(names()).toEqual(['部内','すべてのプロジェクト']);
  fireEvent.click(screen.getByRole('button',{name:'スペース'}));flush();
  fireEvent.click(screen.getByRole('option',{name:'すべてのスペース'}));flush();
  expect(names()).toEqual(['すべてのスペース','すべてのプロジェクト']);
  setRanges(false);flush();
  expect(names()).toEqual(['部内','p1']);
  setRanges(true);flush();
  fireEvent.click(screen.getByRole('button',{name:'プロジェクト'}));flush();
  fireEvent.click(screen.getByRole('option',{name:'p2 · 部外'}));flush();
  expect(untrack(selected)).toEqual({space:groups[1]!.space,project:groups[1]!.selected});
  expect(names()).toEqual(['部外','p2']);
});

test('今日から初めて開くチャットは仕事の一覧に直接つながる', async()=>{
  mount('#/today');
  expect(await screen.findByRole('link',{name:'Chat'})).toHaveAttribute('href','/?fake=1#/work');
});

test('別画面を経由しても左のリンクとAlt+1が同じ仕事のチャットに戻る', {timeout:15000},async()=>{
  class Observer { observe() {} disconnect() {} }
  vi.stubGlobal('ResizeObserver',Observer);
  vi.stubGlobal('IntersectionObserver',Observer);
  mount('#/work/clip');
  await screen.findByRole('link',{name:/Today、返事がいる/});
  const link=screen.getByRole('link',{name:'Chat'});
  expect(link).toHaveAttribute('aria-current','page');
  fireEvent.click(screen.getByRole('link',{name:/Today、返事がいる/}));flush();
  await waitFor(()=>expect(location.hash).toBe('#/today'));
  expect(link).toHaveAttribute('href','/?fake=1#/work/clip');
  fireEvent.keyDown(window,{key:'1',altKey:true});flush();
  expect(location.hash).toBe('#/work/clip');
  await screen.findByRole('textbox',{name:'発言'},{timeout:10000});
  expect(screen.getByRole('link',{name:'Chat'})).toHaveAttribute('aria-current','page');
  expect(fireEvent.keyDown(window,{key:'h',ctrlKey:true})).toBe(false);flush();
  await waitFor(()=>expect(location.hash).toBe('#/today'));
});

test('会社版で個人向けの直リンクや管理者操作を提示しない', {timeout:15000},async()=>{
  mount('#/work/clip',false);
  await screen.findByRole('main',{name:'今日'},{timeout:10000});
  expect(screen.getByRole('link',{name:'Chat'})).toHaveAttribute('href','/?fake=1#/chat');
  expect(screen.getByRole('link',{name:'Today'})).toHaveAttribute('aria-current','page');
  expect(screen.queryByRole('button',{name:'画面を直す'})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'アカウント'}));flush();
  const menu=within(await screen.findByRole('menu'));
  expect(menu.getByText('すぐ書く')).toBeVisible();
  expect(menu.queryByText('サーバーを再起動')).toBeNull();
  fireEvent.keyDown(document,{key:'Escape'});flush();
  fireEvent.keyDown(window,{key:'k',ctrlKey:true});flush();
  const jump=within(await screen.findByRole('dialog',{name:'検索と移動'}));
  expect(jump.queryByText('仕事のチャット')).toBeNull();
  expect(jump.queryByText('サーバーを再起動')).toBeNull();
  expect(jump.getByText('スペースを選択')).toBeVisible();
  for (const title of ['担当の設定','自動化']) {
    fireEvent.input(jump.getByRole('searchbox'),{target:{value:title}});flush();
    expect(jump.queryByText(title+'を開く')).toBeNull();
  }
});

test('長い同名候補を絞り込み、変換確定と選択を分け、参加していない候補を除く',()=>{
  const name='同名のプロジェクト'.repeat(8);
  const projects=Array.from({length:501},(_,i)=>({id:'p'+i,name,owner_id:'u',space_id:'s',is_completed:false,is_participating:i!==500}));
  const groups=choices([{id:'s',name:'制作室',can_write:true}],projects,{});
  const [mode,setMode]=createSignal<Picker>();
  const choose=vi.fn();
  render(()=><ScopePicker inline ranges={false} anchor={document.body} mode={mode()} selected={undefined} groups={groups}
    busy={false} error="" choose={choose} show={setMode} reload={vi.fn()}/>);
  const trigger=screen.getByRole('button',{name:'プロジェクト'});
  fireEvent.click(trigger);flush();
  const field=screen.getByRole('combobox');
  expect(document.querySelectorAll('[role=option]')).toHaveLength(500);
  fireEvent.input(field,{target:{value:'p500'}});flush();
  expect(screen.getByRole('status')).toHaveTextContent('一致する項目がありません');
  fireEvent.input(field,{target:{value:'制作室 p499'}});flush();
  fireEvent.keyDown(field,{key:'Enter',isComposing:true});flush();
  expect(choose).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Enter'});flush();
  expect(choose).toHaveBeenCalledExactlyOnceWith({space:groups[0]!.space,project:projects[499]});
  expect(trigger).toHaveFocus();
});
