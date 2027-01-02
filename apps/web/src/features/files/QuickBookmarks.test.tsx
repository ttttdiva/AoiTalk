import { UploadProvider } from './Uploads';
import { DownloadProvider } from './Downloads';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from './index';
import { QuickBookmarks } from './QuickBookmarks';
import type { Bookmark } from './LocationsMenu';

const home='_users/user_ann';
const group:Bookmark={id:'a',kind:'folder',name:'Ａ 制作資料',path:'aoitalk-bookmark-folder:a'};
const child:Bookmark={id:'b',parent_id:'a',name:'D デザイン',path:home+'/design'};
const notes:Bookmark={id:'c',name:'議事録.md',path:home+'/notes.md'};
const items=[group,child,notes];
const item=(name:string)=>screen.getByRole('menuitem',{name});
function key(key:string,options:KeyboardEventInit={}) {
  fireEvent.keyDown(document.activeElement ?? window,{key,...options});
  flush();
}
async function quick(bookmarks:Bookmark[]=items) {
  const execute=vi.fn<(row:Bookmark,signal:AbortSignal)=>Promise<void>>().mockResolvedValue(undefined);
  const dismiss=vi.fn();
  const view=render(()=><QuickBookmarks execute={execute} load={()=>Promise.resolve(bookmarks)} dismiss={dismiss}/>);
  await waitFor(()=>expect(item(group.name)).toHaveFocus());
  return {execute,dismiss,view};
}

afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});

test('階層ごとの先頭文字で開き、Escと左キーは一段だけ戻して起点にフォーカスする',async()=>{
  const {execute,dismiss}=await quick();
  for(const back of ['Escape','ArrowLeft','Backspace']) {
    key('a');
    await waitFor(()=>expect(item(child.name)).toHaveFocus());
    expect(item(group.name)).toHaveAttribute('aria-expanded','true');
    key(back);
    expect(screen.queryByRole('menuitem',{name:child.name})).toBeNull();
    expect(item(group.name)).toHaveFocus();
    expect(dismiss).not.toHaveBeenCalled();
  }
  key('ArrowRight');
  await waitFor(()=>expect(item(child.name)).toHaveFocus());
  key('d');
  expect(execute).toHaveBeenCalledTimes(1);
  expect(execute.mock.calls[0]?.[0]).toEqual(child);
  key('Escape');
  key('Escape');
  expect(dismiss).toHaveBeenCalledTimes(1);
});

test('IME中・修飾キー・長押しでは起動しない。同じ頭文字は巡回だけ、Enterで確定',async()=>{
  const other={...notes,id:'other',name:'議案.md',path:home+'/other.md'};
  const {execute,dismiss}=await quick([...items,other]);
  for(const extra of [{isComposing:true},{keyCode:229},{repeat:true},{altKey:true},{ctrlKey:true},{metaKey:true},{shiftKey:true}]) {
    key('a',extra);key('議',extra);key('Enter',extra);key('Escape',extra);
  }
  expect(screen.getAllByRole('menu')).toHaveLength(1);
  expect(dismiss).not.toHaveBeenCalled();
  expect(item(group.name)).toHaveFocus();
  key('議');expect(item(notes.name)).toHaveFocus();
  key('議');expect(item(other.name)).toHaveFocus();
  expect(execute).not.toHaveBeenCalled();
  key('Enter');key('Enter',{repeat:true});
  expect(execute).toHaveBeenCalledTimes(1);
  expect(execute.mock.calls[0]?.[0]).toEqual(other);
});

test('実行中は重複せず、失敗後の明示再試行だけ受け付け、閉じると通信を中止する',async()=>{
  const {execute,view}=await quick();
  let reject!: (reason:Error)=>void;
  execute.mockImplementationOnce(()=>new Promise<void>((_,fail)=>{reject=fail;}));
  key('議');key('議');fireEvent.click(item(notes.name));flush();
  expect(execute).toHaveBeenCalledTimes(1);
  reject(new Error('test'));
  await screen.findByRole('alert');
  expect(execute).toHaveBeenCalledTimes(1);
  key('議');
  expect(execute).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('alert')).toBeNull();
  const signal=execute.mock.calls[1]![1];
  expect(signal.aborted).toBe(false);
  view.unmount();
  expect(signal.aborted).toBe(true);
});

