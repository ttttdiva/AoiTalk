import { api, ApiError, json } from '../../../platform';
import { mediaItem, sourceUrl } from '../opportunities/business';
import { belongs, digest, lines, scopedContent, scopeFor, type Content, type Person, type Scope } from './media';
import { nonempty, record } from '../../operations/protocol';
import type { Schema } from '../../operations/domain';
import { validAsset, type Asset } from './Assets';

export type Workspace=Schema['GenerationWorkspaceResponse'];
export type Recipe=Schema['CreativeRecipeSummaryResponse'];
export type Catalog=Schema['GenerationCatalogItemResponse'];
export type Plan=Schema['GenerationPlanDetailResponse'];
export type Run=Schema['GenerationRunResponse'];
export type Output=Schema['GenerationOutputResponse'];
export type Receipt=Schema['GenerationSubmitResponse'];
export type RecipeKind=Schema['CreativeRecipeCreateRequest']['recipe_type'];
export type PlanInput=Schema['GenerationPlanCreateRequest'];
export type PlanSpec=Schema['GenerationRequestSpecRequest'];
export type Selection=Schema['GenerationOutputSelectionResponse'];

export const recipeKinds:Record<RecipeKind,string>={
  image:'画像',image_set:'画像セット',comic:'漫画',video:'動画',thumbnail:'サムネイル',
};
export const statusNames:Record<string,string>={
  draft:'計画のみ',configured:'登録済み',verified:'確認済み',unavailable:'利用不可',
  pending:'受け付け中',submitted:'送信済み',uncertain:'要照合',queued:'待機中',claimed:'開始準備中',
  running:'実行中',output_pending:'出力を確認中',succeeded:'完了',cancelled:'取消済み',quarantined:'隔離済み',failed:'失敗',
};
export const workspaceUrl=(id:string)=>mediaItem('generation-workspaces',id);
export const planUrl=(id:string)=>mediaItem('generation-plans',id);
export const runUrl=(id:string)=>mediaItem('generation-runs',id);
export const invalid=(text:string)=>new ApiError(409,text);
export const kindOf=(recipe:Recipe)=>recipe.current_revision.recipe_type==='video'?'video':'image';
export const selectionId=(value:string,video:boolean)=>
  (video?/^wsl_[A-Za-z0-9_-]{8,160}$/u:/^(?:ims|ien|imd)_[A-Za-z0-9_-]{8,160}$/u).test(value);

