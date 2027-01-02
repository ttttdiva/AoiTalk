import { createEffect, createSignal, onSettled, untrack } from 'solid-js';
import { message } from '../../../platform';
import type { Made } from '../api';
import type { SideProps } from '../Side';

export function createVersions(props:SideProps) {
  const work=untrack(()=>props.screen.work!);
  const api=work.api;
  const [versions,setVersions]=createSignal<Made[]>([]);
  const [id,select]=createSignal(untrack(()=>props.id));
  const selected=()=>versions().find(v=>v.id===id());
  const [loading,setLoading]=createSignal(true);
  const [error,setError]=createSignal('');
  let ticket=0;
  async function reload() {
    const request=++ticket;
    setLoading(true);
    setError('');
    try {
      const result=await api.versions(props.id);
      if (request===ticket) {
        const kind=props.kind==='page'?'screen':props.kind;
        if (result.made.some(item=>item.kind!==kind)) {
          setVersions([]);
          setError('この資料は指定した種類では開けません。');
          return;
        }
        setVersions(previous=>{
          const known=new Map(previous.map(v=>[v.id,v]));
          return result.made.map(v=>{
            const saved=known.get(v.id);
            return saved && saved.seen===v.seen?saved:v;
          });
        });
        if (!result.made.some(v=>v.id===id())) setError('この版が見つかりません。');
      }
    } catch(reason) {
      if (request===ticket) setError(message(reason));
    } finally {
      if (request===ticket) setLoading(false);
    }
  }
  // Keep the selected revision stable when a newer one arrives.
  createEffect(()=>{
    const first=versions()[0];
    if (!first || props.screen.route.section!=='work' || !props.screen.route.id) return;
    return work.chat(props.screen.route.id).detail()?.made?.find(v=>v.key===first.key && v.chat_id===first.chat_id && v.version>first.version)?.id;
  },next=>{if (next) void reload();});
  onSettled(()=>{
    void reload();
    const refresh=()=>{void reload();};
    window.addEventListener('online',refresh);
    window.addEventListener('focus',refresh);
    return ()=>{++ticket;window.removeEventListener('online',refresh);window.removeEventListener('focus',refresh);};
  });
  return {api,versions,selected,select,loading,error,reload,
    stale:()=>!props.screen.online || !!error() || (versions()[0]?.version??0)>(selected()?.version??0)};
}
