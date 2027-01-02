import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { Ledger } from './Ledger';

const click = (name: string) => { fireEvent.click(screen.getByRole('button',{name})); flush(); };
const input = (name: string, value: string) => { fireEvent.input(screen.getByLabelText(name),{target:{value}}); flush(); };
const setDate = (name: string, value: string) => {
  fireEvent.click(screen.getByRole('button', { name: new RegExp('^' + name + 'を変更') }));
  flush();
  const el = screen.getByLabelText(name);
  fireEvent.input(el, { target: { value } });
  flush();
  fireEvent.keyDown(el, { key: 'Enter' });
  flush();
};
const due = {
  candidate_entry_id:'candidate-1', subject_key:'library_book', label:'図書館に返却', due_date:'2027-01-04',
  status:'unverified', candidate_origin:'agent_observation', needs_review:[], confirm_digest:'a'.repeat(64),
};
const paper = {subject_key:'paper',label:'コピー用紙',balances:[{unit:'パック',balance:2}],needs_review:[]};
function mount(sub: string, state: object, statuses = [201]) {
  const writes: Record<string,unknown>[] = [];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (url,init) => {
    if (!init?.body) return Response.json(state);
    expect(String(url)).toBe(sub === 'drafts' ? '/api/personal-drafts/evidence' : '/api/personal-ledger/entries');
    writes.push(JSON.parse(String(init.body)));
    return Response.json({replayed:false},{status:statuses.shift() ?? 201});
  }));
  render(() => <Ledger ctx={{route:{section:'personal',id:'ledger',sub}, online:true,
    user:{id:'person',role:'user',username:'test',display_name:'小川',auth_source:'local'},
    capabilities:{profile:'personal',features:{}}, navigate:vi.fn(), registerGuard:()=>()=>{}}} />);
  return writes;
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('期限は未完了の近い順。訂正は同一キーの後継を追記し、競合後も編集中の入力を保つ', async () => {
  const {artifact} = await captureArtifact(async () => {
    const writes = mount('deadline',{inventory:[],deadlines:[
      {...due, candidate_entry_id:'past', due_date:'2026-01-01', label:'完了済み', completed_on:'2026-01-01'},
      {...due, candidate_entry_id:'later',due_date:'2027-01-07',label:'定期券の更新'},due,
    ]},[409]);
    await screen.findByText('図書館に返却');
    const rows = screen.getAllByRole('article');
    expect(rows[0]).toHaveTextContent('図書館に返却');
    expect(rows[0]).toHaveTextContent('エージェントの記録');
    expect(rows[2]).toHaveTextContent('完了済み');
    expect(screen.queryByLabelText('項目キー')).toBeNull();
    expect(screen.queryByLabelText('名称')).toBeNull();
    const anchor = within(rows[0]!).getByRole('button',{name:'訂正'});
    fireEvent.click(anchor); flush();
    expect(screen.getByLabelText('名称')).toHaveFocus();
    setDate('期限日','2027-01-05');
    expect(screen.queryByRole('button',{name:'再取得'})).toBeNull();
    click('訂正を記録');
    expect(await screen.findByRole('alert')).toHaveTextContent('内容が変わりました');
    expect(writes).toEqual([expect.objectContaining({
      subject_key:'library_book', supersedes_entry_id:'candidate-1', payload:{label:'図書館に返却',due_date:'2027-01-05'},
    })]);
    const discard = vi.spyOn(window,'confirm');
    fireEvent.keyDown(screen.getByLabelText('名称'),{key:'Escape',isComposing:true});flush();
    expect(screen.getByRole('button',{name:'期限日を変更 2027/01/05'})).toBeInTheDocument();
    fireEvent.keyDown(screen.getByLabelText('名称'),{key:'Escape'});flush();
    expect(discard).not.toHaveBeenCalled();
    expect(anchor).toHaveFocus();
  },{scenario:'ledger-edit'});
  expectNoDiagnostics(artifact);
});

test('新しい期限は名称と日付だけ。再照合でも自動の識別子を変えない',async () => {
  const writes=mount('deadline',{deadlines:[],inventory:[]},[503,200]);
  await waitFor(() => expect(screen.getByRole('button',{name:'期限を追加'})).toBeEnabled());
  click('期限を追加');
  input('名称','図書館に返却');
  setDate('期限日','2027-01-04');
  click('期限を保存');
  await screen.findByText('同じ操作を照合');
  click('同じ操作を照合');
  await waitFor(()=>expect(writes).toHaveLength(2));
  expect(writes[0]).toEqual(writes[1]);
  expect(writes[0]).toEqual({ledger:'deadline',entry_type:'deadline_candidate',subject_key:expect.stringMatching(/^[a-f0-9-]{36}$/),
    idempotency_key:expect.any(String),payload:{due_date:'2027-01-04',label:'図書館に返却'}});
});

