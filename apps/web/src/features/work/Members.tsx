import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { message, type ScreenProps } from '../../platform';
import { showDropdown, showModal } from '../../shell/layers';
import { Changes, isChange, Result } from './Messages';
import { Dialog } from '../../shell/Tools';
import { modelLabel } from '../modelAvailability';
import type { ChatMember, Schema } from './api';
import { decisionEditor, Decisions } from './Decisions';
import { Did } from './Did';
import { Graph } from './Graph';
import { displayName, Face, Faces, memberMark, memberState } from './Face';
import { startsAt } from './Time';
import { side } from './Side';
import { StateMark, Status, stopped } from './Status';
import type { Work } from './store';
import { Entrance } from './overview/Beside';
import type { View } from './overview/view';
import css from './Members.module.css';

type Thread=ReturnType<Work['chat']>;
type Context={screen:ScreenProps;chat:Thread};
const states={waiting:'待っています', running:'作業中', ready:'準備中', resting:'休んでいる', stopped:'停止中'};
function name(m:ChatMember) { return displayName(m.handle,m.label); }
function ordered(chat:Thread) {
  const rank=(m:ChatMember)=>m.lead?0:m.state==='running'?1:2;
  return [...chat.members()].sort((a,b)=>rank(a)-rank(b));
}
function activity(m:ChatMember) {
  if (m.state==='waiting' && m.waits_until) return startsAt(m.waits_until);
  return memberMark(m)==='failed' ? memberState(m) : m.doing || states[m.state];
}

function Replacement(props:{work:Work;member:ChatMember;busy:boolean;save:(patch:Schema['MemberPatch'])=>void;cancel:()=>void}) {
  const [choices,setChoices]=createSignal<Schema['ChatChoices']>();
  const [assignee,setAssignee]=createSignal('');
  const [model,setModel]=createSignal('');
  const [error,setError]=createSignal('');
  async function load() {
    setError('');
    try {
      const list=await props.work.api.choices();
      setAssignee(list.members.find(row=>row.disabled_by && row.id===(props.member.assignee??props.member.wanted_model))?.id??'');
      setModel(list.models.find(row=>row.disabled_by && row.id===props.member.wanted_model)?.id??'');
      setChoices(list);
    } catch(reason){setError(message(reason));}
  }
  onSettled(()=>{void load();});
  const members=createMemo(()=>choices()?.members.filter(row=>!row.disabled_by || row.id===assignee())??[]);
  const models=createMemo(()=>choices()?.models.filter(row=>!row.disabled_by || row.id===model())??[]);
  const option=(row:Schema['MemberChoice'])=><option value={row.id} disabled={!!row.off || !!row.disabled_by} selected={!!row.disabled_by}>
    {modelLabel(row.label,row.disabled_by)}{row.disabled_by?'':row.off?'・'+row.off:row.back_at?'・'+startsAt(row.back_at):''}
  </option>;
  return <div class={css.replace}>
    <Show when={error()}><div role="alert">{error()}<button onClick={load}>再試行</button></div></Show>
    <Show when={choices()} fallback={!error() && <span role="status">候補を読んでいます…</span>}>
      <select aria-label="次の担当" disabled={props.busy} onChange={ev=>setAssignee(ev.currentTarget.value)}>
        <option value="">選び直してもらう</option>
        <For each={members()}>{option}</For>
      </select>
      <Show when={models().length}>
        <select aria-label="次のモデル" disabled={props.busy} onChange={ev=>setModel(ev.currentTarget.value)}>
          <option value="">モデルを任せる</option>
          <For each={models()}>{option}</For>
        </select>
      </Show>
      <div class={css.actions}>
        <button onClick={()=>props.cancel()}>やめる</button>
        <button class="outline" disabled={props.busy || members().some(row=>row.disabled_by) || models().some(row=>row.disabled_by)}
          onClick={()=>props.save({assignee:assignee(),model:model()||null})}>交代する</button>
      </div>
    </Show>
  </div>;
}

