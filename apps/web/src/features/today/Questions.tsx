import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { ApiError, basePath, message, type ScreenProps } from '../../platform';
import { Replies } from '../apps/review/Replies';
import type { Ask } from '../work/api';
import { FolderReply } from '../work/FolderReply';
import { RefChip } from '../work/RefChip';
import type { Work } from '../work/store';
import { AskMore, AskStep, question, shortAbout } from '../work/AskText';
import css from './today.module.css';

export type Context = {work:Work; screen:ScreenProps};

export function destination(url?:string|null) {
  if (url?.startsWith('/#/')) return basePath()+url;
  if (!url || !/^https?:\/\//i.test(url)) return;
  try {
    const target=new URL(url);
    if (!target.username && !target.password) return target.href;
  } catch { return; }
}

function Question(props:Context & {ask:Ask; missing:boolean; dismiss:()=>void}) {
  const [text,setText]=createSignal('');
  const [writing,setWriting]=createSignal(false);
  let field:HTMLInputElement|undefined, toggle:HTMLButtonElement|undefined;
  function toggleWriting() {
    setWriting(v=>!v);
    onSettled(()=>(writing()?field:toggle)?.focus());
  }
  const [receipt,setReceipt]=createSignal<Ask>();
  const [verified,setVerified]=createSignal(true);
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const ask=()=>props.ask;
  const choices=createMemo(()=>[...ask().choices??[]].sort((a,b)=>Number(!!b.recommended)-Number(!!a.recommended)));
  const external=()=>ask().place==='desk' && !!ask().url?.startsWith('/#/operations');
  function open() {props.screen.navigate(ask().place==='desk'?'desk':'work',ask().chat_id);}
  let saving=false;
  let disposed=false;
  let timer:number|undefined;
  onSettled(()=>()=>{disposed=true;clearTimeout(timer);});
  function finish(row:Ask) {
    if (disposed) return;
    clearTimeout(timer);
    setReceipt(row);
    timer=window.setTimeout(props.dismiss,6500);
  }
  async function check() {
    const row=await props.work.api.ask(ask().id);
    if (row.state==='answered') {
      finish(row);
      if (!props.missing) props.work.apply({type:'chat.ask',ask:row});
    }
    else if (row.state==='withdrawn') props.dismiss();
    else props.work.apply({type:'chat.ask',ask:row});
    return row;
  }
  createEffect(()=>props.missing,missing=>{
    if (missing && !saving && !untrack(receipt)) void untrack(check).catch(reason=>{
      if (reason instanceof ApiError && reason.status===404) props.dismiss();
      else setError(message(reason));
    });
  });
  // A receipt stays visible briefly after the question leaves the open list.
  // Recheck delivery when the server sends an update, including after reconnect.
  createEffect(()=>props.work.asks(),()=>{
    const shown=untrack(receipt);
    if (!shown?.can_reopen || !props.screen.online) return;
    let stale=false;
    void props.work.api.ask(shown.id).then(latest=>{
      if (!stale) setVerified(latest.version===shown.version && latest.can_reopen);
    }).catch(()=>{if (!stale) setVerified(false);});
    return ()=>{stale=true;};
  });
  async function reply(choice?:string) {
    if (saving || !props.screen.online) return;
    const row=ask();
    const words=choice===undefined?text().trim():'';
    if (choice===undefined && !words) return;
    saving=true;
    setBusy(true);
    setError('');
    setReceipt({...row,state:'answered',answer:words,choice:choice??null});
    try {
      const result=await props.work.api.answer(row.id,{version:row.version,text:words,...(choice!==undefined && {choice})});
      finish(result);
      props.work.apply({type:'chat.ask',ask:result});
    } catch (reason) {
      setReceipt(undefined);
      setError(message(reason));
      try {
        if ((await check()).state==='answered') setError('');
      } catch { void props.work.reload(); }
    } finally {saving=false;setBusy(false);}
  }
  async function reopen() {
    if (saving) return;
    saving=true;
    clearTimeout(timer);
    setBusy(true);
    setError('');
    try {
      const row=await props.work.api.reopen(ask().id);
      props.work.apply({type:'chat.ask',ask:row});
      setReceipt(undefined);
    } catch(reason) {
      setError(message(reason));
      if (reason instanceof ApiError && reason.status===409) {
        try {await check();} catch {void props.work.reload();}
      }
    } finally {saving=false;setBusy(false);}
  }
  return <article class={css.item} data-answered={!!receipt()}>
    <div class={css.title}>
      <strong>{question(ask()).lead}</strong>
      <Show when={!external()}>
        <button class={css.quiet} onClick={open}>チャットで見る</button>
      </Show>
    </div>
    <AskMore ask={ask()}/>
    <Show when={receipt()} fallback={<Show when={!props.missing} fallback={
      <Show when={error()} fallback={<p role="status">返事を確認中…</p>}>
        <button class="outline" onClick={()=>{setError('');void check().catch(reason=>setError(message(reason)));}}>再試行</button>
      </Show>
    }>
      <AskStep ask={ask()}/>
      <p class={css.sub}>{ask().chat_title}{shortAbout(ask()) && ' — '+shortAbout(ask())}</p>
      <For each={ask().refs}>{ref=><div class={css.reference}>
        <Show when={ref.kind==='image' && ref.made_id}>{id=>
          <img loading="lazy" src={props.work.api.contentUrl(id())} alt={ref.label}/>}</Show>
        <div><RefChip target={ref}/><Show when={ref.quote}><p class={css.quote}>「{ref.quote}」</p></Show></div>
      </div>}</For>
      <div class={css.actions}>
        <Show when={destination(ask().url)}>{url=><a class={css.link} href={url()}
          target={ask().url?.startsWith('/#/')?'_self':'_blank'} rel="noopener noreferrer">
          {ask().kind==='login'?'ログイン画面を開く':'内容を確認する'}</a>}</Show>
        <For each={choices()} keyed={c=>c.id}>{choice=>
          <button class={choice().recommended && !writing()?'primary':'outline'} disabled={!props.screen.online}
            onClick={()=>reply(choice().id)}>{choice().label}{choice().detail && '（'+choice().detail+'）'}</button>}
        </For>
        <Show when={!external() && ask().kind!=='permission'}>
          <Show when={ask().kind==='choice' && choices().length}>
            <button ref={toggle} class={css.quiet} aria-expanded={writing()?'true':'false'}
              onClick={toggleWriting}>ほかの返事</button>
          </Show>
          <Show when={ask().folder}>
            <FolderReply online={props.screen.online} disabled={busy()} value={text()} change={setText} send={()=>reply()}/>
          </Show>
          <Show when={!ask().folder && (ask().kind==='text' || !choices().length || writing())}>
            <div class={css.reply}>
              <input ref={field} aria-label={ask().question+'への返事'} value={text()} placeholder="自由に返事を書く" maxlength={20000}
                onInput={e=>setText(e.currentTarget.value)} onKeyDown={e=>{
                  if (e.isComposing || e.keyCode===229) return;
                  if (e.key==='Escape' && writing()) {e.preventDefault();toggleWriting();}
                  if (e.key==='Enter' && (e.ctrlKey || e.metaKey)) {e.preventDefault();void reply();}
                }}/>
              <button class="primary" disabled={!text().trim() || !props.screen.online} aria-keyshortcuts="Control+Enter Meta+Enter" onClick={()=>reply()}>返す</button>
            </div>
          </Show>
        </Show>
      </div>
    </Show>}>{row=><div class={css.actions}>
      <span role="status">{busy()?'':'答えました　'}{row().answer || choices().find(c=>c.id===row().choice)?.label}</span>
      <Show when={busy()} fallback={<Show when={row().can_reopen && verified()}>
        <button class="outline" disabled={!props.screen.online} onClick={reopen}>取り消す</button></Show>}>送信中…</Show>
    </div>}</Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
  </article>;
}

export function Questions(props:Context) {
  // Keep a disappearing question in its original position while checking the winning answer.
  const [rows,setRows]=createSignal<Ask[]>([]);
  const open=createMemo(()=>new Set(props.work.asks().map(a=>a.id)));
  createEffect(()=>({items:props.work.asks(),ids:open()}),({items,ids})=>{
    setRows(previous=>{
      const next=[...items];
      previous.forEach((row,i)=>{if (!ids.has(row.id)) next.splice(i,0,row);});
      return next;
    });
  });
  return <section><header><h2>返事がいる</h2></header>
    <For each={rows()} keyed={row=>row.id+':'+row.version}>{row=>
      <Show when={!row().unavailable} fallback={<p>{row().question}</p>}>
      <Question {...props} ask={row()} missing={!open().has(row().id)}
        dismiss={()=>setRows(items=>items.filter(item=>item!==row() || open().has(item.id)))}/>
      </Show>}
    </For>
    <Replies {...props.screen} work={props.work} empty={!rows().length}/>
  </section>;
}
