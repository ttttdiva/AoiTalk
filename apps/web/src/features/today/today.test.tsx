import { flush } from 'solid-js';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import { ApiError, type ScreenProps } from '../../platform';
import { createFake } from '../work/fake';
import { createWork, type Work } from '../work/store';
import { Questions, destination } from './Questions';
import { Review } from './Review';
import { Diary } from './Diary';
import Today from './index';

let work:Work;
afterEach(()=>{work.dispose();vi.unstubAllGlobals();});
async function setup() {
  const {api}=createFake();
  work=createWork('today',api);
  await work.reload();
  return {work,screen:{online:true,navigate:vi.fn()} as unknown as ScreenProps};
}

test('質問なしで止まった仕事は理由を示し、続けるを二度押しても一度だけ再開する',async()=>{
  const props=await setup();
  const day=await work.api.today();
  const row=await work.api.detail('links');
  vi.spyOn(work.api,'today').mockResolvedValueOnce({...day,failed:[{...row,status:'blocked',asks:0,line:'接続が切れました'}]});
  const again=vi.spyOn(work.api,'again');
  vi.stubGlobal('fetch',async()=>Response.json([]));
  await work.reload();
  render(()=><Today {...props.screen} work={work} route={{section:'today'}}/>);
  expect(await screen.findByRole('heading',{name:'止まっている'})).toBeVisible();
  expect(screen.getByText('接続が切れました')).toBeVisible();
  const button=screen.getByRole('button',{name:'続ける'});
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(()=>expect(screen.queryByText('接続が切れました')).toBeNull());
  expect(again).toHaveBeenCalledExactlyOnceWith(row.id);
});

test('変換中は送らず、二重押しでも同じ版に一度だけ答えて取り消せる',async()=>{
  const props=await setup();
  const send=vi.spyOn(work.api,'answer');
  render(()=><Questions {...props}/>);
  fireEvent.click(await screen.findByText('ほかの返事'));
  const field=await screen.findByLabelText('月額はいくらにしますか？への返事');
  fireEvent.input(field,{target:{value:'来週にしましょう'}});
  flush();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,isComposing:true});
  expect(send).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  expect(send).toHaveBeenCalledExactlyOnceWith('ask-sale',{version:1,text:'来週にしましょう'});
  const cancel=await screen.findByText('取り消す');
  await waitFor(()=>expect(cancel).toBeEnabled());
  fireEvent.click(cancel);
  expect(await screen.findByText('980円')).toBeVisible();
});

test('担当が読んだら今日の返事からも取り消しが消える',async()=>{
  const props=await setup();
  render(()=><Questions {...props}/>);
  fireEvent.click(await screen.findByText('980円'));
  await screen.findByText('取り消す');
  const row=await work.api.ask('ask-sale');
  vi.spyOn(work.api,'ask').mockResolvedValue({...row,can_reopen:false});
  await work.reload();
  await waitFor(()=>expect(screen.queryByText('取り消す')).toBeNull());
  expect(screen.getByText(/答えました.*980円/)).toBeVisible();
});

test('作業フォルダは存在を確かめてから選び直し、質問の版を添えて一度だけ返す',async()=>{
  const props=await setup();
  vi.stubGlobal('fetch',vi.fn(async(url:string,init:RequestInit)=>{
    if (url.endsWith('/projects')) return Response.json({projects:[]});
    if (init.method!=='POST') return Response.json({recent:['work'],projects:{}});
    return init.body===JSON.stringify({folder:'work'})?Response.json({folder:'work'}):
      Response.json({detail:'フォルダが見つかりません'},{status:409});
  }));
  const row=work.asks().find(a=>a.id==='ask-sale')!;
  vi.spyOn(work.api,'today').mockResolvedValue({...work.today()!,asks:[{...row,kind:'text',choices:[],folder:'old',question:'作業先を選び直してください'}]});
  await work.reload();
  const send=vi.spyOn(work.api,'answer');
  render(()=><Questions {...props}/>);
  const field=await screen.findByLabelText('新しい作業フォルダ');
  const button=screen.getByText('ここで続ける');
  fireEvent.input(field,{target:{value:'old'}});
  expect(await screen.findByText('フォルダが見つかりません')).toBeVisible();
  expect(button).toBeDisabled();
  fireEvent.input(field,{target:{value:'work'}});
  await waitFor(()=>expect(button).toBeEnabled());
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,isComposing:true});
  expect(send).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  fireEvent.click(button);
  expect(send).toHaveBeenCalledExactlyOnceWith(row.id,{version:row.version,text:'work'});
});

