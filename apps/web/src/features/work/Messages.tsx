import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../Icon';
import { ApiError, basePath, message, type ScreenProps } from '../../platform';
import { routeUrl } from '../../shell/routes';
import { Copy, MessageBody } from '../chat/MessageBody';
import { action, createQuery } from '../operations/async';
import { displayName, MemberLogo } from './Face';
import type { Ask, ChatMember, ChatMessage, Made, Schema } from './api';
import { chatStamp, chatTime } from './Time';
import { FolderReply } from './FolderReply';
import { proposeDecision } from './Decisions';
import { openRef, RefChip, StoredFile } from './RefChip';
import { mentions } from './rules';
import { side } from './Side';
import type { Line, Work } from './store';
import { AskMore, AskStep, completedReply, question, shortAbout } from './AskText';
import css from './Messages.module.css';

type Thread = ReturnType<Work['chat']>;

export function Speech(props: {
  handle:string; label?:string|undefined; by?:string; logo:string; model?:string|null|undefined; at:string; continued?:boolean; children:JSX.Element
}) {
  const own=()=>props.by==='owner' || ['本人','あなた'].includes(props.handle);
  return <div class={css.speech} data-own={own()?'true':undefined} data-continued={props.continued?'true':undefined}>
    <Show when={!props.continued}>
      <Show when={!own()}><span class={css.avatar} aria-hidden="true" data-dots={props.handle==='AoiDots'?'true':undefined}>
        {props.handle==='AoiDots' ? 'A' : <MemberLogo handle={props.handle} logo={props.logo}/>}
      </span></Show>
      <div class={css.meta}><strong>{displayName(props.handle,props.label,props.by)}</strong>{props.model}
        <Show when={props.at && Number.isFinite(Date.parse(props.at))}>
          <time datetime={props.at} title={chatStamp.format(Date.parse(props.at))}>{chatTime(props.at)}</time>
        </Show>
      </div>
    </Show>
    <div class={css.content}>{props.children}</div>
  </div>;
}

