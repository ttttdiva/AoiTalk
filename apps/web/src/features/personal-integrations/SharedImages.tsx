import { For, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, apiUrl, ApiError } from '../../platform';
import { useLoad, type useCommand } from '../tasks/data';
import { idPart } from '../docs/api';
import { Notice } from '../docs/CatalogNotice';
import css from '../docs/catalog.module.css';

type ContactMedia = components['schemas']['ContactMediaItem'];
type Props = {id:string; ready:boolean; online:boolean; write:ReturnType<typeof useCommand>;
  setDirty:(value:boolean)=>void};

export default function SharedImages(props:Props) {
  const path=()=>'/api/docs/nodes/'+idPart(props.id)+'/contact-media';
  const media=useLoad<{items:ContactMedia[]}>(() => props.ready?path():'');
  return <>
      <h4>共有画像</h4>
      <form onInput={()=>props.setDirty(true)} onSubmit={e=>{
        e.preventDefault();
        const form=e.currentTarget;
        const body=new FormData(form);
        void props.write.createRequest(async()=>{
          const stored=await api<ContactMedia>(path(),{method:'POST',body});
          if (stored.node_id!==props.id) throw new ApiError(409,'保存した連絡先を確認できません。');
        },()=>{props.setDirty(false); form.reset(); media.reload();});
      }}>
        <fieldset disabled={props.write.busy() || !props.online}>
          <input type="file" name="file" accept="image/*" required aria-label="共有する画像"/>
          <input name="source_url" type="url" aria-label="画像の出典" placeholder="元のURL"/>
          <input name="message" aria-label="メッセージ" placeholder="メッセージ"/>
          <input name="note" aria-label="画像のメモ" placeholder="メモ"/>
          <button class="primary">画像を追加</button>
        </fieldset>
      </form>
      <Show when={props.write.error()}><p role="alert">{props.write.error()}</p></Show>
      <Notice query={media}/>
      <For each={media.data()?.items.filter(item=>item.node_id===props.id)}>{item=>
        <div class={css.row}>
          <a target="_blank" rel="noreferrer" href={apiUrl('/api/docs/contact-media/'+idPart(item.id)+'/file')}>
            <img loading="lazy" src={apiUrl('/api/docs/contact-media/'+idPart(item.id)+'/file')} alt={item.message || '共有画像'}/>
          </a>
          <span>{item.message}<small>{item.note}</small></span>
        </div>}
      </For>
  </>;
}
