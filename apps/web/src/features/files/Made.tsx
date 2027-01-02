import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { ApiError, message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import type { Made } from '../work/api';
import { madePages } from '../work/madePages';
import { Empty } from '../work/Empty';
import { Failed } from '../work/Failed';
import { openRef } from '../work/RefChip';
import { refNames } from '../work/refs';
import { side } from '../work/Side';
import { Skeleton } from '../work/Skeleton';
import type { Work } from '../work/store';
import css from './Made.module.css';

type Props = Pick<ScreenProps,'navigate'|'online'> & {work:Work};
const date = new Intl.DateTimeFormat('ja-JP',{month:'numeric',day:'numeric'});

function chats(items:Made[]) {
  const names = new Map<string,string>();
  for (const item of items) names.set(item.chat_id,item.chat_title);
  const duplicates = new Set<string>();
  const titles = new Set<string>();
  for (const title of names.values()) {
    if (titles.has(title)) duplicates.add(title);
    titles.add(title);
  }
  return [{value:'',label:'すべてのチャット'}, ...Array.from(names,([value,title]) => ({
    value,label:(title || '無題のチャット') + (duplicates.has(title) ? '・'+value.slice(0,8) : ''),
  }))];
}

export default function MadeScreen(props:Props) {
  const [items,setItems] = createSignal<Made[]>([]);
  const [loading,setLoading] = createSignal(true);
  const [error,setError] = createSignal('');
  const [retry,setRetry] = createSignal(0);
  const [chat,setChat] = createSignal('');
  const [person,setPerson] = createSignal('');
  const conversations = createMemo(() => chats(items()));
  const people = createMemo(() => [{value:'',label:'すべての担当'},
    ...Array.from(new Set(items().map(item => item.handle).filter(Boolean)),name => ({value:name,label:name}))]);
  const filtered = createMemo(() => items().filter(item =>
    (!chat() || item.chat_id === chat()) && (!person() || item.handle === person())));
  const images = createMemo(() => filtered().filter(item => item.kind === 'image'));
  const rows = createMemo(() => filtered().filter(item => item.kind !== 'image'));

  // The shared store reloads after a made event and after reconnecting. The API
  // has no handle filter, so collect the metadata across pages, never the bytes.
  createEffect(() => [props.work.chats(),props.online,retry()],() => {
    const controller = new AbortController();
    async function load() {
      setLoading(true);
      setError('');
      const next = new Map<string,Made>();
      try {
        for await (const page of madePages(props.work.api,controller.signal)) {
          if (controller.signal.aborted) return;
          for (const item of page) if (item.kind!=='diff' && item.kind!=='file') next.set(item.id,item);
          if (!items().length) setItems([...next.values()]);
        }
        if (controller.signal.aborted) return;
        const result = [...next.values()];
        setItems(result);
        if (chat() && !result.some(item => item.chat_id === chat())) setChat('');
        if (person() && !result.some(item => item.handle === person())) setPerson('');
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && [401,403].includes(reason.status)) setItems([]);
        setError(message(reason));
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }
    void load();
    return () => controller.abort();
  });

  function open(item:Made) {
    if (item.kind === 'link') {
      if (item.url) openRef({kind:'link',url:item.url,label:item.title});
      return;
    }
    props.navigate('work',item.chat_id);
    if (item.kind === 'doc' && item.node_id) openRef({kind:'doc',node_id:item.node_id,label:item.title});
    else side.open(item.kind === 'screen' ? 'page' : item.kind,item.id);
  }

  return <main class={css.page} aria-label="作った物">
    <div class={css.filters}>
      <ComboBox label="チャット" value={chat()} options={conversations()} change={setChat}/>
      <ComboBox label="担当" value={person()} options={people()} change={setPerson}/>
      <span role="status">{loading() ? (items().length ? '更新中…' : '') : filtered().length+'件'}</span>
    </div>
    <Show when={items().length && (!props.online || error())}>
      <p role="status">前に読み込んだ内容を表示しています。</p>
    </Show>
    <Show when={error()}><Failed reason={error()} retry={() => setRetry(n => n+1)}/></Show>
    <Show when={loading() && !items().length}><Skeleton/></Show>
    <Show when={!loading() && !error() && !filtered().length}>
      <Empty>{items().length ? 'この条件に合う物はありません。' : 'まだ作った物はありません。'}</Empty>
    </Show>
    <Show when={images().length}>
      <div class={css.images}>
        <For each={images()} keyed={item => item.id}>{item => {
          const [failed,setFailed] = createSignal(false);
          return <button title={item().title} onClick={() => open(item())}>
            <Show when={!failed()} fallback={<span class={css.missing}>画像を読み込めません</span>}>
              <img loading="lazy" decoding="async" src={props.work.api.contentUrl(item().id)} alt="" onError={() => setFailed(true)}/>
            </Show>
            <Caption item={item()}/>
          </button>;
        }}</For>
      </div>
    </Show>
    <For each={rows()} keyed={item => item.id}>{item =>
      <button class={css.row} title={item().summary || item().title} onClick={() => open(item())}>
        <span>{refNames[item().kind]}</span>
        <Caption item={item()}/>
        <Show when={item().kind === 'diff' && item().added != null}>
          <span>+{item().added} −{item().removed}</span>
        </Show>
        <time datetime={item().at} title={new Date(item().at).toLocaleString('ja-JP')}>{date.format(new Date(item().at))}</time>
      </button>}
    </For>
  </main>;
}

function Caption(props:{item:Made}) {
  return <span class={css.caption}>
    <strong>{props.item.title}</strong>
    <small>{[props.item.handle,props.item.chat_title].filter(Boolean).join(' ・ ')}</small>
  </span>;
}
