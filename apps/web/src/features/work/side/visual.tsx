import { Undo } from './Undo';
import { createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../../Icon';
import { ApiError, message } from '../../../platform';
import type { Made, Ref, WorkApi } from '../api';
import { Empty } from '../Empty';
import { Failed } from '../Failed';
import type { SideProps } from '../Side';
import { Skeleton } from '../Skeleton';
import { createVersions } from './versions';
import css from './visual.module.css';

export type View = {made:Made; api:WorkApi; target:Ref|undefined; versions:JSX.Element; seen:()=>void};

type VisualProps=SideProps & {children:(view:View)=>JSX.Element};

export function Visual(props:VisualProps) {
  return <Show when={props.id} fallback={<Show when={props.target} keyed fallback={<Empty>表示するものがありません。</Empty>}>{target=>
    <div class={css.quote}>
      <Show when={target.kind==='screen' && target.source}><code>{target.kind==='screen' && target.source}</code></Show>
      <p>{target.quote || target.label}</p>
    </div>
  }</Show>}><Versions {...props}/></Show>;
}

function Versions(props:VisualProps) {
  const list=untrack(()=>createVersions(props));
  const at=()=>list.versions().findIndex(v=>v.id===list.selected()?.id);
  let select!:HTMLSelectElement;
  function switchTo(id:string) {
    list.select(id);
    requestAnimationFrame(()=>{select.focus({preventScroll:true});});
  }
  const seen=new Set<string>();
  return <>
    <Show when={props.target?.quote}>{quote=>
      <details class={css.note}><summary>指した時の内容</summary>{quote()}</details>
    }</Show>
    <Show when={list.error()}><Failed reason={list.error()} retry={list.reload}/></Show>
    <Show when={list.selected()?.id} keyed fallback={<Show when={list.loading()}><Skeleton/></Show>}>{id=>{
      const made=untrack(list.selected)!;
      const versions=<Show when={list.versions().length>1}>
        <div class={css.versions}>
          <button title="前の版" aria-label="前の版" disabled={at()+1>=list.versions().length}
            onClick={()=>switchTo(list.versions()[at()+1]!.id)}><Icon name="chevronLeft"/></button>
          <select ref={select} aria-label="版" value={id} onChange={e=>switchTo(e.currentTarget.value)}>
            <For each={list.versions()}>{item=><option value={item.id}>第{item.version}版</option>}</For>
          </select>
          <button title="次の版" aria-label="次の版" disabled={at()<=0}
            onClick={()=>switchTo(list.versions()[at()-1]!.id)}><Icon name="chevronRight"/></button>
        </div>
      </Show>;
      function markSeen() {
        if (seen.has(id) || made.seen || !props.screen.online) return;
        seen.add(id);
        void list.api.seen(id).catch(()=>seen.delete(id));
      }
      return <>
        <Show when={list.stale() && !list.error()}>
          <div class={css.note} role="status">{props.screen.online?'新しい版があります。':'オフラインです。'}</div>
        </Show>
        <Undo item={list.selected()!} screen={props.screen}/>
        {props.children({made,api:list.api,target:id===props.id?props.target:undefined,versions,seen:markSeen})}
      </>;
    }}</Show>
  </>;
}

export function createAsset(view:View, html=false) {
  const [asset,setAsset]=createSignal('');
  const [error,setError]=createSignal('');
  const [loading,setLoading]=createSignal(true);
  let objectUrl='', busy=false, disposed=false;
  async function load() {
    if (busy) return;
    busy=true;
    setLoading(true);
    setError('');
    setAsset('');
    try {
      const response=await view.api.content(view.made.id,html && view.made.mime?.startsWith('image/') ? {path:'index.html'} : {});
      if (html) {
        const markup=await response.text();
        if (!markup.trim()) throw new ApiError(422,'保存した画面が空です。');
        if (!disposed) setAsset(markup);
      } else {
        const blob=await response.blob();
        if (!blob.size) throw new ApiError(422,'保存した画像が空です。');
        if (disposed) return;
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl=URL.createObjectURL(blob);
        setAsset(objectUrl);
      }
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      busy=false;
      if (!disposed) setLoading(false);
    }
  }
  onSettled(()=>{
    void load();
    const online=()=>{if (error()) void load();};
    window.addEventListener('online',online);
    return ()=>{
      window.removeEventListener('online',online);
      disposed=true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  });
  return {asset,error,setError,loading,load};
}
