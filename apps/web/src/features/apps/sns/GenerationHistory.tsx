import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';

import { api, apiUrl, message } from '../../../platform';
import { action, createGuard, createQuery, operationKey } from '../../operations/async';
import type { Binding } from './Assets';
import { media } from '../opportunities/business';
import { date, segment } from '../../operations/domain';
import {
  invalid, keyedPost, planInScope, planUrl, readRun, recoveredRequest, runInScope, runKey, runPlan, runUrl, selectOutput,
  statusNames, validOutput, type Output, type Plan, type Receipt, type Run, type RunMarker,
} from './generation';
import { ActionState, ReadState, Status } from '../../operations/shared';
import css from './sns.module.css';

type Details=Binding & {plan:Plan;refresh:()=>void;openAssets:()=>void};

export function managedPreview(output:Output) {
  if (!output.preview_url || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/u.test(output.id))return undefined;
  const route=media+'/assets/'+output.id+'/preview?expected_sha256='+output.sha256;
  return output.preview_url===route && /^[a-f0-9]{64}$/u.test(output.sha256)?apiUrl(route):undefined;
}

function Result(props:Details & {run:Run}) {
  const changes=action();
  const [chosen,setChosen]=createSignal('');
  const [preview,setPreview]=createSignal('');
  const [failed,setFailed]=createSignal(false);
  const controller=new AbortController();
  onSettled(()=>()=>controller.abort());
  createGuard(()=>props.screen,()=>false,changes.busy);
  const eligible=createMemo(()=>props.screen.online && !changes.busy() && props.run.status==='succeeded');
  const outputs=createMemo(()=>props.run.outputs?.filter(row=>validOutput(row,props.plan.generation_kind))??[]);
  function adopt(row:Output) {
    if (!eligible() || chosen()===row.id)return;
    const {scope,content,plan,run}=props;
    function accepted() {
      setChosen(row.id);
      changes.setNotice('出力を選び、企画の素材に登録しました。');
      props.refresh();
    }
    void changes.run(()=>selectOutput(scope,content,plan,run,row,controller.signal),accepted);
  }
  function show(row:Output) {setFailed(false);setPreview(id=>id===row.id?'':row.id);}
  return <>
    <ActionState state={changes}/>
    <Show when={chosen()}><button class={css.link} onClick={()=>props.openAssets()}>登録した素材を確認する →</button></Show>
    <Show when={(props.run.outputs?.length??0)>outputs().length}>
      <p role="alert">保存版・ハッシュまたは形式を照合できない出力があります。</p>
    </Show>
    <For each={outputs()} fallback={<p class={css.meta}>選択できる出力はありません。</p>}>{row=>
      <article class={css.lineItem}>
        <div class={css.line}>
          <strong>{row.mime_type}　{row.width&&row.height?row.width+' × '+row.height:''}</strong>
          <div class={css.row}>
            <Show when={managedPreview(row)}>
              <button class="outline" onClick={()=>show(row)}>{preview()===row.id?'閉じる':'出力を表示'}</button>
            </Show>
            <Show when={props.run.status==='succeeded'}>
              <button class="outline" disabled={!eligible() || chosen()===row.id} onClick={()=>adopt(row)}>{chosen()===row.id?'登録済み':'選択して素材に登録'}</button>
            </Show>
          </div>
        </div>
        <p class={css.meta}>制作物　{row.external_asset_id} · 版 {row.external_output_version}</p>
        <p class={css.meta}>SHA-256　{row.sha256}</p>
        <Show when={preview()===row.id && managedPreview(row)}>{url=>
          <Show when={!failed()} fallback={<p role="alert">保存済みのプレビューを表示できません。</p>}>
            <Show when={row.mime_type.startsWith('image/')} fallback={
              <video src={url()} controls preload="metadata" onError={()=>setFailed(true)} style={{width:'100%','max-height':'42dvh'}}/>
            }>
              <img alt="保存済みの生成結果" src={url()} onError={()=>setFailed(true)} style={{'max-width':'100%','max-height':'42dvh'}}/>
            </Show>
          </Show>}
        </Show>
      </article>}
    </For>
  </>;
}

