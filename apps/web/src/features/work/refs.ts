import type { Route } from '../../platform';
import type { Ref } from './api';
export type { Ref };

export const refNames = {diff:'差分',file:'ファイル',doc:'Docs',task:'タスク',screen:'画面',image:'画像',message:'発言',link:'リンク'};
export function currentRef(route:Route):Ref|undefined {
  const id=route.id;
  if (!id) return;
  if (route.section==='tasks') return {kind:'task',task_id:id,label:'タスク '+id.slice(0,8)};
  if (route.section==='docs') return {kind:'doc',node_id:id,label:'Docs '+id.slice(0,8)};
  if (route.section==='files') return {kind:'file',path:id,label:(id.split(/[\\/]/).pop()||id).slice(0,300)};
}
export function refId(ref:Ref) {
  switch (ref.kind) {
    case 'doc': return ref.node_id;
    case 'task': return ref.task_id;
    case 'message': return ref.message_id;
    case 'link': return ref.url;
    case 'file': return ref.path;
    default: return ref.made_id??'';
  }
}