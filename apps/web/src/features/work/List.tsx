import { brief, outcome } from './brief';
import { GroupFaces } from '../chat/person';
import { createEffect, createMemo, createSignal, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { message, type ScreenProps } from '../../platform';
import { showDropdown } from '../../shell/layers';
import type { HistoryRow } from '../chat/History';
import { unreadIn } from '../notifications/rooms';
import { Glyph } from '../chat/MessageBody';
import { ProviderLogo } from '../chat/RouteIdentity';
import type { ChatRow, Schema } from './api';
import { Faces } from './Face';
import { type MarkState, markOf, StateMark, summary, word } from './Status';
import { chatStamp, chatTime, startsAt } from './Time';
import css from './List.module.css';

type Visit = (section:string,id?:string)=>void;
export const surfaces = [
  {value:'all',label:'すべての種類'},
  // edition:personal begin personal
  {value:'work',label:'仕事'}, {value:'desk',label:'AoiDots'},
  // edition:personal end personal
  {value:'chat',label:'会話'}, {value:'agent',label:'エージェント'},
  // edition:personal begin character
  {value:'character',label:'キャラクター'},
  // edition:personal end character
];

export function workRow(row:ChatRow,paused?:boolean):HistoryRow {
  const until=row.status==='queued' && !(paused ?? row.paused) && row.waits_until;
  const state = row.asks ? 'needs_attention' :
    row.status==='running' ? 'working' : 'idle';
  return {id:'work:'+row.id,session:row.id,message:undefined,section:'work',work:row,
    title:brief(row.title),snippet:[outcome(summary(row,paused)),until && startsAt(until)].filter(Boolean).join(' '),pin:!!row.pinned,state,unread:!!row.unread,unavailable:!!row.unavailable,
    status:state==='needs_attention'?'返事がいる':state==='working'?'動いている':'',
    project:row.project_id ?? '',activity:Date.parse(row.updated_at),started:Date.parse(row.created_at)};
}
export const residentRow:HistoryRow = {
  id:'desk',session:'',message:undefined,section:'desk',title:'AoiDots',snippet:'',pin:false,
  state:'idle',status:'',project:'',activity:0,started:0,
};

export function grouped(sorted:HistoryRow[]) {
  const labels = new Map<string,string>();
  const groups = new Map<string,HistoryRow[]>([['返事がいる',[]],['動いている',[]],['最近',[]]]);
  for (const row of sorted) {
    const name = row.work && row.state==='needs_attention' ? '返事がいる' : row.state==='working' ? '動いている' : '最近';
    groups.get(name)!.push(row);
  }
  const rows = [...groups].flatMap(([label,items])=>{
    if (items[0]) labels.set(items[0].id,label);
    return items;
  });
  return {rows,labels};
}

/** Keep the live first page in the shared store. Older pages and searches belong to this list. */
export function createWorkList(screen:()=>ScreenProps,query:()=>string,project:()=>string,retry:()=>number) {
  const [extra,setExtra]=createSignal<Schema['ChatList']>();
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const store=()=>screen().work;
  const filtered=()=>!!query() || !!project();
  const more=()=>extra()?.more ?? (!filtered() && store()?.more());
  let revision=0;
  let pending=false;
  async function load(before?:string) {
    const work=store();
    if (!work || !screen().online || pending) return;
    pending=true;
    const ticket=++revision;
    setBusy(true);
    setError('');
    try {
      const page=await work.api.chats({q:query(),...(project() && {project_id:project()}),...(before && {before})});
      if (ticket!==revision) return;
      if (before && page.more && page.chats.at(-1)?.id===before) {
        setError('以前の仕事を取得できませんでした。');
        return;
      }
      setExtra(previous=>before ? {...page,chats:[...previous?.chats??[],...page.chats]} : page);
    } catch (e) {
      if (ticket===revision) setError(message(e));
    } finally {
      if (ticket===revision) {setBusy(false);pending=false;}
    }
  }
  createEffect(()=>[query(),project(),store(),screen().online,retry()] as const, ([q,id,work,online])=>{
    setExtra();
    setError('');
    pending=false;
    const search=!!work && online && !!(q || id);
    setBusy(search);
    const timer=search ? window.setTimeout(()=>void load(),q?240:0) : undefined;
    return ()=>{++revision;clearTimeout(timer);};
  });
  const rows=createMemo(()=>{
    const live=new Map(store()?.chats().map(row=>[row.id,row]));
    const result=filtered() ? new Map<string,ChatRow>() : new Map(live);
    for (const row of extra()?.chats??[]) {
      const current=live.get(row.id);
      result.set(row.id,current && Date.parse(current.updated_at)>=Date.parse(row.updated_at) ? current : row);
    }
    return Array.from(result.values(),row=>workRow(row,store()?.paused()));
  });
  return {rows,busy,error,more,next:()=>load((extra()?.chats??store()?.chats())?.at(-1)?.id)};
}

export function Start(props:{visit:Visit; character:()=>void; people:()=>void; ordinary:()=>void; online:boolean}) {
  let trigger!:HTMLButtonElement;
  const [open,setOpen]=createSignal(false);
  function Menu() {
    let panel!:HTMLDialogElement;
    const buttons=()=>Array.from(panel.querySelectorAll<HTMLButtonElement>('button:enabled'));
    onSettled(()=>{
      const close=showDropdown(panel,trigger,'bottom',{width:'min(15rem,92vw)'});
      buttons()[0]?.focus();
      return close;
    });
    return <dialog ref={panel} aria-label="新しいチャット" class={css.menu} onCancel={()=>setOpen(false)}
      onClick={()=>setOpen(false)} onKeyDown={e=>{
        if (e.isComposing || e.keyCode===229) return;
        const items=buttons();
        const index=items.indexOf(document.activeElement as HTMLButtonElement);
        if (e.key==='ArrowDown' || e.key==='ArrowUp') {
          e.preventDefault();
          items[(index+(e.key==='ArrowDown'?1:-1)+items.length)%items.length]?.focus();
        } else if (e.key==='Tab') {setOpen(false);trigger.focus();}
      }}>
      <button onClick={props.ordinary}>新しいチャット</button>
      {/* edition:personal begin personal */}
      <button onClick={()=>props.visit('work','new')}>頼む</button>
      <button onClick={()=>props.visit('desk')}>AoiDots と話す</button>
      <button onClick={props.character}>キャラクターと話す</button>
      {/* edition:personal end personal */}
      <button disabled={!props.online} onClick={props.people}>人を選んで会話を作る</button>
    </dialog>;
  }
  return <>
    <button ref={trigger} class="icon" aria-expanded={open()?'true':'false'} aria-haspopup="dialog"
      title="新しいチャット" aria-label="新しいチャット" onClick={()=>setOpen(v=>!v)}><Icon name="add"/></button>
    <Show when={open()}><Menu/></Show>
  </>;
}

function rowStateMark(row:HistoryRow, paused?:boolean):{state:MarkState; label:string}|undefined {
  if (row.work) {
    if (row.work.asks > 0) return {state:'asking', label:'返事がいる'};
    return {state:markOf(row.work,paused), label:word(row.work,paused)};
  }
  if (row.section==='chat') {
    if (row.state==='needs_attention') return {state:'asking', label:'要確認'};
    if (row.state==='working') return {state:'running', label:'処理中'};
    if (row.state==='ready') return {state:'done', label:'準備完了'};
  }
  return undefined;
}

export function Summary(props:{row:HistoryRow; title:string; now:number; paused?:boolean|undefined}) {
  const members=()=>props.row.work?.members??[];
  const snippet=()=>props.row.snippet || (props.row.section==='desk' ? 'AoiDots と話す' : '');
  const stateMark=()=>rowStateMark(props.row,props.paused);
  return <span class={css.summary}>
    <span class={css.title}>
      <Show when={stateMark()}>{mark=>
        <span class={css.state} data-state={mark().state} role="img" aria-label={mark().label} title={mark().label}>
          <StateMark state={mark().state}/>
        </span>
      }</Show>
      <Show when={props.row.group}><GroupFaces session={props.row.session}/></Show>
      <Show when={unreadIn(props.row.session)} fallback={<Show when={props.row.unread}><i role="img" aria-label="未読"/></Show>}>
        {count=><b role="img" aria-label={'未読 '+count()+'件'}>{count()}</b>}
      </Show>
      <Show when={props.row.pin}><span role="img" aria-label="ピン留め中"><Glyph icon="pin"/></span></Show>
      <span id={'history-title-'+props.row.id} title={props.title}>{props.title}</span>
    </span>
    <span class={css.line}>
      <Show when={props.row.section==='chat' && (props.row.snippet || props.row.state==='needs_attention') && props.row.status}><span>{props.row.status}</span></Show>
      <span title={snippet()}>{snippet()}</span>
      <Show when={props.row.activity}>{at=>
        <time title={chatStamp.format(at())}>{chatTime(at(),props.now)}</time>}
      </Show>
      <Show when={props.row.section==='desk'}><ProviderLogo id="routing-profile"/></Show>
      <Show when={members().length}><Faces members={members()}/></Show>
    </span>
  </span>;
}