test('Alt+Aは常設欄の折り畳みを維持し、Escで起点に復帰。別所有者の行を表示しない',async()=>{
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1200);
  const fetcher=vi.fn<typeof fetch>().mockImplementation(async raw=>{
    const url=new URL(String(raw),'https://local.invalid');
    if(url.pathname.endsWith('/bookmarks'))return Response.json({bookmarks:[...items,{id:'hidden',name:'非公開',path:'_users/user_other/test'}]});
    if(url.pathname.endsWith('/list'))return Response.json({success:true,current_path:home,parent_path:'_users',directories:[],files:[]});
    return Response.json({}, {status:403});
  });
  vi.stubGlobal('fetch',fetcher);
  render(()=><UploadProvider><DownloadProvider><Screen route={{section:'files'}} user={{id:'ann',username:'ann',display_name:'杏',role:'user',auth_source:'local'}}
    online navigate={vi.fn()} registerGuard={()=>()=>{}}/></DownloadProvider></UploadProvider>);
  const bar=await screen.findByRole('complementary',{name:'ブックマーク'});
  const source=await within(bar).findByRole('button',{name:group.name});
  source.focus();fireEvent.click(source);flush();
  expect(source).toHaveAttribute('aria-expanded','false');
  for(const extra of [{repeat:true},{isComposing:true},{keyCode:229},{shiftKey:true}]) key('a',{altKey:true,...extra});
  expect(screen.queryByRole('menu')).toBeNull();
  let finish!:(response:Response)=>void;
  fetcher.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
  key('a',{altKey:true});
  expect(item(group.name)).toHaveFocus();
  expect(screen.queryByText('読み込み中…')).toBeNull();
  expect(screen.queryByRole('menuitem',{name:'非公開'})).toBeNull();
  key('a');
  await waitFor(()=>expect(item(child.name)).toHaveFocus());
  finish(Response.json({bookmarks:[...items,{id:'hidden',name:'非公開',path:'_users/user_other/test'}]}));
  await new Promise(resolve=>setTimeout(resolve,0));
  flush();
  expect(item(child.name)).toHaveFocus();
  key('Escape');key('Escape');
  await waitFor(()=>expect(source).toHaveFocus());
  expect(screen.queryByRole('menu')).toBeNull();
  expect(source).toHaveAttribute('aria-expanded','false');
  expect(within(bar).queryByText(child.name)).toBeNull();
  expect(fetcher.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
});

test.each([true,false])('権限失効・登録削除と実行が競合しても移動しない（パス確認が先 %s）',async infoFirst=>{
  vi.spyOn(Element.prototype,'clientWidth','get').mockReturnValue(1200);
  let reads=0;
  let finish!:(response:Response)=>void, info!:(response:Response)=>void;
  const navigate=vi.fn();
  const fetcher=vi.fn<typeof fetch>(async raw=>{
    const url=new URL(String(raw),'https://local.invalid');
    if(url.pathname.endsWith('/bookmarks')) {
      if(!reads++)return Response.json({bookmarks:[notes]});
      return new Promise(resolve=>{finish=resolve;});
    }
    if(url.pathname.endsWith('/info'))return new Promise(resolve=>{info=resolve;});
    return Response.json({success:true,current_path:home,parent_path:'_users',directories:[],files:[]});
  });
  vi.stubGlobal('fetch',fetcher);
  render(()=><UploadProvider><DownloadProvider><Screen route={{section:'files'}} user={{id:'ann',username:'ann',display_name:'杏',role:'user',auth_source:'local'}}
    online navigate={navigate} registerGuard={()=>()=>{}}/></DownloadProvider></UploadProvider>);
  const trigger=await screen.findByRole('button',{name:notes.name});
  trigger.focus();
  key('a',{altKey:true});
  expect(item(notes.name)).toHaveFocus();
  key('Enter');
  const ok=()=>info(Response.json({name:notes.name,is_directory:true}));
  if(infoFirst)ok();
  else finish(Response.json({detail:'閲覧不可'},{status:403}));
  await new Promise(resolve=>setTimeout(resolve,0));
  flush();
  if(infoFirst)finish(Response.json({bookmarks:[]}));
  else ok();
  await screen.findByRole('alert');
  expect(screen.queryByRole('menuitem')).toBeNull();
  expect(navigate).not.toHaveBeenCalled();
  expect(fetcher.mock.calls.filter(([url])=>String(url).includes('/list'))).toHaveLength(1);
  key('Escape');
  await waitFor(()=>expect(document.activeElement).toHaveAttribute('data-bookmark-list'));
});