function Runs(props:Details) {
  const [page,setPage]=createSignal(0);
  const [selected,setSelected]=createSignal('');
  const updates=action(),key=operationKey();
  const records=createQuery<Run[]>(()=>media+'/generation-runs?plan_id='+segment(props.plan.id)+'&limit=50&offset='+page()*50);
  const runs=createMemo(()=>records.data()?.filter(row=>runInScope(row,props.scope,props.plan)) ?? []);
  const current=createMemo(()=>runs().find(row=>row.id===selected())??runs()[0]);
  const controller=new AbortController();
  onSettled(()=>()=>controller.abort());
  createGuard(()=>props.screen,()=>false,updates.busy);
  function refreshRun() {
    const row=current(),{scope,plan}=props;
    if (!row||!props.screen.online||updates.busy())return;
    function updated(next:Run) {
      if (!runInScope(next,scope,plan) || next.id!==row?.id || next.external_run_id!==row.external_run_id) {
        throw invalid('実行記録と生成先の応答を照合できません。');
      }
      key.clear();
      records.replace((records.data()??[]).map(item=>item.id===next.id?next:item));
      updates.setNotice('生成先の状態を確認しました。');
    }
    const target=runUrl(row.id)+'/refresh';
    void updates.run(()=>keyedPost<Run>(target,key.claim(target),undefined,controller.signal),updated);
  }
  return <section class={[css.divider,css.stack]}>
    <div class={css.line}>
      <h3>実行履歴</h3>
      <RefreshOnReturn blocked={records.busy()||updates.busy()} run={records.reload}/>
    </div>
    <ReadState busy={records.busy()} error={records.error()} retry={records.reload}/>
    <Show when={records.data() && !runs().length}><p>照合できる実行はありません。</p></Show>
    <Show when={runs().length>1}>
      <select name="run" aria-label="生成の実行記録" value={current()?.id??''} disabled={updates.busy()} onChange={e=>setSelected(e.currentTarget.value)}>
        <For each={runs()}>{item=><option value={item.id}>{date(item.created_at)} · {statusNames[item.status]}</option>}</For>
      </select>
    </Show>
    <ActionState state={updates}/>
    <Show when={!records.error() && current()}>{row=><>
      <div class={css.line}>
        <strong>{statusNames[row().status]}</strong>
        <button class="outline" disabled={!props.screen.online || updates.busy() || records.busy()} onClick={refreshRun}>生成先に進行状況を照会</button>
      </div>
      <p class={css.meta}>{row().external_run_id} · {date(row().updated_at??row().created_at)}</p>
      <Show when={row().error_code}><p class={css.problem}>{row().error_code}</p></Show>
      <Show when={row().cost_summary && Object.keys(row().cost_summary??{}).length}>
        <details><summary>料金の記録</summary><pre class={css.code}>{JSON.stringify(row().cost_summary,null,2)}</pre></details>
      </Show>
      <Show when={row().id} keyed>{id=>
        <Show when={row().id===id}>
          <Result {...props} run={row()} refresh={records.reload}/>
        </Show>}
      </Show>
    </>}</Show>
    <Show when={page() || records.data()?.length===50}>
      <div class={css.row}>
        <button disabled={!page()||records.busy()} onClick={()=>setPage(p=>p-1)}>前へ</button>
        <span>{page()+1}ページ</span>
        <button disabled={records.data()?.length!==50||records.busy()} onClick={()=>setPage(p=>p+1)}>次へ</button>
      </div>
    </Show>
  </section>;
}

