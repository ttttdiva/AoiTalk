import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { History } from '../chat/History';
import { createFake } from './fake';
import { grouped, workRow } from './List';
import { createWork } from './store';
import { chatTime } from './Time';

test('日付をまたぐと昨日になり、予定は日付と開始時刻を残す',()=>{
  const now=new Date(2026,0,1,0,3).getTime();
  expect(chatTime(new Date(2026,0,1,5,6).getTime(),now)).toBe('5:06');
  expect(chatTime(new Date(2025,11,31,23,59).getTime(),now)).toBe('昨日');
  expect(chatTime(new Date(2025,11,28).getTime(),now)).toBe('12/28');
  expect(chatTime(new Date(2026,0,2,6,33).getTime(),now,true)).toBe('1/2 6:33');
});

afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();
  localStorage.removeItem('aoitalk-chat-history-status');
  localStorage.removeItem('aoitalk-chat-history-view');
});

async function setup(handler?:(url:string)=>Response|undefined) {
  const {api}=createFake();
  const store=createWork('user',api);
  const visit=vi.fn();
  const open=vi.fn();
  vi.stubGlobal('fetch',vi.fn(async (url:string)=>{
    const override=handler?.(url);
    if (override) return override;
    return Response.json(url.includes('/search?') ? {results:[]} : {
      conversations:[
        {id:'normal',title:'旅行の相談',character_name:'葵',last_activity:'2025-03-01',snippet:'来週の予定を決めよう。',is_unread:true},
        {id:'empty',title:'新しい相談',history_status:'ready'},
        {id:'failed',title:'途切れた相談',history_status:'needs_attention'},
        {id:'broken',unavailable:true,title:'この会話は開けません'},
      ],
    });
  }));
  await store.reload();
  flush();
  const props={route:{section:'work',id:'sale'},work:store,navigate:visit,registerGuard:()=>()=>{},online:true};
  const result=render(()=><History screen={props} selected="" current={vi.fn()} deleted={vi.fn()} open={open}
    close={vi.fn()} character={vi.fn()} visit={visit} reload={0} online/>);
  await screen.findByText('旅行の相談');
  return {visit,open,store,api,dispose:()=>{result.unmount();store.dispose();}};
}

