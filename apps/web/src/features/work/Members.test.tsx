import { cleanup, fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import { createFake } from './fake';
import { createWork, type Work } from './store';
import { Faces, memberMark } from './Face';
import { markOf } from './Status';
import { Members } from './Members';
import { createView } from './overview/view';
import { proposeDecision } from './Decisions';
import { Did } from './Did';
import { side } from './Side';

let work:Work;
afterEach(()=>{
  cleanup();
  work?.dispose();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function view(id:string):ScreenProps {
  return {work,route:{section:'work',id},online:true,navigate:vi.fn(),registerGuard:()=>()=>{}};
}

async function open(id='clip') {
  const {api}=createFake();
  work=createWork('test',api);
  const chat=work.chat(id);
  await waitFor(()=>{flush();expect(chat.detail()).toBeDefined();});
  const page=view(id);
  render(()=><Members screen={page} chat={chat} view={createView({screen:page})}/>);
  return {api,chat,navigate:page.navigate};
}
const click=(name:string|RegExp)=>{fireEvent.click(screen.getByRole('button',{name}));flush();};

test('担当のグラフは開いたチャットとセッションにだけ編集を届け、担当変更時に通信を切り替える',async()=>{
  const {api}=await open('ledger');
  const stop=vi.spyOn(api,'member');
  const data={members:[{id:'Codex',name:'Codex'},{id:'AoiDots',name:'AoiDots'}],
    member_id:'Codex',editable:true,graph:{graph_id:'live'},levels:['standard'],messages:[]};
  const overview={...data,member_id:'',editable:false,graph:{kind:'work',graph_id:'work:ledger',creatures:[]}};
  const request=vi.fn(async(path:string,init:RequestInit)=>{
    if (init.method==='POST') return Response.json({ok:true});
    if (path.endsWith('?overview=true')) return Response.json(overview);
    return Response.json(path.endsWith('member_id=AoiDots')?
      {...data,member_id:'AoiDots',editable:false,graph:{graph_id:'other'}}:data);
  });
  vi.stubGlobal('fetch',request);
  const port={postMessage:vi.fn(),close:vi.fn(),onmessage:vi.fn()};
  vi.stubGlobal('MessageChannel',class {port1=port;port2={};});
  click('担当のグラフ');
  const first=await screen.findByTitle('KohakuTerrarium Graph') as HTMLIFrameElement;
  expect(request.mock.calls[0]?.[0]).toBe('/api/aoidots/chats/ledger/graph?overview=true');
  expect(screen.queryByText('担当を止める')).toBeNull();
  vi.spyOn(first.contentWindow!,'postMessage').mockImplementation(()=>{});
  window.dispatchEvent(new MessageEvent('message',{origin:'null',source:first.contentWindow,data:{type:'ready'}}));
  expect(port.postMessage).toHaveBeenCalledWith(expect.objectContaining({type:'snapshot',data:overview}));
  port.onmessage({data:{type:'action',id:0,session:'work:ledger',action:'stop',args:{}}});
  expect(port.postMessage).toHaveBeenLastCalledWith(expect.objectContaining({id:0,error:expect.any(String)}));
  fireEvent.change(screen.getByLabelText('グラフの担当'),{target:{value:'Codex'}});
  await waitFor(()=>expect(first).not.toBeInTheDocument());
  const frame=await screen.findByTitle('KohakuTerrarium Graph') as HTMLIFrameElement;
  expect(request.mock.calls[1]?.[0]).toBe('/api/aoidots/chats/ledger/graph?member_id=Codex');
  expect(frame).toHaveAttribute('sandbox','allow-scripts allow-forms');
  expect(frame.srcdoc).toContain("form-action 'none'");
  expect(frame.srcdoc).toContain("connect-src 'none'");
  const init=vi.spyOn(frame.contentWindow!,'postMessage').mockImplementation(()=>{});
  const ready=(origin:string)=>window.dispatchEvent(new MessageEvent('message',{origin,source:frame.contentWindow,data:{type:'ready'}}));
  ready(location.origin);
  expect(init).not.toHaveBeenCalled();
  ready('null');
  expect(port.postMessage).toHaveBeenCalledWith(expect.objectContaining({type:'snapshot',data}));
  const action={type:'action',id:1,action:'addChannel',args:{name:'shared'}};
  port.onmessage({data:{...action,session:'elsewhere'}});
  expect(port.postMessage).toHaveBeenLastCalledWith(expect.objectContaining({id:1,error:expect.any(String)}));
  expect(request).toHaveBeenCalledTimes(2);
  port.onmessage({data:{...action,session:'live'}});
  await waitFor(()=>expect(request.mock.calls[3]?.[0]).toBe('/api/aoidots/chats/ledger/graph?member_id=Codex'));
  expect(JSON.parse(String(request.mock.calls[2]?.[1].body))).toEqual({
    member_id:'Codex',session_id:'live',action:'addChannel',args:{name:'shared'},
  });
  expect(port.postMessage).toHaveBeenCalledWith({type:'result',id:1,result:{ok:true}});
  click('担当を止める');
  expect(stop).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('グラフの担当'),{target:{value:'AoiDots'}});
  expect(await screen.findByText('閲覧のみ')).toBeVisible();
  expect(port.close).toHaveBeenCalled();
  expect(frame).not.toBeInTheDocument();
  expect(screen.queryByText('この担当を止める')).toBeNull();
  click('グラフを閉じる');
  expect(screen.queryByTitle('KohakuTerrarium Graph')).toBeNull();
});

test('変換中は改名せず、保存に失敗したら入力内容を残して再試行する',async()=>{
  const {api}=await open();
  const patch=vi.spyOn(api,'patch').mockRejectedValueOnce(new Error('更新できません'));
  click(/題名を変更/);
  const input=screen.getByLabelText('題名');
  fireEvent.input(input,{target:{value:'変更後'}});
  flush();fireEvent.keyDown(input,{key:'Enter',isComposing:true});
  expect(patch).not.toHaveBeenCalled();
  click('題名を保存');
  await screen.findByRole('alert');
  expect(input).toHaveValue('変更後');
  click('題名を保存');
  expect(await screen.findByText('変更後')).toBeVisible();
});

test('決定の追加は参照を保持し、差し替えは元の決定を指定して送る',async()=>{
  const {api}=await open();
  const decide=vi.spyOn(api,'decide');
  const refs=[{kind:'task' as const,label:'タスク',task_id:'1'}];
  proposeDecision({text:'同じ欄にまとめる',refs});
  flush();
  const input=screen.getByLabelText('決まったことを入力');
  expect(input).toHaveValue('同じ欄にまとめる');
  click('追加');
  await screen.findByText('同じ欄にまとめる',{selector:'div'});
  expect(decide).toHaveBeenCalledWith('clip',{text:'同じ欄にまとめる',refs,replaces:null});
  fireEvent.click(screen.getAllByText('差し替える')[0]!);flush();
  fireEvent.input(input,{target:{value:'新しい行き先'}});
  flush();fireEvent.keyDown(input,{key:'Enter',ctrlKey:true});
  expect(decide).toHaveBeenLastCalledWith('clip',{text:'新しい行き先',refs:[],replaces:'d1'});
});

test('全員の停止は確認後に一度だけ行い、再開できる',async()=>{
  const {api}=await open('ledger');
  const stop=vi.spyOn(api,'stop');
  click('チャットの詳細');
  click('全員を止める');
  expect(stop).not.toHaveBeenCalled();
  const button=screen.getByText('全員を止める');
  fireEvent.click(button);
  fireEvent.click(button);
  expect(stop).toHaveBeenCalledTimes(1);
  await screen.findByText('止めた');
  click('チャットの詳細');
  click('続ける');
  await screen.findByText('進行中');
});

test('個別の操作は開いた人だけに届き、ほかの人を停止しない',async()=>{
  const {api}=await open('ledger');
  const member=vi.spyOn(api,'member');
  click(/担当を表示/);
  expect(screen.getByRole('button',{name:/担当を表示/})).toHaveAttribute('aria-expanded','true');
  const people=within(screen.getByRole('group',{name:'担当'})).getAllByRole('button');
  expect(people[0]).toHaveAccessibleName(/責任者/);
  fireEvent.keyDown(people[0]!,{key:'ArrowDown'});
  expect(people[1]).toHaveFocus();
  click(/Codex/);
  const panel=screen.getByRole('dialog',{name:'Codex'});
  expect(await within(panel).findByText('確認しました')).toBeInTheDocument();
  fireEvent.click(within(panel).getByText('休ませる'));
  await waitFor(()=>expect(member).toHaveBeenCalledWith('ledger','Codex',{state:'resting'}));
  await waitFor(()=>expect(screen.queryByRole('dialog',{name:'Codex'})).toBeNull());
  click(/Codex/);
  const say=vi.spyOn(api,'say');
  fireEvent.click(within(screen.getByRole('dialog',{name:'Codex'})).getByText('続ける'));
  expect(say).toHaveBeenCalledWith('ledger',expect.objectContaining({text:'続けてください。',to:['Codex']}));
});

test('狭い帯は題名から担当・決定・作った物を開き、閉じると題名に戻る',async()=>{
  vi.stubGlobal('ResizeObserver',class {
    constructor(private resize:(entries:unknown[])=>void) {}
    observe() {this.resize([{contentRect:{width:390}}]);}
    disconnect() {}
  });
  await open();
  flush();
  const title=screen.getByRole('button',{name:/クリップ取り込み/});
  fireEvent.click(title);flush();
  const sheet=screen.getByRole('dialog',{name:'チャットの詳細'});
  expect(within(sheet).getByRole('group',{name:'担当'})).toBeInTheDocument();
  expect(within(sheet).getByRole('textbox',{name:'決まったことを入力'})).toBeInTheDocument();
  expect(within(sheet).getByText('作った物')).toBeInTheDocument();
  fireEvent.click(within(sheet).getByRole('button',{name:'閉じる'}));flush();
  expect(title).toHaveFocus();
});

test('担当の記録で仕事に渡した資料と回ごとの時間・使用量を読み、関連タスクを横に開く',async()=>{
  const {api,navigate}=await open('ledger');
  const show=vi.spyOn(side,'open').mockImplementation(()=>{});
  const page={
    skills:[{id:'s1',name:'表の点検'}],learned:[{id:'s2',name:'見出しの補正'}],
    memories:[{id:'m1',kind:'好み',date:'2026-12-30',title:'出力形式',text:'表は縦に並べる'}],
    related_tasks:[{id:'t1',title:'表の確認'}],lent_tools:['集計','検索'],
    more:false,turns:[{run_id:'r1',handle:'Codex',started_at:'2026-12-30T00:00:00Z',ended_at:'2026-12-30T00:01:03Z',
      model:'テストモデル',state:'done' as const,lines:[],usage:['入力 1,234 トークン','出力 18 トークン']}],
  };
  vi.spyOn(api,'did').mockResolvedValue(page);
  click(/担当を表示/);
  click(/Codex/);
  const panel=within(screen.getByRole('dialog',{name:'Codex'}));
  expect(await panel.findByText(/テストモデル/)).toBeVisible();
  expect(panel.getByText(/1分3秒/)).toBeVisible();
  expect(panel.getByText(/入力 1,234 トークン/)).toHaveTextContent('出力 18 トークン');
  expect(panel.getByText('渡したスキル')).not.toBeVisible();
  fireEvent.click(panel.getByText('この仕事の資料と道具'));
  expect(panel.getByText('渡したスキル')).toBeVisible();
  expect(panel.getByText('残したスキル')).toBeVisible();
  expect(panel.getByText(/集計、検索/)).toBeVisible();
  fireEvent.click(panel.getByText(/出力形式/));
  expect(panel.getByText('表は縦に並べる')).toBeVisible();
  click('表の確認');
  expect(show).toHaveBeenCalledWith('task','t1',{kind:'task',task_id:'t1',label:'表の確認'});
  expect(screen.queryByRole('dialog',{name:'Codex'})).toBeNull();
  click(/担当を表示/);
  click(/Codex/);
  fireEvent.click(await screen.findByText('この仕事の資料と道具'));
  click('見出しの補正');
  expect(navigate).toHaveBeenCalledWith('settings','assignees','skills~s2');
});

test('前の回を読んでも仕事全体の資料は一度だけ表示する',async()=>{
  const {api}=createFake();
  work=createWork('test',api);
  const page=await api.did('clip');
  vi.spyOn(api,'did').mockResolvedValueOnce({...page,more:true,lent_tools:['検索']});
  render(()=><Did screen={view('clip')} chatId="clip" memberId="Codex"/>);
  fireEvent.click(await screen.findByText('前の記録を読む'));
  await waitFor(()=>expect(screen.queryByText('前の記録を読む')).toBeNull());
  expect(screen.getByText('検索')).toBeVisible();
});

test('担当がまだ動いていなくても仕事全体の資料は読める',async()=>{
  const {api}=createFake();
  work=createWork('test',api);
  vi.spyOn(api,'did').mockResolvedValue({turns:[],more:false,lent_tools:['検索']});
  render(()=><Did screen={view('clip')} chatId="clip" memberId="Codex"/>);
  expect(await screen.findByText('検索')).toBeVisible();
  expect(screen.getByText('この担当の作業記録はまだありません。')).toBeVisible();
});

test('記録の続きは同じ担当の最後の回から読み、失敗後も読み直せる',async()=>{
  const {api}=createFake();
  work=createWork('test',api);
  const did=vi.spyOn(api,'did');
  const page=await api.did('clip');
  did.mockResolvedValueOnce({...page,more:true}).mockRejectedValueOnce(new Error('読み込み失敗'));
  render(()=><Did screen={view('clip')} chatId="clip" memberId="Codex"/>);
  fireEvent.click(await screen.findByText('前の記録を読む'));
  expect(screen.queryByText(/渡したスキル|残したスキル|渡した記憶|関連するタスク|貸した道具|使用量|所要時間/)).toBeNull();
  fireEvent.click(await screen.findByText('再試行'));
  expect(did).toHaveBeenLastCalledWith('clip',{member_id:'Codex',before:'clip'});
});

test('担当が21人でも印は3人まで。名前を開いても行のクリックやキー操作は起きない',()=>{
  const visit=vi.fn();
  const members=Array.from({length:21},(_,i)=>({
    handle:i?'Codex'+i:'ClaudeCode',label:i?'Codex '+i:'ClaudeCode',logo:'',state:'resting' as const
  }));
  render(()=><button onClick={visit} onKeyDown={visit}><Faces members={members}/></button>);
  const trigger=screen.getByRole('button',{name:'担当を表示（21人）'});
  expect(within(trigger).getAllByRole('img')).toHaveLength(3);
  expect(trigger).toHaveTextContent('+18');
  expect(trigger.querySelector('[data-provider-brand="claudecode"]')).toBeTruthy();
  fireEvent.click(trigger);flush();
  expect(screen.getAllByRole('listitem')).toHaveLength(21);
  expect(screen.getByText('Claude Code')).toBeVisible();
  expect(screen.getByText('Codex 20')).toBeVisible();
  fireEvent.keyDown(trigger,{key:'Escape'});flush();
  expect(screen.queryByRole('list')).toBeNull();
  fireEvent.keyDown(trigger,{key:'Enter'});flush();
  expect(screen.getAllByRole('listitem')).toHaveLength(21);
  fireEvent.pointerDown(document.body);flush();
  expect(screen.queryByRole('list')).toBeNull();
  expect(visit).not.toHaveBeenCalled();
});

test('状態は印で分け、待つ理由があるだけの担当を失敗にしない',()=>{
  const one={handle:'Codex',label:'Codex',logo:'codex-cli',error:'利用枠が戻るのを待っています'};
  expect((['waiting','ready','running','resting','stopped'] as const).map(state=>memberMark({...one,state})))
    .toEqual(['waiting','ready','running','failed','failed']);
  expect(memberMark({handle:'Codex',label:'Codex',logo:'',state:'resting'})).toBe('resting');
  const row={status:'queued',asks:0,paused:false} as Parameters<typeof markOf>[0];
  expect([markOf(row,false),markOf(row,true),markOf({...row,status:'blocked',asks:1}),markOf({...row,status:'blocked',asks:0})])
    .toEqual(['waiting','halted','asking','halted']);
});

test('AoiDotsのホバー一覧は実プロバイダーのアイコンと実モデル名を表示し、未選出は担当未割当と区別する',()=>{
  render(()=><Faces members={[
    {handle:'AoiDots',label:'AoiDots',logo:'codex',model:'GPT-6.3 Astra(Codex)',state:'running'},
    {handle:'AoiDots',label:'AoiDots',logo:'',model:null,state:'waiting'},
  ]}/>);
  const trigger=screen.getByRole('button',{name:'担当を表示（2人）'});
  expect(trigger.querySelector('[data-provider-brand="codex"]')).toBeTruthy();
  expect(trigger.querySelector('[data-provider-brand="aoitalk"]')).toBeTruthy();
  fireEvent.click(trigger);flush();
  const items=screen.getAllByRole('listitem');
  expect(items[0]).toHaveTextContent('AoiDots・GPT-6.3 Astra(Codex)');
  expect(items[0]!.querySelector('[data-provider-brand="codex"]')).toBeTruthy();
  expect(items[1]).toHaveTextContent('AoiDots・担当未割当');
  expect(items[1]!.querySelector('[data-provider-brand="aoitalk"]')).toBeTruthy();
});
