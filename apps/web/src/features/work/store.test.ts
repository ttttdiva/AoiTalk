import { afterEach, expect, test, vi } from 'vitest';
import { flush } from 'solid-js';
import { ApiError } from '../../platform';
import { createFake } from './fake';
import { createWork } from './store';
import type { ChatMessage } from './api';

afterEach(()=>{sessionStorage.clear();vi.restoreAllMocks();});

test('今日に含まれる質問を二重取得せず、今日が開けない時も質問を読める',async()=>{
  const {api}=createFake();
  const work=createWork('user',api);
  const asks=vi.spyOn(api,'asks');
  await work.reload();flush();
  expect(asks).not.toHaveBeenCalled();
  const first=work.asks()[0]!;
  vi.spyOn(api,'today').mockRejectedValueOnce(new ApiError(503,'今日を開けません'));
  asks.mockResolvedValueOnce([first]);
  await work.reconnect();flush();
  expect(asks).toHaveBeenCalledTimes(1);
  expect(work.asks()).toEqual([first]);
  expect(work.error()).toBe('今日を開けません');
  work.dispose();
});

test('タスクへの反映を受けて予定を更新し、既存の会話は保つ',async()=>{
  const {api}=createFake();
  const work=createWork('user',api);
  await work.reload();flush();
  const rows=work.chats();
  work.apply({type:'chat.changed',chat_id:'ledger'});flush();
  expect(work.taskRevision()).toBe(1);
  expect(work.chats()).toBe(rows);
  work.dispose();
});

test('旧カードから読んだ履歴は正規IDでも共有し、再接続・配達の逆転で発言や既読を失わない',async()=>{
  const {api}=createFake();
  const store=createWork('user',api);
  const chat=store.chat('card-ledger');
  await vi.waitFor(()=>{flush();expect(chat.messages()).toHaveLength(60);});
  expect(store.chat('ledger')).toBe(chat);
  await chat.older();flush();
  expect(chat.messages()).toHaveLength(120);
  await chat.reconnect();flush();
  expect(chat.messages()).toHaveLength(120);
  const row=chat.messages().at(-1)!;
  store.apply({type:'chat.message',chat_id:'ledger',message:{...row,reads:[{member_id:'a',state:'heard'}]}});
  store.apply({type:'chat.message',chat_id:'ledger',message:row});flush();
  expect(chat.messages().at(-1)?.reads?.[0]?.state).toBe('heard');
  store.apply({type:'chat.gone',chat_id:'ledger',message_id:row.id});
  store.apply({type:'chat.message',chat_id:'ledger',message:row});flush();
  expect(chat.messages().some(m=>m.id===row.id)).toBe(false);
  store.dispose();
});

test('送信中の二重押し、通知が先に届いた送信、取り消し',async()=>{
  const {api}=createFake();
  const pending=Promise.withResolvers<ChatMessage>();
  const say=vi.spyOn(api,'say').mockReturnValue(pending.promise);
  const store=createWork('user',api), chat=store.chat('clip');
  await vi.waitFor(()=>{flush();expect(chat.detail()?.id).toBe('clip');});
  chat.setDraft({text:'その位置でお願いします'});flush();
  const sending=chat.send();
  chat.send();flush();
  expect(say).toHaveBeenCalledTimes(1);
  const last=chat.messages().at(-1)!;
  expect(last.sending).toBe(true);
  const row:ChatMessage={id:'sent',text:last.text,client_message_id:last.id,at:last.at,kind:'say',by:'owner',logo:'',handle:'本人',can_withdraw:true};
  store.apply({type:'chat.message',chat_id:'clip',message:row});
  pending.resolve(row);await sending;flush();
  expect(chat.messages().filter(m=>m.text===last.text)).toEqual([row]);
  const undo=vi.spyOn(api,'withdraw').mockResolvedValue({ok:true});
  await Promise.all([chat.withdraw('sent'),chat.withdraw('sent')]);flush();
  expect(undo).toHaveBeenCalledTimes(1);
  expect(chat.messages()).not.toContainEqual(row);
  store.dispose();
});

test('失敗の書き直しは新しい文を消さず、再送に元のIDを使う',async()=>{
  const {api}=createFake();
  const say=vi.spyOn(api,'say').mockRejectedValueOnce(new ApiError(409,'受け取れませんでした'));
  const work=createWork('user',api), chat=work.chat('sale');
  await vi.waitFor(()=>{flush();expect(chat.detail()).toBeDefined();});
  await chat.send({text:'最初の文'});flush();
  const failed=chat.messages().at(-1)!;
  expect(failed.failure).toBe('受け取れませんでした');
  chat.setDraft({text:'次の文'});flush();
  expect(chat.edit(failed.id)).toBe(false);
  await chat.retry(failed.id);flush();
  expect(say.mock.calls[1]?.[1].client_message_id).toBe(failed.id);
  expect(chat.draft().text).toBe('次の文');
  expect(createWork('user',api).chat('sale').draft().text).toBe('次の文');
  expect(createWork('other',api).chat('sale').draft().text).toBe('');
  work.dispose();
});