test('AoiDots一覧の3つのフィルター欄が同じ入力欄の構造になり、選択とEscの操作が保たれる',async()=>{
  const {dispose}=await setup(url=>url.includes('/api/projects')
    ? Response.json({projects:[{id:'p1',name:'企画'},{id:'p2',name:'開発'}]}) : undefined);
  try {
    fireEvent.click(screen.getByRole('button',{name:'履歴の表示設定'}));flush();
    const filters=document.getElementById('chat-history-filters')!;
    // プロジェクト候補が届くと、プロジェクト欄もトリガーとして並ぶ
    await waitFor(()=>expect(filters.querySelectorAll('button[aria-haspopup=listbox]').length).toBe(3));
    const picks=Array.from(filters.querySelectorAll('button[aria-haspopup=listbox]'));
    expect(picks.map(pick=>pick.getAttribute('aria-label')))
      .toEqual(['チャットの種類','プロジェクトで絞り込み','履歴の状態で絞り込み']);
    for (const pick of picks) {
      // プロジェクト選択と同じトリガーの構造: 値の文字と右端の山形矢印、閉じた状態
      expect(pick.tagName).toBe('BUTTON');
      expect(pick).toHaveAttribute('aria-expanded','false');
      expect(pick.querySelector('span')?.textContent).toBeTruthy();
      expect(pick.lastElementChild?.tagName).toBe('svg');
    }
    // どこを開いてもEscで閉じ、フィルター全体は開いたままトリガーへ戻る
    fireEvent.keyDown(picks[0]!,{key:'ArrowDown'});flush();
    const kinds=screen.getByRole('listbox',{name:'チャットの種類'});
    expect(within(kinds).getByRole('option',{name:'すべての種類'}).getAttribute('aria-selected')).toBe('true');
    fireEvent.keyDown(kinds,{key:'Escape'});flush();
    expect(picks[0]).toHaveFocus();
    expect(picks[0]).toHaveAttribute('aria-expanded','false');
    expect(screen.getByRole('button',{name:'履歴の表示設定'})).toHaveAttribute('aria-expanded','true');
    // 種類を選ぶと一覧はその種類だけになり、AoiDotsの行は消える
    fireEvent.keyDown(picks[0]!,{key:'ArrowDown'});flush();
    fireEvent.click(within(screen.getByRole('listbox',{name:'チャットの種類'})).getByRole('option',{name:'仕事'}));flush();
    expect(picks[0]!.textContent).toContain('仕事');
    expect(screen.queryByText('AoiDots と話す')).toBeNull();
    expect(screen.getByText('議事録アプリの販売ページ')).toBeVisible();
    // 状態も同じ欄で、選ぶと一覧が絞り込まれる
    fireEvent.keyDown(picks[2]!,{key:'ArrowDown'});flush();
    const states=screen.getByRole('listbox',{name:'履歴の状態で絞り込み'});
    expect(within(states).getByRole('option',{name:'すべて'}).getAttribute('aria-selected')).toBe('true');
    fireEvent.click(within(states).getByRole('option',{name:'処理中'}));flush();
    expect(picks[2]!.textContent).toContain('処理中');
    await screen.findByText('音声合成の新しいモデルを試す');
    expect(screen.queryByText('議事録アプリの販売ページ')).toBeNull();
    // プロジェクト欄も同じ構造で、選択結果とEscを保つ
    fireEvent.keyDown(picks[1]!,{key:'ArrowDown'});flush();
    const projects=screen.getByRole('listbox',{name:'プロジェクトで絞り込みの候補'});
    expect(within(projects).getByRole('option',{name:'すべてのプロジェクト'}).getAttribute('aria-selected')).toBe('true');
    fireEvent.click(within(projects).getByRole('option',{name:'企画'}));flush();
    expect(picks[1]!.textContent).toContain('企画');
    await screen.findByText('一致する会話はありません');
    // 選択で閉じてトリガーへ戻り、Escでも同じく戻る
    expect(picks[1]).toHaveFocus();
    expect(picks[1]).toHaveAttribute('aria-expanded','false');
    fireEvent.keyDown(picks[1]!,{key:'ArrowDown'});flush();
    fireEvent.keyDown(screen.getByRole('listbox',{name:'プロジェクトで絞り込みの候補'}),{key:'Escape'});flush();
    expect(picks[1]).toHaveFocus();
  } finally {dispose();}
});

test('同じ一覧で返事、作業中、最近を分け、会話の種類に応じて開く', async()=>{
  const {visit,open,dispose}=await setup();
  try {
    expect(screen.getAllByRole('heading').map(h=>h.textContent)).toEqual(['返事がいる','動いている','最近']);
    fireEvent.keyDown(window,{key:'ArrowDown',altKey:true});
    expect(visit).toHaveBeenCalledWith('work','login');
    expect(screen.getByText('旅行の相談').closest('button')).toHaveTextContent('来週の予定を決めよう。');
    expect(screen.getByText('新しい相談').closest('button')).not.toHaveTextContent(/準備完了|会話/);
    const failed=screen.getByText('途切れた相談');
    expect(failed.closest('button')).toHaveTextContent('要確認');
    expect(screen.getByText('最近').compareDocumentPosition(failed) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText('この会話は開けません').closest('button')).toBeNull();
    fireEvent.click(screen.getByText('旅行の相談'));
    expect(open).toHaveBeenCalledWith('normal',undefined);
    fireEvent.click(screen.getByText('AoiDots'));
    expect(visit).toHaveBeenCalledWith('desk',undefined);
    fireEvent.click(screen.getByText('カンバン'));
    expect(visit).toHaveBeenCalledWith('board');
    fireEvent.click(screen.getByRole('button',{name:'新しいチャット'}));flush();
    const menu=screen.getByRole('dialog',{name:'新しいチャット'});
    expect(Array.from(menu.querySelectorAll('button'),b=>b.textContent)).toEqual([
      '新しいチャット','頼む','AoiDots と話す','キャラクターと話す','人を選んで会話を作る',
    ]);
    fireEvent.click(screen.getByText('頼む'));
    expect(visit).toHaveBeenCalledWith('work','new');
  } finally {dispose();}
});