export function Question(props:{ask:Ask; work:Work; online?:boolean; onAnswer?:(ask:Ask)=>void}) {
  const [answer,setAnswer] = createSignal('');
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const [result,setResult] = createSignal<Ask>();
  const current = () => (result()?.version ?? 0) > props.ask.version ? result()! : props.ask;
  const report = () => completedReply(current());
  let pending = false;
  async function submit(choice?:string, completed?:string) {
    if (pending || props.online===false) return;
    const ask = current();
    if (completed && (answer().trim() || completed!==completedReply(ask))) return;
    pending = true;
    setBusy(true);
    setError('');
    try {
      const next = ask.state==='answered' ? await props.work.api.reopen(ask.id)
        : await props.work.api.answer(ask.id,{version:ask.version,text:completed ?? answer().trim(),...(choice && {choice})});
      setResult(next);
      props.onAnswer?.(next);
      props.work.apply({type:'chat.ask',ask:next});
      setAnswer('');
    } catch (e) {
      setError(message(e));
      if (e instanceof ApiError && e.status===409) {
        const latest=await props.work.api.ask(ask.id).catch(()=>undefined);
        if (latest) {
          setResult(latest);
          props.work.apply({type:'chat.ask',ask:latest});
        }
      }
      void props.work.reload();
    } finally { pending=false; setBusy(false); }
  }
  return <div class={css.ask}>
    <strong>{question(current()).lead}</strong>
    <AskStep ask={current()}/>
    <Show when={shortAbout(current())}><div>{shortAbout(current())}</div></Show>
    <For each={current().refs}>{target => <RefChip target={target}/>}</For>
    <AskMore ask={current()}/>
    <Show when={!current().unavailable}>
    <Show when={current().state==='open'} fallback={
      <div>{current().state==='withdrawn' ? '質問は取り下げられました' :
        current().answer || current().choices?.find(c=>c.id===current().choice)?.label || '返事済み'}
        <Show when={current().can_reopen}><button disabled={busy() || props.online===false} onClick={()=>void submit()}>返事を取り消す</button></Show>
      </div>}>
      <Show when={current().place!=='desk' || !/^\/#\/operations(?:\/actions\/|\?tab=connections&connection_id=)/.test(current().url??'')}
        fallback={<a href={basePath()+current().url!}>元の画面で確認する</a>}>
      <Show when={current().url && /^https?:\/\//i.test(current().url!)}>
        <a href={current().url!} target="_blank" rel="noopener noreferrer">{current().kind==='login'?'ログイン画面を開く':'内容を確認する'}</a>
      </Show>
      <div class={css.options} role="group" aria-label="選択肢">
        <Show when={report()} keyed>{label =>
          <button type="button" class="outline" disabled={busy() || props.online===false || !!answer().trim()}
            onClick={()=>void submit(undefined,label)}>{label}</button>}
        </Show>
        <For each={report()?[]:current().choices}>{choice =>
          <button class="outline" disabled={busy() || props.online===false} onClick={()=>void submit(choice.id)}>
            {choice.label}{choice.recommended && '（おすすめ）'}<Show when={choice.detail}><small>{choice.detail}</small></Show>
          </button>
        }</For>
      </div>
      <Show when={current().kind!=='permission'}>
        <Show when={current().folder} fallback={
        <form onSubmit={e=>{e.preventDefault();if(answer().trim()) void submit();}}>
          <textarea aria-label="質問への返事" placeholder="返事を書く" rows={1} maxlength={20000}
            value={answer()} disabled={busy()} onInput={e=>setAnswer(e.currentTarget.value)}
            onKeyDown={e=>{
              if (e.key!=='Enter' || !(e.ctrlKey || e.metaKey) || e.isComposing || e.keyCode===229) return;
              e.preventDefault();
              if (!e.repeat && answer().trim()) void submit();
            }}/>
          <button class="primary" disabled={busy() || props.online===false || !answer().trim()}>{busy()?'送信中…':'答える'}</button>
        </form>}>
          <FolderReply online={props.online??true} disabled={busy()} value={answer()} change={setAnswer} send={()=>void submit()}/>
        </Show>
      </Show>
      </Show>
    </Show>
    </Show>
    <Show when={error()}><div role="alert">{error()}</div></Show>
  </div>;
}

export function lastUnread(lines:Line[]) {
  return lines.findLast(line=>line.by==='owner' && line.reads?.some(r=>r.state==='now'));
}

export function receipt(line:ChatMessage,members:ChatMember[]) {
  const groups = new Map<string,string[]>();
  for (const read of line.reads ?? []) {
    const member = members.find(m=>m.id===read.member_id);
    if (read.state!=='now' || member?.state==='waiting' || member?.state==='stopped') continue;
    if (member?.handle==='担当') return '担当を選んでいます';
    const state = member?.hears==='asks' ? 'は確認した時' :
      member?.state==='running' && member.hears==='after' ? 'はこの返事の後に読みます' : 'がすぐ読みます';
    const names = groups.get(state) ?? [];
    names.push(member ? displayName(member.handle,member.label) : '以前の担当');
    groups.set(state,names);
  }
  return [...groups].map(([state,names])=>names.join('、')+' '+state).join('・');
}

export function Changes(props:{items:Made[];onOpen?:()=>void}) {
  const changes=()=>props.items.filter(isChange);
  const total=(key:'added'|'removed')=>changes().reduce((n,m)=>n+(m[key]??0),0);
  return <Show when={changes()[0]}>{first=>
    <button class={css.batch} onClick={()=>{props.onOpen?.();side.open(first().kind,first().id);}}>
      <strong>{changes().length}</strong> 件の変更
      <Show when={total('added') || total('removed')}><b>+{total('added')}</b><b>−{total('removed')}</b></Show>
      <span aria-hidden="true">›</span>
    </button>}
  </Show>;
}

export function isChange(m:Made):m is Made & {kind:'file'|'diff'} {
  return m.kind==='diff' || m.kind==='file';
}

export function Result(props:{id:string; work:Work; chat:Thread; onOpen?:()=>void}) {
  // The detail holds only the latest version. Each message keeps the version it showed.
  const [item,setItem] = createSignal<Made>();
  const [error,setError] = createSignal('');
  async function load() {
    setError('');
    try {
      const list = await props.work.api.versions(props.id);
      const match = list.made.find(m=>m.id===props.id);
      if (!match) throw new ApiError(404,'この版がありません。');
      setItem(match);
    } catch(e) {setError(message(e));}
  }
  createEffect(()=>props.chat.detail()?.made?.find(m=>m.id===props.id),current=>{
    if (current) setItem(current);
    else if (!item()) void load();
  });
  function open(m:Made) {
    props.onOpen?.();
    if (m.kind==='link') return openRef({kind:'link',label:m.title,url:m.url!});
    if (m.kind==='doc') return side.open('doc',m.node_id || m.id);
    side.open(m.kind==='screen'?'page':m.kind,m.id);
  }
  return <Show when={item()} fallback={<Show when={error()} fallback="作った物を読み込み中…">
    <button onClick={load}>{error()}　再試行</button></Show>}>{get =>
    <button class={css.result} onClick={()=>open(get())} title={get().summary}
      disabled={get().kind==='link' && !/^https?:\/\//i.test(get().url ?? '')}>
      <Show when={get().kind==='image'}><img loading="lazy" alt="" src={props.work.api.contentUrl(get().id)}/></Show>
      <span>{get().title}</span>
      <Show when={get().kind==='diff'}>
        <Show when={(get().files??0)>1}>{get().files} ファイル</Show>
        <b>+{get().added??0}</b><b>−{get().removed??0}</b>

      </Show>
    </button>
  }</Show>;
}

export function emphasize(text:string,handles:string[]) {
  const [names] = mentions(text,[...handles,'全員']);
  if (!names.length) return text;
  const pattern = new RegExp('(?<![A-Za-z0-9_@./:+*-])[@＠](?:'+names.map(n=>RegExp.escape(n)).join('|')+')(?![A-Za-z0-9_])','giu');
  return text.replace(/^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t]*$|(?![\s\S]))|`[^`]*`|^>.*?$|[^>`\n]+/gms,
    part=>/^[`>~]/.test(part)?part:part.replace(pattern,'**$&**'));
}

export function Body(props:{text:string; chat:Thread}) {
  const shown = createMemo(()=>{
    const text = props.text;
    return text.includes('@') || text.includes('＠') ? emphasize(text,props.chat.members().map(m=>m.handle)) : text;
  });
  return <MessageBody text={shown()}/>;
}

function Actions(props:{line:Line; chat:Thread; fail:(text:string)=>void}) {
  const [open,setOpen] = createSignal(false);
  let trigger!:HTMLButtonElement;
  let quoteText='';
  function focus() {
    setOpen(false);
    document.querySelector<HTMLElement>('[data-work-composer]')?.focus();
  }
  function reply(quote:boolean) {
    const {line,chat} = props;
    const draft = chat.draft();
    if (quote) {
      const refs = draft.refs ?? [];
      if (refs.length>=20) return props.fail('指せるのは一度に20件までです。');
      const text = quoteText && line.text.includes(quoteText) ? quoteText : line.text;
      chat.setDraft({...draft,refs:[...refs,{kind:'message',message_id:line.id,chat_id:chat.detail()!.id,
        label:displayName(line.handle,chat.members().find(m=>m.id===line.by)?.label,line.by)+'「'+text.slice(0,50)+'」',quote:text.slice(0,8000)}]});
    } else chat.setDraft({...draft,reply_to:line.id});
    focus();
  }
  const link = () => new URL(routeUrl('work',props.chat.detail()!.id,props.line.id),location.href).href;
  return <div class={css.actions} data-open={open()?'true':undefined} onFocusOut={e=>{
    if (!e.currentTarget.contains(e.relatedTarget as Node|null)) setOpen(false);
  }} onKeyDown={e=>{
    if(e.key==='Escape' && open()){e.preventDefault();setOpen(false);trigger.focus();}
    if (!['ArrowDown','ArrowUp'].includes(e.key)) return;
    e.preventDefault();
    const options = [...e.currentTarget.querySelectorAll('button')];
    const at = options.indexOf(e.target as HTMLButtonElement);
    options[(at+(e.key==='ArrowDown'?1:-1)+options.length)%options.length]?.focus();
  }}>
    <button ref={trigger} class="icon" aria-expanded={open()?'true':'false'} aria-label="発言の操作" title="発言の操作"
      onPointerDown={()=>{
        const selection = window.getSelection();
        quoteText = selection?.anchorNode && trigger.closest('article')?.contains(selection.anchorNode) ? selection.toString() : '';
      }}
      onClick={()=>setOpen(!open())}><Icon name="more"/></button>
    <Show when={open()}>
      <div class={css.tools} data-motion="enter">
        <button onClick={()=>reply(false)}>返信</button>
        <button onPointerDown={e=>e.preventDefault()} onClick={()=>reply(true)}>引用して指す</button>
        <Copy text={props.line.text} label="発言をコピー"/>
        <Copy text={link()} label="発言のリンクをコピー"/>
        <button onClick={()=>{setOpen(false);proposeDecision({text:props.line.text,refs:props.line.refs});}}>決まったことにする</button>
        <Show when={props.line.can_withdraw}><button onClick={()=>{
          setOpen(false);
          void props.chat.withdraw(props.line.id).catch(e=>props.fail(message(e)));
        }}>取り消す</button></Show>
      </div>
    </Show>
  </div>;
}

export function continues(line:Line,prev:Line|undefined) {
  return !!prev && prev.kind==='say' && line.kind==='say' && line.by===prev.by && line.model===prev.model &&
    Date.parse(line.at)-Date.parse(prev.at)<5*60000 && new Date(line.at).toDateString()===new Date(prev.at).toDateString();
}

function Reopen(props:{line:Line; chat:Thread; work:Work}) {
  const request=action();
  const work=untrack(()=>props.work);
  // A claimed answer can already be in transit before the receipt arrives.
  const key=()=>props.line.ask_id && !props.line.reads?.some(r=>r.state==='heard')
    ? props.line.ask_id+':'+props.chat.detail()?.updated_at : undefined;
  const ask=createQuery<Ask>(key,()=>work.api.ask(untrack(()=>props.line.ask_id!)),false);
  function reopen() {
    const id=ask.data()?.id;
    if (!id) return;
    void request.run(()=>work.api.reopen(id),next=>{
      ask.replace(next);
      work.apply({type:'chat.ask',ask:next});
    },error=>{void ask.reload();return message(error);});
  }
  return <>
    <Show when={ask.data()?.can_reopen}>
      <button disabled={request.busy()} onClick={reopen}>返事を取り消す</button>
    </Show>
    <Show when={ask.error()}><button onClick={ask.reload}>取り消せるか再確認</button></Show>
    <Show when={request.error()}><span role="alert">{request.error()}</span></Show>
  </>;
}

export function Interrupted(props:{work:Work; chatId:string; runId:string; text:string}) {
  const [opened,setOpened]=createSignal(false);
  const record=createQuery<Schema['DidList']>(()=>opened()?props.runId:undefined,
    run_id=>untrack(()=>props.work.api.did(props.chatId,{run_id})));
  const turn=()=>record.data()?.turns.find(t=>t.run_id===props.runId);
  return <details class={css.interrupted} onToggle={e=>{if(e.currentTarget.open) setOpened(true);}}>
    <summary>{props.text}</summary>
    <Show when={record.busy()}><span role="status">記録を読んでいます…</span></Show>
    <Show when={record.error()}><div role="alert">{record.error()}<button onClick={record.reload}>再試行</button></div></Show>
    <Show when={record.data() && !turn()}>作業の記録が見つかりません。</Show>
    <Show when={turn()}>{item=><>
      <div>{item().state==='cancelled'?'停止の指示を受けました。':
        item().reason || (item().state==='interrupted'?'作業の終了を確認できませんでした。':'理由の記録がありません。')}</div>
      <For each={item().lines?.filter(line=>line.kind==='say')}>{line=><div>{line.what}</div>}</For>
    </>}</Show>
  </details>;
}

export function repeatsQuestion(line:Line,previous?:Line) {
  return previous?.kind==='ask' && line.kind==='say' && line.by===previous.by && line.text===previous.text &&
    !line.reply_to && !line.refs?.length && !line.attachments?.length && !line.made?.length && !line.reads?.length;
}

export function groupRecords(lines:readonly Line[]) {
  const rows:Line[]=[];
  const records=new Map<string,Line[]>();
  const anchors=new Map<string,string>();
  for(const line of lines) {
    const previous=rows.at(-1);
    if(line.kind==='record' && previous?.kind==='record') {
      records.get(previous.id)!.push(line);
      anchors.set(line.id,previous.id);
    } else {
      rows.push(line);
      if(line.kind==='record') records.set(line.id,[line]);
    }
  }
  return {rows,records,anchors};
}

export function Records(props:{items:Line[]}) {
  const [open,setOpen]=createSignal(false);
  return <details class={css.record} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>作業の記録</summary>
    <Show when={open()}>
      <For each={props.items}>{item=><pre>{item.text}</pre>}</For>
    </Show>
  </details>;
}

function Entry(props:{line:Line; online:boolean; read:string; continued:boolean; chat:Thread; work:Work; fail:(text:string)=>void; jump:(id:string)=>void}) {
  const line = () => props.line;
  const author = () => props.chat.members().find(m=>m.id===line().by);
  // お知らせは担当を宛名で書いている。画面では名前にそろえる。
  const text = () => line().kind!=='note' ? line().text : line().text.split(/([\s、。]+)/).map(part=>{
    const member = props.chat.members().find(m=>m.handle===part && m.handle!=='担当');
    return member ? displayName(member.handle,member.label) : part;
  }).join('');
  const ask = () => line().kind==='ask' && (props.work.asks().find(a=>a.id===line().ask_id) ?? props.chat.detail()?.asks_open?.find(a=>a.id===line().ask_id));
  return <article tabindex="-1" class={css.entry} data-line={line().id} data-kind={line().kind}>
    <Show when={line().kind!=='note' && line().kind!=='decision'} fallback={
      <div class={css.annotation}>
        <Show when={line().kind==='note' && line().run_id} fallback={<>{line().kind==='decision' && '決まったこと　'}{text()}</>}>
          {id=><Interrupted work={props.work} chatId={props.chat.detail()!.id} runId={id()} text={text()}/>}
        </Show>
        <For each={line().refs}>{target=><RefChip target={target}/>}</For>
      </div>}>
      <Speech by={line().by} handle={line().handle} label={author()?.label} logo={line().logo??''} at={line().at} model={author()?.kind==='aoidots'?line().model:undefined} continued={props.continued}>
        <Show when={line().reply_to}>{reply=>
          <button class={css.reply} onClick={()=>props.jump(reply().id)}>{displayName(reply().handle,props.chat.members().find(m=>m.handle===reply().handle)?.label)}　{reply().text}</button>
        }</Show>
        <Show when={ask()} fallback={<Body text={line().text} chat={props.chat}/>}>
          {value=><Question ask={value()} work={props.work} online={props.online}/>}
        </Show>
        <For each={line().refs}>{target=><RefChip target={target}/>}</For>
        <For each={line().attachments}>{file=>
          <StoredFile file={file}/>
        }</For>
        <For each={line().made?.filter(id=>!props.chat.detail()?.made?.some(m=>m.id===id && isChange(m)))}>{id=><Result id={id} work={props.work} chat={props.chat}/>}</For>
        <Show when={props.read}><div role="status" class={css.detail}>{props.read}</div></Show>
        <Show when={line().kind==='answer' && line().by==='owner'}>
          <Reopen line={line()} work={props.work} chat={props.chat}/>
        </Show>
        <Show when={line().sending}><span class={css.detail} role="status">送信中…</span></Show>
        <Show when={line().failure}>
          <span role="alert">{line().failure}</span>
          <button onClick={()=>void props.chat.retry(line().id)}>再送</button>
          <button onClick={()=>{
            if(props.chat.edit(line().id)===false) return props.fail('書きかけの文があります。');
            document.querySelector<HTMLElement>('[data-work-composer]')?.focus();
          }}>書き直す</button>
        </Show>
      </Speech>
    </Show>
    <Show when={!line().sending && !line().failure}>
      <Actions line={line()} chat={props.chat} fail={props.fail}/>
    </Show>
  </article>;
}

export function Messages(props:{screen:ScreenProps;chat:Thread;children?:JSX.Element}) {
  // ChatScreen keys this subtree by the thread instance.
  const {chat,work,actor} = untrack(()=>({chat:props.chat,work:props.screen.work!,actor:props.screen.user?.id}));
  const key = untrack(()=>'aoitalk:read:'+actor+':'+chat.detail()!.id);
  let previous = '';
  try {previous=localStorage.getItem(key)??'';} catch { /* Private browsing */ }
  const [error,setError] = createSignal('');
  const [below,setBelow] = createSignal(0);
  const [boundary,setBoundary] = createSignal('');
  const [returnTo,setReturnTo] = createSignal('');
  let view!:HTMLDivElement, column!:HTMLDivElement;
  let follow = true, initialized = false, marking = false;
  let target = '', last = '', routeTarget = '', requested = '', anchor:HTMLElement|undefined;
  let anchorTop = 0;
  let marked = '';
  // Shift a few rows at a time so a scroll event never has to build a full viewport.
  const size = 32, step = 8;
  const [endId,setEndId] = createSignal('');
  const groups = createMemo(()=>groupRecords(chat.messages()));
  const range = createMemo(()=>{
    const all=groups().rows;
    const id=endId();
    const end=(id && all.findIndex(m=>m.id===id)+1) || all.length;
    const start=Math.max(0,end-size);
    return {start,end,rows:all.slice(start,end),latest:end===all.length};
  });
  const unread=createMemo(()=>lastUnread(chat.messages()));
  const pendingText=createMemo(()=>{
    const line=unread();
    if (!line) return '';
    if ((work.paused() ?? chat.detail()?.paused) || chat.detail()?.asks_open?.length) return '未読';
    return receipt(line,chat.members()) || '未読';
  });
  const [heard,setHeard]=createSignal('');
  let live:{id:string; readers:string[]}|undefined;
  createEffect(()=>[chat.messages(),chat.members(),unread()] as const,([rows,members,line])=>{
    const previous=live;
    live=line && {id:line.id,readers:members.filter(m=>m.state==='running' && m.hears==='now' &&
      line.reads?.some(r=>r.member_id===m.id && r.state==='now')).map(m=>m.id)};
    if (!previous?.readers.length || previous.id===line?.id) return;
    const reads=rows.find(row=>row.id===previous.id)?.reads;
    if (reads?.some(r=>r.state==='heard' && previous.readers.includes(r.member_id))) setHeard(previous.id);
  });
  createEffect(heard,id=>{
    if (!id) return;
    const timer=window.setTimeout(()=>setHeard(''),1800);
    return ()=>clearTimeout(timer);
  });
  const progress=createMemo(()=>chat.members().filter(member=>{
    const doing=member.doing;
    return member.state==='running' && doing &&
      !chat.streams().some(stream=>stream.member_id===member.id && stream.text.trimEnd().endsWith(doing));
  }));
  const before = () => range().start>0 || chat.moreBefore();
  function shift(end:number) {
    const all=groups().rows;
    setEndId(end>=all.length ? '' : all[end-1]?.id??'');
  }
  const decisions = createMemo(()=>{
    const rows = groups().rows;
    const ids = new Set(rows.map(row=>row.decision_id));
    const byLine = new Map<string,Schema['ChatDecision'][]>();
    for (const d of chat.detail()?.decisions??[]) {
      if (ids.has(d.id) || !rows.length || (chat.moreBefore() && Date.parse(d.at)<Date.parse(rows[0]!.at))) continue;
      const line = rows.findLast(m=>Date.parse(m.at)<=Date.parse(d.at));
      if (line) byLine.set(line.id,[...byLine.get(line.id)??[],d]);
    }
    return byLine;
  });
  const questions = createMemo(()=>{
    const inThread = new Set(range().rows.filter(m=>m.kind==='ask').map(m=>m.ask_id));
    const asks = new Map((chat.detail()?.asks_open??[]).map(a=>[a.id,a]));
    for (const a of work.asks()) if(a.chat_id===chat.detail()?.id) asks.set(a.id,a);
    return [...asks.values()].filter(a=>!inThread.has(a.id));
  });
  function atBottom() {
    return range().latest && view.scrollHeight-view.clientHeight-view.scrollTop<32;
  }
  function mark() {
    if (!follow || !atBottom() || document.hidden || !view.clientHeight || !chat.messages().length) return;
    setBelow(0);
    const tail = chat.messages().at(-1)!;
    if(tail.sending || tail.failure) return;
    try {localStorage.setItem(key,tail.id);} catch { /* Private browsing */ }
    const info = chat.detail()!;
    if(!info.unread || marking || marked===tail.id) return;
    marking=true;
    marked=tail.id;
    void work.api.patch(info.id,{read:true}).then(row=>{
      work.apply({type:'chat.changed',chat:row});
    }).catch(e=>{marked='';setError(message(e));}).finally(()=>{marking=false;});
  }
  function bottom() {
    follow=true;
    target='';
    setReturnTo('');
    const align=()=>{view.scrollTop=view.scrollHeight;mark();};
    if (endId()) {setEndId('');onSettled(align);}
    else align();
  }
  function moveWindow(direction:-1|1) {
    if (chat.loading() || anchor || (direction<0 ? !before() : range().latest)) return;
    follow=false;
    const nodes=column.querySelectorAll<HTMLElement>('[data-line]');
    anchor=direction<0 ? nodes[0] : nodes[nodes.length-1];
    anchorTop=anchor?.getBoundingClientRect().top??0;
    if(direction<0 && !range().start) {
      if (nodes.length===size) shift(range().end-step);
      void chat.older();
    } else shift(range().end+direction*step);
  }
  function locate() {
    if(!target || chat.loading()) return;
    target=groups().anchors.get(target)??target;
    const rows=range().rows;
    const at=rows.findIndex(m=>m.id===target);
    if (at>0 && repeatsQuestion(rows[at]!,rows[at-1])) target=rows[at-1]!.id;
    const node = column.querySelector<HTMLElement>('[data-line="'+CSS.escape(target)+'"]');
    if(node) {
      target='';
      node.scrollIntoView({block:'center'});
      node.focus({preventScroll:true});
      follow=atBottom();
      mark();
    } else if(chat.messages().some(m=>m.id===target)) {
      shift(groups().rows.findIndex(m=>m.id===target)+size/2);
    } else if(chat.moreBefore() && !chat.error() && requested!==chat.messages()[0]?.id) {
      requested=chat.messages()[0]?.id??'';
      void chat.older();
    } else {
      target='';
      setError('発言が見つかりません。');
    }
  }
  function jump(id:string) {
    target=id;
    requested='';
    follow=false;
    locate();
  }
  createEffect(()=>[chat.messages(),chat.loading(),props.screen.route.sub,endId()] as const,([rows,loading,sub])=>{
    if(loading || !rows.length) return;
    onSettled(()=>{
      const tail=rows.at(-1)!;
      if(!initialized) {
        initialized=true;
        const at=rows.findIndex(m=>m.id===previous);
        const first=chat.detail()?.unread && (at>=0 ? rows[at+1] : rows.at(-1));
        if(first) {
          const prior=rows[rows.indexOf(first)-1];
          setBoundary(prior && repeatsQuestion(first,prior)?prior.id:groups().anchors.get(first.id)??first.id);
        }
        if(!sub && first && at>=0) target=first.id;
      }
      if(sub && sub!==routeTarget) {target=sub;requested='';}
      routeTarget=sub??'';
      if(anchor?.isConnected) view.scrollTop+=anchor.getBoundingClientRect().top-anchorTop;
      anchor=undefined;
      if(target) {follow=false;locate();}
      else if(follow || tail.sending) bottom();
      else if(last && last!==tail.id) {
        const index=rows.findIndex(m=>m.id===last);
        if(index>=0) setBelow(n=>n+rows.length-index-1);
      }
      last=tail.id;
    });
  });
  onSettled(()=>{
    const observer = new ResizeObserver(()=>{
      // The composer keeps the same room at its sides as the scrollbar takes here.
      view.closest('section')?.style.setProperty('--scrollbar',(view.offsetWidth-view.clientWidth)/2+'px');
      if(follow && !target) bottom();
    });
    observer.observe(column);
    observer.observe(view);
    document.addEventListener('visibilitychange',mark);
    return ()=>{observer.disconnect();document.removeEventListener('visibilitychange',mark);};
  });
  return <div class={css.timeline}>
    <Show when={error()}><div role="alert">{error()}<button onClick={()=>{setError('');mark();}}>閉じる</button></div></Show>
    <div ref={view} class={css.viewport} role="region" aria-label="会話本文" tabindex="0" onScroll={()=>{
      if(target) return;
      follow=atBottom();
      if (anchor?.isConnected && chat.loading()) anchorTop=anchor.getBoundingClientRect().top;
      if(follow) mark();
      else if(view.scrollTop<48 && !chat.error()) moveWindow(-1);
      else if(!range().latest && view.scrollHeight-view.scrollTop-view.clientHeight<48) moveWindow(1);
      else if(!endId() && range().rows.length===size) setEndId(range().rows.at(-1)!.id);
    }}>
      <div ref={column} class={css.column}>
        <Show when={before()}><button disabled={chat.loading()} onClick={()=>moveWindow(-1)}>{chat.loading()?'読み込み中…':'前の発言を読む'}</button></Show>
        <Show when={!chat.messages().length && !chat.loading()}><p class={css.detail}>まだ発言がありません。</p></Show>
        <For each={range().rows} keyed={m=>m.id}>{(line,index)=><>
          <Show when={boundary()===line().id}><div class={css.unread}>ここから未読</div></Show>
          <Show when={line().kind!=='record'} fallback={
            <article tabindex="-1" class={css.entry} data-line={line().id} data-kind="record">
              <Records items={groups().records.get(line().id)!}/>
            </article>}>
          <Show when={!repeatsQuestion(line(),range().rows[index()-1])}>
            <Entry line={line()} online={props.screen.online}
              read={heard()===line().id?'読みました':unread()?.id===line().id?pendingText():''}
              work={work} chat={chat} fail={setError}
              jump={id=>{setReturnTo(line().id);jump(id);}}
              continued={line().id!==boundary() && continues(line(),range().rows[index()-1])}/>
          </Show>
          </Show>
          <For each={decisions().get(line().id)}>{d=>
            <div class={css.entry} data-kind="decision"><div class={css.annotation}>決まったこと　{d.text}
              <For each={d.refs}>{target=><RefChip target={target}/>}</For>
            </div></div>
          }</For>
        </>}</For>
        <Show when={range().latest} fallback={<button onClick={()=>moveWindow(1)}>次の発言を読む</button>}>
        <For each={chat.streams()} keyed={s=>s.run_id}>{stream=>{
          const member=()=>chat.members().find(m=>m.id===stream().member_id);
          return <Speech handle={member()?.handle??'担当'} label={member()?.label} logo={member()?.logo??''} at="">
            <MessageBody text={stream().text}/>
          </Speech>;
        }}</For>
        <For each={progress()} keyed={m=>m.id}>{m=>
          <div class={css.detail} role="status">{displayName(m().handle,m().label)}　{m().doing}</div>
        }</For>
        <For each={questions()} keyed={q=>q.id}>{ask=><Question work={work} online={props.screen.online} ask={ask()}/>}</For>
        <Changes items={chat.detail()?.made??[]}/>
        {props.children}
        </Show>
      </div>
    </div>
    <Show when={returnTo() || below() || !range().latest}><div class={css.jump}>
      <Show when={returnTo()}><button onClick={()=>{jump(returnTo());setReturnTo('');}}>返信に戻る</button></Show>
      <Show when={below() || !range().latest}><button onClick={bottom}>{below()?'新しい発言 '+below():'最新へ'} ↓</button></Show>
    </div></Show>
  </div>;
}
