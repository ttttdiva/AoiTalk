import { api, ApiError, json } from '../../../platform';
import { entity, media, mediaItem } from '../opportunities/business';
import { nonempty, record } from '../../operations/protocol';
import { belongs, checkVariant, readyForReview, type Account, type Content } from './media';
import type { Schema } from '../../operations/domain';
import {
  assertAction, operationType, product, proposalFor, publicationConstraint, validPackage,
  type ActionRow, type Credential, type ListEntry, type Package, type Provider, type Readiness, type Target,
} from './publicationPolicy';

export interface Marker {
  idempotencyKey:string;
  revisionId:string;
  contentHash:string;
  accountId:string;
  publicationId:string|null;
  state:'submitting'|'unknown'|'recorded';
  phase?:'intent'|'approve'|'execute';
  deviceId?:string;
  tabId?:number;
  preparationId?:string;
}
export interface Snapshot { row:ActionRow; preview?:Package; marker:Marker }
export const actionPath=(id:string)=>mediaItem('actions',id);
export const connectionPath=(target:Target)=>mediaItem('platform-accounts',target.account.id);
export const conflict=(message:string)=>new ApiError(409,message);
export function lockKey({scope,account,version}:Target) {
  return 'aoitalk-publication-v1:'+ [scope.owner,scope.project,scope.person,account.id,version.content_hash].map(encodeURIComponent).join(':');
}
export const markerKey=(target:Target)=>lockKey(target)+(target.mode==='manual'?':bridge-prepare-only':'');
export function operationKey({account,version,mode}:Target) {
  if (product(version)) return 'product-release-v1:'+version.id+':'+version.content_hash;
  return (mode==='provider'?'persona-publish-v1:':'persona-bridge-action-v1:')+version.id+':'+version.content_hash+':'+account.id;
}

export function readMarker(target:Target):Marker|undefined {
  try {
    const raw=localStorage.getItem(markerKey(target));
    if (raw===null) return;
    const value:unknown=JSON.parse(raw);
    if (record(value) && nonempty(value.idempotencyKey) && value.revisionId===target.version.id &&
        value.contentHash===target.version.content_hash && value.accountId===target.account.id &&
        (value.publicationId===null || nonempty(value.publicationId)) &&
        (value.state==='submitting' || value.state==='unknown' || value.state==='recorded') &&
        (value.phase===undefined || value.phase==='intent' || value.phase==='approve' || value.phase==='execute')) {
      return {idempotencyKey:value.idempotencyKey,revisionId:target.version.id,contentHash:target.version.content_hash,
        accountId:target.account.id,publicationId:value.publicationId,state:value.state,...(value.phase && {phase:value.phase}),
        ...(nonempty(value.deviceId)&&{deviceId:value.deviceId}),
        ...(typeof value.tabId==='number' && Number.isSafeInteger(value.tabId)&&{tabId:value.tabId}),
        ...(nonempty(value.preparationId)&&{preparationId:value.preparationId})};
    }
  } catch { /* Fail closed when persistent storage is not available. */ }
  throw conflict('この端末の操作記録を読み取れません。保存済みの提案を照合してください。');
}
export function saveMarker(target:Target,value:Marker) {
  const key=markerKey(target);
  try {
    const data=JSON.stringify(value);
    localStorage.setItem(key,data);
    if(localStorage.getItem(key)===data) return value;
  } catch { /* Never send before reading the guard back. */ }
  throw conflict('操作記録を端末に保存できません。ブラウザの保存設定を確認してください。');
}

export function withLock<T>(target:Target,signal:AbortSignal,work:()=>Promise<T>):Promise<T> {
  if (!navigator.locks?.request) throw conflict('複数のタブからの重複送信を防ぐため、このブラウザでは発信できません。');
  return navigator.locks.request(lockKey(target),{signal},async ()=>{
    signal.throwIfAborted();
    return work();
  });
}
export async function post<T>(url:string,body:unknown,signal:AbortSignal) {
  signal.throwIfAborted();
  return api<T>(url,{...json('POST',body),signal});
}

/** Projection used by the page and by each mutation. Pagination is required
 * for duplicate checks on a project with more than one page of publications. */
export async function records(target:Target,signal:AbortSignal) {
  const {scope,version,account}=target;
  const found:ListEntry[]=[];
  const seen=new Set<string>();
  for (let offset=0;;offset+=100) {
    const params=new URLSearchParams({project_id:scope.project,platform:version.platform,
      action_type:operationType(version),limit:'100',offset:String(offset)});
    const rows=await api<ListEntry[]>(media+'/actions?'+params,{signal});
    if (!Array.isArray(rows)) throw conflict('保存済みの操作を確認できません。');
    for (const row of rows) {
      if (!nonempty(row?.id) || seen.has(row.id)) throw conflict('操作記録の一覧が更新されました。再取得してください。');
      seen.add(row.id);
      if (row.owner_user_id===scope.owner && row.project_id===scope.project && row.platform_account_id===account.id &&
          row.content_variant_revision_id===version.id) found.push(row);
    }
    if (rows.length<100) return found;
  }
}

