import { Show } from 'solid-js';
import type { EditorView } from '@codemirror/view';
import type { Doc } from '../../docs/model';
import type { Entry } from '../../files/locations';
import type { Task } from '../../tasks/model';
import type { Schema } from '../api';
import { pointAt, pointEnabled } from '../point';

export function clip(text:string, length=8000) {
  return text.length<=length ? text : text.slice(0,length-1).replace(/[\uD800-\uDBFF]$/,'')+'…';
}

export function docRef(doc:Doc):Schema['DocRef'] {
  const label=doc.title || '空の段落';
  const content=doc.body_json?.format==='doc_block' && doc.body_json.content;
  return {kind:'doc',node_id:doc.id,label:clip(label,300),
    quote:clip([label,typeof content==='string' && content,doc.description].filter(Boolean).join('\n'))};
}

export function taskRef(task:Task & {description?:string|null}):Schema['TaskRef'] {
  return {kind:'task',task_id:task.id,label:clip(task.title,300),
    quote:clip([task.title,task.description].filter(Boolean).join('\n'))};
}

export function fileRef(path:string,view:EditorView):Schema['FileRef'] {
  const {doc,selection}=view.state;
  const {from,to,empty}=selection.main;
  const first=doc.lineAt(from);
  const end=doc.lineAt(empty ? from : to-1).number;
  const label=path.split('/').pop()+':'+first.number+(end===first.number?'':'–'+end);
  const text=empty ? first.text : doc.sliceString(from,Math.min(from+8001,to));
  return {kind:'file',path,line:first.number,end,label:clip(label,300),quote:clip(text || '（空行）')};
}

export function fileAction(add:(key:string,label:string,run:()=>void)=>void,item:Entry,path:string,anchor:{x:number;y:number}) {
  if (!pointEnabled()) return;
  add('Q','直す・聞く',()=>pointAt({
    kind:'file',path,label:clip(item.name,300),quote:clip([path,item.modified,item.snippet].filter(Boolean).join('\n')),
  },{anchor}));
}

export function PointAction(props:{
  target:()=>Schema['DocRef']|Schema['TaskRef']|Schema['FileRef']|undefined;
  close?:()=>void; disabled?:boolean; shortcut?:string;
}) {
  return <Show when={pointEnabled()}>
    <button type="button" data-key={props.shortcut} disabled={props.disabled} onClick={event=>{
      const target=props.target();
      if (!target) return;
      const anchor=event.currentTarget.getBoundingClientRect();
      props.close?.();
      pointAt(target,{anchor});
    }}>直す・聞く<Show when={props.shortcut}><kbd>{props.shortcut}</kbd></Show></button>
  </Show>;
}
