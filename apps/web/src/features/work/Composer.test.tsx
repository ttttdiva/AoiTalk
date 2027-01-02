import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { mockUploadRequests } from '../../mockUploadRequests';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { ApiError } from '../../platform';
import { Snippets, type Snippet } from '../../shell/Snippets';
import { Composer, NewChat } from './Composer';
import css from './Composer.module.css';
import type { ChatMessage } from './api';
import { createFake } from './fake';
import { createWork } from './store';

afterEach(()=>{
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
const input=()=>screen.getByRole('textbox',{name:/発言|頼むこと/});
const type=(value:string)=>{fireEvent.input(input(),{target:{value}});flush();};
const key=(key:string,opts={})=>{fireEvent.keyDown(input(),{key,...opts});flush();};
const click=(name:string)=>{fireEvent.click(screen.getByRole('button',{name}));flush();};
async function mount(id='clip') {
  const {api}=createFake();
  const work=createWork('actor',api), chat=work.chat(id);
  const navigate=vi.fn();
  render(()=><Composer work={work} chat={chat} online route={{section:'work',id}}
    registerGuard={()=>()=>{}} navigate={navigate}/>);
  if (id!=='new') await waitFor(()=>{flush();expect(chat.detail()?.id).toBe(id);});
  return {api,work,chat,navigate};
}

test('作った担当に届け、名指しと返信で宛先が変わる。IME中と連打は送らない',async()=>{
  const {api,work,chat}=await mount();
  const say=vi.spyOn(api,'say');
  chat.setDraft({text:'直して',refs:[{kind:'diff',made_id:'menu',label:'12行目',path:'file',line:12,side:'new'}]});flush();
  expect(screen.getByRole('button',{name:/Codex/})).toBeTruthy();
  type('@AoiDots ここを確認して');
  expect(screen.queryByRole('button',{name:/Codex/})).toBeNull();
  chat.setDraft({...chat.draft(),reply_to:chat.messages().find(r=>r.by==='Codex')!.id});flush();
  expect(screen.getByRole('button',{name:/Codex/})).toBeTruthy();
  key('Enter',{isComposing:true});key('Enter',{shiftKey:true});key('Enter',{repeat:true});
  expect(say).not.toHaveBeenCalled();
  key('Enter',{ctrlKey:true});key('Enter');
  expect(say).toHaveBeenCalledTimes(1);
  await waitFor(()=>{flush();expect(input()).toHaveValue('');});
  work.dispose();
});

test('失敗時は添付も本文も戻し、同じ発言番号と保存済みの添付で再送する',async()=>{
  mockUploadRequests();
  const {api,work}=await mount();
  const save=vi.fn(async()=>Response.json({path:'saved/memo.txt'}));
  vi.stubGlobal('fetch',save);
  const say=vi.spyOn(api,'say').mockRejectedValueOnce(new ApiError(500,'失敗しました'));
  type('添付を確認して');
  fireEvent.drop(input(),{dataTransfer:{files:[new File(['abc'],'memo.txt')]}});flush();
  click('送信');
  await waitFor(()=>{flush();expect(say).toHaveBeenCalledTimes(1);expect(input()).toHaveValue('添付を確認して');});
  click('送信');
  await waitFor(()=>{flush();expect(say).toHaveBeenCalledTimes(2);});
  expect(save).toHaveBeenCalledTimes(1);
  expect(say.mock.calls[1]?.[1]).toEqual(say.mock.calls[0]?.[1]);
  expect(say.mock.calls[1]?.[1].attachments?.[0]?.path).toBe('saved/memo.txt');
  work.dispose();
});

test('先の送信に失敗しても書き始めた文は残す',async()=>{
  const {api,chat,work}=await mount();
  const sending=Promise.withResolvers<ChatMessage>();
  vi.spyOn(api,'say').mockReturnValue(sending.promise);
  type('最初の文');key('Enter');
  expect(chat.messages().at(-1)?.sending).toBe(true);
  type('次の文');
  sending.reject(new ApiError(409,'失敗しました'));
  await waitFor(()=>{flush();expect(chat.messages().at(-1)?.failure).toBeTruthy();});
  expect(input()).toHaveValue('次の文');
  work.dispose();
});

test('参加中の候補が先に並び、矢印とEnterで選んでもすぐには送らない',async()=>{
  const {api,work}=await mount();
  const say=vi.spyOn(api,'say');
  type('@');
  expect(screen.getAllByRole('option')[0]?.textContent).toContain('AoiDots');
  key('ArrowDown');key('Enter');
  expect(input()).toHaveValue('@Codex ');
  expect(say).not.toHaveBeenCalled();
  type('@Anti');key('Enter');
  expect(input()).toHaveValue('@Antigravity ');
  work.dispose();
});

test('動いている担当を先に見せ、表示名と宛名を使い分ける',async()=>{
  const {work,chat}=await mount('ledger');
  const person=chat.members().find(m=>m.state==='running')!;
  chat.apply({type:'chat.member',member:{...person,handle:'ClaudeCode',label:'Claude Code',turns:person.turns+1}});
  flush();
  type('@');
  expect(screen.getAllByRole('option')[0]).toHaveTextContent('Claude Code');
  type('@ClaudeC');key('Enter');
  expect(input()).toHaveValue('@ClaudeCode ');
  work.dispose();
});

test('入力だけで始められ、詳しくで選んだフォルダを送る',async()=>{
  vi.stubGlobal('fetch',async()=>Response.json({projects:[]}));
  const {api,work,navigate}=await mount('new');
  const start=vi.spyOn(api,'start');
  expect(screen.queryByLabelText('フォルダ')).toBeNull();
  click('詳しく');
  const folder=screen.getByLabelText('フォルダ');
  expect(input().compareDocumentPosition(folder) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.input(folder,{target:{value:'src'}});flush();
  click('詳しく');
  expect(screen.queryByLabelText('フォルダ')).toBeNull();
  click('詳しく');
  expect(screen.getByLabelText('フォルダ')).toHaveValue('src');
  type('使い方を調べて');key('Enter');key('Enter');
  await waitFor(()=>{flush();expect(navigate).toHaveBeenCalledTimes(1);});
  expect(start).toHaveBeenCalledTimes(1);
  expect(start.mock.calls[0]?.[0]).toMatchObject({text:'使い方を調べて',folder:'src'});
  work.dispose();
});

test('最近とプロジェクトから選べ、無い作業先では送らず入力を残す',async()=>{
  vi.stubGlobal('fetch',async(url:string,init:RequestInit)=>{
    if (url==='/api/projects') return Response.json({projects:[
      {id:'a',name:'展示会'},{id:'b',name:'閲覧だけ',is_participating:false},
    ]});
    if (init.method==='POST') {
      const data=JSON.parse(String(init.body));
      return data.folder==='なし'?Response.json({detail:'作業フォルダが見つかりません'},{status:409}):Response.json(data);
    }
    return Response.json({recent:['D:/old'],projects:{a:'D:/new',b:'D:/secret'}});
  });
  const {api,work,navigate}=await mount('new');
  const start=vi.spyOn(api,'start');
  click('詳しく');
  const field=screen.getByLabelText('フォルダ');
  await waitFor(()=>{flush();expect(screen.getByRole('button',{name:'フォルダを選ぶ'})).toBeEnabled();});
  click('フォルダを選ぶ');
  expect(screen.queryByRole('option',{name:/閲覧だけ/})).toBeNull();
  fireEvent.click(screen.getByRole('option',{name:/最近使った/}));flush();
  expect(field).toHaveValue('D:/old');
  fireEvent.input(field,{target:{value:'なし'}});flush();
  type('案内を修正');
  await waitFor(()=>{flush();expect(screen.getByRole('alert')).toHaveTextContent('作業フォルダが見つかりません');});
  key('Enter');
  expect(start).not.toHaveBeenCalled();
  expect(input()).toHaveValue('案内を修正');
  click('フォルダを選ぶ');
  fireEvent.click(screen.getByRole('option',{name:/展示会/}));flush();
  expect(field).toHaveValue('D:/new');
  key('Enter');key('Enter');
  await waitFor(()=>{flush();expect(navigate).toHaveBeenCalledTimes(1);});
  expect(start.mock.calls[0]?.[0]).toMatchObject({folder:'D:/new'});
  work.dispose();
});

test('今日の入力は新規チャットの下書きを使い、送信中に画面を離れたら移動しない',async()=>{
  const {api}=createFake();
  const work=createWork('actor',api), navigate=vi.fn();
  const pending=Promise.withResolvers<Awaited<ReturnType<typeof api.start>>>();
  const start=vi.spyOn(api,'start').mockReturnValue(pending.promise);
  const page=render(()=><NewChat compact work={work} online route={{section:'today'}}
    registerGuard={()=>()=>{}} navigate={navigate}/>);
  type('新しい依頼');key('Enter');key('Enter');
  expect(start).toHaveBeenCalledTimes(1);
  expect(work.chat('new').draft().text).toBe('新しい依頼');
  page.unmount();
  pending.resolve(await api.detail('clip'));
  await waitFor(()=>{flush();expect(work.chat('new').draft().text).toBe('');});
  expect(navigate).not.toHaveBeenCalled();
  work.dispose();
});

test('顔を押すと本文を変えずに担当を追加でき、Escで入力に戻る',async()=>{
  const {api,work}=await mount();
  const say=vi.spyOn(api,'say');
  type('もう一度確認して');
  fireEvent.click(screen.getByRole('button',{name:/AoiDots/}));flush();
  const group=screen.getByRole('group',{name:'宛先を指定'});
  const codex=within(group).getByRole('button',{name:/Codex/});
  fireEvent.click(codex);flush();
  fireEvent.keyDown(codex,{key:'Escape'});flush();
  expect(input()).toHaveFocus();
  key('Enter');
  expect(say.mock.calls[0]?.[1]).toMatchObject({text:'もう一度確認して',to:['AoiDots','Codex']});
  work.dispose();
});

test('Docs候補は本文の語句ではなく、外せる参照として渡す',async()=>{
  vi.stubGlobal('fetch',async(url:string)=>Response.json(url.startsWith('/api/docs/')?
    {results:[{id:'node',title:'見積書'}]}:url.startsWith('/api/tasks')?[]:{apps:[],projects:[],conversations:[]}));
  const {work,chat}=await mount();
  type('確認して @見積');
  await waitFor(()=>{flush();expect(screen.getByRole('option',{name:/見積書/})).toBeTruthy();});
  key('Enter');
  expect(chat.draft()).toMatchObject({text:'確認して ',refs:[{kind:'doc',node_id:'node',label:'見積書'}]});
  click('見積書を外す');
  expect(chat.draft().refs).toEqual([]);
  work.dispose();
});

async function mountSnippets(items?:Snippet[]) {
  const [read,replace]=createSignal(items);
  const {api}=createFake();
  const work=createWork('actor',api), chat=work.chat('clip');
  render(()=><Snippets value={{read,replace}}><Composer work={work} chat={chat} online
    route={{section:'work',id:'clip'}} registerGuard={()=>()=>{}} navigate={vi.fn()}/></Snippets>);
  await waitFor(()=>{flush();expect(chat.detail()?.id).toBe('clip');});
  return {work,chat,api,replace};
}

test('定型文の候補はTabで確定し、当てはまる候補が無い時は出さない',async()=>{
  const {work,chat}=await mountSnippets([{prefix:'okaeri',body:'おかえりなさいませ'}]);
  type('oka');
  expect(screen.getByRole('listbox',{name:'スニペット候補'})).toBeVisible();
  key('Tab');
  expect(input()).toHaveValue('おかえりなさいませ');
  expect(chat.draft().text).toBe('おかえりなさいませ');
  type('当たらない語');
  expect(screen.queryByRole('listbox',{name:'スニペット候補'})).toBeNull();
  work.dispose();
});

test('続けて頼むは定型文の遅延読込と再フォーカス後も候補を表示し、Tabで確定して送信しない',async()=>{
  const {api,chat,work,replace}=await mountSnippets();
  const say=vi.spyOn(api,'say');
  const field=screen.getByPlaceholderText('続けて頼む') as HTMLTextAreaElement;
  field.focus();type('前 ty');
  replace([{prefix:'ty1',body:'ありがとう'},{prefix:'ty2',body:'よろしく'}]);flush();
  expect(field).toHaveAttribute('aria-controls',screen.getByRole('listbox',{name:'スニペット候補'}).id);
  field.blur();flush();
  expect(screen.queryByRole('listbox')).toBeNull();
  field.focus();flush();
  fireEvent.click(field);flush();
  key('ArrowDown');
  expect(field).toHaveAttribute('aria-activedescendant',screen.getByRole('option',{selected:true,name:/よろしく/}).id);
  key('Tab');
  expect(field).toHaveFocus();
  expect(chat.draft().text).toBe('前 よろしく');
  expect(field.selectionStart).toBe(field.value.length);
  fireEvent.compositionStart(field);type('ty');key('Tab');
  expect(field).toHaveValue('ty');
  fireEvent.compositionEnd(field);flush();key('Escape');
  expect(fireEvent.keyDown(field,{key:'Tab'})).toBe(true);
  expect(say).not.toHaveBeenCalled();
  work.dispose();
});

test('メンションの候補もTabで確定する',async()=>{
  const {work}=await mount();
  type('@');
  expect(screen.getAllByRole('option').length).toBeGreaterThan(0);
  key('Tab');
  expect(input()).toHaveValue('@AoiDots ');
  work.dispose();
});

test('送信ボタンは通常Chatと同じアイコンと操作説明で、送れる時だけ有効',async()=>{
  const {work}=await mount();
  const send=screen.getByRole('button',{name:'送信'});
  expect(send).toHaveAttribute('title','送信（Enter）');
  expect(send).toHaveAttribute('aria-keyshortcuts','Enter');
  expect(send.querySelector('svg')).toBeTruthy();
  expect(send).toBeDisabled();
  type('確認して');
  expect(screen.getByRole('button',{name:'送信'})).toBeEnabled();
  work.dispose();
});

test('入力欄の縦構造は通常Chatと同じで、入力帯に全幅の罫線を置かない',async()=>{
  const read=(name:string)=>readFileSync(fileURLToPath(new URL(name,import.meta.url)),'utf8');
  const esc=(selector:string)=>selector.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  const rule=(text:string,selector:string)=>{
    const found=text.match(new RegExp(`^[ \\t]*${esc(selector)}[ \\t]*\\{([^}]*)\\}`,'m'));
    expect(found,selector).toBeTruthy();
    return found![1];
  };
  const value=(body:string|undefined,name:string)=>body?.match(new RegExp(`(?:^|;)\\s*${name}\\s*:\\s*([^;]+)`))?.[1]?.trim();
  const workCss=read('./Composer.module.css'), chatCss=read('../chat/chat.module.css');
  // 入力帯の上に全幅の水平線は置かない
  expect(rule(read('./Messages.module.css'),'.bottom')).not.toContain('border-top');
  // 外枠・箱の余白・一行目の高さ・ボタン行の間隔を通常Chatの実値と揃える
  expect(value(rule(workCss,'.box'),'border')).toBe(value(rule(chatCss,'.composer'),'border'));
  expect(value(rule(workCss,'.box'),'padding')).toBe(value(rule(chatCss,'.composer'),'padding'));
  expect(value(rule(workCss,'.box textarea'),'min-height')).toBe(value(rule(chatCss,'.composer textarea'),'min-height'));
  expect(value(rule(workCss,'.tools'),'margin-top')).toBe(value(rule(chatCss,'.toolbar'),'margin-top'));
  // 外周の縦余白も通常Chatの入力帯（.dock 12px/10px）と同じ
  expect(value(rule(workCss,'.composer'),'padding')).toMatch(/^12px .* 10px$/);
  // 空でも一行分の高さを保ち、複数行は伸びて上限でスクロールする
  const textarea=rule(workCss,'.box textarea');
  expect(value(textarea,'field-sizing')).toBe('content');
  expect(value(textarea,'max-height')).toBeTruthy();
  const {work}=await mount();
  expect(input()).toHaveAttribute('rows','1');
  expect(input().closest('.'+css.box)!.contains(screen.getByRole('button',{name:'送信'}))).toBeTruthy();
  work.dispose();
});