test('添付だけの失敗を書き直す時も別の添付を消さない',async()=>{
  const {api}=createFake();
  const work=createWork('user',api),chat=work.chat('sale');
  await vi.waitFor(()=>{flush();expect(chat.detail()).toBeDefined();});
  vi.spyOn(api,'say').mockRejectedValueOnce(new Error('通信できません'));
  const value={text:'',attachments:[{name:'案内.txt',path:'案内.txt',size:3,mime_type:'text/plain'}]};
  await chat.send(value);flush();
  const failed=chat.messages().at(-1)!;
  chat.setDraft({text:'',attachments:[{...value.attachments[0]!,path:'別の案内.txt'}]});
  expect(chat.edit(failed.id)).toBe(false);
  chat.setDraft({text:''});
  expect(chat.edit(failed.id)).toBe(true);
  flush();
  expect(chat.draft()).toEqual(value);
  expect(chat.messages()).not.toContain(failed);
  work.dispose();
});

test('最終発言なしで止まった回の途中経過だけを消す',async()=>{
  const {api}=createFake();
  const work=createWork('user',api),chat=work.chat('voice');
  await chat.reload();flush();
  const chunk={type:'chat.stream',chat_id:'voice',run_id:'stopped',delta:'中断'} as const;
  work.apply(chunk);flush();
  const loading=chat.reload();
  work.apply({...chunk,run_id:'next',delta:'続き'});flush();
  await loading;flush();
  work.apply(chunk);flush();
  expect(chat.streams().map(s=>s.text)).toEqual(['続き']);
  work.apply({type:'chat.changed',chat:{...chat.detail()!,status:'cancelled'}});
  flush();
  work.apply({...chunk,run_id:'next',delta:'遅れて到着'});flush();
  expect(chat.streams()).toEqual([]);
  work.dispose();
});

test('完了後の断片と古い質問・古い一覧を無視する',async()=>{
  const {api}=createFake();
  const work=createWork('user',api),chat=work.chat('voice');
  await work.reload();flush();
  const ask=work.asks()[0]!, row=work.chats()[0]!;
  work.apply({type:'chat.ask',ask:{...ask,version:ask.version+1,state:'answered'}});
  work.apply({type:'chat.ask',ask});
  work.apply({type:'chat.changed',chat:{...row,updated_at:'2001-01-01T00:00:00Z',title:'旧題'}});
  const chunk={type:'chat.stream',chat_id:'voice',run_id:'one',delta:'途中'} as const;
  work.apply(chunk);flush();
  expect(chat.streams()[0]?.text).toBe('途中');
  const message=(await api.messages('voice')).messages[0]!;
  work.apply({type:'chat.message',chat_id:'voice',message:{...message,run_id:'one'}});
  work.apply(chunk);flush();
  expect(chat.streams()).toEqual([]);
  expect(work.asks()).toHaveLength(1);
  expect(work.today()?.asks).toEqual(work.asks());
  expect(work.chats()[0]?.title).toBe(row.title);
  work.dispose();
});
test('同じミリ秒に届いた前のページは時刻と番号順に結び、更新後も残す',async()=>{
  const {api}=createFake();
  const store=createWork('user',api);
  const row=(await api.messages('ledger')).messages[0]!;
  const rows=['000001','000001','000002'].map((fraction,i)=>({...row,id:['b','c','a'][i]!,at:'2026-01-01T00:00:00.'+fraction+'Z'}));
  vi.spyOn(api,'messages').mockImplementation(async(_,query)=>({
    messages:query?.before ? rows.slice(0,2) : rows.slice(2),more_before:!query?.before,more_after:false,
  }));
  const chat=store.chat('ledger');
  await vi.waitFor(()=>{flush();expect(chat.moreBefore()).toBe(true);});
  await chat.older();flush();
  await chat.reload();flush();
  expect(chat.messages()).toEqual(rows);
  store.dispose();
});

test('長い切断の間に増えた発言を途中で飛ばさず既存の履歴につなぐ',async()=>{
  const {api}=createFake();
  const store=createWork('user',api);
  const chat=store.chat('ledger');
  await vi.waitFor(()=>{flush();expect(chat.messages()).toHaveLength(60);});
  const rows=chat.messages();
  const newest=rows.at(-1)!;
  const extra=Array.from({length:135},(_,i)=>({...newest,id:String(i),at:new Date(Date.parse(newest.at)+(i+1)*1000).toISOString()}));
  const all=[...rows,...extra];
  vi.spyOn(api,'messages').mockImplementation(async(_,query)=>{
    const end=query?.before ? all.findIndex(m=>m.id===query.before) : all.length;
    return {messages:all.slice(Math.max(end-60,0),end),more_before:end>60,more_after:false};
  });
  const reconnect=chat.reconnect();
  store.apply({type:'chat.message',chat_id:'ledger',message:extra.at(-1)!});
  flush();
  await reconnect;
  await chat.reload();flush();
  expect(chat.messages()).toEqual(all);
  expect(store.chat(chat.detail()!.card_id)).toBe(chat);
  store.dispose();
});

test('新規作成の二重押しと通信失敗からの再試行で同じ依頼を増やさない',async()=>{
  const {api}=createFake();
  const create=vi.spyOn(api,'start').mockRejectedValueOnce(new ApiError(0,'接続できません'));
  const store=createWork('user',api);
  const draft={text:'入口をまとめてください'};
  const first=store.start(draft);
  expect(store.start(draft)).toBe(first);
  await Promise.all([
    expect(first).rejects.toThrow('接続できません'),
    expect(store.start({text:'別件'})).rejects.toThrow('別の依頼を送信中'),
  ]);
  await store.start(draft);
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls[0]?.[0].client_message_id).toBe(create.mock.calls[1]?.[0].client_message_id);
  store.dispose();
});
