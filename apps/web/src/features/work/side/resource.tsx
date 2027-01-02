import { createEffect, Show, type ParentProps } from 'solid-js';
import type { JSX } from '@solidjs/web';
import type { ScreenProps } from '../../../platform';
import { useLoad } from '../../tasks/data';
import type { Schema } from '../api';
import { pointAt } from '../point';
import { Failed } from '../Failed';
import { Skeleton } from '../Skeleton';
import { Empty } from '../Empty';
import { clip } from './resourcePoint';
import css from './resource.module.css';

export function Resource<T>(props:{
  screen:ScreenProps; id:string; quote?:string|null|undefined;
  load:(id:string,signal:AbortSignal)=>Promise<T>; children:(data:T)=>JSX.Element;
}) {
  const query=useLoad<T>(()=>props.id,(id,signal)=>props.load(id,signal));
  createEffect(()=>props.screen.online,online=>{if (online) query.reload();},{defer:true});
  return <>
    <Show when={!props.id}><Empty>参照先がありません。</Empty></Show>
    <Show when={props.quote}><details class={css.quote}>
      <summary>指した時の内容</summary>{props.quote}
    </details></Show>
    <Show when={!props.screen.online}><p role="status" class={css.note}>オフライン</p></Show>
    <Show when={query.busy()}><Skeleton/></Show>
    <Show when={query.error()}><Failed reason={query.error()} retry={query.reload}/></Show>
    <Show when={query.data()} keyed>{data=>props.children(data)}</Show>
  </>;
}

export function Item(props:ParentProps<{target:Schema['DocRef']|Schema['TaskRef']; title?:boolean}>) {
  let content!:HTMLDivElement;
  let button!:HTMLButtonElement;
  function select(anchor:Element) {
    const selection=window.getSelection();
    const range=selection?.rangeCount && !selection.isCollapsed ? selection.getRangeAt(0) : null;
    const text=range && content.contains(range.commonAncestorContainer) && range.toString();
    button.focus({preventScroll:true});
    pointAt({...props.target,quote:clip(text || props.target.quote || props.target.label)},{anchor});
  }
  function move(event:KeyboardEvent) {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const step=event.key==='ArrowDown' ? 1 : event.key==='ArrowUp' ? -1 : 0;
    if (!step) return;
    const buttons=button.closest('aside')?.querySelectorAll<HTMLButtonElement>('[data-point-row]');
    if (!buttons) return;
    event.preventDefault();
    buttons[Array.from(buttons).indexOf(button)+step]?.focus();
  }
  return <div class={css.item} data-title={props.title}>
    <div class={css.content} ref={content} onClick={e=>{
      if (!(e.target as Element).closest('a, button, summary')) select(content);
    }}>{props.children}</div>
    <button ref={button} type="button" data-point-row="" onKeyDown={move} aria-label={clip(props.target.label,60)+'を指す'}
      onMouseDown={event=>event.preventDefault()} onClick={event=>select(event.currentTarget)}>指す</button>
  </div>;
}
