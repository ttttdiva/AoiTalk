import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { Body, continues, emphasize, groupRecords, Records, Interrupted, Question, lastUnread, receipt, repeatsQuestion, Result, Speech } from './Messages';
import { createFake } from './fake';
import { createWork } from './store';

afterEach(()=>vi.restoreAllMocks());

test('途中で止まった回だけを展開して読み、失敗しても再試行できる',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const did=vi.spyOn(api,'did').mockRejectedValueOnce(new Error('切断中')).mockResolvedValue({
    turns:[{run_id:'old',handle:'Codex',state:'limited',started_at:new Date().toISOString(),reason:'枠切れ',
      lines:[{kind:'say',what:'途中の文',ok:true,result:'',tool:''}]}],more:false,
  });
  try {
    render(()=><Interrupted work={work} chatId="clip" runId="old" text="Codex が途中で止まりました。"/>);
    const summary=screen.getByText('Codex が途中で止まりました。');
    expect(did).not.toHaveBeenCalled();
    fireEvent.click(summary);
    fireEvent.click(await screen.findByText('再試行'));
    expect(await screen.findByText('途中の文')).toBeVisible();
    expect(screen.getByText('枠切れ')).toBeVisible();
    fireEvent.click(summary);
    fireEvent.click(summary);
    expect(did).toHaveBeenCalledTimes(2);
    expect(did).toHaveBeenLastCalledWith('clip',{run_id:'old'});
  } finally {work.dispose();}
});

test.each(['本人',''])('自分の発言では内部の呼び名「%s」を表示しない',handle=>{
  render(()=><Speech by="owner" handle={handle} logo="" at="">案内を確認</Speech>);
  expect(screen.getByText('自分')).toBeInTheDocument();
  expect(screen.queryByText('本人')).toBeNull();
  expect(screen.getByText('案内を確認').closest('[data-own]')).not.toBeNull();
});

test('新版が届いても過去の発言には当時の版を残す',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  try {
    const chat=work.chat('clip');
    await waitFor(()=>{flush();expect(chat.detail()?.made?.[0]?.id).toBe('menu');});
    const versions=vi.spyOn(api,'versions');
    render(()=><Result work={work} chat={chat} id="menu"/>);
    const original=screen.getByTitle('メニューを押した場所に表示');
    await chat.send({text:'位置を直して',refs:[{kind:'diff',label:'18行目',made_id:'menu',path:'src/ClipMenu.tsx',line:18,side:'new'}]});
    await chat.reload();flush();
    expect(chat.detail()?.made?.[0]?.id).not.toBe('menu');
    expect(original).toBeInTheDocument();
    expect(versions).not.toHaveBeenCalled();
  } finally {work.dispose();}
});

test('過去の版を読み直せなかったら再試行で同じ版を開く',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  try {
    const chat=work.chat('clip');
    const versions=vi.spyOn(api,'versions').mockRejectedValueOnce(new Error('読み込み失敗'));
    render(()=><Result work={work} chat={chat} id="first"/>);
    fireEvent.click(await screen.findByText(/再試行/));
    expect(await screen.findByText('ClipMenu.tsx')).toBeInTheDocument();
    expect(versions.mock.calls).toEqual([['first'],['first']]);
  } finally {work.dispose();}
});

test('本文中の宛先だけを強調し、引用とコードを変えない',()=>{
  expect(emphasize('@Codex 見て\n> @Codex\n`@Codex`\n```\n@Codex\n```',['Codex']))
    .toBe('**@Codex** 見て\n> @Codex\n`@Codex`\n```\n@Codex\n```');
  expect(emphasize('宛先 ＠全員、a@Codex.jp',[])).toBe('宛先 **＠全員**、a@Codex.jp');
});