function Person(props:Context & {member:ChatMember;anchor:HTMLElement;close:()=>void; dismiss?:()=>void; sheet?:boolean; replace?:boolean}) {
  const work=untrack(()=>props.screen.work!);
  const m=()=>props.member;
  const id=untrack(()=>props.chat.detail()!.id);
  const [action,setAction]=createSignal<'stop'|'replace'|undefined>(()=>props.replace?'replace':undefined);
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const disabled=()=>busy() || !props.screen.online;
  let pending=false;
  function closePreview() {
    props.close();
    props.anchor.focus({preventScroll:true});
    props.dismiss?.();
  }
  async function change(patch:Schema['MemberPatch']|'continue') {
    if (pending || disabled()) return;
    pending=true;
    setError('');
    setBusy(true);
    try {
      if (patch==='continue') {
        await props.chat.send({text:'続けてください。',to:[m().id]});
      } else {
        await work.api.member(id,m().id,patch);
        await props.chat.reload();
      }
      props.close();
      props.anchor.focus({preventScroll:true});
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy(false);}
  }
  const position=untrack(()=>props.sheet?{}:{anchor:props.anchor});
  return <Dialog name={name(m())+(m().lead?'・責任者':'')} {...position} close={props.close}>
    <div class={css.person}>
      <strong class={css.activity} data-state={m().state}><StateMark state={memberMark(m())}/>{activity(m())}</strong>
      <Show when={m().purpose}><div>受け持ち　{m().purpose}</div></Show>
      <Show when={m().kind==='aoidots' && m().model}><div>モデル　{m().model}</div></Show>
      <Show when={m().named || m().chosen_by}><div>{m().named?'名指し':'選ばれた理由'}　{m().chosen_by}</div></Show>
      <For each={m().passed_over}>{p=><small>{p.name} を見送った理由　{p.reason}</small>}</For>
      <Show when={m().folder}><div>フォルダ　{m().folder}</div></Show>
      <Show when={m().branch}><div>枝　{m().branch}</div></Show>
      <Show when={m().error}><div role="alert">{m().error}</div></Show>
      <Show when={error()}><div role="alert">{error()}</div></Show>
      <Show when={!action()}>
        <div class={css.actions}>
          <Show when={m().state==='resting' || m().state==='stopped'}
            fallback={<button disabled={disabled()} onClick={()=>change({state:'resting'})}>休ませる</button>}>
            <button disabled={disabled()} onClick={()=>change('continue')}>続ける</button>
          </Show>
          <Show when={m().state!=='stopped'}><button disabled={disabled()} onClick={()=>setAction('stop')}>止める</button></Show>
          <button disabled={disabled()} onClick={()=>setAction('replace')}>替える</button>
          <Show when={!m().lead}><button disabled={disabled()} onClick={()=>change({lead:true})}>責任者にする</button></Show>
        </div>
      </Show>
      <Show when={action()==='replace'}>
        <Replacement work={work} member={m()} busy={disabled()} save={change} cancel={()=>setAction(undefined)}/>
      </Show>
      <Show when={action()==='stop'}>
        <div class={css.actions}><button onClick={()=>setAction(undefined)}>やめる</button>
          <button class={css.danger} disabled={disabled()} onClick={()=>change({state:'stopped'})}>この担当を止める</button>
        </div>
      </Show>
      <div class={css.actions}>
        <strong>担当の記録</strong>
        <button onClick={()=>{
          closePreview();
          side.open('member',m().id);
        }}>したことをすべて見る<Icon name="arrow"/></button>
      </div>
      <Did screen={props.screen} chatId={id} memberId={m().id} closePreview={closePreview}/>
    </div>
  </Dialog>;
}

export function Waiting(props:Context) {
  const row=()=>props.chat.detail();
  const paused=()=>row()?.status==='queued' && (props.screen.work?.paused() ?? row()?.paused);
  const waiting=()=>props.chat.members().filter(m=>m.state==='waiting');
  return <div class={css.waiting} role="status">
    <For each={waiting()} keyed={m=>m.id}>{m=>{
      const [anchor,setAnchor]=createSignal<HTMLButtonElement>();
      return <div>
        {m().error || row()?.error || name(m())+' の空きを待っています。'}
        <Show when={!paused() && m().waits_until}>{at=> <span> {startsAt(at())}再試行します。</span>}</Show>
        <button aria-haspopup="dialog" disabled={!props.screen.online} onClick={e=>setAnchor(e.currentTarget)}>ほかの担当に替える</button>
        <Show when={anchor()}>{button=>
          <Person screen={props.screen} chat={props.chat} member={m()} anchor={button()} replace close={()=>setAnchor(undefined)}/>
        }</Show>
      </div>;
    }}</For>
    <Show when={!paused() && !waiting().length && !row()?.asks_open?.length && ['queued','failed','blocked'].includes(row()?.status??'')}>
      {row()?.error || (row()?.status==='queued'?'担当の順番待ち':row()?.line)}
    </Show>
  </div>;
}

