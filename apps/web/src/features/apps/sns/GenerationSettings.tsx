import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { ScreenProps } from '../../../platform';
import { action, createGuard, createQuery } from '../../operations/async';
import { command, media, mediaItem } from '../opportunities/business';
import { type Schema } from '../../operations/domain';
import { type Scope } from './media';
import {
  currentPersona, invalid, recipeInScope, recipeInput, recipeKinds, selectionId, statusNames, workspaceInScope, workspaceInput, workspaceUrl,
  type Catalog, type Recipe, type RecipeKind, type Workspace,
} from './generation';
import { ActionState, ReadState } from '../../operations/shared';
import css from './sns.module.css';

type Props = {
  screen:ScreenProps; scope:Scope; workspace:Workspace|undefined;
  receipt:(kind:'workspace'|'recipe',id:string)=>void; close:()=>void;
};

export function ModelChoice(props:{
  workspace:Workspace|undefined;
  video:boolean;
  value:string;
  update:(value:string,entry?:Catalog)=>void;
  online:boolean;
}) {
  const [asked,setAsked]=createSignal('');
  const kind=()=>props.video?'video':'image';
  const path=createMemo(()=>props.workspace && props.workspace.status!=='unavailable'?
    workspaceUrl(props.workspace.id)+'/catalog?kind='+kind() : '');
  const list=createQuery<Catalog[]>(()=>asked() && asked()===path()?path():undefined);
  const choices=createMemo(()=>(list.data()??[]).filter(row=>row.kind===kind() && selectionId(row.model_selection_id,props.video) &&
    row.status!=='unavailable' && (!row.image_model_selection_id || row.image_model_selection_id===row.model_selection_id)));
  function inspect() {
    if(!props.online || !path())return;
    if (asked()===path())void list.reload();
    else setAsked(path());
  }
  function choose(value:string) {
    props.update(value,choices().find(row=>row.model_selection_id===value));
  }
  return <>
    <div class={css.line}>
      <label class={css.field}>モデルの識別名
        <input name="model" maxlength={164} value={props.value} autocomplete="off" spellcheck="false"
          onInput={e=>choose(e.currentTarget.value)}/>
      </label>
      <Show when={path()}>
        <button class="outline" type="button" disabled={!props.online||list.busy()} onClick={inspect}>候補を取得</button>
      </Show>
    </div>
    <ReadState busy={list.busy()} error={list.error()} retry={inspect}/>
    <Show when={list.data() && !list.error()}>
      <label class={css.field}>利用できる{props.video?'動画':'画像'}の候補
        <select name="catalog" value={choices().some(row=>row.model_selection_id===props.value)?props.value:''}
          onChange={e=>choose(e.currentTarget.value)}>
          <option value="">{choices().length?'候補を選択':'該当する候補がありません'}</option>
          <For each={choices()}>{row=>
            <option value={row.model_selection_id}>{row.display_name || row.model_selection_id}</option>}
          </For>
        </select>
      </label>
    </Show>
  </>;
}

export function WorkspaceForm(props: Props) {
  const send=command(),changes=action();
  const [dirty,setDirty]=createSignal(false);
  createGuard(()=>props.screen,dirty,changes.busy);
  function save(form:HTMLFormElement){
    if (!props.screen.online || changes.busy())return;
    const fields=new FormData(form);
    const scope=props.scope;
    async function submit() {
      const body=workspaceInput(scope,fields);
      await currentPersona(scope);
      const row=await send<Workspace>(media+'/generation-workspaces','POST',body);
      if (!workspaceInScope(row,scope) || row.status!=='configured' || row.external_workspace_id!==body.external_workspace_id ||
          row.external_project_id!==body.external_project_id || row.base_url!==body.base_url) {
        throw invalid('保存された制作先とプロジェクトを照合できません。');
      }
      return row.id;
    }
    function saved(id:string){setDirty(false);props.receipt('workspace',id);}
    void changes.run(submit,saved);
  }
  return <form class={css.block} onInput={()=>setDirty(true)} onSubmit={e=>{e.preventDefault();save(e.currentTarget);}}>
    <fieldset disabled={changes.busy()||!props.screen.online}>
      <legend>制作先を登録</legend>
      <label class={css.field}>接続先URL
        <input name="origin" type="url" maxlength={2000} autocomplete="off" required/>
      </label>
      <label class={css.field}>ワークスペース ID<input name="workspace" required maxlength={164} autocomplete="off"/></label>
      <label class={css.field}>プロジェクト ID（任意）<input name="external_project" maxlength={164} autocomplete="off"/></label>
      <div class={css.actions}>
        <button type="button" onClick={()=>props.close()}>閉じる</button>
        <button class="primary">制作先を登録</button>
      </div>
    </fieldset>
    <ActionState state={changes}/>
  </form>;
}