export async function fresh(target:Target,signal:AbortSignal) {
  const root=connectionPath(target);
  const [account,content,readiness,provider,credential]=await Promise.all([
    api<Account>(root,{signal}),
    api<Content>(mediaItem('content-items',target.content.id),{signal}),
    api<Readiness>(mediaItem('content-variants',target.version.content_variant_id)+'/readiness',{signal}),
    target.mode==='provider'?api<Provider>(root+'/provider-readiness',{signal}):undefined,
    target.mode==='provider'?api<Credential|null>(root+'/credential',{signal}):undefined,
  ]);
  signal.throwIfAborted();
  if (account.id!==target.account.id || account.connection_id!==target.account.connection_id ||
      account.account_ref!==target.account.account_ref || !checkVariant(target.version,content,account,target.scope) ||
      content.id!==target.content.id || !belongs(content,target.scope) || !readyForReview(target.version,readiness) ||
      readiness.publication_allowed!==true || readiness.blockers?.length || readiness.blocking_reasons?.length) {
    throw conflict('企画・発信元・原稿または品質と権利の確認結果が変わりました。画面を更新してください。');
  }
  const issue=publicationConstraint({...target,account,content},provider,credential);
  if (issue) throw conflict(issue);
}
export async function reviewedPackage(row:ActionRow,target:Target,signal:AbortSignal) {
  const params=new URLSearchParams({expected_action_version:String(row.action_version),expected_payload_hash:String(row.payload_hash)});
  const value=await api<Package>(entity('actions',row.id)+'/package?'+params,{signal});
  if (!validPackage(value,row,target.version)) throw conflict('公開前の保存内容・対象の版・添付素材を照合できません。');
  return value;
}
export async function getRecord(id:string,target:Target,signal:AbortSignal,key?:string) {
  return assertAction(await api<ActionRow>(actionPath(id),{signal}),target,id,key);
}
export async function guarded<T>(target:Target,marker:Marker,work:()=>Promise<T>) {
  saveMarker(target,{...marker,state:'submitting'});
  try {
    return await work();
  } catch (error) {
    // A response may be lost after the server wrote the action. Never
    // downgrade an execution marker back to a retryable prepared intent.
    const latest=readMarker(target);
    if (latest?.idempotencyKey===marker.idempotencyKey && latest.state==='submitting') {
      saveMarker(target,{...latest,state:'unknown'});
    }
    throw error;
  }
}
function checked(target:Target,row:ActionRow,prior?:Marker):Snapshot {
  const marker=saveMarker(target,{...prior,idempotencyKey:row.execution_key!,revisionId:target.version.id,
    contentHash:target.version.content_hash,accountId:target.account.id,publicationId:row.id,state:'recorded',
    phase:row.attempts?.length || row.receipt ? 'execute' : prior?prior.phase??'execute':'intent'});
  return {row,marker};
}

export async function prepare(target:Target,signal:AbortSignal) {
  if (readMarker(target) || readMarker({...target,mode:target.mode==='manual'?'provider':'manual'})) {
    throw conflict('端末に発信記録があります。既存の操作を照合してください。');
  }
  await fresh(target,signal);
  if ((await records(target,signal)).length || readMarker(target)) throw conflict('この版の操作が存在します。履歴を照合してください。');
  const key=operationKey(target);
  const body=proposalFor(target,key);
  const marker:Marker={idempotencyKey:key,revisionId:target.version.id,contentHash:target.version.content_hash,
    accountId:target.account.id,publicationId:null,state:'submitting',phase:'intent'};
  const path=media+(product(target.version)?'/product-actions':'/actions');
  return guarded(target,marker,async()=>{
    const row=assertAction(await post<ActionRow>(path,body,signal),target,undefined,key);
    return checked(target,row,marker);
  });
}

export async function inspect(target:Target,signal:AbortSignal,requestedId?:string) {
  const saved=readMarker(target);
  let id=requestedId || saved?.publicationId;
  if (id && saved?.publicationId && saved.publicationId!==id) throw conflict('端末の発信記録と照合する操作が一致しません。');
  if (!id && saved) {
    const matches=(await records(target,signal)).filter(row=>row.execution_mode===target.mode && row.execution_key===saved.idempotencyKey);
    if (matches.length===1) id=matches[0]?.id;
  }
  if (!id) throw conflict('操作を一意に照合できません。再送せず「承認と照合」で記録を確認してください。');
  const value=await getRecord(id,target,signal,saved?.idempotencyKey);
  return checked(target,value,saved);
}