test('他の画面で先に答えた場合は保存された答えを表示する',async()=>{
  const props=await setup();
  render(()=><Questions {...props}/>);
  await screen.findByText('980円');
  const ask=await work.api.answer('ask-sale',{version:1,choice:'1',text:''});
  work.apply({type:'chat.ask',ask});
  expect(await screen.findByText(/答えました.*1,480円/)).toBeVisible();
});

test('失敗した返事は書き直せる。再読込でも入力を捨てない',async()=>{
  const props=await setup();
  vi.spyOn(work.api,'answer').mockRejectedValueOnce(new ApiError(503,'通信に失敗しました'));
  render(()=><Questions {...props}/>);
  fireEvent.click(await screen.findByText('ほかの返事'));
  const field=await screen.findByLabelText('月額はいくらにしますか？への返事');
  fireEvent.input(field,{target:{value:'保留します'}});
  flush();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  expect(await screen.findByText('通信に失敗しました')).toBeVisible();
  await work.reload();
  expect(await screen.findByDisplayValue('保留します')).toBeVisible();
});

test('ログイン先は業務の画面か利用可能なウェブのリンクに限る',async()=>{
  await setup();
  expect(destination('/#/operations/actions/a')).toBe('/#/operations/actions/a');
  expect(destination('https://example.org/a')).toBe('https://example.org/a');
  expect(destination('javascript:void(0)')).toBeUndefined();
  expect(destination('//example.org')).toBeUndefined();
  expect(destination('https://user@example.org')).toBeUndefined();
});

test('変更が多数あっても報告から会話を一度で開く',async()=>{
  const props=await setup();
  const day=work.today()!, row=day.look[0]!;
  const made=Array.from({length:40},(_,i)=>({...row.made[0]!,id:String(i),title:'select.rs'}));
  vi.spyOn(work.api,'today').mockResolvedValue({...day,look:[{...row,made}]});
  await work.reload();
  render(()=><Review {...props}/>);
  fireEvent.click(await screen.findByRole('button'));
  expect(screen.queryByText(/select.rs|確認済み|元に戻す/)).toBeNull();
  expect(props.screen.navigate).toHaveBeenCalledExactlyOnceWith('work',row.chat_id);
});

test('日記は開いた時に読み、後から変えた所は残したと伝える',async()=>{
  const props=await setup();
  const load=vi.spyOn(work.api,'entry');
  render(()=><Diary {...props}/>);
  expect(load).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByText(/昨日の会話/));
  expect(await screen.findByText('毎回聞く')).toBeVisible();
  const row=await work.api.entry('morning');
  vi.spyOn(work.api,'undoEntry').mockResolvedValue({...row,state:'undone',can_undo:false,
    effects:[{...row.effects![0]!,changed_since:true}]});
  fireEvent.click(await screen.findByText('元に戻す'));
  expect(await screen.findByText(/その後に変更/)).toBeVisible();
});

test('送信が競合したら後から押した選択肢で上書きしない',async()=>{
  const props=await setup();
  render(()=><Questions {...props}/>);
  const button=await screen.findByText('980円');
  await work.api.answer('ask-sale',{version:1,choice:'1',text:''});
  fireEvent.click(button);
  expect(await screen.findByText(/答えました.*1,480円/)).toBeVisible();
  expect(work.asks().some(row=>row.id==='ask-sale')).toBe(false);
});

test('日記の前のページを読んだ後、新着で境界の行を失わない',async()=>{
  const props=await setup();
  const day=work.today()!;
  const entry=day.diary[0]!;
  const lines=Array.from({length:21},(_,i)=>({...entry,id:String(i),text:'日記の行 '+i,at:new Date(2026,11,30,12,0,-i).toISOString()}));
  const today=vi.spyOn(work.api,'today').mockResolvedValue({...day,diary:lines.slice(0,20)});
  const diary=vi.spyOn(work.api,'diary').mockResolvedValue({entries:lines.slice(20),more:false});
  await work.reload();
  render(()=><Diary {...props}/>);
  fireEvent.click(await screen.findByText('もっと前'));
  await screen.findByText('日記の行 20');
  expect(diary).toHaveBeenCalledExactlyOnceWith({before:lines[19]!.at});
  today.mockResolvedValue({...day,diary:[entry,...lines.slice(0,19)]});
  await work.reload();
  await screen.findByText(entry.text);
  expect(screen.getAllByText(/日記の行/)).toHaveLength(21);
});

