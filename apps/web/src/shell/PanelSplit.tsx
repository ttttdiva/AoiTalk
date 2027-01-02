import { createEffect, createMemo, createSignal, onSettled, untrack } from 'solid-js';
import style from './PanelSplit.module.css';

type Find = (handle: HTMLElement) => HTMLElement | null | undefined;

export type PanelSplitProps = {
  /** localStorage key. New panels use `aoitalk:panel-width:<name>`. */
  storageKey: string;
  /** Accessible name of the separator. */
  label: string;
  /** CSS custom property set on the scope element, e.g. `--docs-tree-width`. */
  variable: string;
  /** Smallest width in px. */
  min: number;
  /** Largest width in px regardless of the available space. */
  max?: number;
  /**
   * Width restored by double-click / Enter. Without it the stored value is cleared
   * and the CSS fallback of the variable (the stylesheet's default) applies again.
   */
  initial?: number;
  /** Space kept for the other side of the split, in px or from the available width. */
  reserve?: number | ((available: number) => number);
  /**
   * `end`: the handle sits on the right edge of a panel before it (the panel grows to the right).
   * `start`: the handle sits on the left edge of a panel after it (the panel grows to the left).
   */
  edge?: 'start' | 'end';
  /** Element that receives the variable and whose width limits the panel. Defaults to the parent. */
  scope?: Find;
  /** The resized panel. Defaults to the sibling on the `edge` side. */
  panel?: Find;
  class?: string | undefined;
};

function stored(key: string, min: number, max: number) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return undefined;
    const n = Number(raw);
    return Number.isFinite(n) && n >= min ? Math.min(n, max) : undefined;
  } catch { return undefined; }
}

/**
 * Draggable separator between a list panel and the main area.
 * The preferred width is kept apart from the shown width so a narrow window
 * only clamps the panel and restores it once there is room again.
 */
export function PanelSplit(props: PanelSplitProps) {
  let handle!: HTMLDivElement;
  const cap = () => props.max ?? 800;
  const direction = () => props.edge === 'start' ? -1 : 1;
  const [available, setAvailable] = createSignal(1000);
  const [measured, setMeasured] = createSignal<number>();
  // The key and limits are fixed for the life of a handle; the stored value is read once.
  const [width, setWidth] = createSignal<number | undefined>(untrack(() => stored(props.storageKey, props.min, cap()) ?? props.initial));
  const limit = createMemo(() => {
    const room = available();
    const keep = typeof props.reserve === 'function' ? props.reserve(room) : props.reserve ?? 360;
    return Math.max(props.min, Math.floor(Math.min(cap(), room - keep)));
  });
  const clamp = (n: number) => Math.round(Math.min(limit(), Math.max(props.min, n)));
  const current = createMemo(() => clamp(width() ?? measured() ?? props.initial ?? props.min));
  const scope = () => props.scope ? props.scope(handle) : handle.parentElement;
  const panel = () => props.panel ? props.panel(handle)
    : (props.edge === 'start' ? handle.nextElementSibling : handle.previousElementSibling) as HTMLElement | null;
  let drag: { id: number; x: number; start: number; original: number | undefined } | undefined;

  function resize(n: number, commit = true) {
    const value = clamp(n);
    setWidth(value);
    if (commit) {
      try { localStorage.setItem(props.storageKey, String(value)); } catch { /* Storage disabled. */ }
    }
  }
  function reset() {
    if (props.initial !== undefined) { resize(props.initial); return; }
    setWidth(undefined);
    try { localStorage.removeItem(props.storageKey); } catch { /* Storage disabled. */ }
  }
  function cancel() {
    if (!drag) return;
    const { id, original } = drag;
    drag = undefined;
    setWidth(original);
    if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
  }
  function shown() {
    if (width() !== undefined) return current();
    const actual = panel()?.getBoundingClientRect().width;
    return actual ? clamp(actual) : current();
  }

  // Only a chosen width overrides the stylesheet; otherwise its responsive default stays.
  createEffect(() => width() === undefined ? undefined : current(), n => {
    // The cleanup must clear the same element it wrote to.
    const initialScope = scope();
    const name = props.variable;
    if (n === undefined) { initialScope?.style.removeProperty(name); return; }
    initialScope?.style.setProperty(name, n + 'px');
    return () => { initialScope?.style.removeProperty(name); };
  });
  onSettled(() => {
    const target = scope();
    const side = panel();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(entries => {
      for (const entry of entries) {
        if (entry.target === target) setAvailable(entry.contentRect.width);
        if (entry.target === side) setMeasured(Math.round(entry.borderBoxSize?.[0]?.inlineSize ?? entry.contentRect.width));
      }
    });
    if (target) observer.observe(target);
    if (side) observer.observe(side);
    return () => observer.disconnect();
  });

  return <div class={[style.handle, props.class]} ref={handle} role="separator" tabindex={0}
    aria-label={props.label} aria-orientation="vertical" aria-valuemin={props.min} aria-valuemax={limit()}
    aria-valuenow={current()} aria-valuetext={current() + 'px'} title="ドラッグで幅を変更・ダブルクリックで戻す"
    onKeyDown={e => {
      if (e.isComposing || e.keyCode === 229 || e.ctrlKey || e.metaKey || e.altKey) return;
      if (drag && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel(); return; }
      if (drag || !['ArrowLeft', 'ArrowRight', 'Home', 'End', 'Enter'].includes(e.key)) return;
      e.preventDefault();
      if (e.key === 'Enter') { reset(); return; }
      const step = e.shiftKey ? 40 : 16;
      resize(e.key === 'Home' ? props.min : e.key === 'End' ? limit()
        : shown() + (e.key === 'ArrowRight' ? step : -step) * direction());
    }}
    onDblClick={() => { cancel(); reset(); }}
    onPointerDown={e => {
      if (drag || e.button !== 0) return;
      e.preventDefault();
      handle.focus({ preventScroll: true });
      handle.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, x: e.clientX, start: shown(), original: width() };
    }}
    onPointerMove={e => { if (drag?.id === e.pointerId) resize(drag.start + (e.clientX - drag.x) * direction(), false); }}
    onPointerUp={e => {
      if (drag?.id !== e.pointerId) return;
      resize(drag.start + (e.clientX - drag.x) * direction());
      drag = undefined;
    }}
    onLostPointerCapture={cancel} onPointerCancel={cancel}>
    <span aria-hidden="true" />
  </div>;
}
