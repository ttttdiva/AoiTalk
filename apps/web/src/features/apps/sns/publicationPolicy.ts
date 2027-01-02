import { ApiError } from '../../../platform';
import { validateReceipt } from '../opportunities/business';
import { allRefs } from './DraftPayload';
import { checkVariant, digest, testedIdentity, type Account, type Content, type Scope, type Variant } from './media';
import { nonempty, record } from '../../operations/protocol';
import type { Schema } from '../../operations/domain';

export type ActionRow=Schema['ActionResponse'];
export type ListEntry=Schema['ActionListItemResponse'];
export type Package=Schema['MediaActionPackagePreview'];
export type Readiness=Schema['ContentVariantReadinessResponse'];
export type Credential=Schema['MediaCredentialResponse'];
export type Mode='manual'|'provider';
export type Target={ scope:Scope; content:Content; version:Variant; account:Account; mode:Mode };
export type Provider={
  platform_account_id:string; account_revision_id:string; platform:string; account_status:string;
  credential_revision:number; credential_status:string; verified:boolean; write_capable:boolean; read_only:boolean;
  operations:Array<{operation:string; owner_user_id:string;project_id:string;platform_account_id:string;
    account_revision_id:string;account_eligibility:string;status:string}>;
};

export const official = (version:Variant) => ['x','youtube'].includes(version.platform);
export const product = (version:Variant) => ['dlsite','fanza'].includes(version.platform);
export const operationType = (version:Variant)=>product(version)?'media.release_product':'media.publish_content';

export function requiredOperation(value:Variant['payload']) {
  if ('scheduled_at' in value && value.scheduled_at) return 'schedule';
  if (value.type==='x_post') return value.media?.length ? 'image':'text';
  if (value.type==='x_thread') return value.posts.some(row=>row.media?.length) ? 'image':'text';
  if (value.type==='youtube_video'||value.type==='youtube_short') return 'video';
  return undefined;
}
export function publicationConstraint(target:Target, provider?:Provider, credential?:Credential|null):string {
  const {account,scope,version,content,mode}=target;
  if (!checkVariant(version,content,account,scope) || !account.connection_id || account.status!=='active') {
    return '確認中の原稿と発信元の接続設定が一致しません。';
  }
  if (mode==='manual') return '';
  const payload=version.payload;
  const operation=requiredOperation(payload);
  if (!official(version) || !operation || (payload.type.startsWith('x_') ? version.platform!=='x':version.platform!=='youtube')) {
    return 'この媒体と原稿形式の組み合わせは公式送信に対応していません。';
  }
  if (version.platform==='x' && operation==='schedule') return 'この接続は X の予約投稿に対応していません。';
  if (payload.type==='x_post' && (payload.alt_text || payload.sensitive_content) ||
      payload.type==='x_thread' && payload.posts.some(row=>row.alt_text)) return 'X の画像説明またはセンシティブ指定をこの経路では保持できません。';
  if ((payload.type==='youtube_video'||payload.type==='youtube_short') && payload.captions?.length) {
    return 'この接続は YouTube の字幕アップロードに対応していません。';
  }
  if (!provider || provider.platform!==account.platform || provider.platform_account_id!==account.id ||
      provider.account_revision_id!==account.current_revision.id || provider.account_status!=='active') {
    return '発信先と本人接続の版を照合できません。';
  }
  if (!credential || !testedIdentity(account,credential) || credential.connection_id!==account.connection_id ||
      credential.revision!==provider.credential_revision || !provider.verified || provider.credential_status!=='verified') {
    return '現在の発信アカウントで本人接続を確認してください。';
  }
  const matches = Array.isArray(provider.operations) ? provider.operations.filter(row=>row?.operation===operation &&
    row.owner_user_id===scope.owner && row.project_id===scope.project && row.platform_account_id===account.id &&
    row.account_revision_id===account.current_revision.id) : [];
  if (provider.write_capable!==true || provider.read_only!==false || matches.length!==1 ||
      matches[0]?.status!=='automatable' || matches[0].account_eligibility!=='eligible') {
    return 'この発信元に必要な操作権限を確認できませんでした。';
  }
  return '';
}

