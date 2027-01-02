import { createMemo, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';
import {
  acceptTag, findContext, loadIrodoriTags, SCOPED_TAGS, suggestions, wrapTag, type TagRow,
} from '../../../../../frontend/src/lib/irodori-tags/core.js';
import css from './Irodori.module.css';

export function IrodoriText(props: {value: string; change: (text: string) => void}) {
  let field!: HTMLTextAreaElement;
  let composing = false;
  let acceptedKey = '';
  const id = createUniqueId();
  const [dictionary, setDictionary] = createSignal<TagRow[]>([]);
  const [failed, setFailed] = createSignal(false);
  const [tools, setTools] = createSignal(false);
  const [cursor, setCursor] = createSignal<number>();
  const [index, setIndex] = createSignal(0);
  const context = createMemo(() => cursor() == null ? null : findContext(props.value, cursor()!));
  const items = createMemo(() => {
    const ctx = context();
    const options = suggestions(dictionary(), ctx);
    return options.length === 1 && ctx?.kind === 'free' && options[0]?.tag === ctx.query ? [] : options;
  });
  onSettled(() => {
    let active = true;
    void loadIrodoriTags().then(rows => { if (active) setDictionary(rows); })
      .catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  });
  function close() { setCursor(undefined); setIndex(0); }
  function refresh() {
    close();
    if (!composing && field.selectionStart === field.selectionEnd) setCursor(field.selectionStart);
  }
  function apply(result: {text: string; caret: number}) {
    close();
    setTools(false);
    props.change(result.text);
    onSettled(() => {
      if (!field.isConnected || field.value !== result.text) return;
      field.focus();
      field.setSelectionRange(result.caret,result.caret);
    });
  }
  function accept(i: number) {
    const ctx = context();
    const row = items()[i];
    if (!row || !ctx || cursor() !== field.selectionStart || field.value !== props.value ||
        field.selectionStart !== field.selectionEnd) return close();
    apply(acceptTag(props.value,field.selectionStart,ctx,row.tag));
  }
  function key(event: KeyboardEvent) {
    if (composing || event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey) return;
    // Holding Enter after accepting a suggestion must not add a newline inside the tag.
    if (!event.repeat) acceptedKey = '';
    if (acceptedKey && event.repeat && acceptedKey === event.key) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    const count = items().length;
    if (!count) return;
    if (event.shiftKey || !['ArrowUp','ArrowDown','Enter','Tab','Escape'].includes(event.key)) {
      if (['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) close();
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (event.key === 'Escape') return close();
    if (event.key === 'Enter' || event.key === 'Tab') {
      if (!event.repeat) { acceptedKey = event.key; accept(index()); }
      return;
    }
    const next = (index() + (event.key === 'ArrowDown' ? 1 : -1) + count) % count;
    setIndex(next);
    document.getElementById(id+'-'+next)?.scrollIntoView?.({block:'nearest'});
  }
  return <div>
    <label>試聴テキスト<textarea rows={2} ref={field} value={props.value}
      aria-autocomplete="list" aria-controls={items().length ? id : undefined}
      aria-activedescendant={items().length ? id+'-'+index() : undefined}
      onInput={e => { props.change(e.currentTarget.value); refresh(); }}
      onClick={refresh} onBlur={close} onKeyDown={key} onKeyUp={() => { acceptedKey = ''; }}
      onCompositionStart={() => { composing = true; close(); }}
      onCompositionEnd={() => { composing = false; refresh(); }}/></label>
    <Show when={items().length}>
      <div id={id} role="listbox" aria-label="演技タグの候補" class={css.tags}>
        <For each={items()}>{(row,i) =>
          <button type="button" id={id+'-'+i()} role="option" tabindex={-1}
            aria-selected={index() === i() ? 'true' : 'false'}
            onMouseDown={e => e.preventDefault()} onClick={() => accept(i())}>
            {row.tag} {row.meaning}
          </button>}
        </For>
      </div>
    </Show>
    <button type="button" aria-expanded={tools() ? 'true' : 'false'}
      onClick={() => { close(); setTools(!tools()); }}>演技タグ ▾</button>
    <Show when={tools()}>
      <div class={css.tags}>
        <For each={[['','[ … ]'], ...SCOPED_TAGS]}>{([tag, title]) =>
          <button type="button" onClick={() => apply(wrapTag(field.value,field.selectionStart,field.selectionEnd,tag ?? '',!tag))}>
            {tag} {title}
          </button>}
        </For>
      </div>
    </Show>
    <Show when={failed()}><small role="status">タグ辞書を読み込めませんでした。</small></Show>
  </div>;
}