test('読んだ担当と、次の回まで届かない担当を区別する',async()=>{
  const {api}=createFake();
  const members=(await api.detail('clip')).members_full!;
  const line=(await api.messages('clip')).messages[0]!;
  expect(receipt({...line,reads:[{member_id:'Codex',state:'now'},{member_id:'AoiDots',state:'heard'}]},
    members.map(m=>({...m,state:'running',hears:'after'})))).toBe('Codex はこの返事の後に読みます');
  const first={...line,by:'owner',reads:[{member_id:'Codex',state:'now' as const}]};
  const second={...first,id:'second'};
  expect(lastUnread([first,second])).toBe(second);
  expect(lastUnread([{...second,reads:[{member_id:'Codex',state:'heard'}]}])).toBeUndefined();
  expect(receipt(first,members.map(m=>({...m,handle:'担当'})))).toBe('担当を選んでいます');
  expect(continues({...line,at:new Date(Date.parse(line.at)+1000).toISOString()},line)).toBe(true);
  expect(continues({...line,model:'別のモデル'},line)).toBe(false);
  expect(continues({...line,kind:'note'},line)).toBe(false);
});

test('質問と直後の同じ担当の同文だけをまとめ、引用・宛先のある発言を残す',async()=>{
  const {api}=createFake();
  const ask={...(await api.messages('clip')).messages[0]!,kind:'ask' as const,by:'Codex'};
  const line={...ask,kind:'say' as const};
  expect(repeatsQuestion(line,ask)).toBe(true);
  expect(repeatsQuestion({...line,by:'Claude'},ask)).toBe(false);
  expect(repeatsQuestion({...line,text:line.text+'。'},ask)).toBe(false);
  expect(repeatsQuestion({...line,reads:[{member_id:'Claude',state:'now'}]},ask)).toBe(false);
  expect(repeatsQuestion({...line,reply_to:ask},ask)).toBe(false);
});

test('返事は変換中のEnterでは送らずCtrl+Enterで一度だけ送る',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const ask=await api.ask('ask-sale');
  const send=vi.spyOn(api,'answer');
  render(()=><Question work={work} ask={ask}/>);
  const field=screen.getByLabelText('質問への返事');
  fireEvent.input(field,{target:{value:'百部'}});flush();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,isComposing:true});
  expect(send).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true,repeat:true});
  await waitFor(()=>expect(send).toHaveBeenCalledExactlyOnceWith(ask.id,{version:1,text:'百部'}));
  work.dispose();
});

test('選択肢の連打で同じ版を二度答えず、読まれるまでは取り消せる',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const ask=await api.ask('ask-sale');
  const send=vi.spyOn(api,'answer');
  const reopen=vi.spyOn(api,'reopen');
  render(()=><Question work={work} ask={ask}/>);
  const choice=screen.getByRole('button',{name:/980円/});
  fireEvent.click(choice);fireEvent.click(choice);flush();
  await waitFor(()=>{flush();expect(screen.getByText('返事を取り消す')).toBeTruthy();});
  expect(send).toHaveBeenCalledExactlyOnceWith(ask.id,{version:1,choice:'0',text:''});
  fireEvent.click(screen.getByText('返事を取り消す'));
  await waitFor(()=>{flush();expect(reopen).toHaveBeenCalledWith(ask.id);});
  work.dispose();
});