export default function GenerationHistory(props:Binding & { id:string; updated:()=>void; openAssets:()=>void }) {
  const [marker,setMarker]=createSignal<RunMarker>();
  const [issue,setIssue]=createSignal('');
  const [ack,setAck]=createSignal(false);
  const [receipt,setReceipt]=createSignal<Receipt>();
  const [tick,update]=createSignal(0);
  const selected=createQuery<Plan>(()=>planUrl(props.id),async (url,signal)=>{
    const row=await api<Plan>(url,{signal});
    if(row?.id!==props.id || !planInScope(row,props.scope,props.content))throw invalid('生成計画と元の企画、チャンネル、出典の版を照合できません。');
    signal.throwIfAborted();read(row);
    return row;
  });
  const changes=action();
  createGuard(()=>props.screen,()=>false,changes.busy);
  const controller=new AbortController();
  onSettled(()=>{
    const refresh=(event:StorageEvent)=>{
      const row=selected.data();
      if(row && event.key===runKey(props.scope,row)) {read(row);setAck(false);void selected.reload();}
    };
    window.addEventListener('storage',refresh);
    return ()=>{controller.abort();window.removeEventListener('storage',refresh);};
  });
  const current=createMemo(()=>selected.error()?undefined:selected.data());
  const hash=createMemo(()=>current()?recoveredRequest(current()!):undefined);
  const billable=createMemo(()=>current()?.request_spec.accept_metered_generation===true);
  const unresolved=createMemo(()=>!!hash() || current()?.status==='uncertain' || ['unknown','uncertain'].includes(marker()?.status??''));
  const draft=createMemo(()=>current()?.status==='draft' && !marker() && !hash());
  const ready=createMemo(()=>!changes.busy() && !selected.busy() && !issue() && props.screen.online && (!billable() || ack()));
  function read(row:Plan) {
    try {
      const value=readRun(props.scope,row);
      setMarker(value);
      setIssue(value?.request && recoveredRequest(row) && value.request!==recoveredRequest(row)?
        'この端末とサーバーの受付記録が一致しません。':'');
    } catch(error) {setIssue(message(error));}
  }
  function refresh() {
    if (changes.busy())return;
    setAck(false);
    void selected.reload();
  }
  function proceed(reconcile:boolean) {
    const row=current();
    if(!ready() || !row || (reconcile?!unresolved():!draft()))return;
    const proof=reconcile?hash()??marker()?.request:undefined;
    if (reconcile && !proof) return;
    const accepted=ack();
    const {scope,content}=props;
    function observe(result:Receipt) {
      read(result.plan);
      setReceipt(result);
      setAck(false);
      selected.replace(result.plan);
      update(value=>value+1);props.updated();
      void selected.reload();
      changes.setNotice(result.status==='uncertain'?'結果は未確認です。同じ要求の照合が必要です。':'生成計画の受付記録を更新しました。');
    }
    function failed(error:unknown) {
      if(row) read(row);
      setAck(false);
      void selected.reload();props.updated();
      return message(error);
    }
    function submit() {return runPlan(scope,content,row!,accepted,controller.signal,proof);}
    void changes.run(submit,observe,failed);
  }
  return <>
    <ReadState busy={selected.busy()} error={selected.error()} retry={refresh}/>
    <Show when={current()}>{row=><>
      <div class={css.line}>
        <h3>{row().generation_kind==='image'?'画像':'動画'} · {row().requested_outputs}件</h3>
        <div class={css.row}>
          <Status value={row().status} text={unresolved()?'要照合':statusNames[row().status]??row().status}/>
          <RefreshOnReturn blocked={changes.busy()||selected.busy()} run={refresh}/>
        </div>
      </div>
      <p class={css.text}>{row().request_spec.prompt}</p>
      <p class={css.meta}>保存日時　{date(row().created_at)} · 計画のハッシュ　{row().plan_hash}</p>
      <details>
        <summary>生成条件と出典を確認</summary>
        <pre class={css.code}>{JSON.stringify(row().request_spec,null,2)}</pre>
      </details>
      <Show when={issue()}><p class={css.problem} role="alert">{issue()}</p></Show>
      <Show when={marker()}>{stored=>
        <p class={css.meta}>端末の受付記録　{statusNames[stored().status]||'送信結果が不明'}　{stored().request}</p>}
      </Show>
      <Show when={receipt()?.plan.receipt_recovery?.video_plan}>{result=>
        <p>動画の照合　{result().status} · {result().plan_status} · {result().reason_code}</p>}
      </Show>
      <ActionState state={changes}/>
      <Show when={draft() || unresolved()}>
        <Show when={billable()} fallback={<p class={css.meta}>従量課金不可</p>}>
          <label class={css.check}><input type="checkbox" name="acknowledge" disabled={changes.busy()} checked={ack()}
            onChange={e=>setAck(e.currentTarget.checked)}/>この計画の従量課金条件を確認し、今回の{draft()?'送信':'照合'}に同意します</label>
        </Show>
        <Show when={draft()} fallback={<>
          <Show when={hash() || marker()?.request} fallback={<p class={css.meta}>照合用の要求ハッシュを取得できません。</p>}>
            <button class="outline" disabled={!ready()} onClick={()=>proceed(true)}>元の要求を照合</button>
          </Show>
        </>}>
          <button class="primary" disabled={!ready()} onClick={()=>proceed(false)}>{billable()?'従量課金を許可して送信':'生成計画を送信'}</button>
        </Show>
      </Show>
      <Show when={'run-'+tick()} keyed>{name=>
        <Show when={name==='run-'+tick()}>
          <Runs screen={props.screen} scope={props.scope} content={props.content} plan={row()} refresh={refresh} openAssets={props.openAssets}/>
        </Show>}
      </Show>
    </>}</Show>
  </>;
}