export function sameReview(before:ActionRow,current:ActionRow) {
  return before.id===current.id && before.version===current.version && before.action_version===current.action_version &&
    before.payload_hash===current.payload_hash && before.execution_key===current.execution_key && current.status===before.status;
}
export function assertPrepared(target:Target,snapshot:Snapshot) {
  const {row,preview}=snapshot;
  const saved=readMarker(target);
  if (!saved || saved.state!=='recorded' || saved.publicationId!==row.id || saved.idempotencyKey!==row.execution_key ||
      saved.phase==='execute' || !preview || !validPackage(preview,row,target.version) || row.receipt || row.attempts?.length ||
      !['proposed','pending_approval','approved'].includes(row.status??'')) {
    throw conflict('確認済みの保存版だけを送信できます。実行済みまたは状況が不明な操作は再送できません。');
  }
  return saved;
}
export async function confirmReview(target:Target,snapshot:Snapshot,signal:AbortSignal) {
  const saved=assertPrepared(target,snapshot);
  await fresh(target,signal);
  const current=await getRecord(snapshot.row.id,target,signal,saved.idempotencyKey);
  if (!sameReview(snapshot.row,current) || current.attempts?.length || current.receipt) throw conflict('保存内容が変更されました。照合し直してください。');
  const checked=await reviewedPackage(current,target,signal);
  if (snapshot.preview?.manifest_sha256!==checked.manifest_sha256) throw conflict('送信内容のプレビューが変わりました。照合し直してください。');
  assertPrepared(target,snapshot);
  if (current.status==='approved')return current;
  return guarded(target,{...saved,phase:'approve'},async()=>{
    const body:Schema['ActionDecisionRequest']={expected_version:current.version!,action_version:current.action_version!,
      payload_hash:current.payload_hash!,artifact_hashes:current.artifact_hashes!};
    const approved=assertAction(await post<ActionRow>(actionPath(current.id)+'/approve',body,signal),target,current.id,saved.idempotencyKey);
    if (approved.action_version!==current.action_version || approved.payload_hash!==current.payload_hash ||
        approved.status!=='approved' || approved.attempts?.length || approved.receipt) throw conflict('承認の対象と保存状態が一致しません。');
    saveMarker(target,{...saved,phase:'approve',state:'recorded'});
    return approved;
  });
}

/** Only the explicit provider button can reach this function. The action
 * marker is durable before posting the attempt. An unknown result stays fenced. */
export async function publish(target:Target,snapshot:Snapshot,signal:AbortSignal) {
  if (target.mode!=='provider') throw conflict('この経路では公式送信を実行できません。');
  const approved=await confirmReview(target,snapshot,signal);
  const saved=assertPrepared(target,snapshot);
  const marker={...saved,phase:'execute' as const};
  return guarded(target,marker,async()=>{
    const body:Schema['AttemptCreateRequest']={expected_version:approved.version!,execution_key:saved.idempotencyKey,
      executor_type:'provider',execution_mode:'provider'};
    const result=await post<Schema['AttemptResponse']>(actionPath(approved.id)+'/attempts',body,signal);
    if (result.action_id!==approved.id || result.action_version!==approved.action_version || result.execution_key!==saved.idempotencyKey || !nonempty(result.id)) {
      throw conflict('発信先または実行の識別子を照合できません。');
    }
    const updated=await getRecord(approved.id,target,signal,saved.idempotencyKey);
    if (updated.action_version!==approved.action_version || updated.payload_hash!==approved.payload_hash ||
        !updated.attempts?.some(item=>item.id===result.id && item.execution_key===saved.idempotencyKey)) {
      throw conflict('保存後の実行結果を照合できません。再送せず再取得してください。');
    }
    return checked(target,updated,marker);
  });
}
export function resumable(target:Target,row:ActionRow) {
  return target.mode==='provider' && target.version.platform==='youtube' && !row.receipt && row.attempts?.some(entry=>
    entry.provider_recovery_available===true && entry.action_id===row.id && entry.action_version===row.action_version &&
    entry.execution_key===row.execution_key);
}
export async function recover(target:Target,snapshot:Snapshot,resume:boolean,signal:AbortSignal) {
  const marker=readMarker(target);
  if (target.mode!=='provider' || !marker || marker.phase!=='execute' || marker.publicationId!==snapshot.row.id ||
      marker.idempotencyKey!==snapshot.row.execution_key) throw conflict('保存した実行記録を照合してください。');
  const row=await getRecord(snapshot.row.id,target,signal,marker.idempotencyKey);
  if (!sameReview(snapshot.row,row) || resume && !resumable(target,row)) throw conflict('保存された実行状態が変わりました。再取得してください。');
  if (resume) await fresh(target,signal);
  return guarded(target,marker,async()=>{
    const body:Schema['ProviderRecoveryRequest']={expected_version:row.version!,resume};
    const updated=assertAction(await post<ActionRow>(actionPath(row.id)+'/provider-recovery',body,signal),target,row.id,marker.idempotencyKey);
    if (updated.action_version!==row.action_version || updated.payload_hash!==row.payload_hash) throw conflict('照合結果の版が変わりました。');
    return checked(target,updated,marker);
  });
}
