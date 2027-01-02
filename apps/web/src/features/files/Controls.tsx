import { useRemSize } from '../../shell/useRemSize';
import { showDropdown, showModal } from '../../shell/layers';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import { message, type ScreenProps } from '../../platform';
import css from './files.module.css';

const symbols = {
  bookmark:'M5 3h14v18l-7-5-7 5z',
  folderPlus:'M3 6V4h7l2 3h9v13H3zM3 10h18M12 12v6m-3-3h6',
  textPlus:'M5 3h9l5 5v13H5zM14 3v6h5M12 11v7m-3.5-3.5h7',
  launch:'m6 4 14 8-14 8Z',
  folderUpload:'M3 7V4h7l2 3h9v13H3zM12 17v-7m-3 3 3-3 3 3',
  home: 'M3 11 12 3l9 8v10h-6v-7H9v7H3z',
  folder: 'M3 8V5a1 1 0 0 1 1-1h6l2 3h8a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18',
  file: 'M6 3h8l5 5v13H6zM14 3v6h5',
  text: 'M6 3h8l5 5v13H6zM14 3v6h5M9 12h6m-6 4h5',
  image: 'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 17l5-5 5 5m-2-2 5-5 5 5M8 8h.1',
  video: 'M3 6h12v12H3zM15 10l6-3v10l-6-3',
  audio: 'M9 17V6l12-3v12M9 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm12-2a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  archive: 'M3 4h18v5H3zM5 9v11h14V9M10 13h4',
  upload: 'M12 16V3m-6 6 6-6 6 6M4 15v5h16v-5',
  download: 'M12 3v13m-6-6 6 6 6-6M4 15v5h16v-5',
  search: 'M17 10A7 7 0 1 1 3 10a7 7 0 0 1 14 0Zm-2 5 6 6',
  storage: 'M5 4h14l3 11v5H2v-5zM2 15h20M16 17.5h2',
  list: 'M8 5h13M8 12h13M8 19h13M3 5h.5M3 12h.5M3 19h.5',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  up: 'M5 12l7-7 7 7M12 5v15',
  prev: 'm15 5-7 7 7 7',
  next: 'm9 5 7 7-7 7',
  add: 'M5 12h14M12 5v14',
  check: 'M4 12l5 5L20 6',
  close: 'M5 5l14 14M19 5 5 19',
  reload: 'M20 10a8 8 0 1 0 0 5M20 4v6h-6',
  star: 'm12 3 2.8 5.6 6.2.9-4.5 4.4 1 6.2-5.5-2.9-5.5 2.9 1-6.2L3 9.5l6.2-.9z',
  filter: 'M3 6h5m4 0h9M3 17h9m4 0h5M8 4h4v4H8zM12 15h4v4h-4z',
  full: 'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5M12 7.5h.1',
  edit: 'M4 16 16 4a2.8 2.8 0 0 1 4 4L8 20l-5 1zM14 6l4 4',
  trash: 'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  move: 'M3 10V5h6l3 3h9v11H3v-3M3 13h11m-3-3 3 3-3 3',
  copy: 'M8 8h12v13H8zM4 16V3h12',
  undo: 'M4 9h10a6 6 0 0 1 0 12h-3M4 9l5-5M4 9l5 5',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3',
};

export function Glyph(props: { name: keyof typeof symbols; filled?: boolean; size?: number }) {
  return <svg width={props.size ?? 17} height={props.size ?? 17} viewBox="0 0 24 24"
    aria-hidden="true" stroke="currentColor" fill={props.filled ? 'currentColor' : 'none'}
    stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d={symbols[props.name]} /></svg>;
}

