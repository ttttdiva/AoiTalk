import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Made } from '../api';
import { createFake } from '../fake';
import { point, setPoint } from '../point';
import { createWork } from '../store';
import Image, { adjust, rectangle } from './Image';
import Page, { developmentUrl, savedPage } from './Page';

afterEach(()=>{setPoint(undefined);vi.restoreAllMocks();});

function setup(kind:'screen'|'image') {
  const {api}=createFake();
  const item:Made={id:'newest',version:2,versions:2,handle:'Codex',seen:false,can_undo:false,summary:'',kind,key:'preview',title:'確認用',chat_id:'clip',chat_title:'入力欄',
    at:'2026-01-01T00:00:00Z',mime:kind==='image'?'image/png':'text/html'};
  api.versions=async()=>({made:[item,{...item,id:'first',version:1}],more:false});
  api.seen=vi.fn(api.seen);
  const props={route:{section:'made'},work:createWork('viewer',api),online:true,navigate:vi.fn(),registerGuard:()=>vi.fn()};
  return {props,api,item};
}

test('開発サーバーは作った物の経路と同じループバックだけを開く',()=>{
  expect(developmentUrl('http://127.0.0.1:5183/a')).toBe('http://127.0.0.1:5183/a');
  for (const value of ['file:///tmp/a','http://127.0.0.1:3000','http://127.0.0.1:3002',
    'http://127.0.0.1:8080@invalid.test/','https://127.0.0.1:8080','javascript:void(0)','/api/aoidots/made/123/content']) {
    expect(developmentUrl(value)).toBeUndefined();
  }
});

test('保存画面を読み込む前に外部通信、移動、スクリプトを無効化する',()=>{
  const html=savedPage('<meta http-equiv="refresh" content="0;url=//bad"><base href="//bad"><script>void 0</script>'+
    '<iframe src="https://bad"></iframe><a href="//bad">本文</a><input autofocus>');
  const doc=new DOMParser().parseFromString(html,'text/html');
  expect(doc.head.firstElementChild?.getAttribute('content')).toContain("default-src 'none'");
  expect(doc.querySelector('script,iframe,base,[autofocus],[href],meta[http-equiv=refresh]')).toBeNull();
  expect(doc.body.textContent).toContain('本文');
});

test('画面の再試行と、幅変更、版の移動、読み直しで当該版を使う',async()=>{
  const {api,props}=setup('screen');
  const content=vi.fn(async(id:string)=>new Response('<h1>'+id+'</h1>')).mockRejectedValueOnce(new Error());
  api.content=content;
  render(()=><Page kind="page" id="newest" close={vi.fn()} screen={props}/>);
  fireEvent.click(await screen.findByText('再試行'));
  const frame=await screen.findByTitle('確認用');
  expect(frame).toHaveAttribute('sandbox','allow-same-origin');
  expect(frame.getAttribute('srcdoc')).toContain('newest');
  fireEvent.change(screen.getByLabelText('画面の幅'),{target:{value:'390px'}});
  flush();
  expect(frame.parentElement).toHaveStyle({width:'390px'});
  fireEvent.click(screen.getByLabelText('前の版'));
  await waitFor(()=>expect(screen.getByTitle('確認用').getAttribute('srcdoc')).toContain('first'));
  expect(screen.getByLabelText('版')).toHaveValue('first');
  expect(screen.queryByLabelText('読み直す')).toBeNull();
  fireEvent.click(screen.getByLabelText('次の版'));
  await waitFor(()=>expect(screen.getByTitle('確認用').getAttribute('srcdoc')).toContain('newest'));
});

test('逆向きに囲んでも画像外にはみ出さず、矢印で移動・拡縮できる',()=>{
  expect(rectangle([1.2,.75],[-.5,.25])).toEqual([0,.25,1,.5]);
  expect(adjust([0,.5,.5,.5],'ArrowDown',false)).toEqual([0,.5,.5,.5]);
  expect(adjust([0,.5,.5,.5],'ArrowRight',true)).toEqual([0,.5,.52,.5]);
});

