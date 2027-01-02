import { createEffect, createSignal, For, Show } from 'solid-js';
import { api, message } from '../platform';
import { Dialog } from './Tools';
import styles from './shell.module.css';

type Hit = {id:string; title:string; matched_alias?:string|null; breadcrumb:string[]};

export default function PageSwitcher(props: {close:()=>void; open:(id:string)=>void}) {
  const [query,setQuery] = createSignal('');
  const [rows,setRows] = createSignal<Hit[]>([]);
  const [focus,setFocus] = createSignal(0);
  const [error,setError] = createSignal('');
  const [loading,setLoading] = createSignal(true);
  let results!:HTMLDivElement;
  let composing = false;
  createEffect(query, value => {
    const controller = new AbortController();
    const signal = controller.signal;
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({q:value.trim(),limit:'30'});
      void api<{pages:Hit[]}>('/api/docs/pages?' + params,{signal,cache:'no-store'}).then(data => {
        if (!signal.aborted) setRows(data.pages);
      }).catch(reason => { if (!signal.aborted) setError(message(reason)); })
        .finally(() => { if (!signal.aborted) setLoading(false); });
    },80);
    return () => { controller.abort(); clearTimeout(timer); };
  });
  function change(value:string) {
    if (value === query()) return;
    setLoading(true);
    setError('');
    setRows([]);
    setFocus(0);
    setQuery(value);
  }
  function keys(event:KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || composing || event.defaultPrevented) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      const row = rows()[focus()];
      if (row && !loading()) props.open(row.id);
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const length = rows().length;
    if (!length) return;
    const next = (focus() + (event.key === 'ArrowDown' ? 1 : -1) + length) % length;
    setFocus(next);
    results.children[next]?.scrollIntoView?.({block:'nearest'});
  }
  return <Dialog name="ページスイッチャー" close={props.close}>
    <div class={styles.find}>
      <input aria-label="Docsページを検索" role="combobox" type="search" aria-autocomplete="list"
        aria-controls="docs-page-results" aria-expanded="true"
        aria-activedescendant={rows().length ? 'docs-page-' + focus() : undefined}
        placeholder="ページ名、ID（8文字以上）、またはエイリアス…" maxlength={256}
        onKeyDown={keys} onCompositionStart={() => {composing = true;}}
        onCompositionEnd={event => { composing = false; change(event.currentTarget.value); }}
        onInput={event => { if (!composing) change(event.currentTarget.value); }}/>
    </div>
    <div class={styles.matches}>
      <h3>{query().trim() ? 'ページを検索' : '最近のDocsページ'}</h3>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Show when={loading()}><p role="status">検索中…</p></Show>
      <Show when={!loading() && !rows().length && !error()}><p>該当するページがありません</p></Show>
      <div ref={results} role="listbox" aria-label="Docsページ" id="docs-page-results">
        <For each={rows()}>{(row,index) =>
          <button type="button" role="option" id={'docs-page-' + index()} class={styles.hit}
            aria-selected={index() === focus() ? 'true' : 'false'} onMouseMove={() => setFocus(index())}
            onClick={() => props.open(row.id)}>
            <strong>{row.title}</strong>
            <span>{[row.matched_alias, row.breadcrumb.join(' / '),row.id.slice(0,8)].filter(Boolean).join('　')}</span>
          </button>}
        </For>
      </div>
    </div>
  </Dialog>;
}