export function workspaceInScope(workspace:Workspace,scope:Scope) {
  return !!workspace.id && belongs(workspace,scope) && workspace.provider==='comfyui_workbench' &&
    /^wsp_[A-Za-z0-9_-]{8,160}$/u.test(workspace.external_workspace_id) &&
    (!workspace.external_project_id || /^prj_[A-Za-z0-9_-]{8,160}$/u.test(workspace.external_project_id)) &&
    digest(workspace.config_hash);
}
export function recipeInScope(recipe:Recipe,scope:Scope) {
  const row=recipe.current_revision;
  return belongs(recipe,scope)&&recipe.persona_id===scope.person && !!row && belongs(row,scope) && row.creative_recipe_id===recipe.id &&
    row.persona_revision_id===scope.revision && (!row.persona_id || row.persona_id===scope.person) && !!row.id &&
    Number.isSafeInteger(row.version) && row.version>0 && digest(row.content_hash) && Object.hasOwn(recipeKinds,row.recipe_type);
}
export async function currentPersona(scope:Scope,signal?:AbortSignal) {
  const actor=await api<Person>(mediaItem('personas',scope.person),signal?{signal}:{});
  const current=scopeFor(actor);
  if (actor.state==='paused' || current.owner!==scope.owner || current.project!==scope.project || current.person!==scope.person ||
      current.revision!==scope.revision || current.hash!==scope.hash) throw invalid('チャンネル設定が変更されました。最新版を取得してください。');
}
export function planInScope(row:Plan,scope:Scope,content:Content) {
  const context=row.request_spec?.research_context;
  if (!record(context) || context.owner_user_id!==scope.owner || context.project_id!==scope.project ||
      context.persona_id!==scope.person || context.content_item_id!==content.id ||
      context.content_item_hash!==content.content_hash || context.content_item_version!==content.version ||
      !record(context.brief) || context.brief.requirements!==content.brief ||
      !(content.input_kind==='user_authored' ? context.brief.input_kind==='user_authored' && context.brief.persona_revision_id===scope.revision :
        content.input_kind==='research' && (context.brief.input_kind===undefined || context.brief.input_kind==='research'))) return false;
  return belongs(row,scope) && scopedContent(content,scope) && row.content_item_id===content.id && row.persona_revision_id===scope.revision &&
    row.persona_revision_hash===scope.hash && !!row.id && !!row.workspace_id && digest(row.plan_hash) && !!row.request_spec &&
    typeof row.request_spec.accept_metered_generation==='boolean' && (row.generation_kind==='video'||row.generation_kind==='image');
}
export function runInScope(run:Run,scope:Scope,plan:Plan) {
  return belongs(run,scope) && run.plan_id===plan.id && !!run.id && digest(run.run_hash) &&
    /^run_[A-Za-z0-9_-]{8,160}$/u.test(run.external_run_id);
}
export function validOutput(output:Output,kind:Plan['generation_kind']) {
  return !!output.id && digest(output.provenance_hash) && digest(output.sha256) &&
    /^ast_[A-Za-z0-9_-]{8,160}$/u.test(output.external_asset_id) && /^outv_[A-Za-z0-9_-]{8,160}$/u.test(output.external_output_version) &&
    (kind==='video'?/^video\/(mp4|webm|quicktime)$/u:/^image\/(png|jpeg|webp|gif)$/u).test(output.mime_type);
}

function reader(form:FormData) {
  const text=(field:string)=>String(form.get(field)??'').trim();
  function maximum(field:string,max:number,required=false,min=1) {
    const value=text(field);
    if (!value && !required) return null;
    const number=Number(value);
    if (!/^\d+$/u.test(value) || !Number.isSafeInteger(number) || number<min || number>max) {
      throw invalid('数値には '+min+' から '+max+' までの整数を指定してください。');
    }
    return number;
  }
  function duration() {
    const value=text('duration');
    if(!value)return null;
    const seconds=Number(value);
    if (!Number.isFinite(seconds) || seconds<1 || seconds>86400) throw invalid('動画の長さは1〜86400秒で入力してください。');
    return seconds;
  }
  function storyboard() {
    const rows=lines(text('storyboard'));
    if(rows.length>100 || rows.some(v=>v.length>1000)) throw invalid('絵コンテは100件まで、1行1000文字以内で入力してください。');
    return rows;
  }
  function aspect() {
    const value=text('aspect');
    if(value && !/^[1-9]\d{0,2}:[1-9]\d{0,2}$/u.test(value))throw invalid('縦横比を16:9のように指定してください。');
    return value||null;
  }
  return {text,maximum,duration,storyboard,aspect};
}

