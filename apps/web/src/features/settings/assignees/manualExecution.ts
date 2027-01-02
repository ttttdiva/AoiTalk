import { api, apiUrl, ApiError, json } from '../../../platform';
import { automationPath, type Schema } from '../../operations/domain';
import { nonempty } from '../../operations/protocol';

type Receipt=Schema['AutomationRunView'];
const format=/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/iu;
const blocked=()=>new ApiError(409,'この端末の受付番号を確認できません。ブラウザの保存設定を確認してから再取得してください。');
const changed=()=>new ApiError(409,'別の画面で受付状態が変わりました。最新の状態を確認してください。');

/** Only the pending UUID is stored. The key separates accounts, server
 * origins, application mounts and automation definitions. */
export function manualExecutionKey(owner:string|undefined,id:string) {
  if (!owner || !id) return '';
  const endpoint=new URL(apiUrl(automationPath(id)+'/run'),location.origin).href;
  return 'aoitalk:manual-run:v1:'+encodeURIComponent(owner)+':'+encodeURIComponent(endpoint);
}
export function pendingExecution(key:string) {
  if (!key) throw blocked();
  try {
    const value=localStorage.getItem(key);
    if (value===null) return '';
    if (format.test(value)) return value;
  } catch { /* Fail before invoking an operation with no durable key. */ }
  throw blocked();
}
export function clearExecution(key:string,expected:string) {
  if (!key || !expected || pendingExecution(key)!==expected)throw changed();
  try {
    localStorage.removeItem(key);
    if (localStorage.getItem(key)===null) return;
  } catch { /* The same UUID remains safe to replay. */ }
  throw blocked();
}
function claim(key:string,expected:string) {
  const previous=pendingExecution(key);
  if (previous!==expected) throw changed();
  if (previous) return previous;
  try {
    const id=crypto.randomUUID();
    if (!format.test(id)) throw blocked();
    localStorage.setItem(key,id);
    if (localStorage.getItem(key)===id) return id;
  } catch { throw blocked(); }
  throw changed();
}
export async function exclusive<T>(key:string,operation:()=>Promise<T>):Promise<T> {
  if (!key) throw blocked();
  if (!navigator.locks?.request) return operation();
  return navigator.locks.request(key,{ifAvailable:true},async lock=>{
    if (!lock) throw new ApiError(409,'別のタブで実行要求を確認中です。');
    return operation();
  });
}
export async function runOnce(owner:string|undefined,id:string,expected:string):Promise<Receipt> {
  const key=manualExecutionKey(owner,id);
  return exclusive(key,async()=>{
    const request_id=claim(key,expected);
    const body:Schema['AutomationRunRequest']={request_id};
    const row=await api<Receipt>(automationPath(id)+'/run',json('POST',body));
    if (!nonempty(row?.id) || row.source!=='manual' || !nonempty(row.state) ||
        !Number.isFinite(Date.parse(row.created_at))) throw new ApiError(502,'実行要求の受付結果を照合できません。');
    clearExecution(key,request_id);
    return row;
  });
}
