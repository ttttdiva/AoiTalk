import { onSettled } from 'solid-js';

// Left/Right arrows outside editors and transient menus move the displayed period.
export function usePeriodNavigation(enabled: () => boolean, move: (amount: -1 | 1) => void) {
  onSettled(() => {
    function navigate(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.altKey ||
          event.ctrlKey || event.metaKey || event.shiftKey || !enabled()) return;
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const target = event.target;
      if (target instanceof Element && target.closest(
        'input, textarea, select, [contenteditable], [role="dialog"], [role="menu"], [role="listbox"], [role="combobox"], [role="slider"], [role="tablist"]'
      )) return;
      if (document.querySelector('dialog[open]') ||
          (typeof HTMLElement.prototype.showPopover === 'function' && document.querySelector(':popover-open:not([inert])'))) return;
      event.preventDefault();
      if (!event.repeat) move(event.key === 'ArrowLeft' ? -1 : 1);
    }
    window.addEventListener('keydown', navigate);
    return () => window.removeEventListener('keydown', navigate);
  });
}
