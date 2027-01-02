import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, lazy, Loading, onSettled, Show } from 'solid-js';

import { api, message, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery, createTabGuard } from '../../operations/async';
import { mediaItem, sourceUrl, stateName } from '../opportunities/business';
import { date } from '../../operations/domain';
import { preview, validAsset, type Asset } from './Assets';
import { PreviewText } from './PreviewText';
import { mediaLabels } from './media';
import {
  boundRecord, official, pinnedAssets, product, publicationConstraint, receiptMatches,
  type Credential, type ListEntry, type Mode, type Provider, type Target,
} from './publicationPolicy';
import {
  conflict, connectionPath, inspect, lockKey, markerKey, post, prepare, publish, readMarker, records,
  recover, resumable, reviewedPackage, withLock, type Marker, type Snapshot,
} from './submission';
import { ActionState, ReadState } from '../../operations/shared';
import css from './sns.module.css';

const PrepareBrowser=lazy(()=>import('./PrepareBrowser'));
type Input = Omit<Target,'mode'> & {screen: ScreenProps; ready:boolean};
type Controls = {screen:ScreenProps; target:Target; ready:boolean};
const name = (mode:Mode)=>mode==='provider'?'公式送信':'手動操作';
const canSend = (snapshot:Snapshot)=>snapshot.marker.phase!=='execute' && snapshot.marker.state==='recorded' &&
  !snapshot.row.attempts?.length && !snapshot.row.receipt && ['proposed','pending_approval','approved'].includes(snapshot.row.status??'');

function Preview(props:{target:Target;ready:(value:boolean)=>void}) {
  const [loaded,setLoaded]=createSignal<string[]>([]);
  const [failed,setFailed]=createSignal(false);
  const list=createQuery<Asset[]>(()=>props.target.version.id,async (_,signal)=>{
    const {version,scope,content}=props.target;
    return Promise.all(pinnedAssets(version).map(async pin=>{
      const item=await api<Asset>(mediaItem('assets',pin.id),{signal});
      if (item.generation_output_id!==pin.id || !validAsset(item,scope) || item.sha256!==pin.hash ||
          item.content_item_id && item.content_item_id!==content.id) throw conflict('添付素材の所有者または版を照合できません。');
      return item;
    }));
  });
  let current=0;
  function reload() {
    current++;
    setFailed(false);setLoaded([]);props.ready(false);
    void list.reload();
  }
  function mark(id:string,epoch:number,good:boolean) {
    if (current!==epoch) return;
    if (!good) {setFailed(true);props.ready(false);return;}
    const next=[...new Set([...loaded(),id])];
    setLoaded(next);
    if(!failed() && list.data()?.every(row=>next.includes(row.generation_output_id))) props.ready(true);
  }
  onSettled(()=>()=>{current++;});
  return <>
    <ReadState busy={list.busy()} error={list.error()} retry={reload} />
    <Show when={failed()}>
      <p class={css.problem}>添付素材を表示できません。</p>
      <button class="outline" onClick={reload}>素材を照合し直す</button>
    </Show>
    <Show when={!list.busy() && !list.error() && list.data()}>{items=>
      <For each={items()}>{row=>{
        const epoch=current;
        function done() {mark(row.generation_output_id,epoch,true);}
        function error() {mark(row.generation_output_id,epoch,false);}
        return <figure class={css.lineItem}>
          <Show when={row.mime_type.startsWith('image/')} fallback={
            <video preload="metadata" controls playsinline src={preview(row)} onLoadedMetadata={done} onError={error}
              style={{width:'100%','max-height':'42dvh'}}/>}>
            <img src={preview(row)} alt="発信する画像" onLoad={done} onError={error} style={{'max-width':'100%','max-height':'42dvh'}}/>
          </Show>
          <figcaption class={css.meta}>{row.mime_type} · {row.size_bytes.toLocaleString()} B · {row.sha256}</figcaption>
        </figure>;
      }}</For>}
    </Show>
  </>;
}

