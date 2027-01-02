import { createEffect, createMemo, createSignal, createUniqueId, For, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../Icon';
import { trackDropdown } from './layers';
import styles from './ComboBox.module.css';

export type ComboOption = {
  value:string;
  label:string;
  group?:string | undefined;
  detail?:string | undefined;
  color?:string | undefined;
  icon?:'projects'|'apps'|'filter';
  alwaysMatch?:boolean;
};

const fold = (s:string) => s.normalize('NFKC').trim().toLocaleLowerCase();

export function ComboBox(props:{
  label:string;
  value:string;
  options:readonly ComboOption[];
  change:(value:string)=>void;
  disabled?:boolean;
  placeholder?:string;
  name?:string;
  showLabel?:boolean;
  class?:string | undefined;
  searchLabel?:string;
  searchPlaceholder?:string;
  queryBusy?:boolean;
  queryError?:string;
  onQueryChange?:(query:string)=>void;
  control?: {
    open:boolean;
    toggle:(open:boolean)=>void;
    anchor?:HTMLElement | undefined;
    busy:boolean;
    error:string;
    retry:()=>void;
    shortcut:string;
  };
}) {
  let trigger!:HTMLButtonElement, panel!:HTMLDivElement, search!:HTMLInputElement;
  const id=createUniqueId();
  const [localOpen,setLocalOpen]=createSignal(false);
  const searchable = () => !!props.onQueryChange || props.options.length > 1 ||
    !!props.control && (props.options.length === 0 || props.control.busy || !!props.control.error);
  const open=()=>props.control ? props.control.open && searchable() : localOpen();
  const anchor=()=>props.control?.anchor ?? trigger;
  function setOpen(value:boolean) {
    if (props.control) {
      if (props.control.open!==value) props.control.toggle(value);
    } else setLocalOpen(value);
  }
  const [mounted,setMounted]=createSignal(false);
  const [query,setQuery]=createSignal('');
  const selected=createMemo(()=>props.options.find(row=>row.value===props.value));
  const matches=createMemo(()=>{
    const terms=fold(query()).split(/\s+/);
    if(!terms[0])return props.options;
    return props.options.filter(row=>{
      if(row.alwaysMatch)return true;
      const text=fold([row.group,row.label,row.detail].join(' '));
      return terms.every(term=>text.includes(term));
    });
  });
  const [index,setIndex]=createSignal(()=>{
    const rows=matches();
    return query() ? 0 : Math.max(0,rows.findIndex(row=>row.value===props.value));
  });
  const optionId=(i:number)=>id+'-item-'+i;
  function close(restore=true) {
    setOpen(false);
    if(restore && !props.control && props.options.length<=1 && selected()) {
      onSettled(()=>document.getElementById(id+'-trigger')?.focus({preventScroll:true}));
    } else if(restore && anchor().isConnected)anchor().focus({preventScroll:true});
  }
  function pick(item:ComboOption) {
    if(!open() || props.disabled || trigger.matches(':disabled') || !props.options.some(option=>option.value===item.value))return;
    close();
    if(props.control || item.value!==props.value) {
      trigger.dispatchEvent(new Event('change',{bubbles:true}));
      props.change(item.value);
    }
  }
  function reveal() {
    document.getElementById(optionId(index()))?.scrollIntoView?.({block:'nearest'});
  }
  function keys(e:KeyboardEvent) {
    if(e.isComposing || e.keyCode===229 || e.defaultPrevented)return;
    if(e.key==='Tab' && !props.control?.error){close();return;}
    if(e.target!==search && e.key!=='Escape')return;
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();return;}
    if(e.ctrlKey || e.metaKey || e.altKey || e.shiftKey)return;
    const rows=matches();
    if(!['ArrowDown','ArrowUp','Home','End','Enter'].includes(e.key))return;
    e.preventDefault();
    e.stopPropagation();
    const row=rows[index()];
    if(e.key==='Enter') { if(row && !e.repeat)pick(row); return; }
    if(!rows.length)return;
    setIndex(e.key==='Home'?0:e.key==='End'?rows.length-1:
      (index()+(e.key==='ArrowUp'?-1:1)+rows.length)%rows.length);
  }
  createEffect(()=>props.control?.open && !searchable(), fixed=>{
    if (!fixed) return;
    setOpen(false);
    onSettled(()=>document.getElementById(id+'-trigger')?.focus({preventScroll:true}));
  });
  createEffect(()=>open() && !props.disabled, visible=>{
    if(!visible) {
      if(untrack(()=>props.control))setQuery('');
      if(panel?.isConnected && untrack(mounted)) {
        panel.hidePopover?.();
        // Keep the contents in place only while the native popover finishes closing.
        const leaving=panel.getAnimations?.() ?? [];
        if(leaving.length) {
          void Promise.allSettled(leaving.map(animation=>animation.finished)).then(()=>{
            if(panel.isConnected && !open())setMounted(false);
          });
        } else setMounted(false);
      }
      untrack(()=>setOpen(false));
      return;
    }
    if(untrack(()=>props.control))setMounted(true);
    const controller=new AbortController();
    const {signal}=controller;
    onSettled(()=>{
      if(signal.aborted || !panel.isConnected)return;
      if (panel.showPopover) {
        panel.popover='manual';
        panel.showPopover();
      }
      const size=()=>{
        const rect=anchor().getBoundingClientRect();
        panel.style.width=Math.min(innerWidth-16,Math.max(264,rect.width))+'px';
        panel.style.maxHeight=Math.min(360,Math.max(rect.top,innerHeight-rect.bottom)-14)+'px';
      };
      size();
      window.addEventListener('resize',size,{signal});
      const observer=typeof ResizeObserver==='undefined'?null:new ResizeObserver(size);
      observer?.observe(anchor());
      signal.addEventListener('abort',()=>observer?.disconnect(),{once:true});
      trackDropdown(panel,anchor(),'bottom',signal);
      search.focus({preventScroll:true});
      reveal();
    });
    const outside=(e:Event)=>{
      if(e.target instanceof Node && !panel.contains(e.target) && !anchor().contains(e.target))close(false);
    };
    document.addEventListener('pointerdown',outside,{signal,capture:true});
    document.addEventListener('focusin',outside,{signal,capture:true});
    return ()=>controller.abort();
  });
  createEffect(()=>open() && [index(),matches()] as const,active=>{if(active)onSettled(reveal);});
  function show(term='') {
    if(props.disabled || trigger.matches(':disabled'))return;
    if (!searchable()) return;
    setQuery(term);
    setMounted(true);
    setOpen(true);
  }
  return <>
    <Show when={props.name}><input type="hidden" name={props.name} value={props.value} disabled={props.disabled}/></Show>
    <Show when={props.showLabel}><label for={id+'-trigger'}>{props.label}</label></Show>
    <Show when={open() || searchable() || !selected()}
      fallback={<span class={props.class} tabindex="-1" id={id+'-trigger'} aria-label={props.label}>{selected()?.label ?? props.placeholder ?? props.label}</span>}>
    <button ref={trigger} type="button" id={id+'-trigger'} value={props.value} class={[styles.trigger,props.class]} disabled={props.disabled || (!searchable() && props.options.length===0)}
      aria-keyshortcuts={props.control?.shortcut} aria-label={props.label} title={[selected()?.group,selected()?.detail,selected()?.label].filter(Boolean).join(' / ') || props.label}
      aria-expanded={open()?'true':'false'} aria-haspopup={searchable()?'listbox':undefined} aria-controls={open()?id:undefined}
      aria-describedby={id+'-value'}
      onClick={()=>{
        if (!searchable() && props.options.length===1) {
          trigger.dispatchEvent(new Event('change',{bubbles:true}));
          props.change(props.options[0]!.value);
        } else if (open()) close(); else show();
      }} onKeyDown={e=>{
        if(e.isComposing || e.keyCode===229 || e.ctrlKey || e.metaKey || e.altKey)return;
        if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();show();}
        else if(e.key.length===1 && e.key!==' ' && e.key!=='/' && e.key!=='?'){e.preventDefault();show(e.key);}
      }}>
      <Show when={selected()?.icon}>{icon=><span class={styles.mark} style={{color:selected()?.color}}><Icon name={icon()}/></span>}</Show>
      <span id={id+'-value'}>{!searchable() && props.options.length===1?props.options[0]?.label:selected()?.label ?? props.placeholder ?? props.label}</span>
      <Show when={searchable()}><Icon name="chevron"/></Show>
    </button>
    </Show>
    <div class={styles.popup} ref={panel} data-combo-popup="" onKeyDown={keys}
      onClick={event=>event.stopPropagation()}
      data-open={open()?'yes':'no'} inert={!open()} aria-hidden={open()?'false':'true'}>
      <Show when={mounted()}>
        <div class={styles.search}>
          <Icon name="search"/>
          <input ref={search} role="combobox" aria-label={props.searchLabel ?? props.label+'を検索'} autocomplete="off"
            aria-controls={id} aria-autocomplete="list" aria-expanded="true"
            aria-activedescendant={matches()[index()]?optionId(index()):undefined}
            placeholder={props.searchPlaceholder ?? '名前で検索…'} value={query()} onInput={e=>{e.stopPropagation();setQuery(e.currentTarget.value);props.onQueryChange?.(e.currentTarget.value);}}
            onChange={e=>e.stopPropagation()}/>
        </div>
        <Show when={props.control?.error}><div role="alert" class={styles.problem}>
          {props.control?.error}<button onClick={()=>{search.focus();props.control?.retry();}}>再試行</button>
        </div></Show>
        <Show when={props.queryError}><div role="alert" class={styles.problem}>{props.queryError}</div></Show>
        <div class={styles.results} id={id} role="listbox" aria-label={props.label+'の候補'}>
          <For each={matches()} fallback={<Show when={!props.control?.error && !props.queryError}><p role="status">{props.control?.busy || props.queryBusy?'読み込み中…':'一致する項目がありません'}</p></Show>}>{(row,i)=>
            <>
              <Show when={row.group && row.group!==matches()[i()-1]?.group}>
                <div class={styles.group} role="presentation">{row.group}</div>
              </Show>
              <div id={optionId(i())} role="option" aria-selected={row.value===props.value?'true':'false'}
                class={styles.option} data-active={index()===i()?'yes':undefined}
                aria-label={[row.label,row.detail,row.group].filter(Boolean).join(' · ')}
                title={[row.group,row.detail,row.label].filter(Boolean).join(' / ')}
                onMouseDown={e=>e.preventDefault()} onClick={()=>pick(row)}>
                <Show when={row.icon}>{icon=><span class={styles.mark} style={{color:row.color}}><Icon name={icon()}/></span>}</Show>
                <span>{row.label}<Show when={row.detail}><small>{row.detail}</small></Show></span>
                <Show when={row.value===props.value}><Icon name="check"/></Show>
              </div>
            </>
          }</For>
        </div>
      </Show>
    </div>
  </>;
}
