import type { components } from '@/lib/api-types.gen';
import { withBasePath } from '@/lib/base-path';
export type BuildView = components['schemas']['BuildView'];
export type RigView = components['schemas']['RigView'];
export type ProductionSettings = components['schemas']['ProductionSettingsView'];
export const productionUrl = withBasePath('/api/python-proxy/rig-production');
export const rigUrl = (character:string) => withBasePath('/api/python-proxy/characters/manage/'+encodeURIComponent(character)+'/rig');
const JAPANESE=/[぀-ヿ㐀-鿿]/;
// Diagnostic wording (hashes, internal identifiers) is never a message for the user.
const INTERNAL=/immutable|hash|sha256|manifest|asset|API Error|HTTP \d{3}|\/api\//i;
export const RIG_MODEL_MISSING_MESSAGE='このモデルのファイルが見つかりません。モデルパッケージを取り込み直してください。';
export const RIG_MODEL_BROKEN_MESSAGE='保存されたモデルの状態を確認できません。モデルパッケージを取り込み直してください。';
export const RIG_SERVER_ERROR_MESSAGE='サーバーで問題が発生しました。しばらくしてから再試行してください。';
export const RIG_NETWORK_MESSAGE='通信できないため取得できません。接続を確認してから再読込してください。';
/** Server-curated Japanese reasons are shown as is; English or empty bodies never reach the screen. */
export const rigFailureMessage=(status:number,detail:unknown)=>typeof detail==='string'&&JAPANESE.test(detail)?detail:status>=500?RIG_SERVER_ERROR_MESSAGE:'操作に失敗しました（'+status+'）';
/** The Japanese reason written for the user, when the server sent one without diagnostic wording. */
export const rigSafeDetail=(detail:unknown)=>typeof detail==='string'&&JAPANESE.test(detail)&&!INTERNAL.test(detail)?detail:undefined;
export class RigRequestError extends Error{
 readonly status:number;
 /** Server Japanese reason (safe to show), if any. */
 readonly detail?:string;
 constructor(message:string,status:number,detail?:string){super(message);this.name='RigRequestError';this.status=status;this.detail=detail;}
}
export const rigErrorFromResponse=async(response:Response)=>{
 const body=await response.json().catch(()=>({})) as {detail?:unknown}|null;
 return new RigRequestError(rigFailureMessage(response.status,body?.detail),response.status,rigSafeDetail(body?.detail));
};
export async function rigRequest<T>(url:string, init:RequestInit = {}):Promise<T> {
 const response=await fetch(url,{credentials:'include',cache:'no-store',...init});
 if(!response.ok)throw await rigErrorFromResponse(response);
 return response.json();
}
/**
 * 404 (files missing), 409 (stored model unusable) and 410 are answers about this model itself.
 * Retrying returns the same answer until the package is imported again.
 */
export const isRigModelUnavailable=(error:unknown)=>error instanceof RigRequestError&&[404,409,410].includes(error.status);
export type RigLoadFailure={message:string;unavailable:boolean};
/** What a model view reports to its parent once loading has a definite outcome. */
export type RigLoadState={ok:true}|({ok:false}&RigLoadFailure);
/** Safe Japanese text for a failed model/settings load, and whether the model is definitively unusable. */
export function rigLoadFailure(error:unknown,fallback='モデルを読み込めません。再読込してください。'):RigLoadFailure{
 if(error instanceof RigRequestError){
  if(isRigModelUnavailable(error))return {message:rigSafeDetail(error.detail)??(error.status===409?RIG_MODEL_BROKEN_MESSAGE:RIG_MODEL_MISSING_MESSAGE),unavailable:true};
  if(error.status>=500)return {message:RIG_SERVER_ERROR_MESSAGE,unavailable:false};
  return {message:rigSafeDetail(error.detail)??fallback,unavailable:false};
 }
 if(error instanceof TypeError)return {message:RIG_NETWORK_MESSAGE,unavailable:false};
 if(error instanceof Error&&JAPANESE.test(error.message)&&!INTERNAL.test(error.message))return {message:error.message,unavailable:false};
 return {message:fallback,unavailable:false};
}
export const rigFetch=(url:string)=>rigRequest<RigView>(url);
/**
 * The server lists a version as `package_available: false` only when its stored files are definitely gone.
 * Nothing of such a version can load, so no client requests its manifest, preview or playback settings.
 * `null`/missing means not applicable or not known: keep requesting as before.
 */
export const isPackageLost=(build?:{package_available?:boolean|null}|null)=>build?.package_available===false;
export const terminalBuild=(status:string)=>['ready','failed','cancelled','canceled','needs_input','unsupported'].includes(status);
export const buildFormat=(build?:{model_format?:string|null}|null)=>{const format=build?.model_format;return typeof format==='string'&&format.trim()?format:'legacy-unavailable';};
export const isProductionBuild=(build:BuildView)=>build.has_production_project===true;
/** Only See-through Rig packages play. Missing, aoirig and legacy formats are never playable. */
export const isPlayableBuild=(build?:{model_format?:string|null}|null)=>buildFormat(build)==='seethrough-rig';
export const LEGACY_BUILD_LABEL='旧形式・再生不可';
export const MODEL_UNAVAILABLE_LABEL='再生不可';
/** Internal format names never reach the screen. */
export const buildSource=(build:BuildView)=>!isPlayableBuild(build)?LEGACY_BUILD_LABEL:isProductionBuild(build)?'制作プロジェクト':'取込パッケージ';
export const buildPreview=(build:BuildView)=>isPlayableBuild(build)?'preview.png':null;
const UUID_LIKE=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** Packages exported from a bare project carry the project id as their name; that is not a label. */
export const buildName=(build:Pick<BuildView,'display_name'>)=>{const name=(build.display_name??'').trim();return name&&!UUID_LIKE.test(name)?name:'';};
/** Row/dialog title: the package name with its version, or just the version for unnamed builds. */
export const buildTitle=(build:Pick<BuildView,'display_name'|'revision'>)=>{const name=buildName(build);return name?name+' · v'+build.revision:'版'+build.revision;};
/**
 * Second line of a build row. `statusLabel` is the label for the build's status;
 * a legacy build is not previewable, so "check the look" never applies to it, and a
 * model that is already in use (`active`) has nothing left to check, so its ready
 * label is dropped (the row title already says "使用中").
 */
export const buildStateText=(build:BuildView,statusLabel:string,filesLost=false,active=false)=>{
 const playable=isPlayableBuild(build);
 if(!playable)return build.status==='ready'?LEGACY_BUILD_LABEL:LEGACY_BUILD_LABEL+' · '+statusLabel;
 if(filesLost)return buildSource(build)+' · '+MODEL_UNAVAILABLE_LABEL;
 if(active&&build.status==='ready')return buildSource(build);
 return buildSource(build)+' · '+statusLabel;
};
