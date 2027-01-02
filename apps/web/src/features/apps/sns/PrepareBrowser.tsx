import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, Show } from 'solid-js';
import { createQuery } from '../../operations/async';
import { date } from '../../operations/domain';
import { type Target } from './publicationPolicy';
import {
  availableDevices, checkTarget, connected, devices, draftConstraint, fill, inspectPreparation,
  savedPreparation, type Preparation, type Selected,
} from './preparation';
import { conflict, prepare, type Snapshot } from './submission';
import { ReadState } from '../../operations/shared';
import css from './sns.module.css';

const phases={
  preparing:'下書きの準備中',awaiting_final_confirmation:'本人による最終操作を待っています',
  uncertain:'準備の結果を未確認',blocked:'準備を停止しました',
};
export default function PrepareBrowser(props:{
  target:Target;
  allowed:boolean;
  blocked:boolean;
  verified:boolean;
  canCreate:boolean;
  snapshot:Snapshot|undefined;
  signal:AbortSignal;
  run:(job:(target:Target)=>Promise<Snapshot>)=>void;
}) {
  const [device,setDevice]=createSignal('');
  const [tab,setTab]=createSignal('');
  const [review,setReview]=createSignal(false);
  const [check,setCheck]=createSignal(false);
  const constraint=createMemo(()=>draftConstraint(props.target));
  const asset=()=>!!props.target.version.generation_output_refs?.length;
  const list=createQuery(()=>constraint()?undefined:devices,availableDevices);
  const selected=createMemo<Selected|undefined>(()=>{
    const id=Number(tab());
    const machine=list.data()?.find(row=>row.id===device());
    return !constraint() && machine && !list.error() && !list.busy() && connected(machine,asset()) && Number.isSafeInteger(id) && id>0 ?
      {device:machine.id,tab:id}:undefined;
  });
  const fromTarget=createMemo(()=>{
    const current=selected();
    return check() && current?JSON.stringify([current.device,current.tab]):undefined;
  });
  const verified=createQuery<string>(fromTarget,async (_,signal)=>{
    const value=selected();
    if(!value) throw conflict('端末と既存タブを選択してください。');
    return checkTarget(props.target,value,signal);
  });
  const proof=createQuery<Preparation|null>(()=>props.snapshot?.row.id,async(_,signal)=>{
    const record=props.snapshot;
    if(!record) throw conflict('確認する操作を選択してください。');
    return savedPreparation(props.target,record,signal);
  });
  const executed=createMemo(()=>!!proof.data() || props.snapshot?.marker.phase==='execute');
  const ready=createMemo(()=>props.allowed && !props.blocked && !!selected() && !!verified.data() && !verified.busy() &&
    !verified.error() && !executed());
  const saved=createMemo(()=>{
    const value=props.snapshot;
    return value && value.preview && value.marker.state==='recorded' && value.marker.phase!=='execute' &&
      !value.row.receipt && !value.row.attempts?.length && !proof.error() && proof.data()===null && !proof.busy()?value:undefined;
  });
  function clear(){setCheck(false);setReview(false);}
  function refresh(){clear();void list.reload();}
  function confirm(){
    setReview(false);
    if(!check()) setCheck(true);
    else void verified.reload();
  }
  function start(){
    const selection=selected();
    if (!props.canCreate || !ready() || !selection)return;
    const signal=props.signal;
    async function create(target:Target) {
      await checkTarget(target,selection!,signal);
      return prepare(target,signal);
    }
    props.run(create);
  }
  function send(){
    const entry=saved(), selection=selected();
    if(!selection || !entry || !ready() || !review() || !props.verified)return;
    setReview(false);
    const signal=props.signal;
    props.run(item=>fill(item,entry,selection,signal));
  }
  function inspect(value:Preparation) {
    const signal=props.signal;
    props.run(item=>inspectPreparation(item,value,signal));
  }
  return <section class={css.block}>
    <h3>本人が開いたブラウザで下書きを準備</h3>
    <ReadState busy={proof.busy()} error={proof.error()} retry={proof.reload}/>
    <Show when={proof.data()}>{row=><>
      <p>{phases[row().status]} · {date(row().finished_at??row().created_at)}</p>
      <p class={css.meta}>端末 {row().device_id} · タブ {row().tab_id}</p>
      <Show when={!row().current_action_matches || !row().current_approval_valid}>
        <p class={css.problem}>現在の操作または承認が以前と異なります。</p>
      </Show>
      <button class="outline" disabled={props.blocked} onClick={()=>inspect(row())}>同じ下書きの状態を照合</button>
    </>}</Show>
    <Show when={!executed() && (props.canCreate || saved())}>
      <Show when={!constraint()} fallback={<p class={css.meta}>{constraint()}</p>}>
        <div class={css.line}><h4>端末とタブを指定</h4><RefreshOnReturn run={refresh} blocked={list.busy() || props.blocked}/></div>
        <ReadState busy={list.busy()} error={list.error()} retry={refresh}/>
        <div class={css.fields}>
          <label class={css.field}>本人の接続済み端末
            <select name="draft_device" value={device()} disabled={props.blocked}
              onChange={e=>{clear();setDevice(e.currentTarget.value);}}>
              <option value="">端末を選択</option>
              <For each={list.data()}>{row=><option value={row.id} disabled={!connected(row,asset())}>
                {row.name} {connected(row,asset())?'':'（接続を確認）'}</option>}
              </For>
            </select>
          </label>
          <label class={css.field}>本人が開いた既存タブ ID
            <input name="draft_tab" type="number" min={1} step={1} value={tab()} disabled={props.blocked}
              onInput={e=>{clear();setTab(e.currentTarget.value);}}/>
          </label>
        </div>
        <button class="outline" disabled={!selected() || props.blocked || verified.busy()} onClick={confirm}>選択したタブを確認</button>
        <ReadState busy={verified.busy()} error={verified.error()} retry={confirm}/>
        <Show when={verified.data()}>{time=><p class={css.meta}>端末・タブ確認済み　{date(time())}</p>}</Show>
        <Show when={props.canCreate}><button class="outline" disabled={!ready()} onClick={start}>この版の下書き内容を固定</button></Show>
        <Show when={saved()}>
          <label class={css.check}>
            <input type="checkbox" name="confirm_draft" checked={review()} disabled={!ready() || !props.verified}
              onChange={e=>setReview(e.currentTarget.checked)}/>発信元、原稿、添付、対象の端末とタブを確認しました
          </label>
          <button class="primary" disabled={!ready() || !props.verified || !review()} onClick={send}>承認して下書きだけを準備</button>
        </Show>
      </Show>
    </Show>
  </section>;
}