test('拡大表示でも画像の札には元の版と位置、指した内容が残る',async()=>{
  const {api,props}=setup('image');
  api.content=async()=>new Response('PNG');
  const revoke=vi.fn();
  const original=URL;
  vi.stubGlobal('URL',class extends original {static override createObjectURL=()=> 'blob:picture';static override revokeObjectURL=revoke;});
  try {
    const view=render(()=><Image kind="image" id="newest" close={vi.fn()} screen={props}/>);
    const image=await screen.findByAltText('確認用');
    Object.defineProperties(image,{naturalWidth:{value:1000},naturalHeight:{value:500}});
    fireEvent.load(image);
    flush();
    fireEvent.click(screen.getByLabelText('拡大'));
    fireEvent.click(screen.getByText('指す'));
    flush();
    const frame=screen.getByLabelText('画像の範囲');
    expect(frame).toHaveStyle({width:'150%'});
    fireEvent.keyDown(frame,{key:'Enter'});
    flush();
    expect(point()?.target).toMatchObject({kind:'image',made_id:'newest',area:[.4,.4,.2,.2],quote:expect.stringContaining('200×100')});
    view.unmount();
    expect(revoke).toHaveBeenCalledWith('blob:picture');
  } finally {vi.unstubAllGlobals();}
});

test('開発画面は明示した時だけ別の枠で動き、指す時は保存版に戻る',async()=>{
  const {api,props,item}=setup('screen');
  item.key='screen:http://127.0.0.1:5183/preview';
  api.content=async()=>new Response('<h1>確認用</h1>');
  render(()=><Page kind="page" id="newest" close={vi.fn()} screen={props}/>);
  expect(await screen.findByTitle('確認用')).not.toHaveAttribute('src');
  fireEvent.change(screen.getByLabelText('表示する画面'),{target:{value:'live'}});
  flush();
  const live=screen.getByTitle('確認用');
  expect(live).toHaveAttribute('src','http://127.0.0.1:5183/preview');
  expect(live).toHaveAttribute('sandbox','allow-scripts');
  fireEvent.click(screen.getByText('指す'));
  flush();
  expect(screen.getByTitle('確認用')).toHaveAttribute('sandbox','allow-same-origin');
  expect(screen.getByText('指す')).toHaveAttribute('aria-pressed','true');
  fireEvent.keyDown(window,{key:'Escape'});
  flush();
  expect(screen.getByText('指す')).toHaveAttribute('aria-pressed','false');
});

test('開発画面を直接読めない時は同じ版の保存画像を指す',async()=>{
  const {api,props,item}=setup('screen');
  item.key='http://127.0.0.1:5183/demo';
  item.mime='image/png';
  const content=vi.fn(async(_id:string,query?:{path?:string|null})=>new Response(query?.path?'<h1>画面</h1>':'PNG'));
  api.content=content;
  const original=URL;
  vi.stubGlobal('URL',class extends original {static override createObjectURL=()=> 'blob:picture';static override revokeObjectURL=vi.fn();});
  try {
    render(()=><Page kind="page" id="newest" close={vi.fn()} screen={props}/>);
    await screen.findByAltText('確認用');
    fireEvent.change(screen.getByLabelText('表示する画面'),{target:{value:'live'}});
    flush();
    expect(screen.getByTitle('確認用')).toHaveAttribute('src',item.key);
    fireEvent.click(screen.getByText('指す'));
    const picture=await screen.findByAltText('確認用');
    fireEvent.load(picture);
    flush();
    expect(screen.getByText('指す')).toHaveAttribute('aria-pressed','true');
    expect(screen.getByLabelText('表示する画面')).toHaveValue('picture');
    expect(screen.getByLabelText('版')).toHaveValue('newest');
    expect(content).toHaveBeenLastCalledWith('newest',{});
  } finally {vi.unstubAllGlobals();}
});
