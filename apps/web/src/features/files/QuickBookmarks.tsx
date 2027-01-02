import { createSignal, For, onSettled, Show } from 'solid-js';
import { message } from '../../platform';
import { presentLayer } from '../../shell/layerMotion';
import { bookmarkTree, isFolder, type Bookmark } from './LocationsMenu';
import { Glyph } from './Controls';
import css from './files.module.css';

type Level = { id:string; anchor?:HTMLButtonElement; name:string };
const initial = (name:string) => Array.from(name.trim().normalize('NFKC'))[0]?.toUpperCase() ?? '';

export function QuickBookmarks(props:{
  initial?: Bookmark[] | undefined;
  load:(signal:AbortSignal)=>Promise<Bookmark[]>;
  execute:(item:Bookmark,signal:AbortSignal)=>Promise<void>;
  dismiss:()=>void;
}) {
  let surface!:HTMLDialogElement;
  const [levels,setLevels]=createSignal<Level[]>([{id:'',name:'ブックマーク'}]);
  const [tree,setTree]=createSignal(bookmarkTree(props.initial ?? []));
  const [loading,setLoading]=createSignal(!props.initial);
  const [error,setError]=createSignal('');
  const controller=new AbortController();
  let pending=false;
  let hover:number|undefined;
  const menus=()=>Array.from(surface.querySelectorAll<HTMLElement>('[role=menu]'));
  const buttons=(depth:number)=>Array.from(menus()[depth]?.querySelectorAll<HTMLButtonElement>('button')??[]);
  function place() {
    menus().forEach((menu,i)=>{
      const anchor=levels()[i]?.anchor;
      if (!anchor) return;
      const box=anchor.getBoundingClientRect();
      const x=box.right+menu.offsetWidth<=innerWidth-6 ? box.right : box.left-menu.offsetWidth;
      menu.style.left=Math.min(innerWidth-menu.offsetWidth-6,Math.max(6,x))+'px';
      menu.style.top=Math.max(6,Math.min(innerHeight-menu.offsetHeight-6,box.top-4))+'px';
    });
  }
  function back(depth:number) {
    clearTimeout(hover);
    if (!depth) { props.dismiss(); return; }
    const trigger=levels()[depth]?.anchor;
    setLevels(levels().slice(0,depth));
    trigger?.focus({preventScroll:true});
  }
  function activate(item:Bookmark,depth:number,anchor:HTMLButtonElement,mouse=false) {
    if (pending || controller.signal.aborted) return;
    clearTimeout(hover);
    if (isFolder(item)) {
      const branch=levels().slice(0,depth+1);
      if(branch.some(level=>level.id===item.id))return;
      setLevels([...branch,{id:item.id,name:item.name,anchor}]);
      onSettled(()=>{
        place();
        if (!mouse) (buttons(depth+1)[0]??menus()[depth+1])?.focus({preventScroll:true});
      });
    } else if(mouse) setLevels(levels().slice(0,depth+1));
    else {
      pending=true;
      setError('');
      void props.execute(item,controller.signal).catch(e=>{
        if(!controller.signal.aborted) setError(message(e));
      }).finally(()=>{pending=false;});
    }
  }
  function keys(e:KeyboardEvent) {
    if(e.defaultPrevented || e.isComposing || e.keyCode===229) return;
    e.stopPropagation();
    if (e.altKey||e.metaKey||e.ctrlKey||e.shiftKey) return;
    const depth=Math.max(0,menus().findIndex(menu=>menu.contains(document.activeElement)));
    const rows=buttons(depth), index=rows.findIndex(row=>row===document.activeElement);
    const k=e.key;
    clearTimeout(hover);
    if(k==='Escape'||k==='ArrowLeft'||k==='Backspace') {
      e.preventDefault();
      if(!e.repeat && (depth || k==='Escape'))back(depth);
      return;
    }
    if(!rows.length)return;
    const target=k==='Home'?0:k==='End'?rows.length-1:k==='ArrowUp'?(index<=0?rows.length-1:index-1):
      k==='ArrowDown'?(index+1)%rows.length:-1;
    if(target>=0) {
      e.preventDefault();setLevels(levels().slice(0,depth+1));rows[target]?.focus();return;
    }
    if(k==='ArrowRight'||k==='Enter'||k===' ') {
      e.preventDefault();
      const row=rows[index];
      if(!e.repeat && (k!=='ArrowRight'||row?.hasAttribute('aria-haspopup'))) row?.click();
      return;
    }
    if(Array.from(k).length!==1)return;
    e.preventDefault();
    if(e.repeat)return;
    const matches=rows.filter(row=>row.dataset.initial===initial(k));
    if(matches.length===1) matches[0]!.click();
    else if(matches.length>1) matches[(matches.indexOf(rows[index]!)+1)%matches.length]?.focus();
  }
  onSettled(()=>{
    presentLayer(surface,'modal',controller.signal);
    surface.showModal();
    surface.focus();
    const {signal}=controller;
    window.addEventListener('resize',place,{signal});
    surface.addEventListener('scroll',place,{signal,capture:true});
    buttons(0)[0]?.focus({preventScroll:true});
    void props.load(signal).then(data=>{
      // An unchanged refresh must not steal focus or close a submenu.
      if(signal.aborted || data===props.initial)return;
      clearTimeout(hover);
      const active=document.activeElement;
      const firstLoad=loading();
      const next=bookmarkTree(data);
      const branch=levels();
      const missing=branch.findIndex((level,i)=>i>0 &&
        !next.get(branch[i-1]!.id)?.some(row=>row.id===level.id && tree().get(branch[i-1]!.id)?.includes(row)));
      if(missing>0)setLevels(branch.slice(0,missing));
      setTree(next);
      setLoading(false);
      onSettled(()=>{
        if(firstLoad || !props.initial?.length)buttons(0)[0]?.focus({preventScroll:true});
        else if(!active?.isConnected)menus().at(-1)?.focus({preventScroll:true});
      });
    }).catch(e=>{
      if(signal.aborted)return;
      clearTimeout(hover);
      setLevels(levels().slice(0,1));
      setTree(new Map());
      setLoading(false);
      setError(message(e));
      onSettled(()=>menus()[0]?.focus({preventScroll:true}));
    });
    return ()=>{clearTimeout(hover);controller.abort();surface.close();};
  });
  return <dialog class={css.quick} ref={surface} aria-label="ブックマーククイックランチャー"
    onCancel={e=>{e.preventDefault();back(levels().length-1);}}
    onClick={e=>{if(e.target===surface)props.dismiss();}} onKeyDown={keys}>
    <For each={levels()}>{(level,i)=>
      <div role="menu" tabindex="-1" aria-label={level.name} class={css.quickLevel}>
        <For each={tree().get(level.id)??[]} fallback={
          <Show when={!error()}><small>{loading()?'読み込み中…':'ブックマークはありません'}</small></Show>
        }>{item=>
          <button role="menuitem" data-initial={initial(item.name)}
            aria-haspopup={isFolder(item)?'menu':undefined}
            aria-expanded={isFolder(item)?(levels()[i()+1]?.id===item.id?'true':'false'):undefined}
            aria-label={item.name} title={isFolder(item)?item.name:item.path}
            onPointerEnter={e=>{
              if(e.pointerType!=='mouse')return;
              const anchor=e.currentTarget; clearTimeout(hover);
              hover=window.setTimeout(()=>{anchor.focus({preventScroll:true});activate(item,i(),anchor,true);},140);
            }}
            onPointerLeave={()=>clearTimeout(hover)}
            onClick={e=>activate(item,i(),e.currentTarget)}>
            <span>{item.name}</span><kbd>{initial(item.name)}</kbd>
            <Show when={isFolder(item)}><Glyph name="next" size={14}/></Show>
          </button>}
        </For>
        <Show when={error()&&i()===levels().length-1}><small role="alert">{error()}</small></Show>
      </div>}
    </For>
  </dialog>;
}
