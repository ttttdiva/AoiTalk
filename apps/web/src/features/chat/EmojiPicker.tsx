import { createEffect, createMemo, createSignal, createUniqueId, For, onSettled } from 'solid-js';
import { message } from '../../platform';
import { trackDropdown } from '../../shell/layers';
import css from './reactions.module.css';

type Categories = typeof import('./emoji').emojis;
const fold = (value: string) => value.normalize('NFKC').toLowerCase()
  .replace(/[ァ-ヶ]/gu, c => String.fromCharCode(c.charCodeAt(0) - 96));
const columns = 8;

export function EmojiPicker(props: {
  anchor: HTMLElement;
  recent: string[];
  pick: (emoji: string) => void;
  close: () => void;
  error: (detail: string) => void;
}) {
  let panel!: HTMLDivElement, input!: HTMLInputElement;
  const id = createUniqueId();
  const [catalog, setCatalog] = createSignal<Categories>([]);
  const [query, setQuery] = createSignal('');
  const [index, setIndex] = createSignal(0);
  const groups = createMemo(() => {
    const text = query().trim();
    const custom = (emoji: string) => ({ emoji, name: emoji, tags: emoji });
    const choices = catalog();
    if (!text) {
      const all = choices.flatMap(group => group.items);
      return [{ label: 'よく使う', items: props.recent.map(emoji => all.find(item => item.emoji === emoji) ?? custom(emoji)) }, ...choices];
    }
    // The OS picker can insert a single emoji absent from our curated list.
    if (/^(?:\p{RGI_Emoji}|\p{Extended_Pictographic})$/v.test(text)) {
      return [{ label: '入力した絵文字', items: [custom(text)] }];
    }
    const words = fold(text).split(/\s+/u);
    return choices.map(group => ({ label: group.label, items: group.items.filter(item =>
      words.every(word => fold(item.tags).includes(word))) })).filter(group => group.items.length);
  });
  const options = createMemo(() => groups().flatMap(group => group.items));
  const optionId = (i: number) => id + '-' + i;
  function keys(e: KeyboardEvent) {
    if (e.isComposing || e.keyCode === 229 || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.key === 'Tab') { props.close(); return; }
    if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Enter'].includes(e.key)) return;
    e.preventDefault();
    e.stopPropagation();
    const items = options();
    if (!items.length) return;
    if (e.key === 'Enter') {
      if (!e.repeat) props.pick(items[index()]!.emoji);
      return;
    }
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      setIndex(Math.max(0, Math.min(items.length - 1, index() + (e.key === 'ArrowRight' ? 1 : -1))));
      return;
    }
    // Each category starts a new row, even after a partially filled row.
    const starts: number[] = [];
    let offset = 0;
    for (const group of groups()) {
      for (let i = 0; i < group.items.length; i += columns) starts.push(offset + i);
      offset += group.items.length;
    }
    const current = index();
    const row = starts.findLastIndex(start => start <= current);
    const next = row + (e.key === 'ArrowDown' ? 1 : -1);
    if (starts[next] !== undefined) {
      setIndex(Math.min(starts[next] + current - starts[row]!, (starts[next + 1] ?? offset) - 1));
    }
  }

  onSettled(() => {
    const owner = new AbortController();
    if (panel.showPopover) {
      panel.popover = 'manual';
      panel.showPopover();
    }
    trackDropdown(panel, props.anchor, 'bottom-end', owner.signal);
    input.focus({ preventScroll: true });
    void import('./emoji').then(module => {
      if (!owner.signal.aborted) setCatalog(module.emojis);
    }, reason => {
      if (owner.signal.aborted) return;
      props.error(message(reason));
      props.close();
    });
    return () => owner.abort();
  });
  createEffect(() => [index(), options()] as const, ([i]) => {
    onSettled(() => { document.getElementById(optionId(i))?.scrollIntoView?.({ block: 'nearest' }); });
  });

  return <div ref={panel} class={css.picker} role="dialog" aria-label="絵文字を選ぶ">
    <input ref={input} type="text" role="combobox" aria-label="絵文字を検索" placeholder="絵文字を検索"
      autocomplete="off" aria-controls={id} aria-expanded="true" aria-autocomplete="list"
      aria-activedescendant={options().length ? optionId(index()) : undefined}
      onInput={e => { setQuery(e.currentTarget.value); setIndex(0); }} onKeyDown={keys} />
    <div role="listbox" id={id} aria-label="絵文字" class={css.list}>
      <For each={groups()} keyed={group => group.label}>{(group, position) => {
        const start = createMemo(() => groups().slice(0, position()).reduce((n, g) => n + g.items.length, 0));
        return <div role="group" aria-label={group().label}>
          <div class={css.heading}>{group().label}</div>
          <div class={css.grid}>
            <For each={group().items} keyed={item => item.emoji}>{(item, i) =>
              <button type="button" role="option" tabindex="-1" id={optionId(start() + i())}
                title={item().name} aria-label={item().name} aria-selected={index() === start() + i() ? 'true' : 'false'}
                onPointerDown={e => e.preventDefault()} onClick={() => props.pick(item().emoji)}>{item().emoji}</button>}
            </For>
          </div>
        </div>;
      }}</For>
    </div>
  </div>;
}
