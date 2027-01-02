import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Catalog from './Catalog';

const base='/api/docs/supertag-apps';
const reply=(value:unknown, status=200)=>Response.json(value,{status});
const click=(text:string)=>{fireEvent.click(screen.getByText(text));flush();};
async function boot(extra:(url:URL, request:RequestInit)=>Response|undefined) {
  const calls=vi.fn<typeof fetch>(async (url,init)=>{
    if (url===base) return reply({apps:['photo','music','contact','ledger'].map(id=>({id,name:id}))});
    return extra(new URL(String(url),location.origin),init || {}) ?? reply({},404);
  });
  vi.stubGlobal('fetch',calls);
  const navigate=vi.fn();
  const open=vi.fn();
  const close=vi.fn();
  render(()=><Catalog screen={{online:true,route:{section:'docs'},registerGuard:()=>()=>{},navigate}}
    open={open} close={close} project={null}/>);
  await screen.findByText('music');
  return {calls,navigate,open,close};
}
afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();});

test('Supertagアプリは選択前に個人情報や外部検索を取得しない',async()=>{
  const {calls,navigate}=await boot(()=>undefined);
  expect(calls).toHaveBeenCalledTimes(1);
  click('photo');
  expect(navigate).toHaveBeenCalledWith('files',undefined,'photos');
});

test('音楽は外部接続が無効でも本人のライブラリを開け、別ホストへのURLを拒否する',async()=>{
  const {calls,open}=await boot(url=>{
    if (url.pathname.endsWith('/status')) return reply({available:false,reason:'disabled'});
    if (url.pathname.endsWith('/library')) return reply({items:[{
      node_id:'node',type:'track',id:'m',name:'練習曲',artists:['演奏者'],external_url:'https://example.invalid/track/m',
    }]});
  });
  click('music');
  await screen.findByText('練習曲');
  expect(screen.queryByRole('link')).toBeNull();
  expect(screen.queryByText('Spotifyで検索')).toBeNull();
  click('Docsで開く');
  expect(open).toHaveBeenCalledWith('node');
  expect(calls.mock.calls.every(([url])=>String(url).startsWith(base))).toBe(true);
});

test('連絡先詳細の紐付けが異なる場合は本人の画像を要求しない',async()=>{
  const {calls}=await boot(url=>{
    if (url.pathname.endsWith('/records')) return reply({items:[{title:'テスト連絡先',id:'a'}]});
    if (url.pathname.endsWith('/records/a')) return reply({contact:{title:'別の人',id:'b'},accounts:[],interactions:[]});
  });
  click('contact');await screen.findByText('テスト連絡先');click('テスト連絡先');
  await waitFor(()=>expect(calls.mock.calls.some(([url])=>String(url).endsWith('/records/a'))).toBe(true));
  expect(screen.queryByText('別の人')).toBeNull();
  expect(calls.mock.calls.some(([url])=>String(url).endsWith('contact-media'))).toBe(false);
});

test('家計簿はユーザー情報の家計簿画面へ移動する',async()=>{
  const {calls,navigate}=await boot(()=>undefined);
  click('ledger');
  expect(navigate).toHaveBeenCalledWith('personal','finance');
  expect(calls).toHaveBeenCalledTimes(1);
});