test('選択肢がある時だけ入力をたたみ、Esc で下書きを保ったまま戻る',async()=>{
  const props=await setup();
  const row=work.asks().find(a=>a.id==='ask-sale')!;
  work.apply({type:'chat.ask',ask:{...row,id:'text',kind:'text',choices:[],question:'希望の日時は？'}});
  render(()=><Questions {...props}/>);
  expect(await screen.findByLabelText('希望の日時は？への返事')).toBeVisible();
  const label=row.question+'への返事';
  expect(screen.queryByLabelText(label)).toBeNull();
  const toggle=screen.getByRole('button',{name:'ほかの返事'});
  fireEvent.click(toggle);
  const input=await screen.findByLabelText(label);
  expect(input).toHaveFocus();
  fireEvent.input(input,{target:{value:'別案'}});
  fireEvent.keyDown(input,{key:'Escape'});
  await waitFor(()=>expect(toggle).toHaveFocus());
  expect(screen.queryByLabelText(label)).toBeNull();
  fireEvent.click(toggle);
  expect(await screen.findByDisplayValue('別案')).toBeVisible();
});

test('ログイン画面を開いた後に今日から返事ができる',async()=>{
  const props=await setup();
  work.apply({type:'chat.ask',ask:{...work.asks()[0]!,id:'login',place:'desk',kind:'login',choices:[],
    url:'https://example.com/login',question:'ログインできましたか？'}});
  render(()=><Questions {...props}/>);
  expect(await screen.findByRole('link',{name:'ログイン画面を開く'})).toBeVisible();
  expect(screen.getByLabelText('ログインできましたか？への返事')).toBeEnabled();
});

test('今日を開いたまま応募期限を過ぎると通知件数と質問を更新する',async()=>{
  const props=await setup();
  props.screen.capabilities={profile:'personal',features:{autonomous_agent_runtime:true}};
  const before=work.asks().length;
  work.apply({type:'chat.ask',ask:{...work.asks()[0]!,id:'expired',place:'desk',kind:'permission',choices:[],
    url:'/#/operations/actions/expired',question:'締切済みの応募'}});
  flush();
  expect(work.asks()).toHaveLength(before+1);
  vi.spyOn(work.api,'ask').mockRejectedValue(new ApiError(404,'終了'));
  vi.stubGlobal('fetch',async()=>Response.json([
    {id:'expired',status:'proposed',action_type:'engagement.submit_application',deadline_passed:true},
  ]));
  render(()=><Questions {...props}/>);
  await waitFor(()=>expect(work.asks()).toHaveLength(before));
  await waitFor(()=>expect(screen.queryByText('締切済みの応募')).toBeNull());
});

test('案件とSNSは同じ確認を一度だけ表示し、手動の送信結果も開ける',async()=>{
  const props=await setup();
  props.screen.capabilities={profile:'personal',features:{autonomous_agent_runtime:true}};
  const row=work.asks()[0]!;
  work.apply({type:'chat.ask',ask:{...row,id:'post',place:'desk',kind:'permission',choices:[],
    url:'/#/operations/actions/post',question:'公開しますか？'}});
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json([
    {id:'post',title:'公開の確認',status:'proposed',action_type:'media.publish_content'},
    {id:'apply',title:'応募の確認',status:'attempting',execution_mode:'manual'},
    {id:'old',title:'終了した募集',status:'proposed',action_type:'engagement.submit_application',deadline_passed:true},
    {id:'open',title:'募集中',status:'proposed',action_type:'engagement.submit_application',deadline_passed:false},
  ])));
  render(()=><Questions {...props}/>);
  fireEvent.click(await screen.findByText('応募の確認'));
  expect(props.screen.navigate).toHaveBeenCalledWith('confirm','act~apply');
  expect(screen.queryByText('公開の確認')).toBeNull();
  expect(screen.queryByText('終了した募集')).toBeNull();
  expect(screen.getByText('募集中')).toBeVisible();
  expect(screen.getByRole('link',{name:'内容を確認する'})).toHaveAttribute('href','/#/operations/actions/post');
  expect(screen.getAllByText('返事がいる')).toHaveLength(1);
});

test('公開済みの変更がある進行中の仕事と同じ会話を報告に重ねない',async()=>{
  const props=await setup();
  const day=work.today()!, row=day.look[0]!;
  const running=day.running[0]!;
  const report={...row,title:'資料を整える',summary:'完了しました。memo.md に一覧を保存しました'};
  vi.spyOn(work.api,'today').mockResolvedValue({...day,look:[report,report,{...row,chat_id:running.id,title:'進行中'}]});
  await work.reload();
  render(()=><Review {...props}/>);
  expect(await screen.findByRole('button')).toHaveTextContent('一覧を保存しました');
  expect(screen.queryByText(/進行中|memo.md|完了しました/)).toBeNull();
});
