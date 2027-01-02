import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { createFake } from '../fake';
import { pointAt } from '../point';
import { createWork } from '../store';
import Diff from './Diff';
import { highlight, lineRef, type Line } from './diffLines';

vi.mock('../point',()=>({pointAt:vi.fn()}));
afterEach(()=>{vi.restoreAllMocks();});

test('前の版と今の版で変わった日本語だけを強調し、引用には元の空白を残す',()=>{
  const lines:Line[]=[{kind:'del',old:20,text:'  赤い車です。'},{kind:'add',new:21,text:'  青い車です。'}];
  const marks=highlight(lines);
  expect(marks.get(lines[0]!)?.filter(p=>p.changed)).toEqual([{changed:true,text:'赤い'}]);
  expect(marks.get(lines[1]!)?.map(p=>p.text).join('')).toBe(lines[1]!.text);
  expect(lineRef('id','src/app.ts',lines,0,0)).toMatchObject({quote:'  赤い車です。',side:'old',line:20});
  expect(lineRef('id','src/app.ts',lines,1,0)).toMatchObject({quote:'-  赤い車です。\n+  青い車です。',side:'new',line:21});
});

test('長い行でも参照の上限を越えずサロゲートペアを切らない',()=>{
  const line:Line={kind:'same',old:1,new:1,text:' '.repeat(7997)+'𠮷野家'};
  const ref=lineRef('id','a'.repeat(500),[line],0,0);
  expect(ref.label.length).toBeLessThanOrEqual(300);
  expect(ref.quote).toBe(' '.repeat(7997)+'\n…');
});

function mount(api:ReturnType<typeof createFake>['api']) {
  const work=createWork('user',api);
  render(()=><Diff kind="diff" id="menu" close={()=>{}} screen={{
    route:{section:'made'},work,online:true,navigate:()=>{},registerGuard:()=>()=>{},
  }}/>);
  return work;
}

test('前に見た版を選び、上下と Shift で範囲を伸ばして Enter で指す',async()=>{
  const {api}=createFake();
  const versions=await api.versions('menu');
  versions.made[1]!.seen=true;
  vi.spyOn(api,'versions').mockResolvedValue(versions);
  const diff=vi.spyOn(api,'diff');
  const work=mount(api);
  const group=await screen.findByRole('group',{name:'差分の行'});
  expect(diff).toHaveBeenCalledWith('menu',{since:1});
  expect(screen.getByRole('combobox')).toHaveValue('first');
  const rows=group.querySelectorAll('button');
  rows[0]!.focus();
  fireEvent.keyDown(rows[0]!,{key:'ArrowDown'});flush();
  expect(rows[1]).toHaveFocus();
  fireEvent.keyDown(rows[1]!,{key:'ArrowDown',shiftKey:true});flush();
  expect(rows[2]).toHaveFocus();
  fireEvent.keyDown(rows[2]!,{key:'Enter'});flush();
  expect(vi.mocked(pointAt).mock.calls.at(-1)?.[0]).toMatchObject({kind:'diff',path:'src/ClipMenu.tsx',line:18,end:19,made_id:'menu',quote:'left: clientX,\ntop: clientY'});
  fireEvent.change(screen.getByLabelText('表示する版'),{target:{value:''}});flush();
  await waitFor(()=>expect(diff).toHaveBeenLastCalledWith('menu',{}));
  fireEvent.change(screen.getByLabelText('表示する版'),{target:{value:'show:first'}});flush();
  await waitFor(()=>expect(diff).toHaveBeenLastCalledWith('first',{}));
  expect(screen.getByRole('combobox')).toHaveFocus();
  work.dispose();
});