function People(props:Context & {sheet?:boolean; close:()=>void}) {
  const [selected,setSelected]=createSignal<{id:string;anchor:HTMLElement}>();
  const members=createMemo(()=>ordered(props.chat));
  const member=(id:string)=>members().find(m=>m.id===id)!;
  return <>
    <div class={css.people} role="group" aria-label="担当" onKeyDown={ev=>{
      if (ev.isComposing || !['ArrowLeft','ArrowRight','ArrowDown','ArrowUp','Home','End'].includes(ev.key)) return;
      const buttons=Array.from(ev.currentTarget.querySelectorAll('button'));
      const i=buttons.indexOf(ev.target as HTMLButtonElement);
      if (i<0) return;
      ev.preventDefault();
      buttons[ev.key==='Home'?0:ev.key==='End'?buttons.length-1:
        (i+buttons.length+(ev.key==='ArrowLeft' || ev.key==='ArrowUp'?-1:1))%buttons.length]?.focus();
    }}>
      <For each={members().map(m=>m.id)} fallback={<small>担当を選んでいます…</small>}>{id=>{
        const m=()=>member(id);
        return <button aria-haspopup="dialog" aria-expanded={selected()?.id===id?'true':'false'}
          title={[name(m()),m().lead && '責任者',m().purpose,activity(m())].filter(Boolean).join('・')}
          aria-label={[name(m()),m().lead && '責任者',activity(m())].filter(Boolean).join('・')}
          onClick={ev=>setSelected(selected()?.id===id?undefined:{id,anchor:ev.currentTarget})}>
          <Face member={m()}/>
          <span class={css.identity}>
            <span><strong>{name(m())}</strong>
              <Show when={m().lead}><span role="img" aria-label="責任者" title="責任者"><Icon name="flag"/></span></Show>
            </span>
            <Show when={m().purpose}><small>{m().purpose}</small></Show>
          </span>
          <span class={css.activity} data-state={m().state}><Show when={m().doing || m().state==='waiting' && m().waits_until}><span>{activity(m())}</span></Show>
            <StateMark state={memberMark(m())} title={memberState(m())}/></span>
        </button>;
      }}</For>
    </div>
    <Show when={selected()} keyed>{chosen=><Show when={member(chosen.id)}>{current=>
      <Person screen={props.screen} chat={props.chat} member={current()} anchor={chosen.anchor} sheet={!!props.sheet} dismiss={props.close} close={()=>setSelected(undefined)}/>
    }</Show>}</Show>
  </>;
}

