import { createMemo, Show } from 'solid-js';
import { api, json } from '../../platform';
import { ComboBox, type ComboOption } from '../../shell/ComboBox';
import { createQuery } from '../operations/async';
import type { Project } from '../tasks/model';
import type { Schema } from './api';
import css from './FolderInput.module.css';

const url='/api/aoidots/chats/folders';

export function validateFolder(folder:string,signal:AbortSignal) {
  return api<Schema['ChatFolder']>(url,{...json('POST',{folder}),signal});
}

export function createFolderCheck(value:()=>string,online:()=>boolean) {
  return createQuery(()=>online() && value().trim() || undefined,async(folder,signal)=>{
    await new Promise<void>(resolve=>{
      const timer=setTimeout(resolve,250);
      signal.addEventListener('abort',()=>{clearTimeout(timer);resolve();},{once:true});
    });
    if (!signal.aborted) return validateFolder(folder,signal);
  });
}

export function FolderInput(props:{
  id:string; value:string; change:(path:string)=>void; online:boolean; disabled:boolean;
  projects?:readonly Project[]; invalid?:boolean;
}) {
  const choices=createQuery<Schema['ChatFolders']>(()=>props.online?url:undefined);
  const own=createQuery<{projects:Project[]}>(()=>props.online && !props.projects?'/api/projects':undefined);
  const options=createMemo<ComboOption[]>(()=>{
    const data=choices.data();
    const recent=(data?.recent??[]).map(path=>({
      label:path.split(/[\\/]/).filter(Boolean).at(-1) || path, detail:path, value:path, group:'最近使ったフォルダ',
    }));
    const projects=(props.projects??own.data()?.projects??[]).flatMap(project=>{
      const path=data?.projects?.[project.id];
      return path && !project.deleted_at && project.is_participating!==false?
        [{label:project.name, detail:path, value:path, group:'プロジェクト'}]:[];
    });
    return [...recent,...projects];
  });
  return <div class={css.field}>
    <input id={props.id} value={props.value} placeholder="パスを入力" disabled={props.disabled}
      aria-invalid={props.invalid?'true':undefined} title={props.value} autocomplete="off"
      maxlength={1000} onInput={e=>props.change(e.currentTarget.value)}/>
    <ComboBox label="フォルダを選ぶ" placeholder="選ぶ" value="" options={options()}
      disabled={props.disabled || !props.online || choices.busy() || own.busy()} change={props.change}/>
    <Show when={choices.busy() || own.busy()}><small role="status">フォルダを読み込み中…</small></Show>
    <Show when={choices.error() || own.error()}>{error=><small role="alert">{error()}
      <button type="button" onClick={()=>choices.error()?choices.reload():own.reload()}>再試行</button>
    </small>}</Show>
  </div>;
}
