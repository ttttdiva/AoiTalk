import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, lazy, Loading, Match, onSettled, Show, Switch } from 'solid-js';

import { api } from '../../../platform';
import { action, createGuard, createQuery, createTabGuard } from '../../operations/async';
import { command, media, mediaItem } from '../opportunities/business';
import { date, segment } from '../../operations/domain';
import type { Binding } from './Assets';
import {
  currentPersona, durationHint, invalid, kindOf, planInScope, recipeInScope, recipeKinds, statusNames,
  type Catalog, type Plan, type Recipe, type Workspace, planInput, workspaceInScope, workspaceUrl,
} from './generation';
import { ModelChoice, Retire, SelectList, WorkspaceForm } from './GenerationSettings';
import { ActionState, ReadState } from '../../operations/shared';
import css from './sns.module.css';

const History=lazy(()=>import('./GenerationHistory'));
type Input=Binding & {openAssets:()=>void;openRules:()=>void};
type Form=Binding & {workspace:Workspace;recipe:Recipe;saved:(plan:Plan)=>void;close:()=>void};
const sizes={normal_square:'正方形',normal_landscape:'横長',normal_portrait:'縦長',custom:'幅と高さを指定'};
type Editor='workspace'|'plan'|'history';

function NewPlan(props:Form) {
  const changes=action(),send=command();
  const [dirty,setDirty]=createSignal(false);
  const [model,setModel]=createSignal('');
  const [catalog,setCatalog]=createSignal<Catalog>();
  const [size,setSize]=createSignal('normal_square');
  const [time,setTime]=createSignal('');
  const [frames,setFrames]=createSignal('');
  const controller=new AbortController();
  const signal=controller.signal;
  const source=()=>props.recipe.current_revision;
  const video=()=>kindOf(props.recipe)==='video';
  const hint=createMemo(()=>durationHint(catalog(),Number(time())));
  const metered=()=>source().cost_policy.metered===true||source().cost_policy.requires_metered_ack===true;
  createGuard(()=>props.screen,dirty,changes.busy);
  onSettled(()=>{
    const row=source();
    setModel(row.model_selection_id??row.image_model_selection_id??'');
    if(row.width && row.height) setSize('custom');
    if(row.duration_seconds) setTime(String(row.duration_seconds));
    if(row.frame_count) setFrames(String(row.frame_count));
    return ()=>controller.abort();
  });
  function adjust(){
    const value=hint();
    if(!value)return;
    setTime(String(value.time));setFrames(String(value.frames));setDirty(true);
  }
  function update(id:string,entry?:Catalog) {setModel(id);setCatalog(entry);setDirty(true);}
  function save(form:HTMLFormElement){
    if (!props.screen.online || changes.busy())return;
    const fields=new FormData(form);
    const {scope,content,workspace,recipe}=props;
    const modelInfo=catalog();
    async function submit(){
      const body=planInput(scope,content,workspace,recipe,fields,modelInfo);
      const [destination,saved]=await Promise.all([
        api<Workspace>(workspaceUrl(workspace.id),{signal}),api<Recipe>(mediaItem('creative-recipes',recipe.id),{signal}),
        currentPersona(scope,signal),
      ]);
      if (!workspaceInScope(destination,scope)||destination.id!==workspace.id||destination.config_hash!==workspace.config_hash ||
          destination.status==='unavailable'||!recipeInScope(saved,scope)||saved.id!==recipe.id||
          saved.current_revision.id!==recipe.current_revision.id||saved.current_revision.content_hash!==recipe.current_revision.content_hash) {
        throw invalid('制作条件または制作先が変更されました。再取得してから計画を確認してください。');
      }
      signal.throwIfAborted();
      const plan=await send<Plan>(media+'/generation-plans','POST',body);
      if (!planInScope(plan,scope,content) || plan.creative_recipe_revision_id!==body.creative_recipe_revision_id ||
          plan.workspace_id!==body.workspace_id || plan.requested_outputs!==body.requested_outputs || plan.generation_kind!==kindOf(recipe) ||
          plan.request_spec.prompt!==body.request_spec.prompt ||
          plan.request_spec.accept_metered_generation!==body.request_spec.accept_metered_generation ||
          plan.request_spec.model_selection_id!==body.request_spec.model_selection_id) {
        throw invalid('生成計画を元の制作指示と照合できません。計画一覧を再取得してください。');
      }
      return plan;
    }
    function saved(plan:Plan){setDirty(false);props.saved(plan);}
    void changes.run(submit,saved);
  }
  return <form class={css.block} onSubmit={e=>{e.preventDefault();save(e.currentTarget);}} onInput={()=>setDirty(true)}>
    <fieldset disabled={!props.screen.online || changes.busy()}>
      <legend>生成計画を作成</legend>
      <p>{props.recipe.name} · 第{source().version}版 · {recipeKinds[source().recipe_type]}</p>
      <p class={css.meta}>{props.workspace.base_url} · {props.workspace.external_workspace_id} · {props.workspace.external_project_id}</p>
      <ModelChoice workspace={props.workspace} video={video()} online={props.screen.online} value={model()} update={update}/>
      <label class={css.field}>生成指示<textarea name="prompt" required rows={6} maxlength={8000} defaultValue={source().prompt_template}/></label>
      <Show when={!video()} fallback={<>
        <div class={css.fields}>
          <label class={css.field}>長さ（秒）<input name="duration" type="number" value={time()} min={1} max={86400} step="0.001"
            required onInput={e=>setTime(e.currentTarget.value)}/></label>
          <label class={css.field}>フレーム数（任意）<input name="frames" type="number" value={frames()} min={1} max={100000}
            onInput={e=>setFrames(e.currentTarget.value)}/></label>
        </div>
        <Show when={hint()}>{value=><div class={css.row}>
          <p class={css.meta}>候補の条件　{value().fps}fps · {value().time}秒 · {value().frames}フレーム</p>
          <Show when={!value().valid || (frames() && Number(frames())!==value().frames)}>
            <button type="button" class="outline" onClick={adjust}>候補に合わせる</button>
          </Show>
        </div>}</Show>
      </>}>
        <label class={css.field}>避ける内容<textarea name="negative" rows={3} maxlength={8000} defaultValue={source().negative_requirements??''}/></label>
        <div class={css.fields}>
          <label class={css.field}>画像サイズ
            <select name="size" value={size()} onChange={e=>setSize(e.currentTarget.value)}>
              <For each={Object.entries(sizes)}>{([key,name])=><option value={key}>{name}</option>}</For>
            </select>
          </label>
          <label class={css.field}>縦横比（任意）<input name="aspect" maxlength={16} defaultValue={source().aspect_ratio??''}/></label>
          <Show when={size()==='custom'}>
            <label class={css.field}>幅<input type="number" name="width" required min={64} max={2048} step={64} defaultValue={source().width??''}/></label>
            <label class={css.field}>高さ<input type="number" name="height" required min={64} max={2048} step={64} defaultValue={source().height??''}/></label>
          </Show>
        </div>
      </Show>
      <div class={css.fields}>
        <label class={css.field}>出力数<input name="count" type="number" min={1} max={20} defaultValue={source().candidate_count} required/></label>
        <label class={css.field}>シード（任意）<input name="seed" type="number" min={0} max={Number.MAX_SAFE_INTEGER}/></label>
      </div>
      <label class={css.check}><input type="checkbox" name="metered" required={metered()}/>従量課金の対象として計画する</label>
      <Show when={metered()}><p class={css.meta}>従量課金対象</p></Show>
      <div class={css.actions}>
        <button type="button" onClick={()=>props.close()}>閉じる</button>
        <button class="primary" disabled={!model()}>生成計画を保存</button>
      </div>
    </fieldset>
    <ActionState state={changes}/>
  </form>;
}