export function Retire(props:Props) {
  const changes=action(),send=command();
  createGuard(()=>props.screen,()=>false,changes.busy);
  function retire(){
    const item=props.workspace;
    const scope=props.scope;
    if (!item || !workspaceInScope(item,scope) || changes.busy() || !props.screen.online || item.status==='unavailable' ||
        !window.confirm(item.external_workspace_id+' を新しい生成計画の対象外にしますか？ 過去の計画と出力は残ります。'))return;
    const body:Schema['GenerationWorkspaceRetireRequest']={expected_config_hash:item.config_hash};
    function saved(row:Workspace) {
      if(!workspaceInScope(row,scope)||row.id!==item?.id||row.status!=='unavailable')throw invalid('無効にした制作先を照合できません。');
      props.receipt('workspace',row.id);
    }
    void changes.run(()=>send<Workspace>(workspaceUrl(item.id)+'/retire','POST',body),saved);
  }
  return <Show when={props.workspace}>{entry=>
    <div class={css.lineItem}>
      <div class={css.line}>
        <strong>{entry().external_workspace_id}</strong>
        <span class={css.meta}>{statusNames[entry().status]}</span>
      </div>
      <p class={css.meta}>{entry().base_url}　{entry().external_project_id}</p>
      <Show when={entry().status!=='unavailable'}><button class={css.danger} disabled={!props.screen.online || changes.busy()}
        onClick={retire}>この制作先を無効化…</button></Show>
      <ActionState state={changes}/>
    </div>}</Show>;
}

