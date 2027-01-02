import { createUniqueId, onSettled } from 'solid-js';
import css from './Tooltip.module.css';

const MARGIN = 8;
const GAP = 6;
const SELECTOR = '[data-tooltip], [title]';

function readText(el: HTMLElement): string {
  const custom = el.getAttribute('data-tooltip')?.trim();
  if (custom) return custom;
  return el.getAttribute('title')?.trim() ?? '';
}

function matchesFocusVisible(el: HTMLElement): boolean {
  try {
    return el.matches(':focus-visible');
  } catch {
    return false;
  }
}

/**
 * Shared delegated tooltip layer for hover and keyboard focus.
 * Upgrades `[data-tooltip]` and native `[title]` elements without adding
 * wrapper DOM nodes, preserving existing flex/grid layouts and shortcuts.
 */
export function TooltipLayer(props: { root?: () => HTMLElement | undefined }) {
  const id = createUniqueId();
  let open = false;
  let panel!: HTMLDivElement;
  let active: HTMLElement | undefined;
  let savedTitle: string | undefined;
  let addedDescribedBy = false;
  let keyboard = false;
  let timer: number | undefined;

  const clearTimer = () => {
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timer = undefined;
    }
  };

  const restoreActive = () => {
    if (!active) return;
    if (savedTitle !== undefined && !active.hasAttribute('title')) {
      active.setAttribute('title', savedTitle);
    }
    if (addedDescribedBy && active.getAttribute('aria-describedby') === id) {
      active.removeAttribute('aria-describedby');
    }
    active = undefined;
    savedTitle = undefined;
    addedDescribedBy = false;
  };

  const hide = () => {
    clearTimer();
    restoreActive();
    open = false;
    if (panel) {
      delete panel.dataset.open;
      panel.hidden = true;
      panel.textContent = '';
      if (panel.hidePopover) {
        try { panel.hidePopover(); } catch { /* already hidden */ }
      }
    }
  };

  const position = (anchor: HTMLElement) => {
    if (!panel) return;
    const rect = anchor.getBoundingClientRect();
    const tipWidth = panel.offsetWidth || 0;
    const tipHeight = panel.offsetHeight || 0;
    const viewW = window.innerWidth || document.documentElement.clientWidth || 1024;
    const viewH = window.innerHeight || document.documentElement.clientHeight || 768;

    let left = rect.left + rect.width / 2 - tipWidth / 2;
    left = Math.max(MARGIN, Math.min(left, viewW - tipWidth - MARGIN));

    let top = rect.bottom + GAP;
    if (top + tipHeight > viewH - MARGIN && rect.top - GAP - tipHeight >= MARGIN) {
      top = rect.top - GAP - tipHeight;
    } else {
      top = Math.max(MARGIN, Math.min(top, viewH - tipHeight - MARGIN));
    }

    panel.style.left = `${Math.round(left)}px`;
    panel.style.top = `${Math.round(top)}px`;
  };

  const show = (el: HTMLElement) => {
    if (el === active && open) return;
    const value = readText(el);
    if (!value) {
      hide();
      return;
    }
    restoreActive();
    active = el;

    // Suppress the native browser title popup while our tooltip is displayed.
    const nativeTitle = el.getAttribute('title');
    if (nativeTitle !== null) {
      savedTitle = nativeTitle;
      el.removeAttribute('title');
    }

    // Link via aria-describedby only when it adds information beyond aria-label.
    const label = el.getAttribute('aria-label')?.trim();
    if (!el.hasAttribute('aria-describedby') && label !== value) {
      el.setAttribute('aria-describedby', id);
      addedDescribedBy = true;
    }

    panel.textContent = value;
    panel.hidden = false;
    if (panel.showPopover) {
      try {
        panel.popover = 'manual';
        panel.showPopover();
      } catch { /* fallback to fixed z-index */ }
    }
    position(el);
    panel.dataset.open = 'true';
    open = true;
  };

  const findTarget = (node: EventTarget | null): HTMLElement | undefined => {
    if (!(node instanceof Element)) return undefined;
    const container = props.root?.() ?? document.body;
    if (!container.contains(node)) return undefined;
    if (node.closest('[role="tooltip"]')) return undefined;
    const candidate = node.closest<HTMLElement>(SELECTOR);
    if (!candidate || !container.contains(candidate)) return undefined;
    // Skip elements that already own a custom aria-describedby tooltip/hint.
    if (candidate !== active && candidate.hasAttribute('aria-describedby')) return undefined;
    if (!readText(candidate)) return undefined;
    return candidate;
  };

  onSettled(() => {
    const onPointerOver = (event: PointerEvent) => {
      if (event.pointerType === 'touch') return;
      const target = findTarget(event.target);
      if (!target) return;
      if (target === active) return;
      clearTimer();
      timer = window.setTimeout(() => show(target), 120);
    };

    const onPointerOut = (event: PointerEvent) => {
      if (!active) return;
      const related = event.relatedTarget;
      if (related instanceof Node && active.contains(related)) return;
      if (event.target instanceof Node && active.contains(event.target)) hide();
    };

    const onFocusIn = (event: FocusEvent) => {
      const target = findTarget(event.target);
      if (!target) return;
      if (!keyboard && !matchesFocusVisible(target)) return;
      clearTimer();
      show(target);
    };

    const onFocusOut = (event: FocusEvent) => {
      if (!active) return;
      const related = event.relatedTarget;
      if (related instanceof Node && active.contains(related)) return;
      hide();
    };

    const onPointerDown = () => {
      keyboard = false;
      if (open || timer !== undefined) hide();
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && open) {
        hide();
        return;
      }
      if (!event.ctrlKey && !event.metaKey && !event.altKey) {
        if (event.key === 'Tab' || event.key.startsWith('Arrow') || event.key === 'Home' || event.key === 'End') {
          keyboard = true;
        }
      }
    };

    const onViewportChange = () => {
      if (open) hide();
    };

    document.addEventListener('pointerover', onPointerOver, true);
    document.addEventListener('pointerout', onPointerOut, true);
    document.addEventListener('focusin', onFocusIn, true);
    document.addEventListener('focusout', onFocusOut, true);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('scroll', onViewportChange, true);
    window.addEventListener('resize', onViewportChange);

    return () => {
      hide();
      document.removeEventListener('pointerover', onPointerOver, true);
      document.removeEventListener('pointerout', onPointerOut, true);
      document.removeEventListener('focusin', onFocusIn, true);
      document.removeEventListener('focusout', onFocusOut, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('scroll', onViewportChange, true);
      window.removeEventListener('resize', onViewportChange);
    };
  });

  return (
    <div
      ref={panel}
      id={id}
      role="tooltip"
      class={css.tooltip}
      hidden
    />
  );
}
