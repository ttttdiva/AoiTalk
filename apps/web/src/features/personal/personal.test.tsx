import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from './index';

type Data = Record<string, unknown>;
const ok = (body:unknown, status = 200) => Response.json(body,{status});
const button = (name:string) => screen.getByRole('button',{name});
const click = (name:string) => {fireEvent.click(button(name)); flush();};
const fill = (name:string,value:string) => {fireEvent.input(screen.getByLabelText(name),{target:{value}}); flush();};
function mount(id:string, handler:(url:string,data:Data) => Response | Promise<Response>, sub = '', profile = 'personal') {
  const fetcher = vi.fn<typeof fetch>(async (url,init) => handler(String(url),JSON.parse(String(init?.body ?? '{}'))));
  vi.stubGlobal('fetch',fetcher);
  const navigate = vi.fn();
  const user = {id:'user',role:'user',display_name:'小川',username:'ogawa',auth_source:'local'};
  render(() => <Screen route={{section:'personal',id,sub}} user={user} capabilities={{profile,features:{}}}
    navigate={navigate} registerGuard={() => () => {}} online />);
  return {fetcher,navigate};
}
afterEach(() => {vi.restoreAllMocks(); vi.unstubAllGlobals();});

test('Enterprise では本人用の一覧を要求しない', () => {
  const {fetcher} = mount('finance', () => ok({}), '', 'enterprise');
  flush();
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('本人用の画面を開けません');
});

test('期限確認は表示したダイジェストのみを含め、通信断後もキーと本文を変えない', async () => {
  const requests: Data[] = [];
  const {artifact} = await captureArtifact(async () => {
    const {fetcher}=mount('ledger',(url,data) => {
      if (url.endsWith('/state')) return ok({inventory:[],deadlines:[
        {candidate_entry_id:'deadline-1',subject_key:'return',due_date:'2026-12-31',status:'unverified',label:'図書返却',
          candidate_origin:'user_entered',confirm_digest:'a'.repeat(64),needs_review:[]},
      ]});
      if (!url.endsWith('/deadline-1/verify')) return ok({},400);
      requests.push(data);
      return requests.length === 1 ? ok({},503) : ok({replayed:true});
    });
    await screen.findByText('図書返却');
    click('この期限日を確認');
    await screen.findByText('同じ操作を照合');
    click('同じ操作を照合');
    await waitFor(() => expect(requests).toHaveLength(2));
    expect(requests[0]).toEqual(requests[1]);
    for (const [,init] of fetcher.mock.calls.filter(([url])=>String(url).endsWith('/verify')))
      expect(new Headers(init?.headers).get('X-AoiTalk-Personal-Owner')).toBe('user');
    expect(requests[0]).toEqual({confirmed_digest:'a'.repeat(64),idempotency_key:expect.any(String)});
  },{scenario:'personal-deadline-retry'});
  expectNoDiagnostics(artifact);
});

test('家計の新規登録は確認画面の正規化された行とダイジェストを送る', async () => {
  const row = {occurred_on:'2026-11-10',amount_minor:1200,currency:'JPY',account_alias:'日用品',kind:'expense',row_ref:'r1'};
  let saved:Data | undefined;
  const {artifact} = await captureArtifact(async () => {
    mount('finance',(url,data) => {
      if (url.includes('/entries?')) return ok({entries:[]});
      if (url.endsWith('/entries/preview')) return ok({row,confirmed_digest:'c'.repeat(64),source:null});
      saved=data;
      return ok({entry:row});
    },'entries');
    await screen.findByText('明細を追加');
    click('明細を追加');
    fireEvent.click(screen.getByRole('button',{name:/^取引日を変更/})); flush();
    const tradeDate = screen.getByLabelText('取引日');
    fireEvent.input(tradeDate,{target:{value:'2026-11-10'}}); flush();
    fireEvent.keyDown(tradeDate,{key:'Enter'}); flush();
    fill('金額（通貨の最小単位）','1200');
    fill('口座別名','日用品');
    click('入力内容を確認');
    await screen.findByText('明細を確定');
    expect(saved).toBeUndefined();
    fireEvent.click(screen.getByLabelText('この内容を確認しました'));
    click('明細を確定');
    await waitFor(() => expect(saved).toMatchObject({row,confirmed_digest:'c'.repeat(64),owner_confirmed:true,source:null}));
    expect(saved).not.toHaveProperty('owner_id');
  },{scenario:'finance-confirmed-entry'});
  expectNoDiagnostics(artifact);
});

test('職歴の確認には選択した版のダイジェストを用いる', async () => {
  const digest = 'd'.repeat(64);
  let confirmed:Data|undefined;
  const {artifact} = await captureArtifact(async () => {
    mount('career',(url,data) => {
      if (url.includes('/sources?')) return ok({sources:[]});
      if (url.endsWith('/v1/confirm')) { confirmed=data; return ok({version_ref:'v1'}); }
      return ok({versions:[{
        version:1,version_ref:'v1',confirmed:false,actor_kind:'user_action',profile:{skills:['デザイン'],preferences:[],constraints:[]},
        source_refs:[],confirmed_digest:digest,unconfirmed_claim_count:0,
      }]});
    });
    await screen.findByText('デザイン');
    expect(confirmed).toBeUndefined();
    fireEvent.click(screen.getByLabelText('この版の内容と資料を確認しました'));
    click('この版を本人確認する');
    await waitFor(() => expect(confirmed).toMatchObject({confirmed_digest:digest,owner_confirmed:true}));
  },{scenario:'career-revision-confirm'});
  expectNoDiagnostics(artifact);
});