export function RecipeForm(props:Props & {prior:Recipe|undefined}) {
  const [kind,setKind]=createSignal<RecipeKind>('image');
  const [model,setModel]=createSignal('');
  const [dirty,setDirty]=createSignal(false);
  const [baseline,setBaseline]=createSignal<Recipe>();
  const before=createMemo(()=>baseline()?.current_revision);
  const send=command(),changes=action();
  createGuard(()=>props.screen,dirty,changes.busy);
  onSettled(()=>{
    const row=props.prior;
    if(!row)return;
    setBaseline(row);setKind(row.current_revision.recipe_type);
    setModel(row.current_revision.model_selection_id??row.current_revision.image_model_selection_id??'');
  });
  function change(next:RecipeKind) {
    if ((next==='video')!==(kind()==='video'))setModel('');
    setKind(next);setDirty(true);
  }
  function save(form:HTMLFormElement){
    if (!props.screen.online || changes.busy())return;
    const fields=new FormData(form);
    const scope=props.scope,prior=baseline();
    if (prior&&!recipeInScope(prior,scope)) {changes.setError('対象の制作条件を再取得してください。');return;}
    async function submit() {
      const body=recipeInput(scope,fields);
      await currentPersona(scope);
      if (!prior) {
        const row=await send<Recipe>(media+'/creative-recipes','POST',body);
        if (!recipeInScope(row,scope) || row.name!==body.name || row.current_revision.recipe_type!==body.recipe_type ||
            row.current_revision.prompt_template!==body.prompt_template ||
            (row.current_revision.model_selection_id??row.current_revision.image_model_selection_id??null)!==body.image_model_selection_id) throw invalid('登録した制作条件とチャンネルを照合できません。');
        return row.id;
      }
      const revision=prior.current_revision;
      const request:Schema['CreativeRecipeRevisionCreateRequest']={
        expected_version:revision.version,recipe_type:body.recipe_type,prompt_template:body.prompt_template,
        candidate_count:body.candidate_count,image_model_selection_id:body.image_model_selection_id??null,
        workflow_id:body.workflow_id??null,identity_pack_id:body.identity_pack_id??null,prompt_schema_id:body.prompt_schema_id??null,
        negative_requirements:body.negative_requirements??null,reference_asset_ids:body.reference_asset_ids??[],
        aspect_ratio:body.aspect_ratio??null,width:body.width??null,height:body.height??null,duration_seconds:body.duration_seconds??null,
        frame_count:body.frame_count??null,storyboard:body.storyboard??[],
        cost_policy:{...revision.cost_policy,...body.cost_policy},
      };
      const next=await send<Schema['CreativeRecipeRevisionResponse']>(mediaItem('creative-recipes',prior.id)+'/revisions','POST',request);
      if (!recipeInScope({...prior,current_revision:next},scope) || next.version!==revision.version+1) {
        throw invalid('更新した制作条件の版とチャンネルを照合できません。');
      }
      return prior.id;
    }
    function saved(id:string){setDirty(false);props.receipt('recipe',id);}
    void changes.run(submit,saved);
  }
  return <form class={css.block} onSubmit={e=>{e.preventDefault();save(e.currentTarget);}} onInput={()=>setDirty(true)}>
    <Show when={!props.prior || before()}>
      <fieldset disabled={changes.busy() || !props.screen.online}>
        <legend>{before()?'制作条件を改訂':'制作条件を登録'}</legend>
        <div class={css.fields}>
          <label class={css.field}>名前
            <input name="name" required maxlength={255} readonly={!!before()} defaultValue={baseline()?.name || (before()?'登録済みの条件':'')}/>
          </label>
          <label class={css.field}>形式
            <select name="kind" value={kind()} onChange={e=>change(e.currentTarget.value as RecipeKind)}>
              <For each={Object.entries(recipeKinds)}>{([key,title])=><option value={key}>{title}</option>}</For>
            </select>
          </label>
        </div>
        <ModelChoice video={kind()==='video'} workspace={props.workspace} online={props.screen.online} value={model()}
          update={value=>{setModel(value);setDirty(true);}}/>
        <label class={css.field}>プロンプトのひな形<textarea name="prompt" required maxlength={8000} rows={5} defaultValue={before()?.prompt_template}/></label>
        <label class={css.field}>避ける内容<textarea name="negative" maxlength={8000} rows={2} defaultValue={before()?.negative_requirements??''}/></label>
        <div class={css.fields}>
          <label class={css.field}>候補数<input name="count" required type="number" min={1} max={20} defaultValue={before()?.candidate_count??1}/></label>
          <label class={css.field}>縦横比<input name="aspect" maxlength={16} defaultValue={before()?.aspect_ratio??''}/></label>
          <label class={css.field}>幅<input name="width" type="number" min={1} max={16384} defaultValue={before()?.width??''}/></label>
          <label class={css.field}>高さ<input name="height" type="number" min={1} max={16384} defaultValue={before()?.height??''}/></label>
        </div>
        <Show when={kind()==='video'}>
          <div class={css.fields}>
            <label class={css.field}>長さ（秒）<input name="duration" type="number" min={1} step="0.001" max={86400} defaultValue={before()?.duration_seconds??''}/></label>
            <label class={css.field}>フレーム数<input name="frames" type="number" min={1} max={100000} defaultValue={before()?.frame_count??''}/></label>
          </div>
          <label class={css.field}>絵コンテ<textarea name="storyboard" rows={4} defaultValue={before()?.storyboard.join('\n')??''}/></label>
        </Show>
        <details>
          <summary>既存の設定と素材の参照</summary>
          <label class={css.field}>ワークフロー ID<input name="workflow" defaultValue={before()?.workflow_id??''}/></label>
          <label class={css.field}>一貫性の設定 ID<input name="identity" defaultValue={before()?.identity_pack_id??''}/></label>
          <label class={css.field}>プロンプトの書式 ID<input name="schema" defaultValue={before()?.prompt_schema_id??''}/></label>
          <label class={css.field}>参照素材 ID<textarea name="refs" rows={2} defaultValue={before()?.reference_asset_ids.join('\n')??''}/></label>
        </details>
        <label class={css.check}><input name="metered" type="checkbox" defaultChecked={before()?.cost_policy.metered===true}/>従量課金の対象として登録</label>
        <div class={css.actions}>
          <button type="button" onClick={()=>props.close()}>閉じる</button>
          <button class="primary" disabled={!dirty()}>{before()?'制作条件の新版を保存':'制作条件を保存'}</button>
        </div>
      </fieldset>
    </Show>
    <ActionState state={changes}/>
  </form>;
}

export function SelectList<T extends {id:string}>(props:{entries:readonly T[];value:string;label:string;
  name:string;title:(entry:T)=>string;select:(id:string)=>void;busy:boolean;refresh:()=>void}) {
  return <div class={css.line}>
    <label class={css.field}>{props.label}
      <select name={props.name} value={props.value} onChange={e=>props.select(e.currentTarget.value)}>
        <option value="">選択してください</option>
        <For each={props.entries}>{row=><option value={row.id}>{props.title(row)}</option>}</For>
      </select>
    </label>
    <RefreshOnReturn blocked={props.busy} run={props.refresh}/>
  </div>;
}
