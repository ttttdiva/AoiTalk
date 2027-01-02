import { createMemo, Errored, For, lazy, Loading, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import type { ScreenProps } from '../../platform';
import { moveNavigationFocus } from '../../shell/navigationFocus';
import { PanelSplit } from '../../shell/PanelSplit';
import { Failed } from './Failed';
import { refId } from './refs';
import { names, side, type Item, type SideKind } from './Side';
import { Skeleton } from './Skeleton';
import css from './Side.module.css';

const panels={
  diff:lazy(()=>import('./side/Diff')),
  page:lazy(()=>import('./side/Page')),
  doc:lazy(()=>import('./side/Doc')),
  file:lazy(()=>import('./side/File')),
  image:lazy(()=>import('./side/Image')),
  task:lazy(()=>import('./side/Task')),
  member:lazy(()=>import('./Did')),
};
const order:SideKind[]=['diff','page','doc','file','task','member'];
const group=(item:Item)=>item.kind==='image'?'file':item.kind;

export default function SidePanel(props:{item:Item;screen:ScreenProps}) {
  let nav!:HTMLElement;
  const active=()=>group(props.item);
  const changes=createMemo(()=>{
    const {route,work}=props.screen;
    if (route.section!=='work' || !route.id || !work) return [];
    return work.chat(route.id).detail()?.made?.filter(m=>m.kind==='file' || m.kind==='diff')??[];
  });
  const tabs=createMemo(()=>{
    const items=new Map<SideKind,Item>();
    const {route,work}=props.screen;
    const chat=route.section==='work' && route.id && work?.chat(route.id);
    if (chat) {
      const detail=chat.detail();
      if (detail?.task_id) items.set('task',{kind:'task',id:detail.task_id});
      for (const made of detail?.made??[]) {
        if (made.kind==='link') continue;
        const item={kind:made.kind==='screen'?'page' as const:made.kind,id:made.node_id||made.id};
        if (!items.has(group(item))) items.set(group(item),item);
      }
      const messages=chat.messages();
      for (let index=messages.length-1;index>=0 && items.size<5;--index) {
        for (const target of messages[index]!.refs??[]) {
          if (target.kind==='link' || target.kind==='message') continue;
          const id=refId(target);
          const item={kind:target.kind==='screen'?'page' as const:target.kind,id,target};
          if (id && !items.has(group(item))) items.set(group(item),item);
        }
      }
    }
    items.set(active(),props.item);
    return items;
  });
  function open(kind:SideKind) {
    const item=tabs().get(kind);
    if (item && kind!==active()) side.open(item.kind,item.id,item.target);
  }
  onSettled(()=>nav.querySelector<HTMLButtonElement>('[aria-pressed=true]')?.focus());
  return <>
    <PanelSplit class={css.divider} edge="start" storageKey="aoitalk:panel-width:work" label="資料の幅"
      variable="--work-width" min={300} initial={460} max={1100} reserve={400}/>
    <aside class={css.side} aria-label={names[props.item.kind]}>
      <header class={css.header}>
        <nav ref={nav} aria-label="資料の切り替え"
          onKeyDown={e=>moveNavigationFocus(e,Array.from(nav.querySelectorAll('button')),true)}>
          <For each={order.filter(kind=>tabs().has(kind))}>{kind=>
            <button aria-pressed={kind===active()?'true':'false'} onClick={()=>open(kind)}>{names[kind]}</button>}
          </For>
        </nav>
        <button class={css.close} aria-label="資料を閉じる" title="閉じる" onClick={side.close}><Icon name="close"/></button>
      </header>
      <Show when={changes().length>1 && changes().some(m=>m.id===props.item.id)}>
        <div class={css.changes} aria-label="変更したファイル">
          <For each={changes()} keyed={m=>m.id}>{m=>
            <button aria-current={m().id===props.item.id?'true':undefined} disabled={m().id===props.item.id}
              onClick={()=>side.open(m().kind==='diff'?'diff':'file',m().id)}>
              <span>{m().path || m().title}</span>
              <Show when={m().added!=null}>+{m().added} −{m().removed??0}</Show>
            </button>}
          </For>
        </div>
      </Show>
      <Show when={props.item} keyed>{item=>{
        const Content=panels[item.kind];
        return <Errored fallback={(_,reset)=><Failed reason="資料を開けませんでした。" retry={reset}/>}>
          <Loading fallback={<Skeleton/>}><Content {...item} screen={props.screen} close={side.close}/></Loading>
        </Errored>;
      }}</Show>
    </aside>
  </>;
}