function RecordView(props:Controls & {snapshot:Snapshot;blocked:boolean;displayed:(value:boolean)=>void;send:()=>void;recover:(resume:boolean)=>void}) {
  const [reviewed,setReviewed]=createSignal(false);
  const [displayed,setDisplayed]=createSignal(false);
  const snapshot=()=>props.snapshot;
  const row=()=>snapshot().row;
  const receipt=createMemo(()=>receiptMatches(row())?row().receipt:undefined);
  const sent=createMemo(()=>snapshot().marker.phase==='execute');
  const manual=createMemo(()=>props.target.mode==='manual');
  const assets=createMemo(()=>!!props.target.version.generation_output_refs?.length);
  const enabled=createMemo(()=>!props.blocked && canSend(snapshot()) && !!snapshot().preview &&
    (!assets() || displayed()) && reviewed() && props.ready);
  function show(value:boolean) {setDisplayed(value);props.displayed(value);}
  return <section class={[css.divider,css.stack]}>
    <div class={css.line}><h3>保存した操作 · 第{row().action_version}版</h3><span>{stateName(row().status)}</span></div>
    <p class={css.meta}>{row().id} · {row().payload_hash}</p>
    <Show when={row().receipt && !receipt()}>
      <p class={css.problem}>結果と実行記録を照合できません。</p>
    </Show>
    <Show when={receipt()}>{value=><>
      <p>外部の受付記録と実行を照合しました。</p>
      <p class={css.meta}>受付番号　{String(value().provider_receipt_ref || value().id)}</p>
      <p>{String(value().remote_status || '')}</p>
      <Show when={sourceUrl(value().remote_url)}>{url=>
        <a href={url()} target="_blank" rel="noopener noreferrer">送信結果を開く ↗</a>}
      </Show>
    </>}</Show>
    <Show when={sent() && !manual() && !receipt()}>
      <p>実行済み、または実行の結果をまだ確認できません。新規の送信は停止しています。</p>
      <div class={css.actions}>
        <button class="outline" disabled={props.blocked} onClick={()=>props.recover(false)}>同じ実行を外部と照合</button>
        <Show when={resumable(props.target,row())}>
          <button class="outline" disabled={props.blocked} onClick={()=>props.recover(true)}>同じ動画の送信を再開</button>
        </Show>
      </div>
    </Show>
    <Show when={!sent() && snapshot().preview}>{details=><>
      <p>{mediaLabels[props.target.version.platform]} · {props.target.account.account_ref}</p>
      <Show when={props.target.version.platform==='x'}><p>公開範囲　Xの設定</p></Show>
      <PreviewText value={props.target.version.payload}/>
      <Show when={!details().manifest.payload.scheduled_at}><p class={css.meta}>予約なし</p></Show>
      <details>
        <summary>保存データの詳細</summary>
        <pre class={css.code}>{JSON.stringify(details().manifest.payload,null,2)}</pre>
      </details>
      <Show when={assets()}><Preview target={props.target} ready={show}/></Show>
      <Show when={!manual() && canSend(snapshot())}>
        <label class={css.check}>
          <input type="checkbox" name="reviewed" checked={reviewed()} disabled={props.blocked || !props.ready || (assets() && !displayed())}
            onChange={e=>setReviewed(e.currentTarget.checked)} />
          発信先、原稿と添付、公開範囲、予約時刻を確認しました
        </label>
        <button class="primary" disabled={!enabled()} onClick={()=>{if(enabled()) props.send();}}>
          {props.target.version.platform==='youtube'?'YouTube に動画を送信':'X に投稿'}
        </button>
      </Show>
    </>}</Show>
    <button class={css.link} onClick={()=>props.screen.navigate('operations','confirm','act~'+row().id)}>
      「確認」で開く ›
    </button>
  </section>;
}

