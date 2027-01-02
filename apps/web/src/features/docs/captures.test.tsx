import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import DailyCapture, { captureDay } from './DailyCapture';
import { MeetingImport } from './MeetingImport';

const context:ScreenProps = {route:{section:'docs'},online:true,registerGuard:()=>()=>{},navigate:()=>{}};
const button = (name:string) => screen.getByRole('button',{name});
const click = (name:string) => {fireEvent.click(button(name));flush();};
const input = (element:HTMLElement,value:string) => {fireEvent.input(element,{target:{value}});flush();};
afterEach(() => {vi.unstubAllGlobals();vi.restoreAllMocks();});

test('Dailyは端末タイムゾーンではなくJSTの暦日で受付を分ける', () => {
  expect(captureDay(new Date('2026-12-31T14:59:59Z'))).toBe('2026-12-31');
  expect(captureDay(new Date('2026-12-31T15:00:00Z'))).toBe('2027-01-01');
});

test('Dailyの閉じる操作で原稿を保ち、結果不明時は同じ日時・受付番号で確認する',async () => {
  const messages:Record<string,string>[]=[];
  vi.stubGlobal('fetch',async (url:string,init:RequestInit) => {
    if (init.method !== 'POST') return Response.json({day:new URL(url,location.origin).searchParams.get('day'),
      docs_library_id:'library',items:[],library_name:'本人用'});
    const payload = JSON.parse(String(init.body));
    messages.push(payload);
    if (messages.length === 1) throw new Error('lost');
    return Response.json({...payload,id:'record',node_id:'node',day_node_id:'day',created_at:'2026-12-14T03:00:00Z',status:'succeeded'});
  });
  const {artifact}=await captureArtifact(async () => {
    const [open,setOpen] = createSignal(true);
    let anchor!: HTMLButtonElement;
    render(() => <>
      <button ref={anchor} onClick={() => setOpen(true)}>メモを開く</button>
      <DailyCapture screen={context} anchor={anchor} open={open()} close={() => setOpen(false)} show={()=>{}}/>
    </>);
    await screen.findByText(/本人用/);
    expect(screen.getByRole('dialog',{name:'今日のメモ'})).toHaveAttribute('aria-modal','false');
    const field = screen.getByLabelText('原文');
    input(field,'  下書き\n\tあ  ');
    fireEvent.pointerDown(document.body);
    flush();
    expect(screen.queryByRole('dialog')).toBeNull();
    click('メモを開く');
    expect(field).toHaveFocus();
    fireEvent.keyDown(field,{key:'Escape'});
    flush();
    expect(anchor).toHaveFocus();
    click('メモを開く');
    click('今日のメモを閉じる');
    expect(screen.queryByRole('dialog')).toBeNull();
    setOpen(true);
    flush();
    expect(screen.getByLabelText('原文')).toHaveValue('  下書き\n\tあ  ');
    click('今日のメモに保存');
    await screen.findByRole('button',{name:'保存を再試行'});
    expect(field).toHaveAttribute('readonly');
    click('保存を再試行');
    await screen.findByText(/原文を保存しました/);
    expect(messages).toHaveLength(2);
    expect(messages[1]).toEqual(messages[0]);
    expect(messages[0]).toMatchObject({docs_library_id:'library',day:captureDay(),content:'  下書き\n\tあ  '});
    expect(messages[0]?.idempotency_key).toBeTruthy();
    expect(field).toHaveValue('');
  },{scenario:'daily-retry-receipt'});
  expectNoDiagnostics(artifact);
});

test('Daily保存成功でDay再読み込みイベントを発火し、履歴は中間メモでなくDayページを開く',async () => {
  const day=captureDay();
  const item={id:'record',node_id:'memo-node',day_node_id:'day-node',docs_library_id:'library',
    day,content:'ISMS受講',created_at:'2026-12-14T03:00:00Z',status:'succeeded',
    changes:[],error_message:null,undo_skipped_count:0};
  vi.stubGlobal('fetch',async (url:string,init:RequestInit) => {
    if (init.method !== 'POST') return Response.json({day,docs_library_id:'library',
      day_node_id:'day-node',items:[item],library_name:'本人用'});
    const payload=JSON.parse(String(init.body));
    return Response.json({...payload,id:'record2',node_id:'outline-row',day_node_id:'day-node',
      created_at:'2026-12-14T04:00:00Z',status:'queued',changes:[],error_message:null,undo_skipped_count:0});
  });
  const show=vi.fn();
  const savedDetails:unknown[]=[];
  const saved=(event:Event) => savedDetails.push((event as CustomEvent).detail);
  window.addEventListener('aoitalk:daily-capture-saved',saved);
  try {
    let anchor!: HTMLButtonElement;
    render(() => <>
      <button ref={anchor}>メモを開く</button>
      <DailyCapture screen={context} anchor={anchor} open={true} close={()=>{}} show={show}/>
    </>);
    await screen.findByText('ISMS受講');
    click('今日のページで開く');
    expect(show).toHaveBeenCalledWith('day-node');
    expect(show).not.toHaveBeenCalledWith('memo-node');
    input(screen.getByLabelText('原文'),'新しい行');
    click('今日のメモに保存');
    await screen.findByText(/原文を保存しました/);
    expect(savedDetails).toEqual([{dayNodeId:'day-node',nodeId:'outline-row'}]);
  } finally {
    window.removeEventListener('aoitalk:daily-capture-saved',saved);
  }
});

test('議事メモの取込はClipIngestを通さず単一ファイルと会議メタデータを送り、重複時は既存ページを開く',async () => {
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({action:'duplicate_skip',node_id:'minutes'}));
  vi.stubGlobal('fetch',caller);
  const done = vi.fn();
  render(() => <MeetingImport screen={context} initial={null} close={()=>{}} done={done}/>);
  const field=screen.getByLabelText('議事録ファイル');
  fireEvent.change(field,{target:{files:[new File(['bad'],'会議.pdf')]}});
  flush();
  expect(button('取り込む')).toBeDisabled();
  fireEvent.change(field,{target:{files:[new File(['議事録'],'会議.MD')]}});
  flush();
  fireEvent.change(screen.getByLabelText('種類'),{target:{value:'memo'}});
  input(screen.getByLabelText('タイトル（任意）'),'   共有メモ   ');
  fireEvent.click(screen.getByRole('button',{name:/^会議日（任意）を変更/}));
  flush();
  const meetingDate = screen.getByLabelText('会議日（任意）');
  input(meetingDate,'2026-12-14');
  fireEvent.keyDown(meetingDate,{key:'Enter'});
  flush();
  input(screen.getByLabelText(/参加者/),'青木\n 上田, 小林');
  click('取り込む');
  await waitFor(()=>expect(done).toHaveBeenCalledWith('minutes',true));
  expect(caller).toHaveBeenCalledTimes(1);
  const [url,init] = caller.mock.calls[0]!;
  expect(url).toBe('/api/docs/meeting-import');
  expect(init?.method).toBe('POST');
  const data = init?.body as FormData;
  expect((data.get('file') as File).name).toBe('会議.MD');
  expect(data.get('role')).toBe('memo');
  expect(data.get('meeting_date')).toBe('2026-12-14');
  expect(data.get('title')).toBe('共有メモ');
  expect(data.get('participants')).toBe('["青木","上田","小林"]');
});