test('在庫は日本語の品名と単位で新規登録し、既存品の出庫は同じ項目に記録する',async () => {
  const {artifact} = await captureArtifact(async () => {
    const writes=mount('inventory',{deadlines:[],inventory:[paper]});
    await screen.findByText('コピー用紙');
    click('品目を追加');
    input('品名','文庫本');
    input('数量','3');
    input('単位','冊');
    setDate('記録日','2026-12-05');
    click('品目を登録');
    await waitFor(()=>expect(writes).toHaveLength(1));
    expect(writes[0]).toMatchObject({entry_type:'opening_balance',subject_key:expect.stringMatching(/^[a-f0-9-]{36}$/),
      payload:{quantity:3,unit:'冊',label:'文庫本',occurred_on:'2026-12-05'}});
    await waitFor(()=>expect(screen.getByRole('button',{name:'出庫'})).toBeEnabled());
    click('出庫');
    expect(screen.getByLabelText('数量')).toHaveFocus();
    expect(screen.getByLabelText('単位')).toHaveValue('パック');
    input('数量','1');
    setDate('記録日','2026-12-08');
    click('出庫を記録');
    await waitFor(()=>expect(writes).toHaveLength(2));
    expect(writes[1]).toMatchObject({entry_type:'consumption',subject_key:'paper',
      payload:{label:'コピー用紙',unit:'パック',quantity:1}});
  },{scenario:'ledger-inventory'});
  expectNoDiagnostics(artifact);
});

test('品名のない従来の在庫を検索して同じ単位で入庫できる',async () => {
  const writes=mount('inventory',{deadlines:[],inventory:[{...paper,label:null,balances:[{unit:'box',balance:3}]}]});
  await screen.findByText('paper');
  input('品名を検索','ＰＡＰＥＲ');
  click('入庫');
  expect(screen.getByLabelText('品名')).toHaveValue('paper');
  input('品名','ノート');
  input('数量','4');
  setDate('記録日','2026-12-03');
  click('入庫を記録');
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({entry_type:'purchase',subject_key:'paper',payload:{label:'ノート',unit:'box',quantity:4}});
});

test('在庫の履歴で訂正すると対象行のID・操作・単位を保つ',async () => {
  const writes=mount('history',{entries:[{
    id:'old-row',subject_key:'paper',ledger:'inventory',entry_type:'purchase',origin:'user_entered',
    payload:{label:'コピー用紙',unit:'パック',quantity:2,occurred_on:'2026-12-05',note:'まとめ買い'},
  }]});
  await screen.findByText('まとめ買い');
  click('訂正');
  input('数量','5');
  click('訂正を記録');
  await waitFor(()=>expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({entry_type:'purchase',subject_key:'paper',supersedes_entry_id:'old-row',
    payload:{label:'コピー用紙',unit:'パック',quantity:5,occurred_on:'2026-12-05',note:'まとめ買い'}});
});

test('記帳候補の根拠は登録済み品目を選び、原文と同じ名称・数量・単位で保存する',async () => {
  const {artifact} = await captureArtifact(async () => {
    const writes=mount('drafts',{items:[],inventory:[paper]});
    await screen.findByText('記帳候補はありません。');
    click('根拠を登録・選択');
    fireEvent.change(screen.getByLabelText('種類'),{target:{value:'inventory'}});flush();
    await screen.findByRole('button',{name:'登録先'});
    click('登録先');
    fireEvent.click(screen.getByRole('option',{name:/コピー用紙/}));flush();
    expect(screen.getByLabelText('原文の名称')).toHaveValue('コピー用紙');
    const source='コピー用紙 入庫 2 パック 2026-12-08';
    input('根拠の原文',source);
    setDate('原文の日付','2026-12-08');
    fireEvent.change(screen.getByLabelText('操作'),{target:{value:'purchase'}});
    input('数量','2');
    input('単位','パック');
    click('根拠を保存');
    await screen.findByText(/根拠を保存しました/);
    expect(writes).toEqual([{source_text:source,idempotency_key:expect.any(String),proposal:{kind:'inventory',data:{
      subject_key:'paper',label:'コピー用紙',unit:'パック',quantity:2,occurred_on:'2026-12-08',entry_type:'purchase',
    }}}]);
  },{scenario:'ledger-draft-evidence'});
  expectNoDiagnostics(artifact);
});
