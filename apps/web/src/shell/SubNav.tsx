import { For, Show, createEffect } from 'solid-js';
import type { Route } from '../platform';
import { moveNavigationFocus } from './navigationFocus';
import { routeTitle } from './routes';
import css from './shell.module.css';

type Tab = [section:string, title?:string];
const groups:Record<string,Tab[]> = {
  tasks:[['tasks','一覧'],['calendar'],['projects'],['reports']],
  docs:[['docs','項目'],['memories','記憶'],['meeting'],['clip']],
  files:[['files'],['photos'],['made']],
};

export function groupFor(route:Route) {
  if (['chat','desk','work','board'].includes(route.section)) return 'chat';
  if (['personal-agent','work-settings'].includes(route.section)) return 'settings';
  if (['personal','characters','model-lab','opportunities','sns','automation-settings'].includes(route.section)) return 'apps';
  if (route.section==='confirm') return 'today';
  return Object.keys(groups).find(group=>groups[group]!.some(([section])=>section===route.section)) ?? route.section;
}

/** Task-like screens can show a whole space or every space. The others work in one project. */
export const hasRanges = (section:string) => groups.tasks!.some(([key])=>key===section);

/** Screens under the shared header that shows the space and the project. */
export function hasContext(route:Route) {
  return ['tasks','docs','files'].includes(groupFor(route)) ||
    ['work','chat'].includes(route.section) && route.sub!=='companion-window';
}

export function hasTabs(route:Route) { return groupFor(route)!=='docs' && !!groups[groupFor(route)]; }

export function SubNav(props:{route:Route; visible:(key:string)=>boolean;
  href:(key:string)=>string; navigate:(key:string)=>void}) {
  let nav!:HTMLElement;
  const tabs = () => !hasTabs(props.route) ? [] : groups[groupFor(props.route)]?.filter(([key])=>props.visible(key))??[];
  const selected = (key:string) => {
    if (props.route.section==='files' && ['photos','albums'].includes(props.route.sub??'')) return key==='photos';
    return key===props.route.section;
  };
  createEffect(()=>props.route,()=>{nav?.querySelector('[aria-current]')?.scrollIntoView?.({block:'nearest',inline:'nearest'});});
  return <Show when={tabs().length>1}>
    <nav ref={nav} onKeyDown={e=>moveNavigationFocus(e,Array.from(nav.querySelectorAll('a')),true)} class={css.subnav} aria-label={routeTitle(groupFor(props.route))+'の切り替え'}>
      <For each={tabs()}>{([key,title])=>
        <a href={props.href(key)} aria-current={selected(key)?'page':undefined} onClick={event=>{
          if (event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
          event.preventDefault();
          props.navigate(key);
        }}>{title??routeTitle(key)}</a>}
      </For>
    </nav>
  </Show>;
}