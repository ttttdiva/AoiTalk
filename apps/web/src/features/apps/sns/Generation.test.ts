import { afterEach, expect, test, vi } from 'vitest';
import { type Scope, type Content } from './media';
import {
  durationHint, planInScope, planInput, readRun, recipeInput, runKey, runPlan, selectOutput, workspaceInput,
  type Plan, type Workspace, type Recipe, type Run, type Output,
} from './generation';
import { managedPreview } from './GenerationHistory';

const base={owner_user_id:'owner',project_id:'project'};
const scope:Scope={owner:'owner',project:'project',person:'actor',revision:'actor-v2',hash:'a'.repeat(64)};
const content={...base,id:'c',version:4,persona_revision_id:scope.revision,input_kind:'user_authored',
  brief:'街を眺める小鳥',content_hash:'b'.repeat(64)} as Content;
const model='ims_12345678';
const workspace={...base,id:'w',provider:'comfyui_workbench',external_workspace_id:'wsp_12345678',status:'configured',
  config_hash:'f'.repeat(64)} as Workspace;
const recipe={...base,id:'r',persona_id:scope.person,current_revision:{...base,id:'rv',version:3,creative_recipe_id:'r',
  recipe_type:'image',persona_id:scope.person,persona_revision_id:scope.revision,content_hash:'c'.repeat(64),cost_policy:{}}} as Recipe;
const plan:Plan={...base,id:'plan',workspace_id:'w',content_item_id:'c',creative_recipe_revision_id:'rv',
  created_at:'2026-10-31',generation_kind:'image',requested_outputs:1,status:'draft',plan_hash:'d'.repeat(64),
  persona_revision_id:scope.revision,persona_revision_hash:scope.hash,request_spec:{
    prompt:'小鳥',negative_prompt:'',model_selection_id:model,accept_metered_generation:true,
    research_context:{...base,persona_id:scope.person,content_item_id:content.id,content_item_hash:content.content_hash,
      content_item_version:4,brief:{input_kind:'user_authored',persona_revision_id:scope.revision,requirements:content.brief}},
  }};
const signal=()=>new AbortController().signal;
function data(values:Record<string,string>){
  const form=new FormData();
  for (const [key,value] of Object.entries(values)) form.set(key,value);
  return form;
}
afterEach(()=>{localStorage.removeItem(runKey(scope,plan));vi.unstubAllGlobals();vi.restoreAllMocks();});

test('73の制作先にトークン付きURLやローカルファイルパスを記録しない',()=>{
  const fields={workspace:'wsp_12345678',external_project:'prj_12345678'};
  expect(workspaceInput(scope,data({...fields,origin:'https://work.example.invalid/'})))
    .toMatchObject({project_id:'project',provider:'comfyui_workbench',base_url:'https://work.example.invalid'});
  for (const origin of ['file:///a.png','https://user:pw@example.invalid/','https://work.example.invalid/path','https://work.example.invalid/?token=x']) {
    expect(()=>workspaceInput(scope,data({...fields,origin}))).toThrow();
  }
  expect(()=>recipeInput(scope,data({name:'映像',kind:'video',model,prompt:'原案',count:'1'}))).toThrow();
  expect(recipeInput(scope,data({name:'映像',kind:'video',model:'wsl_12345678',prompt:'原案',count:'1'})))
    .toMatchObject({recipe_type:'video',image_model_selection_id:'wsl_12345678',cost_policy:{metered:false,requires_metered_ack:false}});
});

test('生成計画は元の企画・指示本文・版を固定し、候補別のフレーム条件を反映する',()=>{
  expect(planInScope(plan,scope,content)).toBe(true);
  expect(planInScope(plan,scope,{...content,version:5})).toBe(false);
  expect(planInScope(plan,scope,{...content,brief:'別の企画'})).toBe(false);
  expect(planInScope(plan,{...scope,owner:'different'},content)).toBe(false);
  const form=data({model,prompt:'小鳥',count:'1',size:'custom',width:'640',height:'512'});
  expect(planInput(scope,content,workspace,recipe,form).request_spec).toMatchObject({width:640,height:512,accept_metered_generation:false});
  form.set('width','100');
  expect(()=>planInput(scope,content,workspace,recipe,form)).toThrow();
  const entry={kind:'video' as const,status:'available' as const,model_selection_id:'wsl_12345678',
    video_duration_constraints:{fps:24,frame_multiple:17,frame_remainder:5,min_frames:5}} as const;
  const hint=durationHint(entry,2);
  expect(hint).toMatchObject({valid:false,frames:56});
  expect(durationHint(entry,hint!.time)).toMatchObject({valid:true,frames:56});
});