test('再試行まで既読にせず、長い差分は選んだファイルだけを読み直す',async()=>{
  const {api}=createFake();
  const change=await api.diff('menu');
  const cut={...change.files[0]!,hunks:[],cut:true};
  const diff=vi.spyOn(api,'diff').mockRejectedValueOnce(new Error('接続が切れました')).mockResolvedValueOnce({...change,files:[cut]});
  const seen=vi.spyOn(api,'seen');
  const work=mount(api);
  const retry=await screen.findByText('再試行');
  expect(seen).not.toHaveBeenCalled();
  fireEvent.click(retry);
  fireEvent.click(await screen.findByText('長い差分を読む'));
  await screen.findByRole('group',{name:'差分の行'});
  expect(seen).toHaveBeenCalledTimes(1);
  expect(diff).toHaveBeenLastCalledWith('menu',{path:cut.path,context:3});
  fireEvent.click(screen.getByText('周りの行を開く'));
  expect(diff).toHaveBeenLastCalledWith('menu',{path:cut.path,context:15});
  work.dispose();
});

test('改名した画像は比較元の版とパスで取得し、削除済みなら変更前だけを表示する',async()=>{
  const {api}=createFake();
  const versions=await api.versions('menu');
  versions.made[1]!.seen=true;
  vi.spyOn(api,'versions').mockResolvedValue(versions);
  const change=await api.diff('menu');
  const file={...change.files[0]!,binary:true,hunks:[],added:0,removed:0};
  vi.spyOn(api,'diff').mockResolvedValue({...change,files:[
    {...file,path:'after.png',change:'renamed',old_path:'before.png'},
    {...file,path:'gone.png',change:'deleted'},
  ]});
  const url=vi.spyOn(api,'contentUrl');
  const work=mount(api);
  await screen.findByAltText('変更後');
  expect(url).toHaveBeenCalledWith('first',{path:'before.png',side:'new'});
  expect(url).toHaveBeenCalledWith('menu',{path:'after.png',side:'new'});
  fireEvent.click(screen.getByText('gone.png'));flush();
  expect(screen.queryByAltText('変更後')).toBeNull();
  expect(url).toHaveBeenCalledWith('first',{path:'gone.png',side:'new'});
  work.dispose();
});

test('ファイル単位の差分にも収まらない場合は、版ごとに本文を取得し指せる',async()=>{
  const {api}=createFake();
  const change=await api.diff('menu');
  const cut={...change.files[0]!,hunks:[],cut:true};
  vi.spyOn(api,'diff').mockResolvedValue({...change,files:[cut]});
  const content=vi.spyOn(api,'content');
  const work=mount(api);
  fireEvent.click(await screen.findByText('長い差分を読む'));
  await waitFor(()=>expect(screen.getByText('選択箇所を指す')).toBeEnabled());
  expect(content).toHaveBeenCalledWith('menu',{path:cut.path,side:'new'});
  fireEvent.click(screen.getByText('選択箇所を指す'));
  expect(vi.mocked(pointAt).mock.calls.at(-1)?.[0]).toMatchObject({kind:'diff',made_id:'menu',quote:'left: clientX,'});
  work.dispose();
});

test('差分の行はポインターを離した後のクリックで一度だけ開く',async()=>{
  const work=mount(createFake().api);
  const group=await screen.findByRole('group',{name:'差分の行'});
  const row=group.querySelectorAll('button')[1]!;
  const previous=Object.getOwnPropertyDescriptor(document,'elementFromPoint');
  Object.defineProperty(document,'elementFromPoint',{configurable:true,value:()=>row});
  group.setPointerCapture=vi.fn();
  vi.mocked(pointAt).mockClear();
  try {
    fireEvent.pointerDown(row,{button:0,isPrimary:true,pointerId:1});flush();
    fireEvent.pointerUp(group,{pointerId:1});flush();
    expect(pointAt).not.toHaveBeenCalled();
    fireEvent.click(group,{detail:1});flush();
    expect(pointAt).toHaveBeenCalledTimes(1);
    expect(vi.mocked(pointAt).mock.calls[0]![0]).toMatchObject({line:18,side:'new'});
  } finally {
    if (previous) Object.defineProperty(document,'elementFromPoint',previous);
    else Reflect.deleteProperty(document,'elementFromPoint');
    work.dispose();
  }
});
