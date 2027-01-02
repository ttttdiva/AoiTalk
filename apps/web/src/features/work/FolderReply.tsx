import { createUniqueId, Show } from 'solid-js';
import { createFolderCheck, FolderInput } from './FolderInput';
import css from './FolderReply.module.css';

export function FolderReply(props:{
  online:boolean; disabled:boolean; value:string; change:(path:string)=>void; send:()=>void;
}) {
  const id=createUniqueId();
  const check=createFolderCheck(()=>props.value,()=>props.online);
  const ready=()=>props.online && !props.disabled && !check.busy() && !!check.data() && !check.error();
  return <div class={css.reply} onKeyDown={e=>{
    if ((e.target as HTMLElement).id!==id || e.key!=='Enter' || !(e.ctrlKey || e.metaKey) || e.isComposing || e.keyCode===229) return;
    e.preventDefault();
    if (!e.repeat && ready()) props.send();
  }}>
    <label for={id}>新しい作業フォルダ</label>
    <FolderInput id={id} value={props.value} change={props.change} online={props.online}
      disabled={props.disabled} invalid={!!check.error()}/>
    <button class="primary" disabled={!ready()} aria-keyshortcuts="Control+Enter Meta+Enter" onClick={()=>props.send()}>
      {props.disabled?'変更中…':'ここで続ける'}
    </button>
    <Show when={!props.online || check.busy()}>
      <small role="status">{props.online?'フォルダを確認中…':'オフライン'}</small>
    </Show>
    <Show when={check.error()}>{error=><small role="alert">{error()}
      <button onClick={check.reload}>再試行</button>
    </small>}</Show>
  </div>;
}
