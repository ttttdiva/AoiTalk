import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { bookmarkTree, Bookmarks, type Bookmark } from './LocationsMenu';

const folder: Bookmark = { id:'a', name:'資料', path:'aoitalk-bookmark-folder:a', kind:'folder',sort_order:1 };
const first = { id:'b', name:'設計', path:'_users/user_ann/design', parent_id:'a',sort_order:2 };
const second = { id:'c', name:'原稿', path:'_users/user_ann/note.md', parent_id:'a',sort_order:3 };
const outside = { id:'d',name:'画像',path:'_users/user_ann/pictures',sort_order:4 };
const root = '_users/user_ann';
const button = (name:string) => screen.getByRole('button',{name});
const key = (name:string, key:string, shiftKey=false) => {
  const target = button(name);
  target.focus();
  fireEvent.keyDown(target,{ key,shiftKey });
  flush();
};

async function mount() {
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
    if (init?.method==='PATCH') return Response.json({success:true});
    return Response.json({bookmarks:[second,first,folder,outside]});
  });
  vi.stubGlobal('fetch',fetcher);
  render(() => <Bookmarks nav={{route:{section:'files'}, navigate:vi.fn(), online:true,registerGuard:()=>()=>{}}}
    detached={false} sidebar={{}} launchers={false} revision={0} focusOnMount={()=>false} change={vi.fn()}
    takeDragged={()=>[]} focusCanvas={vi.fn()} source={{kind:'user',id:'ann'}}
    access={{title:'マイファイル',write:true,remove:true}} path={root} close={vi.fn()} visit={vi.fn()} online/>);
  await screen.findByText('資料');
  return fetcher;
}

afterEach(()=>vi.unstubAllGlobals());

test('同じパスの別項目と孤児を維持し、兄弟内の順序を使う',()=>{
  const duplicate={...first,id:'b2',parent_id:'missing'};
  const groups=bookmarkTree([second,first,outside,duplicate,folder]);
  expect(groups.get('')?.map(i=>i.id)).toEqual(['a','b2','d']);
  expect(groups.get('a')).toEqual([first,second]);
});

test('ツリーを初期展開し、左右キーで親子を移動・折り畳みする',async()=>{
  await mount();
  expect(screen.getByText('設計')).toBeVisible();
  key('資料','ArrowRight');
  expect(button('設計')).toHaveFocus();
  key('設計','ArrowLeft');
  expect(button('資料')).toHaveFocus();
  key('資料','ArrowLeft');
  expect(screen.queryByText('設計')).toBeNull();
  expect(button('画像')).toBeVisible();
  key('資料','ArrowRight');
  expect(button('原稿')).toBeVisible();
});

test('並べ替えは同一階層内だけで、入力フォームは必要な時だけ表示する',async()=>{
  const fetcher=await mount();
  key('設計','ArrowUp',true);
  key('原稿','ArrowDown',true);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(screen.queryByLabelText('ブックマークフォルダ名')).toBeNull();
  fireEvent.click(button('フォルダ作成')); flush();
  const input=await screen.findByLabelText('ブックマークフォルダ名');
  await waitFor(()=>expect(input).toHaveFocus());
  fireEvent.keyDown(input,{key:'Escape', keyCode:229});flush();
  expect(input).toBeVisible();
  fireEvent.keyDown(input,{key:'Escape'});flush();
  expect(screen.queryByLabelText('ブックマークフォルダ名')).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});