/** HTTP fills only certain optional fields with no-value defaults. Preserve
 * array order, explicit flags, all media IDs and every nonempty value. */
function normalized(value:unknown) {
  if (!record(value) || !nonempty(value.type)) return value;
  const data={...value};
  function empty(keys:string[]) { for(const key of keys) if(data[key]===null) delete data[key]; }
  function list(keys:string[]) { for(const key of keys) if(data[key]===undefined) data[key]=[]; }
  switch(data.type) {
    case 'x_post':
      empty(['alt_text','reply_to','scheduled_at']);list(['media','links','hashtags']);
      if(data.sensitive_content===undefined) data.sensitive_content=false;
      break;
    case 'x_thread':
      empty(['reply_to','scheduled_at']);
      if(Array.isArray(data.posts)) data.posts=data.posts.map(row=>{
        if(!record(row))return row;
        const post={...row};
        if (post.alt_text===null) delete post.alt_text;
        if (post.media===undefined) post.media=[];
        return post;
      });
      break;
    case 'youtube_video':case 'youtube_short':
      empty(['scheduled_at','audience','disclosure']);list(['thumbnail','captions']);break;
    case 'instagram_feed':case 'instagram_carousel':case 'instagram_reel':
      empty(['alt_text','scheduled_at']);list(['cover']);break;
    case 'tiktok_video':
      empty(['scheduled_at']);list(['cover']);break;
    case 'patreon_post':
      empty(['scheduled_at','public_preview']);list(['attachments','tier_refs']);break;
    case 'pixiv_work':
      empty(['series_id','rating','r18','r18g','ai_generated']);break;
    case 'dlsite_release':case 'fanza_release':
      list(['thumbnail_assets']);break;
  }
  return data;
}
export function canonical(value:unknown):string {
  if (Array.isArray(value)) return '['+value.map(canonical).join(',')+']';
  if (record(value)) return '{'+Object.keys(value).filter(key=>value[key]!==undefined).sort()
    .map(key=>JSON.stringify(key)+':'+canonical(value[key])).join(',')+'}';
  return JSON.stringify(value)??'undefined';
}
export function samePayload(left:unknown,right:unknown) {
  return record(left) && record(right) && nonempty(left.type) && left.type===right.type &&
    canonical(normalized(left))===canonical(normalized(right));
}

