import { EditorState } from '@codemirror/state';
import { EditorView, lineNumbers } from '@codemirror/view';
import { createSignal, onSettled, Show } from 'solid-js';
import { message } from '../../../platform';
import { createTextEditor } from '../../../shell/textEditor';
import type { Made, WorkApi } from '../api';
import { Failed } from '../Failed';
import { pointAt } from '../point';
import { Skeleton } from '../Skeleton';
import type { FileChange } from './diffLines';
import { fileRef } from './resourcePoint';
import css from './diff.module.css';

// Beyond Git's patch budget, inspect either immutable blob with a virtualised editor.
export default function Full(props:{file:FileChange;api:WorkApi;current:Made;prior:Made|undefined}) {
  let host!:HTMLDivElement;
  let view:EditorView|undefined;
  let disposed=false, pending=false;
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const [old,setOld]=createSignal(false);
  async function load(before:boolean) {
    if (pending) return;
    pending=true;setBusy(true);setOld(before);setError('');
    view?.destroy();view=undefined;
    try {
      const id=before && props.prior ? props.prior.id : props.current.id;
      const response=await props.api.content(id,{path:before ? props.file.old_path??props.file.path : props.file.path,
        side:before && !props.prior ? 'old' : 'new'});
      const text=await response.text();
      if (disposed) return;
      view=createTextEditor(host,text,'ファイルの内容',[
        EditorState.readOnly.of(true),EditorView.editable.of(false),lineNumbers(),
        EditorView.contentAttributes.of({tabindex:'0','aria-readonly':'true'}),
        EditorView.domEventHandlers({keydown:event=>{
          if (event.isComposing || event.key!=='Enter') return false;
          if (!event.repeat) point();
          return true;
        }}),
      ]);
    } catch (e) {setError(message(e));}
    finally {pending=false;setBusy(false);}
  }
  function point() {
    if (!view) return;
    const ref=fileRef(props.file.path,view);
    pointAt({...ref,kind:'diff',made_id:props.current.id,side:old()?'old':'new',line:ref.line!,
      label:((old()?'変更前 ':'')+ref.label).slice(0,300)},{anchor:host});
  }
  onSettled(()=>{void load(props.file.change==='deleted');return ()=>{disposed=true;view?.destroy();};});
  return <>
    <div class={css.tools}>
      <Show when={props.file.change!=='added'}><button disabled={busy() || old()} onClick={()=>void load(true)}>変更前</button></Show>
      <Show when={props.file.change!=='deleted'}><button disabled={busy() || !old()} onClick={()=>void load(false)}>変更後</button></Show>
      <button disabled={busy() || !!error()} onClick={point}>選択箇所を指す</button>
    </div>
    <Show when={error()}><Failed reason={error()} retry={()=>void load(old())}/></Show>
    <Show when={busy()}><Skeleton/></Show>
    <div class={css.editor} ref={host}/>
  </>;
}
