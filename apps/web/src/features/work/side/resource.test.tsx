import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { EditorView } from '@codemirror/view';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { createFake } from '../fake';
import { point, setPoint, setPointEnabled } from '../point';
import { createWork } from '../store';
import Doc from './Doc';
import Task from './Task';
import File from './File';
import { PointAction } from './resourcePoint';

if (!Range.prototype.getClientRects) Object.defineProperty(Range.prototype,'getClientRects',{configurable:true,value:()=>[]});
if (!Range.prototype.getBoundingClientRect) Object.defineProperty(Range.prototype,'getBoundingClientRect',{configurable:true,value:()=>new DOMRect()});
const panel={
  screen:{route:{section:'work'},user:{id:'me',role:'user',username:'me',auth_source:'local',display_name:'本人'},
    navigate:vi.fn(),registerGuard:()=>()=>{},online:true},close:vi.fn(),
};
afterEach(()=>{vi.unstubAllGlobals();setPoint(undefined);setPointEnabled(false);});

test('Docs の同名の子を区別し、続きのコードの本文も引用する',async()=>{
  const fetcher=vi.fn(async(url:string)=>{
    const more=url.includes('cursor=next');
    return Response.json({parent:{id:'clip',title:'取り込み'},ancestors:[],has_children_ids:[],next_cursor:more?null:'next',
      nodes:[{id:more?'b':'a',parent_id:'clip',title:'条件',body_json:{format:'doc_block',block_type:'code',content:more?'二':'一'}}]});
  });
  vi.stubGlobal('fetch',fetcher);
  render(()=><Doc {...panel} kind="doc" id="clip"/>);
  fireEvent.click(await screen.findByText('続きを表示'));
  fireEvent.click(await screen.findByText('二'));
  flush();
  expect(point()?.target).toEqual({kind:'doc',node_id:'b',label:'条件',quote:'条件\n二'});
  expect(fetcher).toHaveBeenCalledTimes(2);
});

test('タスクを再試行して選択中の本文だけを引用する',async()=>{
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(Response.json({},{status:404})).mockResolvedValueOnce(
    Response.json({id:'task',title:'作成',description:'説明の一部',status:'open',priority:'high'})));
  render(()=><Task {...panel} kind="task" id="task"/>);
  fireEvent.click(await screen.findByText('再試行'));
  const text=(await screen.findByText('説明の一部')).firstChild!;
  const range=document.createRange();
  range.setStart(text,3); range.setEnd(text,5);
  getSelection()!.removeAllRanges();
  getSelection()!.addRange(range);
  fireEvent.click(text.parentElement!);
  flush();
  expect(point()?.target).toEqual({kind:'task',task_id:'task',label:'作成',quote:'一部'});
});

test('ファイルの行を復元し末尾の改行で次行を含めない',async()=>{
  const fetcher=vi.fn<typeof fetch>(async()=>Response.json({content:'一\n二\n三'}));
  vi.stubGlobal('fetch',fetcher);
  render(()=><File {...panel} kind="file" id="memo.txt" target={{kind:'file',label:'メモ',path:'memo.txt',line:2}}/>);
  const host=await screen.findByLabelText('ファイルの内容');
  const view=EditorView.findFromDOM(host)!;
  expect(view.state.sliceDoc(view.state.selection.main.from,view.state.selection.main.to)).toBe('二');
  view.dispatch({selection:{anchor:4,head:0}});
  fireEvent.click(screen.getByText('指す'));flush();
  expect(point()?.target).toEqual({kind:'file',path:'memo.txt',label:'memo.txt:1–2',line:1,end:2,quote:'一\n二\n'});
  expect(fetcher.mock.calls[0]?.[0]).toBe('/api/explorer/content');
  expect(new Headers(fetcher.mock.calls[0]?.[1]?.headers).get('X-AoiTalk-Files')).toBe('path=_users%2Fuser_me%2Fmemo.txt');
});

test('作ったファイルは指定版を読み、切り替えても同名の作業ファイルを開かない',async()=>{
  const {api}=createFake();
  const revisions=await api.versions('menu');
  const made=revisions.made.map(item=>({...item,kind:'file' as const,path:'src/memo.txt'}));
  api.versions=async()=>({made,more:false});
  api.content=async id=>new Response(id==='first'?'前の本文':'今の本文');
  const work=createWork('viewer',api);
  const fetcher=vi.fn();
  vi.stubGlobal('fetch',fetcher);
  render(()=><File {...panel} screen={{...panel.screen,work}} kind="file" id="first"/>);
  expect(await screen.findByLabelText('ファイルの内容')).toHaveTextContent('前の本文');
  fireEvent.click(screen.getByLabelText('次の版'));
  await waitFor(()=>expect(screen.getByLabelText('ファイルの内容')).toHaveTextContent('今の本文'));
  expect(fetcher).not.toHaveBeenCalled();
  work.dispose();
});

test('仕事のチャットを使わない場合は項目の操作も隠す',()=>{
  const close=vi.fn();
  render(()=><PointAction close={close} target={()=>({kind:'task',label:'予定',task_id:'t',quote:'本文'})}/>);
  expect(screen.queryByRole('button')).toBeNull();
  setPointEnabled(true); flush();
  fireEvent.click(screen.getByText('直す・聞く'));flush();
  expect(close).toHaveBeenCalledOnce();
  expect(point()?.target.quote).toBe('本文');
});
