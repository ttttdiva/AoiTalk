import { onCleanup } from 'solid-js';

interface Options {
  count: () => number;
  move: (from: number, to: number) => void;
  disabled?: () => boolean;
  canMove?: (from: number, to: number) => boolean;
  nativeMouse?: () => boolean;
  allowStart?: (target: Element, row: HTMLElement) => boolean;

}
const exclude = 'input, select, button, textarea, a, label, [role=button], [role=menuitem], [role=combobox], [contenteditable], [data-no-reorder]';
let nextList = 0;

/** Shared row interaction; persistence and Undo belong to the existing store. */
export function createDragReorder(options: Options) {
  const list = String(++nextList);
  let source: HTMLElement | undefined;
  let from = -1, to = -1, startX = 0, startY = 0, x = 0, y = 0;
  let active = false, touch = false, hold = 0, frame = 0;
  const rows = () => Array.from(document.querySelectorAll<HTMLElement>('[data-reorder-list="' + list + '"]'));
  const allowed = (a: number, b: number) => !options.disabled?.() && a >= 0 && b >= 0 && a < options.count() && b < options.count() && (options.canMove?.(a,b) ?? true);
  function clearGuide() {
    for (const row of rows()) { delete row.dataset.reorderBefore; delete row.dataset.reorderAfter; }
  }
  function update() {
    clearGuide();
    const candidates = rows().filter(row => Number(row.dataset.reorderIndex) >= 0);
    const target = candidates.find(row => { const box = row.getBoundingClientRect(); return y >= box.top && y <= box.bottom; });
    if (!target) { to = -1; return; }
    const index = Number(target.dataset.reorderIndex);
    const before = y < (target.getBoundingClientRect().top + target.getBoundingClientRect().bottom) / 2;
    const insertion = index + (before ? 0 : 1);
    const dest = insertion > from ? insertion - 1 : insertion;
    to = allowed(from, dest) ? dest : -1;
    if (to < 0 || to === from) return;
    if (before) target.dataset.reorderBefore = 'true';
    else target.dataset.reorderAfter = 'true';
  }
  function tick() {
    if (!active || !source) return;
    let el = source.parentElement;
    while (el && !(el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY))) el = el.parentElement;
    const box = el?.getBoundingClientRect();
    const top = box?.top ?? 0, bottom = box?.bottom ?? window.innerHeight;
    const delta = y < top + 32 ? -Math.min(18, Math.ceil((top + 32 - y)/2)) : y > bottom - 32 ? Math.min(18, Math.ceil((y - bottom + 32)/2)) : 0;
    if (delta) { if (el) el.scrollTop += delta; else window.scrollBy(0,delta); update(); }
    frame = requestAnimationFrame(tick);
  }
  function begin() {
    if (!source || !allowed(from, from)) { cancel(); return; }
    active = true; source.dataset.reorderDragging = 'true'; update(); frame = requestAnimationFrame(tick);
  }
  function cancel() {
    window.clearTimeout(hold); cancelAnimationFrame(frame); clearGuide();
    if (source) delete source.dataset.reorderDragging;
    source = undefined; active = false; touch = false; from = -1; to = -1;
    window.removeEventListener('mousemove', mouseMove); window.removeEventListener('mouseup', finish);
    window.removeEventListener('touchmove', touchMove); window.removeEventListener('touchend', finish);
    window.removeEventListener('touchcancel', cancel); window.removeEventListener('blur', cancel);
  }
  function finish(event: Event) {
    const a = from, b = to, commit = active && a !== b && allowed(a,b);
    if (active && event.cancelable) event.preventDefault();
    const focus = source; cancel();
    if (commit) { options.move(a,b); queueMicrotask(() => { const row = rows().find(item => Number(item.dataset.reorderIndex) === b); (row ?? focus)?.focus({preventScroll:true}); }); }
  }
  function mouseMove(event: MouseEvent) {
    x = event.clientX; y = event.clientY;
    if (!active && Math.hypot(x-startX,y-startY) >= 5) begin();
    if (active) { event.preventDefault(); update(); }
  }
  function touchMove(event: TouchEvent) {
    const finger = event.touches[0]; if (!finger || event.touches.length !== 1) { cancel(); return; }
    x=finger.clientX; y=finger.clientY;
    if (!active && Math.hypot(x-startX,y-startY) > 8) { cancel(); return; }
    if (active) { if (event.cancelable) event.preventDefault(); update(); }
  }
  function prepare(el: HTMLElement, index: number, clientX: number, clientY: number, isTouch: boolean) {
    cancel(); if (!allowed(index,index)) return false;
    source=el; from=index; startX=x=clientX; startY=y=clientY; touch=isTouch;
    window.addEventListener('blur', cancel);
    return true;
  }
  function excluded(target: Element, row: HTMLElement) {
    return !!target.closest(exclude) && !options.allowStart?.(target,row);
  }
  onCleanup(cancel);
  return {
    nativeOver(index: number, event: DragEvent) {
      from=index; y=event.clientY; update();
      if (to >= 0 && to !== from) { event.preventDefault(); return true; }
      return false;
    },
    nativeDrop(event: DragEvent) {
      const a=from,b=to; cancel();
      if (a!==b && allowed(a,b)) { event.preventDefault(); options.move(a,b); return true; }
      return false;
    },
    nativeEnd: cancel,
    row(index: () => number) {
      return {
        'data-reorder-list': list,
        get 'data-reorder-index'() { return index(); },
        get tabIndex() { return allowed(index(),index()) ? 0 : undefined; },
        onMouseDown(event: MouseEvent & { currentTarget: HTMLElement }) {
          if (options.nativeMouse?.() || event.button !== 0 || excluded(event.target as Element,event.currentTarget)) return;
          if (!prepare(event.currentTarget,index(),event.clientX,event.clientY,false)) return;
          event.preventDefault(); event.currentTarget.focus({preventScroll:true});
          window.addEventListener('mousemove',mouseMove); window.addEventListener('mouseup',finish);
        },
        onTouchStart(event: TouchEvent & { currentTarget: HTMLElement }) {
          if (event.touches.length !== 1 || excluded(event.target as Element,event.currentTarget)) return;
          const f = event.touches[0]!;
          if (!prepare(event.currentTarget,index(),f.clientX,f.clientY,true)) return;
          hold=window.setTimeout(begin,350);
          window.addEventListener('touchmove',touchMove,{passive:false}); window.addEventListener('touchend',finish,{passive:false});
          window.addEventListener('touchcancel',cancel);
        },
        onContextMenu(event: MouseEvent) { if (touch && active) event.preventDefault(); },
        onKeyDown(event: KeyboardEvent & {currentTarget:HTMLElement}) {
          if (event.target !== event.currentTarget || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return;
          if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
          const a=index(), b=a+(event.key==='ArrowUp'?-1:1);
          if (!allowed(a,b)) return;
          event.preventDefault(); options.move(a,b);
          queueMicrotask(() => rows().find(row => Number(row.dataset.reorderIndex) === b)?.focus({preventScroll:true}));
        },
      };
    },
  };
}
