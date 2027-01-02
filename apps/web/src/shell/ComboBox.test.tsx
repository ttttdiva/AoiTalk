import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { expect, test, vi } from 'vitest';
import { referenceOptions } from '../features/tasks/Controls';
import { ComboBox } from './ComboBox';

const spaces=[{id:'a',name:'FWD',can_write:true},{id:'b',name:'制作室',can_write:false}];
const projects=spaces.map(space=>({id:'p'+space.id,space_id:space.id,owner_id:'u',name:'企画',is_completed:false}));
function setup() {
  const change=vi.fn();
  const [items,setItems]=createSignal(projects);
  render(()=><form>
    <ComboBox label="表示範囲" name="project" value="pa" change={change} options={items().map(item=>(
      {value:item.id,label:item.name,detail:spaces.find(space=>space.id===item.space_id)!.name}))}/>
    <button type="button">次へ</button>
  </form>);
  const trigger=screen.getByRole('button',{name:'表示範囲'});
  fireEvent.click(trigger);flush();
  const search=screen.getByRole('combobox',{name:'表示範囲を検索'});
  return {trigger,search,change,setItems};
}

test('所属を含めて検索し、選択中の値とキーボード移動を分離する',()=>{
  const {trigger,search,change}=setup();
  expect(search).toHaveFocus();
  expect(screen.getByRole('option',{name:/企画.*FWD/})).toHaveAttribute('aria-selected','true');
  fireEvent.input(search,{target:{value:'ＦＷＤ 企画'}});flush();
  expect(screen.getAllByRole('option')).toHaveLength(1);
  fireEvent.input(search,{target:{value:'企画'}});flush();
  fireEvent.keyDown(search,{key:'End'});flush();
  expect(search).toHaveAttribute('aria-activedescendant',screen.getByRole('option',{name:/企画.*制作室/}).id);
  fireEvent.keyDown(search,{key:'Enter',isComposing:true});flush();
  expect(change).not.toHaveBeenCalled();
  fireEvent.keyDown(search,{key:'Enter'});flush();
  expect(change).toHaveBeenCalledExactlyOnceWith('pb');
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute('aria-expanded','false');
});

test('候補から外れた案件は確定できず、Escと外側クリックは変更しない',()=>{
  const {search,change,setItems}=setup();
  fireEvent.input(search,{target:{value:'制作室 企画'}});flush();
  setItems(projects.slice(0,1));flush();
  expect(screen.queryByRole('option')).toBeNull();
  fireEvent.keyDown(search,{key:'Enter'});flush();
  fireEvent.keyDown(search,{key:'Escape'});flush();
  const fixed=screen.getByLabelText('表示範囲');
  expect(fixed).toHaveFocus();
  expect(fixed.tagName).toBe('SPAN');
  fireEvent.keyDown(fixed,{key:'ArrowDown'});flush();
  fireEvent.pointerDown(screen.getByText('次へ'));flush();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(change).not.toHaveBeenCalled();
  expect(new FormData(fixed.closest('form')!).get('project')).toBe('pa');
});

test.each(['/','?'])('閉じた検索付き選択欄は %s を画面のショートカットに渡す',key=>{
  const {trigger,search,change}=setup();
  fireEvent.keyDown(search,{key:'Escape'});flush();
  expect(fireEvent.keyDown(trigger,{key,cancelable:true})).toBe(true);flush();
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAttribute('aria-expanded','false');
  expect(change).not.toHaveBeenCalled();
});

test('参照範囲は読み取り専用だけを並べ、完了済み・削除済みは選択中だけ残す',()=>{
  const allSpaces=[...spaces,{id:'c',name:'空室',can_write:true}];
  const rows=[
    {id:'pa',space_id:'a',owner_id:'u',name:'進行中',is_completed:false},
    {id:'pb',space_id:'b',owner_id:'u',name:'終わった企画',is_completed:true},
    {id:'pd',space_id:'a',owner_id:'u',name:'消えた企画',is_completed:false,deleted_at:'2026-12-19T00:00:00Z'},
  ];
  const names=new Map(allSpaces.map(space=>[space.id,space.name]));
  const values=(selected?:string)=>referenceOptions(names,allSpaces,rows,selected).map(option=>option.value);
  // 完了済み・削除済みは出ず、表示できる案件が無いスペース（b・c）も出ない
  expect(values()).toEqual(['browse:space:a','browse:project:pa']);
  // 選択中の完了済みプロジェクトは「（完了）」付きで残り、所属スペースも残る
  expect(values('browse:project:pb')).toEqual(['browse:space:a','browse:space:b','browse:project:pa','browse:project:pb']);
  expect(referenceOptions(names,allSpaces,rows,'browse:project:pb').at(-1)?.label).toBe('終わった企画（完了）');
  // 選択中のスペースは配下が無くても残る
  expect(values('browse:space:c')).toEqual(['browse:space:a','browse:space:c','browse:project:pa']);
});

test('選択済みのスペースが一つならショートカットでもメニューを開かない',()=>{
  const toggle=vi.fn();
  render(()=><ComboBox label="スペース" value="a" options={[{value:'a',label:'制作室'}]} change={vi.fn()}
    control={{open:true,toggle,busy:false,error:'',retry:vi.fn(),shortcut:'Alt+Shift+s'}}/>);
  flush();
  expect(screen.getByText('制作室').tagName).toBe('SPAN');
  expect(screen.queryByRole('button')).toBeNull();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(toggle).toHaveBeenCalledWith(false);
});

test.each([0,1])('外部検索は初期候補が%d件でも別の候補を探せる',count=>{
  const search=vi.fn();
  render(()=><ComboBox label="モデル" value="a" options={[{value:'a',label:'選択中'}].slice(0,count)}
    onQueryChange={search} change={vi.fn()}/>);
  fireEvent.click(screen.getByRole('button',{name:'モデル'}));flush();
  fireEvent.input(screen.getByRole('combobox'),{target:{value:'another'}});flush();
  expect(search).toHaveBeenCalledWith('another');
});
