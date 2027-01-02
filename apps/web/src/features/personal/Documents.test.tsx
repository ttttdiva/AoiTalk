import { webcrypto } from 'node:crypto';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Screen from './index';

const reply = (data:unknown, status = 200) => Response.json(data,{status});
const user = {id:'owner-a',username:'a',display_name:'本人',role:'user',auth_source:'local' as const};
const settings = {
  configured:true,connected:true,email:'a@example.invalid',can_trash:true,folder_id:'folder',folder_name:'スキャン',
  archive_node_id:'11111111-1111-1111-1111-111111111111',archive_title:'書類',recognition:'local',enabled:true,
  trash_enabled:false,last_sync_at:'2026-12-23T01:00:00+00:00',sync_status:'ok',stored:1,failed:1,waiting:0,excluded:1,trashed:0,
};
const followup = {
  id:'f1',topic_node_id:'topic',document_title:'車検証',document_name:'車検証',kind:'printed_deadline',field_label:'有効期限',
  suggested_date:'2027-03-31',printed_date:'2027-03-31',page_index:1,basis:'有効期限 2027年3月31日',action:'有効期限',
  status:'open',task_id:null,
};
const receipt = {
  id:'r1',file_id:'file-1',revision:'rev',name:'保険証券.pdf',status:'stored',replacement:true,duplicate:false,
  error_message:null,topic_node_id:'topic',preserved:true,ocr_status:'partial',unread_pages:[2,3],
  trash_status:'blocked',trash_reason:'ocr_incomplete',updated_at:'2026-12-23T01:00:00+00:00',
};
const excluded = {...receipt,id:'r2',name:'以前の書類.jpg',status:'excluded',topic_node_id:null,preserved:false,
  replacement:false,ocr_status:null,unread_pages:[],trash_status:'none',trash_reason:null};

type Call = {path:string;method:string;body:unknown;headers:Headers};
type Handle = (call:Call) => Response | Promise<Response> | undefined;
function mount(handler:Handle = () => undefined, value:Partial<typeof settings> = {}) {
  const calls:Call[] = [];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (raw,init) => {
    const url = new URL(String(raw),location.origin);
    const call = {path:url.pathname.replace(/^\/at/,''),method:init?.method || 'GET',headers:new Headers(init?.headers),
      body:typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body};
    calls.push(call);
    const handled = handler(call);
    if (handled) return handled;
    if (call.path === '/api/v2/session') return reply({authenticated:true,user:{id:user.id}});
    if (call.path === '/api/personal-documents/followups') return reply({items:[followup,
      {...followup,id:'f2',kind:'suggested_recheck',suggested_date:'2027-03-01',action:'車検の予約を確認',basis:'期限の30日前'}]});
    if (call.path === '/api/personal-documents/drive/settings') return reply({...settings,...value});
    if (call.path === '/api/personal-documents/drive/receipts') return reply({items:[receipt,excluded],has_more:false});
    return reply({detail:'no fixture'},500);
  }));
  const navigate = vi.fn();
  const app:ScreenProps = {user,capabilities:{profile:'personal',features:{}},
    route:{section:'personal',id:'documents'},online:true,navigate,registerGuard:() => () => {}};
  render(() => <Screen {...app}/>);
  return {calls,navigate};
}
const button = (name:string) => screen.getByRole('button',{name});
async function click(name:string) {
  await waitFor(() => expect(button(name)).toBeEnabled());
  fireEvent.click(button(name)); flush();
}
function choose(...names:string[]) {
  const input = screen.getByLabelText('写真・PDF（複数選択できます）');
  Object.defineProperty(input,'files',{configurable:true,value:names.map(name =>
    new File([name],name,{type:name.endsWith('.pdf') ? 'application/pdf' : 'image/jpeg'}))});
  fireEvent.change(input); flush();
}
const job = (key:string, body:{upload_ids:string[];target_node_id:string}, digest:string, status = 'queued') => ({
  actor_user_id:user.id,job_id:'job-1',status,idempotency_key:key,source_sha256:digest,
  target_node_id:body.target_node_id,upload_ids:body.upload_ids,
});
// SHA-256 of the empty source that every document submission sends.
const emptyDigest = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855';

