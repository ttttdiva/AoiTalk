import { createSignal, Errored, lazy, Loading, onSettled, Show } from 'solid-js';
import { Skeleton } from './Skeleton';
import { Failed } from './Failed';
import type { ScreenProps } from '../../platform';
import type { Ref } from './api';

const Panel=lazy(()=>import('./SidePanel'));
export const names = {diff:'差分',page:'画面',doc:'Docs',file:'ファイル',task:'タスク',image:'画像',member:'担当'};
export type SideKind = keyof typeof names;
export type Item = {kind:SideKind; id:string; target?:Ref};
export type SideProps = Item & {screen:ScreenProps; close:()=>void};
const [current,setCurrent] = createSignal<Item>();
let origin:HTMLElement|undefined;
let owner:string|undefined;

function restore() {
  const params = new URLSearchParams(location.hash.split('?')[1]);
  const kind=params.get('side') as SideKind;
  if (!kind || !Object.hasOwn(names,kind)) {
    setCurrent(undefined);
    origin?.focus({preventScroll:true});
    origin=undefined;
    return;
  }
  const target = history.state?.pointOwner===owner ? history.state?.pointed as Ref|undefined : undefined;
  const file=history.state?.pointOwner===owner ? history.state?.fileId : undefined;
  setCurrent({kind,id:kind==='file' ? file??'' : params.get('item')??'',...(target && {target})});
}
function address(kind?:SideKind,id?:string) {
  const [base,search] = location.hash.split('?');
  const params = new URLSearchParams(search);
  params.delete('side'); params.delete('item');
  if (kind) params.set('side',kind);
  if (id && kind!=='file') params.set('item',id);
  return location.pathname+location.search+(base || (params.size?'#':''))+(params.size?'?'+params:'');
}
function close() {
  if (!current()) return;
  if (history.state?.workSide) { setCurrent(undefined);history.back(); }
  else {history.replaceState(history.state,'',address());restore();}
}
export const side = {
  current,close,restore,
  open(kind:SideKind,id:string,target?:Ref) {
    if (!current() && document.activeElement instanceof HTMLElement) origin=document.activeElement;
    const state = {...history.state,pointOwner:owner,pointed:target,fileId:kind==='file'?id:undefined,workSide:history.state?.workSide || !current()};
    if (current()) history.replaceState(state,'',address(kind,id));
    else history.pushState(state,'',address(kind,id));
    restore();
  },
};

export function Side(props:{screen:ScreenProps}) {
  onSettled(()=>{
    owner=props.screen.user?.id;
    restore();
    const escape = (e:KeyboardEvent)=>{
      if (e.key==='Escape' && !e.isComposing && !e.defaultPrevented && !document.querySelector('dialog[open]')) close();
    };
    window.addEventListener('popstate',restore);
    window.addEventListener('keydown',escape);
    return ()=>{window.removeEventListener('popstate',restore);window.removeEventListener('keydown',escape);setCurrent(undefined);origin=undefined;owner=undefined;};
  });
  return <Show when={current()}>{item=>
    <Errored fallback={(_,reset)=><Failed reason="資料を開けませんでした。" retry={reset}/>}>
      <Loading fallback={<Skeleton/>}><Panel item={item()} screen={props.screen}/></Loading>
    </Errored>
  }</Show>;
}
