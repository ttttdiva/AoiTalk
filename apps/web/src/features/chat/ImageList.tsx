import { createEffect, createMemo, For, Show } from 'solid-js';
import { CharacterFace, ProviderLogo } from './RouteIdentity';
import css from './route.module.css';

export interface ImageRow {
  value: string;
  label: string;
  /** A character face. `src` is the API image of that character. */
  face?: { name: string; src?: string | undefined };
  /** A provider id whose logo is shown. */
  logo?: string;
  hasModel?: boolean;
  disabled?: boolean;
  title?: string;
}

let sequence = 0;

/**
 * A single-choice list with an image per row. It follows the native `<select size>` model the route menu used before:
 * the list holds focus, the arrow keys move the choice, and the choice is applied as it moves.
 */
export function ImageList(props: {
  label: string;
  rows: ImageRow[];
  value: string;
  disabled?: boolean | undefined;
  /** Marks the provider column so a number key picks a model instead. */
  provider?: boolean;
  change: (value: string) => void;
}) {
  const id = 'route-list-' + ++sequence;
  let list!: HTMLUListElement;
  const enabled = createMemo(() => props.rows.filter(row => !row.disabled));
  const at = createMemo(() => props.rows.findIndex(row => row.value === props.value));

  createEffect(at, () => {
    const row = list?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (row && typeof row.scrollIntoView === 'function') row.scrollIntoView({ block: 'nearest' });
  });

  function pick(row: ImageRow) {
    if (props.disabled || row.disabled) return;
    if (row.value !== props.value) props.change(row.value);
    list.focus({ preventScroll: true });
  }
  function key(e: KeyboardEvent) {
    if (props.disabled || e.isComposing || e.keyCode === 229 || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const rows = enabled();
    const current = rows.findIndex(row => row.value === props.value);
    let next: ImageRow | undefined;
    if (e.key === 'ArrowDown') next = rows[current < 0 ? 0 : Math.min(current + 1, rows.length - 1)];
    else if (e.key === 'ArrowUp') next = rows[current < 0 ? 0 : Math.max(current - 1, 0)];
    else if (e.key === 'Home') next = rows[0];
    else if (e.key === 'End') next = rows[rows.length - 1];
    else return;
    e.preventDefault();
    if (next && next.value !== props.value) props.change(next.value);
  }

  return <ul ref={list} class={css.rows} role="listbox" aria-label={props.label} data-provider={props.provider ? 'true' : undefined}
    tabindex={props.disabled ? -1 : 0} aria-disabled={props.disabled ? 'true' : undefined}
    aria-activedescendant={at() >= 0 ? id + '-' + at() : undefined} onKeyDown={key}>
    <For each={props.rows}>{(row, index) =>
      <li id={id + '-' + index()} role="option" class={css.row} title={row.title ?? row.label}
        aria-label={row.hasModel ? row.label + '、モデルあり' : undefined}
        aria-selected={row.value === props.value ? 'true' : 'false'} aria-disabled={row.disabled ? 'true' : undefined}
        data-active={row.value === props.value ? 'true' : undefined} onClick={() => pick(row)}>
        <Show when={row.face} fallback={<Show when={row.logo} fallback={<span class={css.spacer} aria-hidden="true" />}>
          <ProviderLogo id={row.logo ?? ''} />
        </Show>}>
          <CharacterFace name={row.face?.name ?? ''} src={row.face?.src} />
        </Show>
        <span class={css.label}>{row.label}</span>
        <Show when={row.hasModel}><span class={css.modelBadge} title="モデルあり">モデル</span></Show>
        <span class={css.mark} aria-hidden="true" />
      </li>}
    </For>
  </ul>;
}