export function pinnedAssets(version:Variant) {
  const entries = version.generation_output_refs ?? [];
  const refs=allRefs(version.payload);
  if (entries.length!==refs.length || new Set(entries.map(row=>row.generation_output_id)).size!==entries.length) {
    throw new ApiError(409,'添付素材が保存済みの原稿と一致しません。');
  }
  return entries.map(row=>{
    if (!refs.includes(row.generation_output_id) || !digest(row.sha256)) throw new ApiError(409,'添付素材の保存版を照合できません。');
    return {id:row.generation_output_id,hash:row.sha256};
  });
}
export function proposalFor(target:Target,key:string):Schema['MediaActionCreateRequest'] {
  const {account,scope,version,content,mode}=target;
  if (!account.connection_id || !nonempty(key) || !checkVariant(version,content,account,scope) || !version.id ||
      !version.content_variant_id || !Number.isSafeInteger(version.version) || version.version<=0 || (mode==='provider' && !official(version))) {
    throw new ApiError(409,'原稿と発信元の対象が一致しません。');
  }
  const hashes=[...new Set(pinnedAssets(version).map(pin=>pin.hash))];
  return {
    action_type:operationType(version),execution_mode:mode,execution_key:key,idempotency_key:key,project_id:scope.project,
    platform:version.platform,connection_id:account.connection_id,platform_account_id:account.id,
    platform_account_revision_id:account.current_revision.id,platform_account_revision_hash:account.current_revision.content_hash,
    persona_revision_id:scope.revision,persona_revision_hash:scope.hash,content_item_id:content.id,content_item_hash:content.content_hash,
    content_variant_id:version.content_variant_id,content_variant_revision_id:version.id,content_variant_revision_hash:version.content_hash,
    content_variant_revision_version:version.version,payload:{...version.payload},...(!product(version)&&{artifact_hashes:hashes}),
  };
}
export function boundRecord(row:ListEntry,target:Target) {
  const {version,scope,account,mode}=target;
  return !!row?.id && row.owner_user_id===scope.owner && row.project_id===scope.project && row.action_type===operationType(version) &&
    row.platform===version.platform && row.execution_mode===mode && row.platform_account_id===account.id &&
    row.platform_account_revision_id===account.current_revision.id && row.persona_revision_id===scope.revision &&
    row.content_variant_revision_id===version.id && row.content_variant_id===version.content_variant_id &&
    row.content_item_id===version.content_item_id && row.connection_id===account.connection_id;
}
export function assertAction(row:ActionRow,target:Target,id?:string|null,key?:string) {
  const data=row?.payload;
  const {version,scope,account}=target;
  if (!boundRecord(row,target) || !validateReceipt(row) || !digest(row.payload_hash) || !nonempty(row.execution_key) ||
      id && id!==row.id || key && key!==row.execution_key || !data || !samePayload(data.payload,version.payload) ||
      data.content_variant_revision_id!==version.id || data.content_variant_revision_hash!==version.content_hash ||
      data.content_item_id!==version.content_item_id || data.content_item_hash!==version.content_item_hash ||
      data.persona_revision_id!==scope.revision || data.persona_revision_hash!==scope.hash ||
      data.platform_account_id!==account.id || data.platform_account_revision_id!==account.current_revision.id ||
      data.platform_account_revision_hash!==account.current_revision.content_hash ||
      (!product(version) && canonical(row.artifact_hashes)!==canonical([...new Set(pinnedAssets(version).map(pin=>pin.hash))]))) {
    throw new ApiError(409,'保存された操作と原稿・添付・発信元の版を照合できません。再送を停止しました。');
  }
  return row;
}

export function validPackage(value:Package,action:ActionRow,version:Variant) {
  const manifest=value?.manifest;
  if (!digest(value?.manifest_sha256) || !manifest || manifest.action?.id!==action.id ||
      manifest.action.action_version!==action.action_version || manifest.action.payload_hash!==action.payload_hash ||
      manifest.source?.content_variant_revision_id!==version.id || manifest.source.content_variant_revision_hash!==version.content_hash ||
      !samePayload(manifest.payload,version.payload) || !Array.isArray(manifest.assets)) return false;
  const pins=pinnedAssets(version);
  if (manifest.assets.some(asset=>asset.reference_type==='generation_output' &&
    !pins.some(pin=>pin.id===asset.reference_id && (!asset.sha256||asset.sha256===pin.hash)))) return false;
  if (manifest.status==='verified') return true;
  return manifest.status==='partial' && pins.length>0 && manifest.assets.every(asset=>asset.reference_type==='generation_output') &&
    !!manifest.reasons?.length && manifest.reasons.every(reason=>['generation_output_artifact_binding_unavailable','package_total_size_exceeded']
      .includes(String(reason.code)));
}

export function receiptMatches(row:ActionRow) {
  const receipt=row.receipt;
  return !!receipt && nonempty(receipt.id) && receipt.action_id===row.id && receipt.action_version===row.action_version &&
    nonempty(receipt.attempt_id) && nonempty(row.execution_key) && !!row.attempts?.some(entry=>
      entry.id===receipt.attempt_id && entry.action_id===row.id && entry.action_version===row.action_version && entry.execution_key===row.execution_key);
}