export function Members(props:Context & {openList?:(()=>void)|undefined; view:View}) {
  const work=untrack(()=>props.screen.work!);
  const editor=decisionEditor();
  const row=()=>props.chat.detail()!;
  const [title,setTitle]=createSignal<string>();
  const [stop,setStop]=createSignal(false);
  const [roster,setRoster]=createSignal<HTMLElement>();
  const [graph,setGraph]=createSignal<string>();
  const [compact,setCompact]=createSignal(false);
  const [more,setMore]=createSignal(false);
  let band!:HTMLElement, menu!:HTMLButtonElement, graphButton!:HTMLButtonElement;
  createEffect(()=>!compact() && !row().decisions?.length && title()===undefined,empty=>{
    if (empty) editor.bind(menu);
  });
  onSettled(()=>{
    if (typeof ResizeObserver==='undefined') return;
    const observer=new ResizeObserver(([entry])=>{
      if (!entry?.contentRect.width) return; // Hidden while the overview stands in its place.
      const next=entry.contentRect.width<610;
      if (next!==compact()) {setCompact(next);setMore(false);setRoster(undefined);}
    });
    // The compact layout changes the band height. Watch the stable conversation pane.
    observer.observe(band.parentElement!);
    return ()=>observer.disconnect();
  });
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const disabled=()=>busy() || !props.screen.online;
  const ended=()=>stopped(row()) || ['done','cancelled','failed'].includes(row().status);
  let titleButton!:HTMLButtonElement, input!:HTMLInputElement;
  let pending=false;
  function cancel() {
    setTitle(undefined);
    setError('');
    onSettled(()=>titleButton.focus());
  }
  async function change(action:'title'|'again'|'stop') {
    if (pending || disabled()) return;
    const id=row().id;
    const value=title()?.trim();
    if (action==='title' && (!value || value===row().title)) return cancel();
    pending=true;
    setBusy(true);
    setError('');
    try {
      const chat=action==='title'?await work.api.patch(id,{title:value!}):await work.api[action](id);
      work.apply({type:'chat.changed',chat});
      if (action==='title') cancel();
      setStop(false);
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy(false);}
  }
  function editTitle() {
    setMore(false);
    editor.setOpen(false);
    setTitle(row().title);
    onSettled(()=>{input.focus();input.select();});
  }
  function controls() {
    return <Show when={ended()} fallback={<button disabled={disabled()} onClick={()=>{
      setMore(false);editor.setOpen(false);setStop(true);setError('');
    }}>全員を止める</button>}>
      <button disabled={disabled()} onClick={()=>{setMore(false);editor.setOpen(false);void change('again');}}>続ける</button>
    </Show>;
  }
  function decisions() {
    return <Decisions editor={editor} chat={props.chat} work={work} online={props.screen.online}/>;
  }
  function Details() {
    let dialog!:HTMLDialogElement;
    const sheet=untrack(compact);
    function close() {
      if (sheet) editor.close();
      else {setMore(false);menu.focus({preventScroll:true});}
    }
    const initial=untrack(side.current);
    createEffect(side.current,item=>{if (item && item!==initial) close();});
    onSettled(()=>{
      if (!sheet) {
        const simple=!row().made?.length && !row().branch && !row().task_id && !row().project_id && !row().origin_id && !row().folder;
        const remove=showDropdown(dialog,menu,'bottom',simple?{width:'9rem'}:undefined);
        dialog.querySelector('button')?.focus();
        return remove;
      }
      showModal(dialog,'drawer');
      return ()=>dialog.close();
    });
    return <dialog ref={dialog} class={css.details} data-sheet={sheet?'yes':'no'} aria-label="チャットの詳細"
      onCancel={e=>{e.preventDefault();close();}}>
      <Show when={sheet}>
        <div class={css.actions}>
          <strong>{row().title}</strong>
          <button class="icon" aria-label="閉じる" onClick={close}><Icon name="close"/></button>
        </div>
        <People screen={props.screen} chat={props.chat} sheet close={close}/>
        <strong>決まったこと</strong>
        {decisions()}
      </Show>
      <Show when={!sheet && !row().decisions?.length}>
        <button onClick={()=>{close();editor.edit({text:''});}}>決まったことを追加</button>
      </Show>
      <Show when={row().made?.length}>
        <strong>作った物</strong>
        <Changes items={row().made??[]} onOpen={close}/>
        <For each={row().made?.filter(m=>!isChange(m))}>{item=><Result id={item.id} work={work} chat={props.chat} onOpen={close}/>}</For>
      </Show>
      <Show when={row().branch}>{name=><small>作業中の枝　{name()}</small>}</Show>
      <Show when={row().task_id}>{task=><button onClick={()=>{
        close();side.open('task',task(),{kind:'task',task_id:task(),label:row().title});
      }}><Icon name="tasks"/>タスクを開く</button>}</Show>
      <Show when={row().project_id}>{project=><button onClick={()=>{
        close();props.screen.navigate('projects',project());
      }}><Icon name="projects"/>プロジェクトを開く</button>}</Show>
      <Show when={row().origin_id}>{origin=><button onClick={()=>{
        close();
        if (['desk','desk_mention'].includes(row().source)) props.screen.navigate('desk');
        else props.screen.navigate('chat',origin());
      }}><Icon name="conversations"/>元の会話を開く</button>}</Show>
      <Show when={row().folder}>{folder=>props.screen.user?.role!=='admin' ? <span>{folder()}</span> : <button title={folder()} onClick={()=>{
        close();props.screen.navigate('files',folder(),'host');
      }}><Icon name="projects"/>フォルダを開く</button>}</Show>
      <div class={css.actions}>
        <Show when={sheet}><button onClick={editTitle}>題名を変更</button></Show>
        {controls()}
      </div>
    </dialog>;
  }
  return <Show when={props.chat.detail()}>
    <header ref={band} class={css.band}>
      <div class={css.bar}>
        <Show when={props.openList}><button class="icon" title="一覧を開く" aria-label="一覧を開く" onClick={()=>props.openList?.()}><Icon name={compact()?'back':'panel'}/></button></Show>
        <Show when={title()!==undefined} fallback={
          <Show when={compact()} fallback={<>
            <button ref={titleButton} class={css.title} title={row().title} aria-label={'題名を変更　'+row().title} onClick={editTitle}><span>{row().title}</span></button>
            <Status row={row()} paused={work.paused()}/>
            <Faces members={ordered(props.chat)} expanded={!!roster()} open={anchor=>setRoster(current=>current?undefined:anchor)}/>
            <Show when={row().decisions?.length}>
              <button ref={editor.bind} class={css.decide} aria-expanded={editor.open()?'true':'false'} onClick={()=>editor.setOpen(v=>!v)}>
                決まったこと {row().decisions?.length}<Icon name="chevron"/>
              </button>
            </Show>
            <button ref={menu} class={css.more} title="チャットの詳細" aria-label={row().made?.length?'作った物とチャットの詳細':'チャットの詳細'} aria-haspopup="dialog"
              aria-expanded={more()?'true':'false'} onClick={()=>setMore(v=>!v)}><Show when={row().made?.length}>作った物</Show><Icon name="more"/></button>
          </>}>
            <button ref={el=>{titleButton=el;editor.bind(el);}} class={css.mobile} aria-haspopup="dialog"
              aria-expanded={editor.open()?'true':'false'} onClick={()=>editor.setOpen(true)}>
              <span>{row().title}</span>
              <Status row={row()} paused={work.paused()}/>
              <Faces members={ordered(props.chat)} expanded={editor.open()} open={()=>editor.setOpen(true)}/>
              <Icon name="chevron"/>
            </button>
          </Show>}>
          <div class={css.edit}>
            <input ref={input} aria-label="題名" maxlength={255} value={title()} readonly={busy()}
              onInput={ev=>setTitle(ev.currentTarget.value)} onKeyDown={ev=>{
                if (ev.isComposing || ev.keyCode===229) return;
                if (ev.key==='Enter') {ev.preventDefault();if (title()?.trim()) void change('title');}
                if (ev.key==='Escape' && !busy()) {ev.preventDefault();cancel();}
              }}/>
            <button class="icon" aria-label="題名を保存" disabled={disabled() || !title()?.trim()} onClick={()=>change('title')}><Icon name="check"/></button>
            <button class="icon" aria-label="変更をやめる" disabled={busy()} onClick={cancel}><Icon name="close"/></button>
          </div>
        </Show>
        <button ref={graphButton} type="button" class="icon" title="担当のグラフ" aria-label="担当のグラフ"
          aria-haspopup="dialog" onClick={()=>setGraph(row().id)}><Icon name="jobs"/></button>
        <Entrance view={props.view}/>
      </div>
      <Show when={graph()===row().id}>
        <Graph screen={props.screen} chat={props.chat} close={()=>{
          setGraph(undefined);
          onSettled(()=>graphButton.focus({preventScroll:true}));
        }}/>
      </Show>
      <Show when={roster()}>{anchor=>
        <Dialog name="担当" anchor={anchor()} close={()=>setRoster(undefined)}>
          <People screen={props.screen} chat={props.chat} close={()=>setRoster(undefined)}/>
        </Dialog>}
      </Show>
      <Show when={compact()?editor.open():more()}><Details/></Show>
      <Show when={stop() && !ended()}>
        <Dialog name="全員を止めますか？" close={()=>{setStop(false);setError('');}}>
          <div class={css.person}>
            <div>{row().title}</div>
            <Show when={error()}><div role="alert">{error()}</div></Show>
            <div class={css.actions}>
              <button onClick={()=>setStop(false)}>やめる</button>
              <button class={css.danger} disabled={disabled()} onClick={()=>change('stop')}>全員を止める</button>
            </div>
          </div>
        </Dialog>
      </Show>
      <Show when={error() && !stop()}><div role="alert">{error()}</div></Show>
      <Show when={!compact() && editor.open()}>{decisions()}</Show>
    </header>
  </Show>;
}
