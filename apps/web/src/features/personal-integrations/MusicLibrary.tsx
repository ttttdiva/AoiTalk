import { createSignal, For, Show } from 'solid-js';
import type { components } from '../../openapi';
import { useLoad } from '../tasks/data';
import { Notice } from '../docs/CatalogNotice';
import css from '../docs/catalog.module.css';

const base = '/api/docs/supertag-apps';
type Track = components['schemas']['MusicSearchResult'] & {node_id?:string};

function musicLink(item:Track) {
  if (!['track','playlist'].includes(item.type) || !/^[A-Za-z0-9]+$/.test(item.id)) return;
  const link = 'https://open.spotify.com/' + item.type + '/' + item.id;
  return item.external_url === link ? link : undefined;
}

export default function MusicLibrary(props:{open:(id:string)=>void}) {
  const status=useLoad<components['schemas']['MusicStatus']>(() => base+'/music/status');
  const [query,setQuery]=createSignal('');
  const items=useLoad<{items:Track[]}>(() => query() ? base+'/music/search?'+query() : base+'/music/library?limit=500');
  return <>
    <Notice query={status}/>
    <Show when={status.data()}>{data =>
      <Show when={data().available} fallback={<p>Spotifyの検索は{data().reason==='unconfigured'?'未設定':'無効'}です。</p>}>
        <form onSubmit={e=>{
          e.preventDefault();
          const form=new FormData(e.currentTarget);
          const text=String(form.get('q')||'').trim();
          if (text) setQuery(new URLSearchParams({q:text,type:String(form.get('type')),limit:'10'}).toString());
        }}>
          <input name="q" aria-label="Spotifyを検索" placeholder="曲名、アーティスト…" maxlength={200}/>
          <select aria-label="種類" name="type"><option value="track">楽曲</option><option value="playlist">プレイリスト</option></select>
          <button class="primary">Spotifyで検索</button>
          <button type="button" onClick={()=>setQuery('')}>ライブラリ</button>
        </form>
      </Show>}
    </Show>
    <Notice query={items}/>
    <Show when={items.data()}>{data =>
      <For each={data().items} fallback={<p>音楽はありません。</p>}>{track =>
        <div class={css.row}>
          <span>{track.name}<small>{track.artists.join(' / ')}</small></span>
          <Show when={track.node_id}>{id => <button onClick={()=>props.open(id())}>Docsで開く</button>}</Show>
          <Show when={musicLink(track)}>{link => <a href={link()} target="_blank" rel="noreferrer">Spotifyで開く</a>}</Show>
        </div>}
      </For>}
    </Show>
  </>;
}