export function Modal(props: {
  title: string; close: () => void; children: JSX.Element; large?: boolean; dropdown?:boolean;
  actions?: JSX.Element;
  keys?: (e: KeyboardEvent) => void;
}) {
  let dialog!: HTMLDialogElement;
  onSettled(() => {
    const trigger = document.activeElement;
    const dropdown=props.dropdown && trigger instanceof HTMLElement?showDropdown(dialog,trigger):undefined;
    if(!dropdown)showModal(dialog);
    const initial = dialog.querySelector<HTMLElement>('[data-initial-field],.cm-content');
    if (initial) {
      initial.focus({preventScroll:true});
      if (initial instanceof HTMLInputElement || initial instanceof HTMLTextAreaElement) initial.select();
    }
    return () => {
      if(dropdown)dropdown();else dialog.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  });
  return <dialog ref={dialog} class={props.large ? css.viewer : css.dialog} aria-label={props.title}
    onCancel={event => { event.preventDefault(); props.close(); }}
    onKeyDown={event => props.keys?.(event)}>
    <div class={css.dialogTitle}>
      <h2 title={props.title}>{props.title}</h2>
      {props.actions}
      <button type="button" class="icon" aria-label="閉じる" title="閉じる" onClick={() => props.close()}>
        <Glyph name="close" />
      </button>
    </div>
    {props.children}
  </dialog>;
}

export function createDraftGuard(register: ScreenProps['registerGuard'], dirty: () => boolean) {
  const canLeave = () => !dirty() || window.confirm('保存していない変更を破棄して閉じますか？');
  onSettled(() => {
    const remove = register(canLeave);
    const warn = (event: BeforeUnloadEvent) => {
      if (dirty()) event.preventDefault();
    };
    window.addEventListener('beforeunload', warn);
    return () => { remove(); window.removeEventListener('beforeunload', warn); };
  });
  return canLeave;
}

// Operations are serialized without retry. An abort is not proof that the server rolled back.
export function operations() {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  let active: AbortController | undefined;
  onSettled(() => () => active?.abort());
  async function run(job: (signal: AbortSignal) => Promise<string | void>, options?: { inlineError: boolean }) {
    if (active) return;
    const controller = new AbortController();
    active = controller;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const text = await job(controller.signal);
      if (!controller.signal.aborted && text) setNotice(text);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (options?.inlineError) throw reason;
      setError(message(reason));
    } finally {
      active = undefined;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return { busy, error, notice, createOperation: run, setError, setNotice };
}

export function Feedback(props: { state: ReturnType<typeof operations> }) {
  return <>
    <Show when={props.state.error()}><p class={css.feedback} role="alert">{props.state.error()}</p></Show>
    <Show when={props.state.notice() || props.state.busy()}>
      <p role="status" class={css.feedback}>{props.state.busy() ? '処理中…' : props.state.notice()}</p>
    </Show>
  </>;
}

// One bounded viewport for Files rows, contact sheets and albums. DOM work follows
// the visible rows rather than the entire server page history.
export function WindowList<T>(props: {
  items: T[]; label: string; reset: string; tile?: boolean; caption?: boolean;
  bindCursor?: (focus: (index:number) => void, page: () => number) => void;
  onMove?: (item: T, extend: boolean) => void; render: (item: T) => JSX.Element; nearEnd?: (value: boolean) => void;
}) {
  let pane!: HTMLDivElement;
  const rem = useRemSize();
  const [size, setSize] = createSignal({ width: 880, height: 660 });
  const [top, setTop] = createSignal(0);
  const layout = createMemo(() => {
    const columns = props.tile ? Math.max(1, Math.floor(size().width / 156)) : 1;
    const height = props.tile
      ? Math.floor(size().width / columns) + (props.caption ? Math.ceil(1.3125 * rem()) + 24 : 0)
      : Math.ceil(2.625 * rem()) + 10;
    const rows = Math.ceil(props.items.length / columns);
    const count = Math.ceil(size().height / height);
    return { columns, height, rows, count };
  });
  const start = createMemo(() => {
    const { height, rows, count, columns } = layout();
    return Math.max(0, Math.min(rows - count, Math.floor(top() / height)) - 2) * columns;
  });
  const visible = createMemo(() => {
    const rows = props.items;
    const first = start();
    const end = first + (layout().count + 5) * layout().columns;
    // A resize that does not change the visible rows need not remount any row.
    return first === 0 && end >= rows.length ? rows : rows.slice(first, end);
  }, {
    equals: (before, after) => before === after ||
      (before.length === after.length && before.every((row, index) => row === after[index])),
  });
  const near = createMemo(() => start() + visible().length >= props.items.length && props.items.length > 0);
  onSettled(() => {
    if (!window.ResizeObserver) return;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry || !entry.contentRect.width || !entry.contentRect.height) return;
      setSize({ width: entry.contentRect.width, height: entry.contentRect.height });
    });
    observer.observe(pane);
    return () => observer.disconnect();
  });
  createEffect(() => props.reset, () => { pane.scrollTop = 0; setTop(0); }, { defer: true });
  createEffect(() => ({ edge: near(), notify: props.nearEnd }), ({ edge, notify }) => {
    notify?.(edge);
    return () => notify?.(false);
  });
  function move(event: KeyboardEvent) {
    const target = event.target;
    if (event.isComposing || event.defaultPrevented || !(target instanceof HTMLElement) || event.altKey || event.metaKey || event.ctrlKey) return;
    if (props.bindCursor) return;
    const item = target.closest<HTMLElement>('[data-position]');
    if (!item) return;
    const index = Number(item.dataset.position);
    const { columns, count } = layout();
    const offsets: Record<string, number> = {
      ArrowRight: 1, ArrowLeft: -1, ArrowUp: -columns, ArrowDown: columns,
      Home: -index, End: props.items.length - 1 - index, PageUp: -count * columns, PageDown: count * columns,
    };
    const delta = offsets[event.key];
    if (delta === undefined) return;
    event.preventDefault();
    const next = Math.max(0, Math.min(index + delta, props.items.length - 1));
    const row = props.items[next];
    if (row !== undefined) props.onMove?.(row, event.shiftKey);
    focus(next);
  }
  onSettled(() => {
    const page = createPageSize;
    props.bindCursor?.(focus, page);
  });
  function createPageSize() { return Math.max(1,layout().count * layout().columns); }
  function focus(next:number) {
    const { columns, height } = layout();
    const offset = Math.floor(next / columns) * height;
    const scroll = Math.max(offset + height - pane.clientHeight, Math.min(offset, pane.scrollTop));
    pane.scrollTop = scroll;
    setTop(scroll);
    onSettled(() => {
      pane.querySelector<HTMLElement>(`[data-position="${next}"] [data-open]`)?.focus({ preventScroll: true });
    });
  }
  return <div class={css.scroller} ref={pane} onScroll={event => setTop(event.currentTarget.scrollTop)}
    onKeyDown={move} role="list" aria-label={props.label}>
    <div class={css.window} style={{
      height: `${layout().rows * layout().height}px`,
      'grid-template-columns': `repeat(${layout().columns}, minmax(0, 1fr))`,
      'grid-auto-rows': `${layout().height}px`,
      'padding-top': `${start() / layout().columns * layout().height}px`,
    }}>
      <For each={visible()}>{(item, index) =>
        <div role="listitem" data-position={start() + index()} aria-posinset={start() + index() + 1}
          aria-setsize={props.items.length}>{props.render(item)}</div>}
      </For>
    </div>
  </div>;
}
