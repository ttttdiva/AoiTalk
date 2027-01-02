import { api } from '../../../platform';
import { media, mediaItem } from '../opportunities/business';
import { validAsset, type Asset } from './Assets';
import { record, nonempty } from '../../operations/protocol';
import { pinnedAssets, type ActionRow, type Target } from './publicationPolicy';
import {
  actionPath, assertPrepared, confirmReview, conflict, getRecord, guarded, post, readMarker, saveMarker,
  type Marker, type Snapshot,
} from './submission';
import type { Schema } from '../../operations/domain';

export type Preparation=Schema['MediaBrowserPreparationResponse'];
export type Device={id:string;name:string;online:boolean;edge_connected:boolean;browser_backend?:string|null;capabilities:string[];
  media_preparation_backend?:string|null;media_preparation_connected?:boolean};
export type Selected={device:string;tab:number};
export const devices='/api/pc-bridge/devices';
const path=(id:string)=>actionPath(id)+'/browser-preparation';

function isDevice(row:unknown):row is Device {
  return record(row) && nonempty(row.id) && nonempty(row.name) && typeof row.online==='boolean' &&
    typeof row.edge_connected==='boolean' && Array.isArray(row.capabilities) && row.capabilities.every(nonempty);
}
export async function availableDevices(url:string,signal:AbortSignal) {
  const response=await api<Schema['BridgeReply']>(url,{signal});
  const rows=response?.result?.devices;
  if (response.success===false || !Array.isArray(rows) || !rows.every(isDevice)) throw conflict('本人の接続済み端末を確認できません。');
  return rows;
}
export function connected(row?:Device,assets=false) {
  return !!row && row.online && (!assets || row.capabilities.includes('media_asset')) &&
    (row.media_preparation_backend==='managed_profile' ? row.media_preparation_connected===true && row.capabilities.includes('media_prepare') :
      !row.media_preparation_backend && row.browser_backend==='extension' && row.edge_connected && row.capabilities.includes('browser'));
}

