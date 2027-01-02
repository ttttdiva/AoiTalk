import { beforeEach, expect, test, vi } from 'vitest';

const h = vi.hoisted(()=>({
  events:undefined as any, dispose:vi.fn(), accepted:vi.fn(), submit:vi.fn(), api:vi.fn(), reaction:vi.fn(),
}));
vi.mock('../../platform',()=>({api:h.api,ApiError:class extends Error {constructor(readonly status:number,text:string){super(text)}}}));
vi.mock('../chat/conversation',()=>({path:(id:string)=>'/c/'+id,stableId:()=>'mine',submit:h.submit}));
vi.mock('../chat/live',()=>({createFeed:(_id:string,events:unknown)=>{h.events=events;return {setOnline(){},accepted:h.accepted,dispose:h.dispose}}}));
vi.mock('./Front',()=>({readReaction:h.reaction}));
import { spoken, talkIn } from './talk';

const input = (text:string)=>({text,activity:'read' as const,progress:0,works:[],turn:0});
const rows = [
  {role:'assistant',content:'前の返事'},
  {role:'user',content:'ねえ',client_message_id:'mine'},
  {role:'assistant',content:'*顔を上げる* うん、なあに？',metadata:{agent_run_id:'r1'}},
];
beforeEach(()=>{
  vi.clearAllMocks();
  h.api.mockResolvedValue({session:{id:'s'}});h.submit.mockResolvedValue({receipt:{agent_run_id:'r1'}});
  h.reaction.mockResolvedValue({version:1,session_id:'s',character_id:'h',emotion:'embarrassment',strength:.6,mood:0,values:null});
});

test('字幕と声には地の文や画像を含めない',()=>{
  expect(spoken('*本を閉じる*\n**うん**、[これ](https://example.com)だよ。\n![絵](a.png)')).toBe('うん、これだよ。');
  expect(spoken('*うなずく*')).toBe('うなずく');
});

test('会話を通じて返事を受け取り、気持ちはエンジンの状態から読む',async()=>{
  const answer = talkIn('s')(input('ねえ'),new AbortController().signal);
  await vi.waitFor(()=>expect(h.accepted).toHaveBeenCalled());
  h.events.history(rows.slice(0,2));h.events.history(rows);
  await expect(answer).resolves.toEqual({text:'うん、なあに？',mood:'shy',gesture:'nod'});
  expect(h.submit.mock.calls[0]![0]).toMatchObject({text:'ねえ',profile:'chat'});
  expect(h.dispose).toHaveBeenCalled();
});

test('中断すると書きかけの返事も止める',async()=>{
  const stop = new AbortController(), answer = talkIn('s')(input('ねえ'),stop.signal);
  await vi.waitFor(()=>expect(h.accepted).toHaveBeenCalled());
  stop.abort();
  await expect(answer).rejects.toBeTruthy();
  expect(h.api).toHaveBeenCalledWith('/c/s/generation/stop',{method:'POST'});
});

test('生成の失敗は返事の代わりに失敗として返す',async()=>{
  const answer = talkIn('s')(input('ねえ'),new AbortController().signal);
  await vi.waitFor(()=>expect(h.accepted).toHaveBeenCalled());
  h.events.progress({running:false,run:'r1',status:'failed'});
  await expect(answer).rejects.toThrow('返答を取得できませんでした。');
});
