import { createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { message } from '../../platform';
import type { Ref, Schema } from './api';
import { speaker } from './rules';
import { RefChip } from './RefChip';
import type { Work } from './store';
import { Time } from './Time';
import css from './Members.module.css';

type Proposal = {text:string; refs?:Ref[]|undefined; replaces?:string};
const proposals=new EventTarget();

export function proposeDecision(value:Proposal) {
  proposals.dispatchEvent(new CustomEvent('proposal',{detail:value}));
}

export function decisionEditor() {
  const [open,setOpen]=createSignal(false);
  const [draft,setDraft]=createSignal<Proposal>({text:''});
  const [error,setError]=createSignal('');
  const [sending,setSending]=createSignal(false);
  let trigger!:HTMLButtonElement;
  let input!:HTMLTextAreaElement;
  function edit(value:Proposal) {
    if (sending()) return;
    setOpen(true);
    if (draft().text && draft().text!==value.text) {
      setError('書きかけの内容を保存するか、入力をやめてください。');
    } else {
      setError('');
      setDraft(value);
    }
    onSettled(()=>{input.focus();input.scrollIntoView?.({block:'nearest'});});
  }
  onSettled(()=>{
    const propose=(event:Event)=>edit((event as CustomEvent<Proposal>).detail);
    proposals.addEventListener('proposal',propose);
    return ()=>proposals.removeEventListener('proposal',propose);
  });
  function clear() {
    setDraft({text:''});
    setError('');
  }
  return {open,setOpen,draft,setDraft,error,setError,sending,setSending,edit,clear,
    bind:(el:HTMLButtonElement)=>{trigger=el;}, field:(el:HTMLTextAreaElement)=>{input=el;},
    close:()=>{setOpen(false);trigger.focus();}};
}

export function Decisions(props:{
  editor:ReturnType<typeof decisionEditor>; chat:ReturnType<Work['chat']>; work:Work; online:boolean;
}) {
  const e=untrack(()=>props.editor);
  const [confirm,setConfirm]=createSignal('');
  const decisions=()=>props.chat.detail()?.decisions??[];
  const missing=()=>e.draft().replaces && !decisions().some(d=>d.id===e.draft().replaces);
  let pending=false;
  async function save(remove?:string) {
    const value=e.draft();
    if (pending || !props.online || (!remove && (!value.text.trim() || value.text.length>4000 || missing()))) return;
    pending=true;
    e.setSending(true);
    e.setError('');
    const id=props.chat.detail()!.id;
    try {
      if (remove) {
        await props.work.api.undecide(id,remove);
        setConfirm('');
      } else {
        const data:Schema['DecisionIn']={text:value.text.trim(),refs:value.refs??[],replaces:value.replaces??null};
        await props.work.api.decide(id,data);
        e.clear();
      }
      await props.chat.reload();
    } catch(reason) {
      e.setError(message(reason));
    } finally {
      pending=false;
      e.setSending(false);
    }
  }
  return <section class={css.decisions} aria-label="決まったこと" onKeyDown={ev=>{
    if (ev.key==='Escape' && !ev.isComposing && ev.keyCode!==229) {
      ev.preventDefault();
      if (confirm()) setConfirm(''); else e.close();
    }
  }}>
    <div class={css.items}>
      <For each={decisions()} fallback={<small>まだ決まったことはありません。</small>}>{d=>
        <div class={css.item}>
          <div>{d.text}<For each={d.refs}>{ref=><RefChip target={ref}/>}</For></div>
          <div class={css.actions}>
            <small>{speaker(d.handle,d.by)}　<Time at={d.at}/></small>
            <Show when={confirm()===d.id} fallback={<>
              <button disabled={e.sending()} onClick={()=>e.edit({text:d.text,replaces:d.id,refs:d.refs})}>差し替える</button>
              <button disabled={e.sending()} onClick={()=>setConfirm(d.id)}>取り消す</button>
            </>}>
              <button disabled={e.sending()} onClick={()=>setConfirm('')}>やめる</button>
              <button class={css.danger} disabled={e.sending() || !props.online} onClick={()=>save(d.id)}>決定を取り消す</button>
            </Show>
          </div>
        </div>
      }</For>
    </div>
    <For each={e.draft().refs}>{ref=><RefChip target={ref} onRemove={()=>{
      if (!e.sending()) e.setDraft(v=>({...v,refs:v.refs?.filter(r=>r!==ref)}));
    }}/> }</For>
    <textarea aria-label="決まったことを入力" ref={e.field} rows={2} maxlength={4000} readonly={e.sending()}
      placeholder="決まったことを入力" value={e.draft().text}
      onInput={ev=>{const text=ev.currentTarget.value;e.setDraft(v=>({...v,text}));e.setError('');}}
      onKeyDown={ev=>{
        if (ev.key==='Enter' && (ev.ctrlKey || ev.metaKey) && !ev.isComposing && ev.keyCode!==229) {
          ev.preventDefault();void save();
        }
      }}/>
    <Show when={missing()}><div role="alert">差し替え元がありません。入力をやめて、最新の決定を確認してください。</div></Show>
    <Show when={e.draft().text.length>4000}><div role="alert">4,000文字以内に短くしてください。</div></Show>
    <Show when={e.error()}><div role="alert">{e.error()}</div></Show>
    <div class={css.actions}>
      <Show when={e.draft().text || e.draft().replaces || e.draft().refs?.length}>
        <button disabled={e.sending()} onClick={e.clear}>入力をやめる</button>
      </Show>
      <button class="outline" disabled={!props.online || e.sending() || !e.draft().text.trim() || !!missing() || e.draft().text.length>4000}
        onClick={()=>save()}>{e.sending()?'保存中…':e.draft().replaces?'差し替える':'追加'}</button>
    </div>
  </section>;
}
