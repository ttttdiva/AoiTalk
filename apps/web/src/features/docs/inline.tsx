import { createSignal } from 'solid-js';
import type { ScreenProps } from '../../platform';
import type { OpenPage } from './navigation';

export interface FindMarks {
  path:string[];
  hits:{id:string|null;start:number;length:number}[];
  index:number;
}

interface Session {
  following:(after:()=>void)=>void;
  current:()=>string|undefined;
  focus:()=>void;
}

export function createLines(screen:ScreenProps, open:OpenPage, pageId:()=>string,openPanel:OpenPage, panelId:()=>string, openTag:(id:string,tag:import('./model').Tag)=>void) {
  const [expanded,setExpanded]=createSignal(new Set<string>());
  const [source,setMarks]=createSignal<{read:()=>FindMarks|undefined}>();
  const marks=()=>source()?.read();
  let session:Session|undefined;
  function connect(value:Session) {
    session=value;
    return ()=>{if(session===value) session=undefined;};
  }
  function following(after:()=>void) {
    if (session) session.following(after);
    else after();
  }
  function expand(id:string,value:boolean) {
    setExpanded(old=>{const next=new Set(old);if(value)next.add(id);else next.delete(id);return next;});
  }
  return {marks,setMarks,open,pageId,openPanel,panelId,openTag,user:()=>screen.user,task:(id:string)=>screen.navigate('tasks',id),guard:screen.registerGuard,expanded,expand,connect,
    following,focus:()=>session?.focus(),current:()=>session?.current(),clear:()=>setExpanded(new Set<string>())};
}

export type Lines=ReturnType<typeof createLines>;
