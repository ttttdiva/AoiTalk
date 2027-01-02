import { createSignal, For, onSettled, Show } from 'solid-js';
import { trackDropdown } from '../../shell/layers';
import { ProviderLogo, providerBrand } from '../chat/RouteIdentity';
import { speaker } from './rules';
import { StateMark, type MarkState } from './Status';
import type { Schema } from './api';
import css from './work.module.css';

type Member=Schema['ChatFace'] & { model?: string | null };
const labels = {running:'動いている',ready:'準備中',resting:'休み',waiting:'空き待ち',stopped:'止めた'};
/** 待っている間の error は待つ理由。続きの予定が無い時だけ失敗と見る。 */
const broken = (member:Member) => 'error' in member && !!member.error && (member.state==='resting' || member.state==='stopped');
/** 担当の状態の印と、マウスを載せた時の言葉。 */
export const memberMark = (member:Member):MarkState => broken(member)?'failed':member.state;
export const memberState = (member:Member) => broken(member)?'失敗':labels[member.state];

export function displayName(handle:string, label?:string|null,by?:string) {
  return speaker(handle==='担当'?handle:label || handle,by).replace(/^ClaudeCode(?=\d*$)/,'Claude Code');
}

export function MemberLogo(props:{handle:string; logo?:string|undefined}) {
  const id=()=>{
    if (props.logo && providerBrand(props.logo)) return props.logo;
    const handle=props.handle.replace(/\d+$/,'').replace(/\s/g,'');
    if (handle==='AoiDots') return 'routing-profile';
    if (handle==='Claude') return 'claude-cli';
    if (handle==='Gemini(Web版)') return 'gemini';
    // edition:personal begin personal
    if (handle==='GPTdots') return 'gpt-dots';
    // edition:personal end personal
    return handle;
  };
  return <Show when={providerBrand(id())} fallback={<span aria-hidden="true">{Array.from(props.handle)[0] || '担'}</span>}>
    <ProviderLogo id={id()}/>
  </Show>;
}

export function Face(props:{member:Member}) {
  const label=()=>displayName(props.member.handle,props.member.label)+'・'+memberState(props.member);
  return <span class={css.face} role="img" aria-label={label()} data-state={broken(props.member)?'stopped':props.member.state}>
    <MemberLogo handle={props.member.handle} logo={props.member.logo}/>
    <i aria-hidden="true" data-motion={props.member.state==='running'?'spin':undefined}/>
  </span>;
}

export function Faces(props:{members:readonly Member[]; expanded?:boolean; open?:(anchor:HTMLElement)=>void}) {
  let anchor!:HTMLSpanElement;
  const [view,setView]=createSignal<'hover'|'pinned'>();
  function toggle() {
    if (props.open) {
      setView(undefined);
      props.open(anchor);
    } else setView(view()==='pinned'?undefined:'pinned');
  }
  function Roster() {
    let panel!:HTMLSpanElement;
    onSettled(()=>{
      const lifetime=new AbortController();
      const {signal}=lifetime;
      if (panel.showPopover) {panel.popover='manual';panel.showPopover();}
      trackDropdown(panel,anchor,'bottom',signal);
      const outside=(ev:Event)=>{
        if (ev.target instanceof Node && !anchor.contains(ev.target) && !panel.contains(ev.target)) setView(undefined);
      };
      document.addEventListener('pointerdown',outside,{capture:true,signal});
      document.addEventListener('focusin',outside,{signal});
      document.addEventListener('keydown',ev=>{
        if (ev.key==='Escape' && !ev.isComposing) {
          ev.stopPropagation();
          ev.preventDefault();
          if (panel.contains(document.activeElement)) anchor.focus({preventScroll:true});
          setView(undefined);
        }
      },{capture:true,signal});
      return ()=>lifetime.abort();
    });
    return <span ref={panel} class={css.roster} role="list" aria-label="担当者一覧"
      tabindex={view()==='pinned'?0:-1} onPointerDown={ev=>ev.stopPropagation()}
      onKeyDown={ev=>ev.stopPropagation()} onClick={ev=>{ev.preventDefault();ev.stopPropagation();}}>
      <For each={props.members} keyed={false}>{m=>{
        const name=()=>displayName(m().handle,m().label);
        const model=()=>('model' in m() && m().model) ? m().model! : '';
        const extra=()=>model() && model()!==name() ? model() : (m().handle==='AoiDots' || m().handle==='担当') && !model() ? '担当未割当' : '';
        return <span role="listitem">
          <Face member={m()}/><span>{name()}<Show when={extra()}>・{extra()}</Show></span><StateMark state={memberMark(m())} title={memberState(m())}/>
        </span>;
      }}</For>
    </span>;
  }
  return <Show when={props.members.length}>
    <span ref={anchor} class={css.faces} role="button" tabindex="0"
      aria-label={'担当を表示（'+props.members.length+'人）'} aria-haspopup={props.open?'dialog':undefined}
      aria-expanded={props.expanded || view()?'true':'false'}
      onPointerMove={ev=>{if (ev.pointerType==='mouse' && !props.expanded && !view()) setView('hover');}}
      onPointerLeave={()=>{if (view()==='hover') setView(undefined);}}
      onPointerDown={ev=>ev.stopPropagation()} onContextMenu={ev=>{ev.preventDefault();ev.stopPropagation();}}
      onClick={ev=>{ev.preventDefault();ev.stopPropagation();toggle();}}
      onKeyDown={ev=>{
        if (!ev.isComposing && (ev.key==='Enter' || ev.key===' ')) {
          ev.preventDefault();ev.stopPropagation();
          if (!ev.repeat) toggle();
        }
      }}>
      <For each={props.members.slice(0,3)} keyed={false}>{m=><Face member={m()}/>}</For>
      <Show when={props.members.length>3}>+{props.members.length-3}</Show>
    </span>
    <Show when={view()}><Roster/></Show>
  </Show>;
}
