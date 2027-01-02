import { Show } from 'solid-js';
import { side } from './Side';
import { refId, refNames, type Ref } from './refs';
import { routeUrl } from '../../shell/routes';
import { isPicture } from '../chat/Files';
import { createMediaUrl } from '../files/locations';
import type { Schema } from './api';
import css from './work.module.css';

export function openRef(target:Ref) {
  if (target.kind==='link') {
    if (/^https?:\/\//i.test(target.url)) window.open(target.url,'_blank','noopener,noreferrer');
  } else if (target.kind==='message') location.assign(routeUrl('work',target.chat_id,target.message_id));
  else side.open(target.kind==='screen'?'page':target.kind,refId(target),target);
}
export function RefChip(props:{target:Ref; onOpen?:(ref:Ref)=>void; onRemove?:()=>void}) {
  return <span class={css.chip}>
    <button title={props.target.label} onClick={()=> (props.onOpen??openRef)(props.target)}>
      <small>{refNames[props.target.kind]}</small><span>{props.target.label}</span>
    </button>
    <Show when={props.onRemove}><button aria-label={props.target.label+'を外す'} onClick={()=>props.onRemove?.()}>×</button></Show>
  </span>;
}

/** 保存済みの添付。画像は絵で見せ、押すとファイルを開く。 */
export function StoredFile(props:{file:Schema['AoidotsAttachment']; onRemove?:()=>void}) {
  const target=()=>({kind:'file',label:props.file.name,path:props.file.path}) as const;
  const picture=createMediaUrl(()=>isPicture(props.file.name,props.file.mime_type)
    ? {endpoint:'/api/explorer/image-thumbnail',params:new URLSearchParams({path:props.file.path,size:'640'}).toString()} : undefined);
  return <Show when={picture.url()} fallback={<RefChip target={target()} {...(props.onRemove && {onRemove:props.onRemove})}/>}>{src=>
    <span class={css.picture} title={props.file.name}>
      <button aria-label={props.file.name+'を開く'} onClick={()=>openRef(target())}><img alt={props.file.name} src={src()}/></button>
      <Show when={props.onRemove}><button class={css.pictureOff} aria-label={props.file.name+'を外す'} onClick={()=>props.onRemove?.()}>×</button></Show>
    </span>}
  </Show>;
}