beforeEach(() => { sessionStorage.clear(); vi.stubGlobal('crypto',webcrypto); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

test('printed deadlines and suggested rechecks stay distinct and only an explicit press creates a task', async () => {
  const {calls} = mount(call => call.path.endsWith('/f1/accept') ? reply({...followup,status:'accepted',task_id:'task-9'})
    : call.path.endsWith('/f2/dismiss') ? reply({...followup,id:'f2',status:'dismissed'}) : undefined);
  await screen.findByText('書類に記載の期限');
  expect(screen.getByText('再確認の提案')).toBeInTheDocument();
  expect(screen.getByText('根拠: 期限の30日前')).toBeInTheDocument();
  expect(screen.getAllByRole('link',{name:'車検証'})[0]).toHaveAttribute('href','#/docs/topic');
  expect(calls.filter(call => call.method === 'POST')).toHaveLength(0);
  const first = screen.getAllByRole('listitem').find(row => within(row).queryByText('書類に記載の期限'))!;
  fireEvent.click(within(first).getByRole('button',{name:/^日付を変更/})); flush();
  const dateInput = within(first).getByLabelText('日付');
  fireEvent.input(dateInput,{target:{value:'2027-03-20'}}); flush();
  fireEvent.keyDown(dateInput,{key:'Enter'}); flush();
  fireEvent.click(within(first).getByRole('button',{name:'タスクに登録'}));
  expect(await screen.findByRole('link',{name:'タスクを開く'})).toHaveAttribute('href','#/tasks/task-9');
  const accept = calls.find(call => call.path.endsWith('/f1/accept'))!;
  expect(accept.body).toEqual({on_date:'2027-03-20'});
  expect(accept.headers.get('X-AoiTalk-Personal-Owner')).toBe(user.id);
  await click('見送る');
  await waitFor(() => expect(screen.queryByText('再確認の提案')).not.toBeInTheDocument());
});

test('several files become one document in the shown order and a lost response resends with the same key', async () => {
  const keys:(string|null)[] = [];
  const bodies:unknown[] = [];
  let staged:string[] = [];
  const {calls} = mount(call => {
    if (call.path === '/api/docs/ingest/uploads') {
      staged = (call.body as FormData).getAll('files').map(file => (file as File).name);
      return reply({uploads:staged.map(name => ({upload_id:'up-' + name}))});
    }
    if (call.path === '/api/docs/ingest/jobs' && call.method === 'POST') {
      keys.push(call.headers.get('Idempotency-Key'));
      bodies.push(call.body);
      return keys.length === 1 ? reply({detail:'busy'},503)
        : reply(job(keys[0]!,call.body as {upload_ids:string[];target_node_id:string},emptyDigest));
    }
    return undefined;
  });
  await screen.findByText('選んだファイルは1通の書類として、この順番で保存します。');
  choose('a.jpg','b.jpg','c.pdf');
  await click('c.pdfを前へ');
  await click('a.jpgを外す');
  await click('書類を保存');
  await screen.findByText('送信の結果を確認できません。');
  await click('同じ内容で再送');
  await screen.findByText('受付済み');
  expect(staged).toEqual(['c.pdf','b.jpg']);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(bodies[1]).toEqual(bodies[0]);
  expect(bodies[0]).toMatchObject({source:'',target_node_id:settings.archive_node_id,upload_ids:['up-c.pdf','up-b.jpg'],
    skip_image_recognition:false});
  expect(calls.filter(call => call.path === '/api/docs/ingest/uploads')).toHaveLength(1);
});

test('without a document archive nothing can be added', async () => {
  mount(() => undefined,{archive_node_id:null as unknown as string});
  expect(await screen.findByText('保存先（個人Docsの書類アーカイブ）がないため、追加できません。')).toBeInTheDocument();
  expect(screen.getByLabelText('写真・PDF（複数選択できます）')).toBeDisabled();
  expect(button('書類を保存')).toBeDisabled();
});

test('receipts report preservation, reading and trash state separately and act only on allowed rows', async () => {
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(true);
  const {calls} = mount(call => call.path.endsWith('/r2/retry')
    ? reply({...excluded,status:'failed',error_message:'取り込む前にDrive側で変更されました。'})
    : call.path.endsWith('/r1/trash') ? reply({...receipt,trash_status:'trashed',trash_reason:null}) : undefined);
  await screen.findByRole('link',{name:'保険証券.pdf'});
  expect(screen.getByText('一部のみ読取（未読: 2、3ページ）')).toBeInTheDocument();
  expect(screen.getByText('移動していません：文字の読み取りが完了していません。')).toBeInTheDocument();
  expect(screen.getByText('対象外（取込開始前からあったファイル）')).toBeInTheDocument();
  expect(screen.getByText('差替え')).toBeInTheDocument();
  expect(screen.queryByRole('button',{name:'以前の書類.jpgをDriveのゴミ箱へ移動'})).not.toBeInTheDocument();
  await click('以前の書類.jpgを取り込む');
  expect(await screen.findByText('取り込む前にDrive側で変更されました。')).toBeInTheDocument();
  await click('保険証券.pdfをDriveのゴミ箱へ移動');
  await screen.findByText('移動済み');
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(calls.filter(call => call.method === 'POST').map(call => call.path)).toEqual([
    '/api/personal-documents/drive/receipts/r2/retry','/api/personal-documents/drive/receipts/r1/trash']);
  expect(screen.queryByRole('button',{name:'保険証券.pdfをDriveのゴミ箱へ移動'})).not.toBeInTheDocument();
});

test('an unconnected Drive shows only the way to settings', async () => {
  const {calls,navigate} = mount(() => undefined,{connected:false});
  await click('Google Driveの接続を設定');
  expect(navigate).toHaveBeenCalledWith('settings','connections','drive-documents');
  expect(calls.some(call => call.path.endsWith('/receipts'))).toBe(false);
});
