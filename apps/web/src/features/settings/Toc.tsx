import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { routeUrl } from '../../shell/routes';
import { pageGroups, type VisiblePage } from './sections';
import { normalizeSearch, searchSettings, type SearchMatch } from './searchIndex';
import css from './page.module.css';

export const normalize = normalizeSearch;

type Props = {
  pages: VisiblePage[];
  visibleSectionKeys: ReadonlySet<string>;
  current: string;
  goPage: (pageKey: string) => void;
  goSearch: (entry: SearchMatch) => void;
  mobile?: boolean;
};

export function Toc(props: Props) {
  const [query, setQuery] = createSignal('');
  const [highlightIndex, setHighlightIndex] = createSignal(-1);
  const [focused, setFocused] = createSignal(false);
  const [composing, setComposing] = createSignal(false);

  const trimmed = createMemo(() => query().trim());
  // 検索候補のページ名は、今見えているページの題名に合わせる。
  const results = createMemo(() => searchSettings(trimmed(), props.visibleSectionKeys).map(item => {
    const page = props.pages.find(p => p.key === item.section || p.sectionKeys.includes(item.section));
    return page ? { ...item, pageTitle: page.title } : item;
  }));
  const dropdownOpen = createMemo(() => focused() && trimmed().length > 0);
  const idPrefix = () => (props.mobile ? 'jump-' : 'setting-');
  const optionId = (index: number) => `${idPrefix()}search-opt-${index}`;
  const listboxId = () => `${idPrefix()}search-results`;

  function selectMatch(entry: SearchMatch) {
    props.goSearch(entry);
    setQuery('');
    setHighlightIndex(-1);
    setFocused(false);
  }

  function selectPage(pageKey: string) {
    props.goPage(pageKey);
    setQuery('');
    setHighlightIndex(-1);
    setFocused(false);
  }

  createEffect(
    () => ({ current: props.current, mobile: props.mobile }),
    ({ current, mobile }) => {
      if (mobile) return;
      const link = document.getElementById(`setting-${current}`);
      if (!link || !link.offsetWidth) return;
      const nav = link.closest('nav');
      if (nav && (link.offsetTop < nav.scrollTop || link.offsetTop + link.offsetHeight > nav.scrollTop + nav.clientHeight)) {
        nav.scrollTop = link.offsetTop - nav.clientHeight / 2;
      }
    },
  );

  function keydown(event: KeyboardEvent) {
    if (composing() || event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === 'Escape') {
      if (query() || dropdownOpen()) {
        event.preventDefault();
        event.stopPropagation();
        setQuery('');
        setHighlightIndex(-1);
        setFocused(false);
      }
      return;
    }
    const items = results();
    if (!items.length) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      if (!event.repeat) {
        const idx = highlightIndex() >= 0 && highlightIndex() < items.length ? highlightIndex() : 0;
        selectMatch(items[idx]!);
      }
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setFocused(true);
      const currentIdx = highlightIndex();
      const next = event.key === 'ArrowDown'
        ? (currentIdx + 1) % items.length
        : (currentIdx <= 0 ? items.length - 1 : currentIdx - 1);
      setHighlightIndex(next);
    }
  }

  const searchBox = () => (
    <div
      class={css.searchWrap}
      onFocusIn={() => setFocused(true)}
      onFocusOut={e => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setFocused(false);
        }
      }}
    >
      <div class={css.searchField}>
        <Icon name="search" />
        <input
          type="search"
          role="combobox"
          aria-label="設定項目を検索"
          aria-expanded={dropdownOpen() ? 'true' : 'false'}
          aria-controls={listboxId()}
          aria-autocomplete="list"
          aria-activedescendant={dropdownOpen() && highlightIndex() >= 0 ? optionId(highlightIndex()) : undefined}
          autocomplete="off"
          placeholder="設定を検索…"
          value={query()}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          onInput={e => {
            setQuery(e.currentTarget.value);
            setHighlightIndex(0);
            setFocused(true);
          }}
          onKeyDown={keydown}
        />
      </div>
      <Show when={dropdownOpen()}>
        <div id={listboxId()} role="listbox" aria-label="設定の検索候補" class={css.results} data-layer="menu">
          <Show
            when={results().length > 0}
            fallback={<p class={css.tocEmpty}>一致する設定はありません。</p>}
          >
            <For each={results()}>{(item, index) => (
              <button
                id={optionId(index())}
                type="button"
                role="option"
                class={css.resultItem}
                aria-selected={highlightIndex() === index() ? 'true' : 'false'}
                data-highlight={highlightIndex() === index() ? 'true' : undefined}
                onMouseEnter={() => setHighlightIndex(index())}
                onMouseDown={e => e.preventDefault()}
                onClick={() => selectMatch(item)}
              >
                <span class={css.resultLabel}>{item.label}</span>
                <span class={css.resultPage}>{item.pageTitle}</span>
              </button>
            )}</For>
          </Show>
        </div>
      </Show>
    </div>
  );

  return (
    <Show
      when={props.mobile}
      fallback={(
        <aside class={css.toc} aria-label="設定メニュー">
          <div class={css.tocHead}><h1>設定</h1></div>
          <div class={css.tocSearch}>{searchBox()}</div>
          <nav id="setting-toc" aria-label="設定の目次">
            <For each={pageGroups}>{group => (
              <Show when={props.pages.some(page => page.group === group)}>
                <h3>{group}</h3>
                <For each={props.pages.filter(page => page.group === group)}>{page => (
                  <a
                    id={`setting-${page.key}`}
                    href={routeUrl('settings', page.key)}
                    aria-current={props.current === page.key ? 'page' : undefined}
                    onClick={e => {
                      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
                      e.preventDefault();
                      selectPage(page.key);
                    }}
                  >
                    <Icon name={page.icon} />
                    <span>{page.title}</span>
                  </a>
                )}</For>
              </Show>
            )}</For>
          </nav>
        </aside>
      )}
    >
      <div class={css.jump}>
        <h1>設定</h1>
        {searchBox()}
        <select
          aria-label="設定ページを選択"
          value={props.current}
          onChange={e => selectPage(e.currentTarget.value)}
        >
          <For each={pageGroups}>{group => (
            <Show when={props.pages.some(page => page.group === group)}>
              <optgroup label={group}>
                <For each={props.pages.filter(page => page.group === group)}>{page => (
                  <option value={page.key}>{page.title}</option>
                )}</For>
              </optgroup>
            </Show>
          )}</For>
        </select>
      </div>
    </Show>
  );
}