test('質問がなければ止まった仕事は理由とともに最近へ、進行中でも質問があれば返事がいるへ',async()=>{
  const {api}=createFake();
  const row=await api.detail('sale');
  const paused=workRow({...row,asks:0,line:'接続が切れました'});
  const asked=workRow({...row,id:'another',status:'running',asks:1});
  const {labels}=grouped([paused,asked]);
  expect(labels.get(paused.id)).toBe('最近');
  expect(paused.snippet).toBe('接続が切れました');
  expect(labels.get(asked.id)).toBe('返事がいる');
});

test('一覧で一時停止を解除でき、失敗してもその場からやり直せる',async()=>{
  const {store,api,dispose}=await setup();
  try {
    const day=await api.today();
    vi.spyOn(api,'today').mockResolvedValueOnce({...day,paused:true});
    const calls=vi.mocked(fetch);
    calls.mockResolvedValueOnce(Response.json({paused:true,can_update:true}));
    await store.reload();
    const button=await screen.findByRole('button',{name:'再開'});
    calls.mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(button);
    await screen.findByText(/設定を保存できませんでした/);
    calls.mockResolvedValueOnce(Response.json({paused:false,can_update:true}));
    fireEvent.click(button);
    await waitFor(()=>expect(screen.queryByText('仕事を一時停止中')).toBeNull());
    expect(JSON.parse(String(calls.mock.calls.at(-1)?.[1]?.body))).toEqual({paused:false});
  } finally {dispose();}
});

test('長い一覧は近くの行だけを描画し、EndとHomeは一覧全体を移動する',async()=>{
  vi.stubGlobal('IntersectionObserver',class {observe() {} disconnect() {}});
  const {store,api,dispose}=await setup();
  try {
    const source=await api.detail('clip');
    const chats=Array.from({length:500},(_,i)=>({...source,id:String(i),title:'仕事'+i,
      updated_at:new Date(2025,4,1,0,i).toISOString()}));
    vi.spyOn(api,'chats').mockResolvedValue({chats,more:false});
    await store.reload();flush();
    expect(document.querySelectorAll('button[data-session]').length).toBeLessThan(50);
    const first=screen.getByText('仕事499').closest('button')!;
    fireEvent.keyDown(first,{key:'End'});flush();
    const last=screen.getByText('AoiDots').closest('button')!;
    expect(last).toHaveFocus();
    fireEvent.keyDown(last,{key:'Home'});flush();
    expect(first).toHaveFocus();
  } finally {dispose();}
});

test('仕事の検索先、改名、ピンは通常会話の更新と混ぜない',async()=>{
  const {api,dispose}=await setup();
  const patch=vi.spyOn(api,'patch');
  try {
    fireEvent.input(screen.getByRole('searchbox'),{target:{value:'音声合成'}});flush();
    await waitFor(()=>expect(screen.queryByText('議事録アプリの販売ページ')).toBeNull());
    const title=await screen.findByText('音声合成の新しいモデルを試す');
    fireEvent.contextMenu(title);flush();
    expect(screen.queryByText('削除')).toBeNull();
    fireEvent.click(screen.getByText('ピン留め'));flush();
    await waitFor(()=>expect(patch).toHaveBeenCalledWith('voice',{pinned:true}));
    await screen.findByRole('img',{name:'ピン留め中'});
    fireEvent.contextMenu(title);flush();
    fireEvent.click(screen.getByText('名前を変更'));flush();
    fireEvent.input(screen.getByRole('textbox',{name:'会話履歴のタイトル'}),{target:{value:'音声合成の確認'}});flush();
    fireEvent.click(screen.getByRole('button',{name:'保存'}));flush();
    await waitFor(()=>expect(patch).toHaveBeenCalledWith('voice',{title:'音声合成の確認'}));
  } finally {dispose();}
});

