import { createEffect,createSignal,For,onSettled,Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { showContextMenu, showDropdown } from '../../shell/layers';
import css from './AppMenu.module.css';

// checked は選択状態を持つ行。group を付けた行は組から1つを選ぶ。
type Item={label:string;key?:string;run:(trigger:HTMLButtonElement)=>void;checked?:boolean;group?:boolean;disabled?:boolean;danger?:boolean};
export type MenuItem=Item | {head:string};
const ticks=(open:boolean)=>open?'true':'false';
const editableSelector='input, textarea, select, [contenteditable]';

export function AppMenu(props:{title:string;ariaLabel?:string|undefined;items:MenuItem[];context?:boolean;atPointer?:boolean;
  target?:(()=>HTMLElement|undefined)|undefined;disabled?:boolean;
  class?:string|(string|undefined)[]|undefined;wide?:boolean;opened?:()=>void;children?:JSX.Element}) {
  const [open,setOpen]=createSignal(false);
  const [point,setPoint]=createSignal<{x:number;y:number}>();
  const actions=()=>props.items.filter((item):item is Item=>'run' in item);
  const solo=()=>actions().length===1?actions()[0]:undefined;
  let trigger!:HTMLButtonElement;
  let returnTo:HTMLElement|undefined;
  function close(focus=false) {
    setOpen(false);
    setPoint();
    const back=returnTo;
    returnTo=undefined;
    if(focus) {
      if(back && back.isConnected) back.focus({preventScroll:true});
      else if(trigger.isConnected) trigger.focus({preventScroll:true});
    }
  }
  function expand(at?:{x:number;y:number}, origin?:HTMLElement) {
    if(!props.disabled && actions().length>1){
      returnTo=origin;
      setPoint(at);
      props.opened?.();
      setOpen(true);
    }
  }
  onSettled(()=>{
    if(!props.context)return;
    const controller=new AbortController();
    const row=props.target?.() ?? trigger.parentElement;
    if(!row)return;
    const origin=()=>document.activeElement instanceof HTMLElement && row.contains(document.activeElement) ? document.activeElement : trigger;
    row.addEventListener('contextmenu',e=>{
      if(e.defaultPrevented || props.disabled || actions().length<2)return;
      if(e.target instanceof Element && e.target.closest(editableSelector))return;
      e.preventDefault();
      expand(props.atPointer ? {x:e.clientX,y:e.clientY} : undefined, origin());
    },{signal:controller.signal});
    row.addEventListener('keydown',e=>{
      if(e.defaultPrevented || e.isComposing || e.keyCode===229 || props.disabled || actions().length<2)return;
      if(e.target instanceof Element && e.target.closest(editableSelector))return;
      if(e.key==='ContextMenu' || (e.key==='F10' && e.shiftKey)){
        e.preventDefault();
        expand(undefined, origin());
      }
    },{signal:controller.signal});
    return ()=>controller.abort();
  });
  function menu() {
    let panel!:HTMLDialogElement;
    const options=()=>Array.from(panel.querySelectorAll<HTMLElement>('[role^=menuitem]:enabled'));
    let escapeClosing=false;
    onSettled(()=>{
      const at=point();
      if(at) {
        const dismiss=showContextMenu(panel);
        const controller=new AbortController();
        const {signal}=controller;
        panel.style.inset='auto';
        panel.style.margin='0';
        panel.style.left=Math.max(8,Math.min(at.x,innerWidth-panel.offsetWidth-8))+'px';
        panel.style.top=Math.max(8,Math.min(at.y,innerHeight-panel.offsetHeight-8))+'px';
        window.addEventListener('resize',()=>close(),{signal});
        window.addEventListener('scroll',e=>{
          if(!(e.target instanceof Element && panel.contains(e.target))) close();
        },{capture:true,signal});
        document.addEventListener('keydown',e=>{
          if(e.key==='Escape' && !e.isComposing && e.keyCode!==229) escapeClosing=true;
        },{capture:true,signal});
        options()[0]?.focus();
        return ()=>{controller.abort();dismiss();};
      }
      const controller=new AbortController();
      const {signal}=controller;
      document.addEventListener('keydown',e=>{
        if(e.key==='Escape' && !e.isComposing && e.keyCode!==229 && !e.defaultPrevented && panel.open) {
          e.preventDefault();
          e.stopPropagation();
          close(true);
        }
      },{capture:true,signal});
      const cleanup=showDropdown(panel,trigger);
      options()[0]?.focus();
      return ()=>{controller.abort();cleanup();};
    });
    // 開いた後に項目が届いて描き直されても、矢印キーの起点を失わない。
    createEffect(()=>props.items,()=>{
      if(panel.open && !panel.contains(document.activeElement))options()[0]?.focus();
    });
    function key(e:KeyboardEvent) {
      if(e.isComposing || e.keyCode===229 || e.altKey || e.ctrlKey || e.metaKey)return;
      const list=options();
      const index=list.findIndex(el=>el===document.activeElement);
      const match=list.findIndex(el=>el.getAttribute('aria-keyshortcuts')===e.key.toUpperCase());
      if(e.key==='Tab'){close();return;}
      if(match>=0){if(!e.repeat)list[match]?.click();}
      else if(e.key==='Home')list[0]?.focus();
      else if(e.key==='End')list.at(-1)?.focus();
      else if(e.key==='ArrowDown')list[(index+1)%list.length]?.focus();
      else if(e.key==='ArrowUp')list[(index+list.length-1)%list.length]?.focus();
      else return;
      e.preventDefault();e.stopPropagation();
    }
    return <dialog ref={panel} class={[css.menu,props.wide && css.wide]} aria-label={props.title}
      onCancel={e=>{e.preventDefault();const back=escapeClosing;escapeClosing=false;close(back);}} onKeyDown={key}>
      <div role="menu" aria-label={props.title}>
        <For each={props.items}>{item=>
          <Show when={'run' in item ? item : undefined} fallback={<small>{'head' in item && item.head}</small>}>{row=>
            <button role={row().checked===undefined?'menuitem':row().group?'menuitemradio':'menuitemcheckbox'} type="button"
              class={row().danger ? css.danger : undefined}
              aria-checked={row().checked===undefined?undefined:ticks(!!row().checked)} disabled={row().disabled}
              aria-keyshortcuts={row().key} onClick={()=>{
                const run=row().run;
                close(true);if(!props.disabled)run(trigger);
              }}>{row().label}<Show when={row().key}><kbd aria-hidden="true">{row().key}</kbd></Show></button>}
          </Show>}
        </For>
      </div>
    </dialog>;
  }
  return <>
    <button ref={trigger} class={props.class ?? 'outline'} type="button" aria-label={solo()?.label ?? props.ariaLabel ?? props.title} title={solo()?.label ?? props.title}
      hidden={!actions().length} disabled={props.disabled || solo()?.disabled} aria-haspopup={solo()?undefined:'menu'}
      aria-pressed={solo()?.checked===undefined?undefined:ticks(!!solo()?.checked)}
      aria-expanded={solo()?undefined:open()?'true':'false'}
      onKeyDown={e=>{if(e.key==='ArrowDown'){e.preventDefault();expand();}}}
      onClick={()=>{
        const action=solo();
        if (action) action.run(trigger);
        else if (open()) close(); else expand();
      }}>{solo()?.label ?? props.children ?? '操作'}</button>
    <Show when={open()}>{menu()}</Show>
  </>;
}