export function workspaceInput(scope:Scope,form:FormData):Schema['GenerationWorkspaceCreateRequest'] {
  const {text}=reader(form);
  const external_workspace_id=text('workspace'),external_project_id=text('external_project')||null;
  const raw=text('origin'),url=sourceUrl(raw);
  if (!url || !/^https?:\/\/[^/?#\s\\]+\/?$/iu.test(raw) || new URL(url).pathname!=='/' ||
      !/^wsp_[A-Za-z0-9_-]{8,160}$/u.test(external_workspace_id) ||
      (external_project_id && !/^prj_[A-Za-z0-9_-]{8,160}$/u.test(external_project_id))) {
    throw invalid('接続先は認証情報とパスを含まない URL、制作枠とプロジェクトは73の参照 ID を指定してください。');
  }
  return {provider:'comfyui_workbench',project_id:scope.project,status:'configured',
    base_url:new URL(url).origin,external_workspace_id,external_project_id};
}

export function recipeInput(scope:Scope,form:FormData):Schema['CreativeRecipeCreateRequest'] {
  const {text,maximum,aspect,duration,storyboard}=reader(form);
  const name=text('name'),kind=text('kind') as RecipeKind,prompt=text('prompt'),selection=text('model');
  const video=kind==='video';
  const metered=text('metered')==='on';
  if (!Object.hasOwn(recipeKinds,kind) || !name || !prompt || prompt.length>8000 || ((video || selection) && !selectionId(selection,video))) {
    throw invalid('制作条件名・生成指示・形式に対応するモデル選択 ID を確認してください。');
  }
  function reference(value:string) {
    if(!/^[A-Za-z][A-Za-z\d._:-]{1,254}$/u.test(value))throw invalid('ファイルや URL の代わりに参照 ID を指定してください。');
    return value;
  }
  const refs=[...new Set(text('refs').split(/\s+/u).filter(Boolean).map(reference))];
  if (refs.length>20)throw invalid('参照素材は20件以内で指定してください。');
  const optional=(name:string)=>text(name)?reference(text(name)):null;
  return {persona_id:scope.person,project_id:scope.project,persona_revision_id:scope.revision,name,recipe_type:kind,
    // The generated request uses this wire alias for both image and video selectors.
    image_model_selection_id:selection||null,prompt_template:prompt,negative_requirements:text('negative')||null,
    workflow_id:optional('workflow'),identity_pack_id:optional('identity'),prompt_schema_id:optional('schema'),reference_asset_ids:refs,
    width:maximum('width',16384),height:maximum('height',16384),aspect_ratio:aspect(),duration_seconds:video?duration():null,
    frame_count:video?maximum('frames',100000):null,storyboard:video?storyboard():[],candidate_count:maximum('count',20,true)!,
    cost_policy:{metered,requires_metered_ack:metered}};
}

export function durationHint(item:Catalog|undefined,seconds:number) {
  const limits=item?.video_duration_constraints;
  if (!limits || !Number.isFinite(seconds) || seconds<1 || !Number.isSafeInteger(limits.frame_multiple) ||
      !Number.isSafeInteger(limits.fps) || limits.fps<=0 || limits.frame_multiple<=0 ||
      !Number.isSafeInteger(limits.frame_remainder) || !Number.isSafeInteger(limits.min_frames)) return;
  const {fps,frame_multiple:step,frame_remainder:offset,min_frames:minimum}=limits;
  const needed=Math.max(Math.round(seconds*fps),minimum);
  const frames=needed+((offset-needed)%step+step)%step;
  const time=Math.round(1000*frames/fps)/1000;
  return {frames,time,fps,valid:Math.abs(seconds-time)<1e-7};
}
export function planInput(scope:Scope,content:Content,workspace:Workspace,recipe:Recipe,form:FormData,catalog?:Catalog):PlanInput {
  if(!scopedContent(content,scope) || !workspaceInScope(workspace,scope) || workspace.status==='unavailable' || !recipeInScope(recipe,scope)) {
    throw invalid('制作先・チャンネル設定・企画・制作条件の版を更新してください。');
  }
  const {text,maximum,aspect,duration,storyboard}=reader(form);
  const selection=text('model'),prompt=text('prompt'),video=kindOf(recipe)==='video';
  if(!selectionId(selection,video) || !prompt || prompt.length>8000 || catalog &&
      (catalog.model_selection_id!==selection || catalog.kind!==kindOf(recipe) || catalog.status==='unavailable')) {
    throw invalid('選択した作成形式とモデル、生成指示を確認してください。');
  }
  const request:PlanSpec={prompt,negative_prompt:text('negative'),model_selection_id:selection,
    accept_metered_generation:text('metered')==='on',seed:maximum('seed',Number.MAX_SAFE_INTEGER,false,0)};
  if ((recipe.current_revision.cost_policy.metered===true || recipe.current_revision.cost_policy.requires_metered_ack===true) &&
      !request.accept_metered_generation) throw invalid('選択した制作条件は従量課金の計画として保存する必要があります。');
  if(video) {
    request.duration_seconds=duration() ?? recipe.current_revision.duration_seconds;
    if (!request.duration_seconds) throw invalid('動画の長さを指定してください。');
    request.frame_count=maximum('frames',100000);
    request.storyboard=storyboard();
    if(request.storyboard.length) throw invalid('現在の動画経路では絵コンテを送信できません。制作条件の補足として保存してください。');
    const hint=durationHint(catalog,request.duration_seconds??0);
    if(hint && (!hint.valid || request.frame_count && request.frame_count!==hint.frames)) {
      throw invalid('このモデルでは '+hint.time+' 秒、'+hint.frames+' フレームの設定を確認してください。');
    }
  } else {
    const size=text('size') as NonNullable<PlanSpec['size_preset_id']>;
    if(!['normal_square','normal_landscape','normal_portrait','custom'].includes(size))throw invalid('画像サイズを選択してください。');
    request.size_preset_id=size;
    request.aspect_ratio=aspect();
    if (size==='custom') {
      request.width=maximum('width',2048,true,64)!;request.height=maximum('height',2048,true,64)!;
      if(request.width%64 || request.height%64) throw invalid('幅と高さは64の倍数で指定してください。');
    }
  }
  return {content_item_id:content.id,creative_recipe_revision_id:recipe.current_revision.id,persona_revision_id:scope.revision,
    workspace_id:workspace.id,requested_outputs:maximum('count',20,true)!,request_spec:request};
}

export function recoveredRequest(row:Plan) {
  return digest(row.intent_request_hash) ? row.intent_request_hash : undefined;
}

export interface RunMarker { plan:string; hash:string; request?:string; status:Receipt['status']|'unknown' }
export const runKey=(scope:Scope,plan:Plan)=>'aoitalk-generation-v2:'+ [scope.owner,scope.project,scope.person,plan.id,plan.plan_hash]
  .map(encodeURIComponent).join(':');
export function readRun(scope:Scope,plan:Plan):RunMarker|undefined {
  try {
    const raw=localStorage.getItem(runKey(scope,plan));
    if (raw===null)return;
    const data:unknown=JSON.parse(raw);
    if (record(data) && data.plan===plan.id && data.hash===plan.plan_hash && (data.request===undefined || digest(data.request)) &&
        nonempty(data.status) && ['pending','submitted','unavailable','uncertain','failed','unknown'].includes(data.status)) {
      return {plan:plan.id,hash:plan.plan_hash,status:data.status as RunMarker['status'],...(digest(data.request)&&{request:data.request})};
    }
  } catch { /* Invalid data must not allow a second submission. */ }
  throw invalid('この端末の受付記録を確認できません。実行履歴と照合してください。');
}
function persistRun(scope:Scope,plan:Plan,data:RunMarker) {
  const key=runKey(scope,plan);
  try {
    const value=JSON.stringify(data);localStorage.setItem(key,value);
    if (localStorage.getItem(key)===value) return;
  } catch { /* No prompt or media is retained in the local receipt. */ }
  throw invalid('受付記録を端末に保存できません。ブラウザの保存設定を確認してください。');
}
export async function keyedPost<T>(path:string,key:string,body:unknown,signal:AbortSignal) {
  signal.throwIfAborted();
  const init=body===undefined?{method:'POST'}:json('POST',body);
  return api<T>(path,{...init,signal,headers:{...init.headers,'Idempotency-Key':key}});
}

export async function runPlan(scope:Scope,content:Content,plan:Plan,acknowledged:boolean,signal:AbortSignal,reconcile?:string) {
  if (!planInScope(plan,scope,content)) throw invalid('企画の対象を照合できません。');
  const live=await api<Plan>(planUrl(plan.id),{signal});
  if (!planInScope(live,scope,content) || live.plan_hash!==plan.plan_hash || live.id!==plan.id ||
    live.workspace_id!==plan.workspace_id || live.creative_recipe_revision_id!==plan.creative_recipe_revision_id ||
    live.request_spec.accept_metered_generation!==plan.request_spec.accept_metered_generation) {
    throw invalid('生成計画の対象か版が変わりました。実行前に再取得してください。');
  }
  const accepted=live.request_spec.accept_metered_generation;
  if (accepted && !acknowledged) throw invalid('従量課金の生成計画は送信と照合の前に内容を確認してください。');
  const old=readRun(scope,live);
  const lookup=reconcile!==undefined;
  const serverHash=recoveredRequest(live);
  if (lookup) {
    if (serverHash && serverHash!==reconcile || !digest(reconcile) || (old?.request && old.request!==reconcile) ||
        !(serverHash || live.status==='uncertain' || old?.status==='uncertain' || old?.status==='unknown')) {
      throw invalid('照合には対象の計画と送信時の要求ハッシュが必要です。');
    }
  } else if (serverHash || old || live.status!=='draft' || plan.status!=='draft') {
    throw invalid('同じ計画は再送できません。既存の受付記録を照合してください。');
  }
  const body:Schema['GenerationSubmitRequest']|Schema['GenerationReconcileRequest']={
    expected_plan_hash:live.plan_hash,acknowledge_metered_generation:accepted && acknowledged,
    ...(lookup && {expected_intent_request_hash:reconcile}),
  };
  const mode=lookup?'reconcile':'submit';
  const key='generation-'+mode+':'+live.id+':'+live.plan_hash;
  persistRun(scope,live,{plan:live.id,hash:live.plan_hash,status:'unknown',...(reconcile&&{request:reconcile})});
  const result=await keyedPost<Receipt>(planUrl(live.id)+'/'+mode,key,body,signal);
  const intent=result?.intent;
  if (!result?.plan || !planInScope(result.plan,scope,content) || result.plan.id!==live.id || result.plan.plan_hash!==live.plan_hash ||
      !intent || intent.plan_id!==live.id || !digest(intent.request_hash) || (reconcile && intent.request_hash!==reconcile) ||
      (intent.owner_user_id && intent.owner_user_id!==scope.owner) || (intent.project_id && intent.project_id!==scope.project) ||
      !nonempty(intent.external_idempotency_key) || intent.external_idempotency_key!==result.external_idempotency_key ||
      result.run && !runInScope(result.run,scope,live)) {
    throw invalid('実行と受付先を照合できません。新規送信は停止しています。');
  }
  persistRun(scope,live,{plan:live.id,hash:live.plan_hash,status:result.status,request:intent.request_hash});
  return result;
}

export async function selectOutput(scope:Scope,content:Content,plan:Plan,run:Run,output:Output,signal:AbortSignal) {
  if(!planInScope(plan,scope,content) || !runInScope(run,scope,plan) || run.status!=='succeeded' ||
      !validOutput(output,plan.generation_kind) || !run.outputs?.some(item=>item.id===output.id && item.sha256===output.sha256)) {
    throw invalid('確認済みの出力と企画の版が一致しません。');
  }
  const result=await keyedPost<Selection>(runUrl(run.id)+'/outputs/select','output:'+run.id+':'+output.id,
    {output_id:output.id} satisfies Schema['GenerationOutputSelectionRequest'],signal);
  if (!belongs(result,scope) || !digest(result.selection_hash) || result.generation_run_id!==run.id ||
      result.generation_output_id!==output.id || result.output?.id!==output.id || result.output.sha256!==output.sha256 ||
      result.output.provenance_hash!==output.provenance_hash) throw invalid('保存済みの出力選択を照合できません。');
  const input:Schema['MediaAssetRegisterRequest']={source_kind:'generation_output',source_id:output.id,expected_sha256:output.sha256,
    persona_id:scope.person,content_item_id:content.id,expected_content_item_hash:content.content_hash};
  const asset=await keyedPost<Asset>('/api/operations/media/assets/register','generation-output:'+output.id,input,signal);
  if (!validAsset(asset,scope) || asset.content_item_id!==content.id || asset.generation_output_id!==output.id ||
      asset.sha256!==output.sha256) throw invalid('出力の選択は保存されましたが、登録済みの素材を照合できません。');
  return asset;
}