test('タイトル先頭に返事待ち・進行中・完了を区別する状態アイコンを出す',async()=>{
  const {store,api,dispose}=await setup();
  try {
    const source=await api.detail('clip');
    const asked={...source,id:'s-ask',title:'返事が必要な仕事',status:'running' as const,asks:1,updated_at:'2025-05-01T03:00:00Z'};
    const running={...source,id:'s-run',title:'進行中の仕事',status:'running' as const,asks:0,updated_at:'2025-05-01T02:00:00Z'};
    const done={...source,id:'s-done',title:'完了した仕事',status:'done' as const,asks:0,updated_at:'2025-05-01T01:00:00Z'};
    vi.spyOn(api,'chats').mockResolvedValue({chats:[asked,running,done],more:false});
    await store.reload();flush();
    const askRow=screen.getByText('返事が必要な仕事').closest('button')!;
    const runRow=screen.getByText('進行中の仕事').closest('button')!;
    const doneRow=screen.getByText('完了した仕事').closest('button')!;
    const askIcon=askRow.querySelector('[role="img"][aria-label="返事がいる"] [data-state="asking"]')!;
    const runIcon=runRow.querySelector('[role="img"][aria-label="進行中"] [data-state="running"]')!;
    const doneIcon=doneRow.querySelector('[role="img"][aria-label="完了"] [data-state="done"]')!;
    expect(askIcon).not.toBeNull();
    expect(runIcon).not.toBeNull();
    expect(doneIcon).not.toBeNull();
    // タイトルより前（左側）に並ぶ
    expect(askIcon.compareDocumentPosition(screen.getByText('返事が必要な仕事')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // 色だけでなく形で区別する
    expect(askIcon.querySelector('svg')?.innerHTML).not.toBe(runIcon.querySelector('svg')?.innerHTML);
    expect(runIcon.querySelector('svg')?.innerHTML).not.toBe(doneIcon.querySelector('svg')?.innerHTML);
    expect(askIcon.querySelector('svg')?.innerHTML).not.toBe(doneIcon.querySelector('svg')?.innerHTML);
  } finally {dispose();}
});

test('表示中の未読だけを仕事と通常会話で既読にし、失敗した行は未読のまま再試行できる',async()=>{
  const {api,dispose}=await setup();
  try {
    const original=api.patch;
    let failClip=true;
    const patch=vi.spyOn(api,'patch').mockImplementation(async(key,data)=>{
      if(failClip && key==='clip' && data.read) throw new Error('保存できませんでした');
      return original(key,data);
    });
    const calls=vi.mocked(fetch);
    const mark=()=>screen.getByRole('button',{name:'表示中の未読を既読にする'});
    const row=async(text:string)=> (await screen.findByText(text)).closest('button')!;
    expect(mark()).toBeEnabled();
    expect((await row('旅行の相談')).querySelector('[aria-label="未読"]')).not.toBeNull();
    fireEvent.click(mark());flush();
    await screen.findByText(/1件を既読にできませんでした/);
    expect(patch).toHaveBeenCalledWith('sale',{read:true});
    expect(patch).toHaveBeenCalledWith('clip',{read:true});
    expect(calls.mock.calls.some(([url,init])=>String(url).includes('/api/conversations/normal/read') && init?.method==='POST')).toBe(true);
    // 成功した仕事と通常会話は既読になり、失敗した仕事だけ未読で残る
    expect((await row('議事録アプリの販売ページ')).querySelector('[aria-label="未読"]')).toBeNull();
    expect((await row('旅行の相談')).querySelector('[aria-label="未読"]')).toBeNull();
    expect((await row('クリップ取り込みの入口を1つにする')).querySelector('[aria-label="未読"]')).not.toBeNull();
    expect(mark()).toBeEnabled();
    failClip=false;
    fireEvent.click(mark());flush();
    await waitFor(()=>expect(screen.getByText('クリップ取り込みの入口を1つにする').closest('button')!.querySelector('[aria-label="未読"]')).toBeNull());
    expect(mark()).toBeDisabled();
    expect(patch.mock.calls.filter(([key,data])=>key==='clip' && data.read)).toHaveLength(2);
    expect(patch.mock.calls.filter(([key,data])=>key==='sale' && data.read)).toHaveLength(1);
    expect(calls.mock.calls.filter(([url,init])=>String(url).includes('/api/conversations/normal/read') && init?.method==='POST')).toHaveLength(1);
  } finally {dispose();}
});