test('CSVの重複候補は別物としての確認と登録内容の確認を分離する', async () => {
  const row = {occurred_on:'2026-12-14',kind:'expense',amount_minor:300,currency:'JPY',account_alias:'日用品',category:'文具'};
  let saved:Data|undefined;
  const {artifact} = await captureArtifact(async () => {
    mount('finance',(url,data) => {
      if (url.includes('imports?')) return ok({batches:[{batch_ref:'a',file_name:'架空.csv',registered_count:0,excluded_count:0,row_count:1}]});
      if (url.includes('/rows?')) return ok({total:1,rows:[
        {line_no:1,row_ref:'r1',status:'possible_duplicate',selectable:true,proposal:row,signed_amount:-300,
          decision:null,match:{candidates:[]},review_reasons:[],flags:[]},
      ]});
      if (url.endsWith('/source')) return ok({text:'明細の原本'});
      if (url.endsWith('/register/preview')) return ok({
        batch_ref:'a',rows:[{line_no:1,row,duplicate_required:true,duplicate_confirmed:true}],confirmation_digest:'e'.repeat(64),
      });
      saved=data;
      return ok({batch_ref:'a',results:[]});
    },'import');
    await screen.findByText('明細を確認');
    click('明細を確認');
    await screen.findByText('詳細');
    click('詳細');
    await screen.findByText('明細の原本');
    fireEvent.click(screen.getByLabelText(/重複の可能性を確認/));
    click('登録対象に追加');
    click('選択した1件を確認');
    await screen.findByText('確認した明細を登録');
    expect(saved).toBeUndefined();
    fireEvent.click(screen.getByLabelText('選択した明細をすべて確認しました'));
    click('確認した明細を登録');
    await waitFor(() => expect(saved).toMatchObject({selections:[{line_no:1,row,duplicate_confirmed:true}],
      confirmation_digest:'e'.repeat(64),owner_confirmed:true}));
  }, {scenario:'finance-import'});
  expectNoDiagnostics(artifact);
});

test('CSVの確認リクエスト中に選択が変わると前のダイジェストを使用できない', async () => {
  const deferred = Promise.withResolvers<Response>();
  const proposal = {occurred_on:'2026-12-14',kind:'expense',amount_minor:300,currency:'JPY',account_alias:'日用品'};
  const {fetcher} = mount('finance',url => {
    if (url.includes('imports?')) return ok({batches:[{batch_ref:'a',file_name:'単発.csv'}]});
    if (url.includes('/rows?')) return ok({total:1,rows:[
      {line_no:2,status:'new',selectable:true,proposal,decision:null,match:{candidates:[]},review_reasons:[]},
    ]});
    if (url.endsWith('/source')) return ok({text:'明細の原本'});
    if (url.endsWith('/register/preview')) return deferred.promise;
    return ok({},400);
  },'import');
  await screen.findByText('明細を確認');
  click('明細を確認');
  await screen.findByText('詳細');
  click('詳細');
  await screen.findByText('明細の原本');
  click('登録対象に追加');
  click('選択した1件を確認');
  await waitFor(() => expect(fetcher.mock.calls.some(([raw])=>String(raw).endsWith('/register/preview'))).toBe(true));
  click('選択を外す');
  deferred.resolve(ok({batch_ref:'a',rows:[{line_no:2,row:proposal}],confirmation_digest:'d'.repeat(64)}));
  await screen.findByText(/選択した行と確認結果が一致しません/);
  expect(screen.queryByText('確認した明細を登録')).not.toBeInTheDocument();
});

test('記帳候補の一覧から確認画面を開くと、変更済み候補は過去の根拠で受理できない', async () => {
  const item = {draft_ref:'d1',revision:1,status:'awaiting_user_review',confirmed_digest:'a'.repeat(64),
    proposal:{kind:'deadline',data:{subject_key:'book_return',due_date:'2027-01-20'}}, evidence:{source_text:'返却日 2027-01-20'}};
  mount('ledger',url => url.includes('?limit') ? ok({items:[item],next_cursor:null})
    : ok({...item,revision:2,confirmed_digest:'b'.repeat(64)}), 'drafts');
  await screen.findByText('内容を確認');
  click('内容を確認');
  await screen.findByText('変更後の候補を確認');
  expect(screen.queryByText('台帳に反映')).not.toBeInTheDocument();
});

test('レシートは原本が一致しなければ確認操作を表示しない', async () => {
  const source = {source_ref:'receipt', source_sha256:'a'.repeat(64),byte_size:42,mime_type:'text/plain'};
  mount('finance',url => url.endsWith('/sources') ? ok([source])
    : ok([{source:{...source,source_sha256:'b'.repeat(64)},status:'pending'}]), 'receipts');
  const select = await screen.findByRole('combobox',{name:/資料/});
  fireEvent.change(select,{target:{value:'receipt'}});
  flush();
  await screen.findByText('元資料が変わりました。');
  expect(screen.queryByText('レシートの内容を確認')).not.toBeInTheDocument();
});

test('個人通知のサービス停止は空一覧と区別し、再試行と配信状況の再取得ができる',async()=>{
  let count=0;
  mount('ledger',()=>{
    count++;
    if(count===1)return ok({detail:'internal_error'},503);
    return ok({delivery_available:count>2,items:[{title:'図書返却',status:'awaiting_user_review',draft_ref:'d1',
      confirmation_digest:'a'.repeat(64),delivery_available:true,remind_at:'2026-12-24T03:00:00Z'}]});
  },'reminders');
  expect(await screen.findByRole('alert')).toHaveTextContent('予約状況は未確認です');
  expect(screen.queryByText('通知の記録はありません。')).toBeNull();
  click('再試行');await screen.findByText('図書返却');
  expect(screen.queryByText('この日時で通知を予約')).toBeNull();
  fireEvent(document,new Event('visibilitychange'));flush();await screen.findByText('この日時で通知を予約');
  expect(count).toBe(3);
});