test('本人の操作の変更に追従し、許可や下書きを送らず現行版に一度だけ完了を伝える',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const base=await api.ask('ask-sale');
  const [ask,setAsk]=createSignal(base);
  const send=vi.spyOn(api,'answer').mockImplementation(async(_,data)=>({...ask(),state:'answered' as const,answer:data.text??'',version:5}));
  render(()=><Question work={work} ask={ask()}/>);
  const login={...base,kind:'login' as const,question:'ログインしてください',choices:[],url:'https://example.org'};
  setAsk(login);flush();
  expect(screen.getByRole('button',{name:'ログインしました'})).toBeEnabled();
  const file={...base,kind:'text' as const,question:'ファイルを用意してください',version:2,
    choices:[{id:'completed',label:'ファイルを用意しました',detail:'',recommended:false}]};
  setAsk(file);flush();
  expect(screen.queryByText('ログインしました')).toBeNull();
  const field=screen.getByLabelText('質問への返事');
  fireEvent.input(field,{target:{value:'まだです'}});flush();
  expect(screen.getByRole('button',{name:'ファイルを用意しました'})).toBeDisabled();
  expect(field).toHaveValue('まだです');
  fireEvent.input(field,{target:{value:''}});flush();
  setAsk({...base,kind:'permission',version:3,question:'支払いを許可しますか？'});flush();
  expect(screen.queryByText('ファイルを用意しました')).toBeNull();
  expect(send).not.toHaveBeenCalled();
  setAsk({...file,question:'画面を開いてください',version:4,choices:[{...file.choices[0]!,label:'画面を開きました'}]});flush();
  const button=screen.getByRole('button',{name:'画面を開きました'});
  fireEvent.click(button);fireEvent.click(button);
  await waitFor(()=>{flush();expect(screen.queryByRole('button',{name:'画面を開きました'})).toBeNull();});
  expect(send).toHaveBeenCalledExactlyOnceWith(base.id,{version:4,text:'画面を開きました'});
  work.dispose();
});

test('許可は選択肢だけで返し、オフラインでは送信できない',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const ask=await api.ask('ask-sale');
  render(()=><Question work={work} ask={{...ask,kind:'permission'}} online={false}/>);
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.getByRole('button',{name:/980円/})).toBeDisabled();
  work.dispose();
});

test('外部操作は元画面で確認する',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const ask=await api.ask('ask-sale');
  render(()=><Question work={work} ask={{...ask,place:'desk',url:'/#/operations/actions/abc'}}/>);
  expect(screen.getByRole('link').getAttribute('href')).toBe('/#/operations/actions/abc');
  expect(screen.queryByRole('textbox')).toBeNull();
  work.dispose();
});

test('続く作業記録をまとめ、開いた時だけ本文を表示する',async()=>{
  const {api}=createFake();
  const line=(await api.messages('clip')).messages[0]!;
  const record={...line,kind:'record' as const,id:'one',text:'記録の本文'};
  const groups=groupRecords([record,{...record,id:'two',text:'二つ目'},line,{...record,id:'three'}]);
  expect(groups.rows.map(m=>m.id)).toEqual(['one',line.id,'three']);
  expect(groups.anchors.get('two')).toBe('one');
  render(()=><Records items={groups.records.get('one')!}/>);
  expect(screen.queryByText('記録の本文')).toBeNull();
  fireEvent.click(screen.getByText('作業の記録'));
  expect(await screen.findByText('二つ目')).toBeInTheDocument();
  expect(screen.getByText('記録の本文')).toBeInTheDocument();
});

test('通常本文は長文・短文とも省略や開閉ボタンを出さず初期状態から全文表示する',()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  try {
    const chat=work.chat('clip');
    const longText=Array.from({length:22},(_,i)=>`行${i+1}: ${'あ'.repeat(70)}`).join('\n');
    const {unmount}=render(()=><Body text={longText} chat={chat}/>);
    expect(screen.getByText(/行1: /)).toBeInTheDocument();
    expect(screen.getByText(/行22: /)).toBeInTheDocument();
    expect(screen.queryByRole('button',{name:'全文を読む'})).toBeNull();
    expect(screen.queryByRole('button',{name:'折りたたむ'})).toBeNull();
    expect(screen.queryByText(/…/)).toBeNull();
    unmount();

    const shortText='短い本文です';
    render(()=><Body text={shortText} chat={chat}/>);
    expect(screen.getByText(shortText)).toBeInTheDocument();
    expect(screen.queryByRole('button',{name:'全文を読む'})).toBeNull();
    expect(screen.queryByRole('button',{name:'折りたたむ'})).toBeNull();
    expect(screen.queryByText(/…/)).toBeNull();
  } finally {work.dispose();}
});