const title=(row:Workspace)=>row.external_workspace_id+' · '+(row.external_project_id||'プロジェクト未登録')+' · '+statusNames[row.status];
const recipeTitle=(row:Recipe)=>(row.name||'制作条件')+' · 第'+row.current_revision.version+'版 · '+recipeKinds[row.current_revision.recipe_type];
export default function Generate(props:Input) {
  const guard=createTabGuard(()=>props.screen);
  const [workspaceId,setWorkspace]=createSignal('');
  const [recipeId,setRecipe]=createSignal('');
  const [planId,setPlan]=createSignal('');
  const [page,setPage]=createSignal(0);
  const [notice,setNotice]=createSignal('');
  const [mode,setMode]=createSignal<Editor>();
  const project=()=>segment(props.scope.project);
  const list=createQuery<Workspace[]>(()=>media+'/generation-workspaces?project_id='+project()+'&limit=100');
  const records=createQuery<Recipe[]>(()=>media+'/creative-recipes?persona_id='+segment(props.scope.person)+'&project_id='+project()+'&limit=100');
  const plans=createQuery<Plan[]>(()=>media+'/generation-plans?project_id='+project()+'&limit=50&offset='+page()*50);
  const workspaces=createMemo(()=>list.data()?.filter(row=>workspaceInScope(row,props.scope))??[]);
  const recipes=createMemo(()=>records.data()?.filter(row=>recipeInScope(row,props.scope))??[]);
  const workspace=createMemo(()=>workspaces().find(row=>row.id===workspaceId()));
  const recipe=createMemo(()=>recipes().find(row=>row.id===recipeId()));
  const available=createMemo(()=>props.screen.online && !list.error() && !records.error() && !list.busy()&&!records.busy());
  const visible=createMemo(()=>plans.data()?.filter(row=>planInScope(row,props.scope,props.content)));
  function open(next?:Editor){
    if(!guard.allowed())return;
    setNotice('');setMode(next);
  }
  function close(){open();}
  function refresh(){setNotice('');void plans.reload();}
  function show(id:string){setPlan(id);open('history');}
  function registered(_kind:'workspace'|'recipe',id:string){
    setWorkspace(id);void list.reload();
    setNotice('制作先の状態を更新しました。');setMode(undefined);
  }
  function created(plan:Plan){
    setPlan(plan.id);setMode('history');
    if(page())setPage(0);else refresh();
    setNotice('生成計画を保存しました。');
  }
  return <section class={css.stack}>
    <div class={css.line}>
      <h3>画像と動画の生成</h3>
      <Show when={mode()==='history'}><button class="outline" onClick={close}>計画一覧へ</button></Show>
    </div>
    <Show when={notice()}><p role="status" class={css.notice}>{notice()}</p></Show>
    <Switch fallback={<>
      <ReadState busy={list.busy()} error={list.error()} retry={list.reload}/>
      <SelectList entries={workspaces()} value={workspace()?.id??''} select={setWorkspace} name="workspace_id"
        label="制作先" title={title} busy={list.busy()} refresh={list.reload}/>
      <button class="outline" disabled={!props.screen.online} onClick={()=>open('workspace')}>制作先を登録</button>
      <Show when={workspace()}><details>
        <summary>制作先の設定</summary>
        <Retire {...props} workspace={workspace()} receipt={registered} close={close}/>
      </details></Show>
      <ReadState busy={records.busy()} error={records.error()} retry={records.reload}/>
      <SelectList entries={recipes()} value={recipe()?.id??''} select={setRecipe} name="recipe_id"
        label="制作条件" title={recipeTitle} busy={records.busy()} refresh={records.reload}/>
      <button class={css.link} type="button" onClick={()=>props.openRules()}>制作条件を追加・編集 ›</button>
      <Show when={workspace() && !workspace()?.external_project_id}><p class={css.problem}>送信には プロジェクト ID を含む制作先が必要です。</p></Show>
      <button class="primary" disabled={!available() || !recipe() || !workspace()?.external_project_id || workspace()?.status==='unavailable'}
        onClick={()=>open('plan')}>生成計画を作成</button>
      <div class={[css.line,css.divider]}><h3>企画の生成計画</h3><RefreshOnReturn run={refresh} blocked={plans.busy()}/></div>
      <ReadState busy={plans.busy()} error={plans.error()} retry={refresh}/>
      <Show when={visible()}>{items=>
        <For each={items()} fallback={<p class={css.meta}>生成計画はありません。</p>}>{row=>
          <button class={css.listItem} onClick={()=>show(row.id)}>
            <strong>{row.generation_kind==='video'?'動画':'画像'} · {row.requested_outputs}件 · {statusNames[row.status]}</strong>
            <span class={css.ellipsis}>{row.request_spec.prompt}</span>
            <span class={css.meta}>{date(row.created_at)}</span>
          </button>}
        </For>}
      </Show>
      <Show when={page()||plans.data()?.length===50}><div class={css.row}>
        <button disabled={plans.busy()||!page()} onClick={()=>setPage(p=>p-1)}>前へ</button>
        <span>プロジェクトの計画 · {page()+1}ページ</span>
        <button disabled={plans.busy()||plans.data()?.length!==50} onClick={()=>setPage(p=>p+1)}>次へ</button>
      </div></Show>
    </>}>
      <Match when={mode()==='workspace'}>
        <WorkspaceForm {...props} screen={guard.screen()} workspace={workspace()} close={close} receipt={registered}/>
      </Match>
      <Match when={mode()==='plan' && recipe() && workspace()}>{row=>
        <NewPlan {...props} screen={guard.screen()} workspace={row()} recipe={recipe()!} close={close} saved={created}/>}
      </Match>
      <Match when={mode()==='history' && planId()} keyed>{id=>
        <Loading fallback={<p role="status">計画を照合中…</p>}>
          <History {...props} screen={guard.screen()} id={id} updated={refresh}/>
        </Loading>}
      </Match>
    </Switch>
  </section>;
}