export function draftConstraint({account,version,mode}:Target) {
  if (mode!=='manual' || !account.connection_id || account.status!=='active') return '手動接続を設定してから準備してください。';
  const p=version.payload;
  if (version.platform==='x') {
    if (!/^@[A-Za-z0-9_]{1,15}$/u.test(account.account_ref)) return '発信元に X の本人の @ユーザー名を設定してください。';
    if (p.type!=='x_post' || (p.media?.length??0)>1 || p.reply_to || p.scheduled_at || p.alt_text || p.sensitive_content) {
      return 'ブラウザでの下書き準備は X の本文と画像1件に対応します。返信や予約、画像説明、センシティブ指定は保持できません。';
    }
    return '';
  }
  if (version.platform==='youtube') {
    if (!/^UC[A-Za-z0-9_-]{22}$/u.test(account.account_ref)) return '発信元に UC から始まる本人のチャンネル ID を登録してください。';
    if (p.type!=='youtube_video' || p.visibility!=='private' || p.audience!=='not_made_for_kids' || p.media_asset.length!==1 ||
        p.tags?.length || p.thumbnail?.length || p.captions?.length || p.disclosure || p.scheduled_at) {
      return '下書き準備は、子ども向けでない非公開動画1件に限ります。タグ、追加画像、字幕、開示指定、予約は保持できません。';
    }
    return '';
  }
  return 'この媒体での下書き準備には対応していません。';
}
export async function contentDigest(target:Target) {
  const data=target.version.payload;
  let text:string;
  if (data.type==='x_post') text=[data.text.trim(),...(data.hashtags??[]).filter(v=>v.trim()).map(v=>'#'+v.trim().replace(/^#+/u,'')),
    ...(data.links??[]).map(v=>v.trim()).filter(Boolean)].join(' ').trim();
  else if (data.type==='youtube_video') text=JSON.stringify({audience:'not_made_for_kids',description:data.description??'',
    tags:[],title:data.title,visibility:'private'});
  else throw conflict('下書きの本文を照合できません。');
  const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map(n=>n.toString(16).padStart(2,'0')).join('');
}
export function assertConnection(target:Target,row:ActionRow) {
  const connection=row.payload?.connection;
  if (target.mode!=='manual' || !record(connection) || connection.id!==target.account.connection_id ||
      connection.provider_key!==target.version.platform || connection.remote_account_ref!==target.account.account_ref || row.attempts?.length ||
      row.receipt) throw conflict('保存済みの接続先と下書きの版を照合できません。');
}

export function assertTarget(target:Target,source:unknown,selected:Selected) {
  const wanted={
    owner_user_id:target.scope.owner,project_id:target.scope.project,persona_id:target.scope.person,platform:target.version.platform,
    platform_account_id:target.account.id,platform_account_revision_id:target.account.current_revision.id,
    device_id:selected.device,tab_id:selected.tab,
  };
  if (!record(source) || source.execution_mode!=='manual' || source.publication_confirmation_allowed!==false ||
      source.required_terminal_stage!=='awaiting_final_confirmation' || source.prepare_operation_id!=='media_operations_prepare_browser_action' ||
      source.get_operation_id!=='media_operations_get_browser_preparation' || source.inspect_operation_id!=='media_operations_inspect_browser_preparation' ||
      source.source_available!==true || !Array.isArray(source.blockers)) throw conflict('確認対象を下書きに限定できません。');
  if (source.available!==true || source.blockers.length) {
    if (source.blockers.includes('browser_preparation_new_document_required')) throw conflict('本人が新しい制作タブを開いて選択してください。');
    if (source.blockers.includes('browser_prepare_device_busy')) throw conflict('対象端末の別の操作が完了してから確認し直してください。');
    throw conflict('対象の端末・タブで下書きを準備できません。専用ブラウザと本人の発信先を確認してください。');
  }
  const checked=source.readiness_target;
  if (!record(checked) || !nonempty(checked.checked_at) || !Number.isFinite(Date.parse(checked.checked_at)) ||
      Object.entries(wanted).some(([key,value])=>checked[key]!==value)) throw conflict('確認した発信元と選択中の端末・タブが一致しません。');
  return checked.checked_at;
}
export async function checkTarget(target:Target,selected:Selected,signal:AbortSignal) {
  const issue=draftConstraint(target);
  if (issue) throw conflict(issue);
  if (!selected.device || selected.device.length>120 || !Number.isSafeInteger(selected.tab) || selected.tab<1) {
    throw conflict('本人の接続済み端末と既存タブを選択してください。');
  }
  const pins=pinnedAssets(target.version);
  const available=await availableDevices(devices,signal);
  const device=available.find(row=>row.id===selected.device);
  if (!connected(device,!!pins.length)) throw conflict('選択した端末の接続と素材の転送権限を確認してください。');
  for (const pin of pins) {
    const row=await api<Asset>(mediaItem('assets',pin.id),{signal});
    const image=target.version.platform==='x';
    const allowed=image?['image/png','image/jpeg','image/webp']:['video/mp4','video/webm'];
    if (!validAsset(row,target.scope) || row.generation_output_id!==pin.id || row.sha256!==pin.hash ||
        !allowed.includes(row.mime_type) || row.size_bytes>(image?25:64)*1048576) {
      throw conflict('下書きの素材を照合できません。X は画像1件25 MiB、YouTube は MP4 または WebM 64 MiB が上限です。');
    }
  }
  const params=new URLSearchParams({platform_account_id:target.account.id,device_id:selected.device,tab_id:String(selected.tab)});
  const response=await api<Schema['MediaAdapterStatusResponse']>(media+'/adapter-status?'+params,{signal});
  const platform=response.platforms?.[target.version.platform];
  const browser=record(platform)?platform.browser_publication:undefined;
  return assertTarget(target,record(browser)?browser.preparation:undefined,selected);
}

async function verified(value:Preparation,target:Target,row:ActionRow,marker:Marker) {
  const digest=await contentDigest(target);
  if (!nonempty(value?.id) || value.owner_user_id!==target.scope.owner || value.project_id!==target.scope.project ||
      value.action_id!==row.id || value.action_version!==row.action_version || value.payload_hash!==row.payload_hash ||
      value.platform!==target.version.platform || value.platform_account_id!==target.account.id ||
      value.platform_account_revision_id!==target.account.current_revision.id || value.publication_confirmed!==false ||
      value.automatic_retry_allowed!==false || typeof value.current_action_matches!=='boolean' || typeof value.current_approval_valid!=='boolean' ||
      !Number.isSafeInteger(value.action_state_version) || value.action_state_version<=0 ||
      value.current_action_matches && value.action_state_version!==row.version || value.current_approval_valid && row.status!=='approved' ||
      value.content_sha256!==digest || (value.platform==='x'?value.text_sha256:value.metadata_sha256)!==digest ||
      !nonempty(value.device_id) || !Number.isSafeInteger(value.tab_id) || value.tab_id<1 || !Number.isSafeInteger(value.version) ||
      value.version<1 || !['preparing','awaiting_final_confirmation','uncertain','blocked'].includes(value.status) ||
      marker.deviceId && marker.deviceId!==value.device_id || marker.tabId && marker.tabId!==value.tab_id ||
      marker.preparationId && marker.preparationId!==value.id) {
    throw conflict('下書き準備の保存先・送信内容・端末・タブが一致しません。再入力を停止しました。');
  }
  return value;
}
export async function savedPreparation(target:Target,snapshot:Snapshot,signal:AbortSignal) {
  const data=await api<Schema['MediaBrowserPreparationEnvelope']>(path(snapshot.row.id),{signal});
  if (!data || data.publication_confirmed!==false) throw conflict('下書きの記録を照合できません。');
  if (!data.preparation) return null;
  return verified(data.preparation,target,snapshot.row,snapshot.marker);
}
export async function fill(target:Target,snapshot:Snapshot,selected:Selected,signal:AbortSignal) {
  assertConnection(target,snapshot.row);
  if (await savedPreparation(target,snapshot,signal)) throw conflict('保存済みの下書きがあります。再入力せず既存記録を照合してください。');
  await checkTarget(target,selected,signal);
  const approved=await confirmReview(target,snapshot,signal);
  assertConnection(target,approved);
  const marker:Marker={...assertPrepared(target,snapshot),phase:'execute',deviceId:selected.device,tabId:selected.tab};
  return guarded(target,marker,async()=>{
    const body:Schema['MediaBrowserPreparationRequest']={expected_version:approved.version!,action_version:approved.action_version!,
      payload_hash:approved.payload_hash!,device_id:selected.device,tab_id:selected.tab,
      idempotency_key:'persona-bridge-prepare-v1:'+approved.id+':'+approved.action_version+':'+approved.payload_hash};
    const data=await post<Preparation>(path(approved.id),body,signal);
    const row=await getRecord(approved.id,target,signal,marker.idempotencyKey);
    const prepared=await verified(data,target,row,marker);
    const next=saveMarker(target,{...marker,preparationId:prepared.id,state:prepared.status==='uncertain'?'unknown':'recorded'});
    return {row,marker:next};
  });
}
export async function inspectPreparation(target:Target,saved:Preparation,signal:AbortSignal) {
  const marker=readMarker(target);
  if (!marker || marker.publicationId!==saved.action_id) throw conflict('照合対象の下書きを確認できません。');
  const row=await getRecord(saved.action_id,target,signal,marker.idempotencyKey);
  await verified(saved,target,row,marker);
  const body:Schema['MediaBrowserPreparationInspectRequest']={preparation_id:saved.id,expected_version:saved.version};
  const value=await post<Preparation>(path(row.id)+'/inspect',body,signal);
  const next=await verified(value,target,row,{...marker,preparationId:saved.id,deviceId:saved.device_id,tabId:saved.tab_id});
  return {row,marker:saveMarker(target,{...marker,phase:'execute',preparationId:next.id,deviceId:next.device_id,tabId:next.tab_id,
    state:next.status==='uncertain'?'unknown':'recorded'})};
}