test('従量課金は送信時と再照合時に確認し、未確定の送信を新しく実行しない',async()=>{
  const requests:{path:string;body:Record<string,unknown>}[]=[];
  const hash='e'.repeat(64);
  let saved:Plan=plan;
  const fetcher=vi.fn<typeof fetch>(async (url,init)=>{
    if(init?.method!=='POST')return Response.json(saved);
    requests.push({path:String(url),body:JSON.parse(String(init.body))});
    saved={...plan,status:'submitted',intent_request_hash:hash};
    return Response.json({status:'uncertain',plan:saved,external_idempotency_key:'same',
      intent:{...base,plan_id:plan.id,request_hash:hash,external_idempotency_key:'same'}});
  });
  vi.stubGlobal('fetch',fetcher);
  await expect(runPlan(scope,content,plan,false,signal())).rejects.toThrow(/従量課金/);
  expect(requests).toHaveLength(0);
  await runPlan(scope,content,plan,true,signal());
  expect(readRun(scope,plan)).toMatchObject({status:'uncertain',request:hash});
  await expect(runPlan(scope,content,plan,true,signal())).rejects.toThrow(/再送/);
  await expect(runPlan(scope,content,saved,false,signal(),hash)).rejects.toThrow(/従量課金/);
  await expect(runPlan(scope,content,saved,true,signal(),'f'.repeat(64))).rejects.toThrow();
  // Simulate a second device. The authenticated detail supplies the same proof.
  localStorage.removeItem(runKey(scope,plan));
  await runPlan(scope,content,saved,true,signal(),hash);
  expect(requests).toHaveLength(2);
  expect(requests[0]?.path).toMatch(/\/submit$/u);
  expect(requests[1]?.path).toMatch(/\/reconcile$/u);
  expect(requests[1]?.body).toEqual({expected_intent_request_hash:hash,expected_plan_hash:plan.plan_hash,acknowledge_metered_generation:true});
});

test('送信後に応答を失っても新規送信を抑止し、再読込後に元の要求だけを照合できる',async()=>{
  const writes:string[]=[];
  let remote:Plan=plan;
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (url,init)=>{
    if(init?.method!=='POST')return Response.json(remote);
    writes.push(String(url));
    remote={...plan,status:'submitted',intent_request_hash:'2'.repeat(64)};
    throw new Error('lost');
  }));
  await expect(runPlan(scope,content,plan,true,signal())).rejects.toThrow();
  expect(readRun(scope,plan)?.status).toBe('unknown');
  await expect(runPlan(scope,content,plan,true,signal())).rejects.toThrow();
  expect(writes).toHaveLength(1);
  await expect(runPlan(scope,content,remote,true,signal(),remote.intent_request_hash??undefined)).rejects.toThrow();
  expect(writes[1]).toMatch(/\/reconcile$/u);
});

test('現在の実行から選択した出力だけを企画へ取り込む。外部プレビューへの通信は禁止',async()=>{
  const id='11111111-1111-4111-a111-111111111111';
  const hash='9'.repeat(64);
  const row:Output={id,sha256:hash,provenance_hash:'a'.repeat(64),external_asset_id:'ast_12345678',external_output_version:'outv_12345678',
    mime_type:'image/png',preview_url:'https://example.invalid/signed?private=1'};
  expect(managedPreview(row)).toBeUndefined();
  const preview_url='/api/operations/media/assets/'+id+'/preview?expected_sha256='+hash;
  expect(managedPreview({...row,preview_url})).toBe(preview_url);
  const run:Run={...base,id:'run',plan_id:plan.id,external_run_id:'run_12345678',status:'succeeded',created_at:'2026-11-11',
    run_hash:'b'.repeat(64),outputs:[row]};
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url).endsWith('/outputs/select')) return Response.json({...base,generation_run_id:'run',generation_output_id:id,output:row,
      selection_hash:'d'.repeat(64)});
    expect(new Headers(init?.headers).get('Idempotency-Key')).toBe('generation-output:'+id);
    return Response.json({...base,persona_id:'actor',asset_revision_id:'asset',revision_hash:'f'.repeat(64),generation_output_id:id,
      sha256:hash,mime_type:'image/png',size_bytes:12,content_item_id:content.id});
  });
  vi.stubGlobal('fetch',fetcher);
  await expect(selectOutput(scope,content,plan,run,{...row,sha256:'1'.repeat(64)},signal())).rejects.toThrow();
  expect(fetcher).not.toHaveBeenCalled();
  await selectOutput(scope,content,plan,run,row,signal());
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toMatchObject({source_kind:'generation_output',source_id:id,
    expected_sha256:hash,expected_content_item_hash:content.content_hash,content_item_id:content.id});
});