function Workflow(props:Controls) {
  const [marker,setMarker]=createSignal<Marker>();
  const [busyOther,setOther]=createSignal(false);
  const [problem,setProblem]=createSignal('');
  const [snapshot,setSnapshot]=createSignal<Snapshot>();
  const [verified,setVerified]=createSignal(false);
  const bridge=createMemo(()=>props.target.mode==='manual' && official(props.target.version));
  const changes=action();
  const controller=new AbortController();
  const signal=controller.signal;
  createGuard(()=>props.screen,()=>false,changes.busy);
  const target=()=>props.target;
  const provider=createMemo(()=>target().mode==='provider');
  const key=createMemo(()=>markerKey(target()));
  const history=createQuery<ListEntry[]>(key,(_,signal)=>records(target(),signal));
  const status=createQuery<Provider>(()=>provider()?connectionPath(target())+'/provider-readiness':undefined);
  const token=createQuery<Credential|null>(()=>provider()?connectionPath(target())+'/credential':undefined);
  const issue=createMemo(()=>publicationConstraint(target(),status.data(),token.data()));
  const eligible=createMemo(()=>props.ready && !issue() && !history.error() && !status.error() && !token.error() &&
    !status.busy() && !token.busy() && !history.busy() && !busyOther());
  const unavailable=createMemo(()=>!props.screen.online || changes.busy() || !!problem());
  const choices=createMemo(()=>history.data()?.filter(row=>boundRecord(row,target())) ?? []);
  function read() {
    try {
      setMarker(readMarker(target()));
      setOther(!!readMarker({...target(),mode:provider()?'manual':'provider'}));
      setProblem('');
    } catch(e) {setProblem(message(e));}
  }
  function refresh() {
    read();setSnapshot(undefined);
    void history.reload();void status.reload();void token.reload();
  }
  onSettled(()=>{
    read();
    function onUpdate(e:StorageEvent) {
      if (!e.key || e.key.startsWith(lockKey(target()))) refresh();
    }
    window.addEventListener('storage',onUpdate);
    return ()=>{controller.abort();window.removeEventListener('storage',onUpdate);};
  });
  function run(job:(item:Target)=>Promise<Snapshot>) {
    if (unavailable()) return;
    const item=target();
    setSnapshot(undefined);setVerified(false);
    function failed(error:unknown) {
      read();
      void history.reload();
      return message(error);
    }
    async function execute() {
      return withLock(item,signal,async()=>{
        const saved=await job(item);
        if (item.mode==='manual' && !official(item.version) || saved.marker.phase==='execute' || !canSend(saved)) return saved;
        const preview=await reviewedPackage(saved.row,item,signal);
        return {...saved,preview};
      });
    }
    function done(value:Snapshot) {
      setSnapshot(value);read();void history.reload();
    }
    void changes.run(execute,done,failed);
  }
  function lookup(id?:string) {run(item=>inspect(item,signal,id));}
  function start() {if (eligible()) run(item=>prepare(item,signal));}
  function send() {
    const data=snapshot();
    if (data && eligible() && provider()) run(item=>publish(item,data,signal));
  }
  function retry(resume:boolean) {
    const data=snapshot();
    if (!data || !provider() || resume && !eligible()) return;
    run(item=>recover(item,data,resume,signal));
  }
  function refreshPermissions() {
    if (unavailable() || !provider()) return;
    const url=connectionPath(target())+'/provider-readiness/refresh';
    void changes.run(()=>post<Provider>(url,{},signal),refresh);
  }
  return <>
    <div class={css.line}>
      <h3>{name(target().mode)} · {target().account.account_ref}</h3>
      <RefreshOnReturn blocked={changes.busy() || history.busy()} run={refresh}/>
    </div>
    <ReadState busy={history.busy()} error={history.error()} retry={refresh}/>
    <Show when={provider()}>
      <ReadState busy={status.busy()} error={status.error()} retry={refresh}/>
      <ReadState busy={token.busy()} error={token.error()} retry={refresh}/>
      <button class="outline" disabled={unavailable()} onClick={refreshPermissions}>接続と投稿権限を更新</button>
    </Show>
    <Show when={!props.ready}><p class={css.meta}>品質・権利の確認待ち</p></Show>
    <Show when={issue() && !status.busy() && !token.busy()}>
      <p>{issue()}</p>
      <button class={css.link} onClick={()=>props.screen.navigate('settings','assignees','connections~'+target().account.id)}>設定の外部連携で開く ›</button>
    </Show>
    <Show when={problem()}><p role="alert">{problem()}</p></Show>
    <Show when={busyOther() || history.data()?.some(row=>row.execution_mode!==target().mode)}>
      <p>別の経路でこの版の操作が記録されています。</p>
    </Show>
    <Show when={marker()}>{stored=><>
      <Show when={stored().state!=='recorded'}><p role="alert">結果が不明です。確認が取れるまで送信できません。</p></Show>
      <button class="outline" disabled={unavailable()} onClick={()=>lookup()}>保存記録と結果を照合</button>
    </>}</Show>
    <Show when={!marker()}>
      <For each={choices()}>{row=><button class="outline" disabled={unavailable()} onClick={()=>lookup(row.id)}>
        保存記録 · {stateName(row.status)} · {date(row.updated_at??row.created_at)}</button>}
      </For>
      <Show when={!bridge() && eligible() && history.data()?.length===0}>
        <button class="outline" disabled={unavailable()} onClick={start}>
          {provider()?'この版の送信内容を確認':'手動用にこの版を準備'}
        </button>
      </Show>
    </Show>
    <Show when={changes.busy()}><p role="status">保存状態を確認しています…</p></Show>
    <ActionState state={changes}/>
    <Show when={snapshot()} keyed>{saved=>
      <RecordView {...props} displayed={setVerified} blocked={unavailable()} ready={eligible()} snapshot={saved} send={send} recover={retry}/>}
    </Show>
    <Show when={bridge()}>
      <Loading fallback={<p class={css.info}>端末の確認を準備中…</p>}>
        <PrepareBrowser target={props.target} allowed={eligible()} blocked={unavailable()} snapshot={snapshot()} run={run}
          signal={signal} canCreate={eligible() && !marker() && history.data()?.length===0}
          verified={!props.target.version.generation_output_refs?.length || verified()}/>
      </Loading>
    </Show>
  </>;
}

export default function Publication(props:Input) {
  const guard=createTabGuard(()=>props.screen);
  const [mode,setMode]=createSignal<Mode>();
  const current=createMemo(()=>mode() ?? (official(props.version)?'provider':'manual'));
  const target=createMemo<Target>(()=>({scope:props.scope,content:props.content,version:props.version,account:props.account,mode:current()}));
  return <section class={[css.divider,css.stack]}>
    <Show when={official(props.version) && !product(props.version)}>
      <div class={css.tabs} role="group" aria-label="投稿方法">
        <For each={['provider','manual'] as const}>{option=>
          <button aria-pressed={current()===option?'true':'false'} onClick={()=>{if(guard.allowed())setMode(option);}}>{name(option)}</button>}
        </For>
      </div>
    </Show>
    <Show when={markerKey(target())} keyed>{key=>
      <Show when={key===markerKey(target())}><Workflow screen={guard.screen()} target={target()} ready={props.ready}/></Show>}
    </Show>
  </section>;
}
