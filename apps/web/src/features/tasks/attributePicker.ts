import { trackDropdown } from '../../shell/layers';

export function showAttributePicker(panel:HTMLElement,anchor:HTMLButtonElement,close:()=>void) {
  const controller = new AbortController();
  const {signal} = controller;
  if (typeof panel.showPopover === 'function') {
    panel.popover = 'manual';
    panel.showPopover();
  }
  trackDropdown(panel,anchor,'bottom',signal);
  panel.querySelector<HTMLElement>('[data-autofocus],input[type="search"],button:enabled')?.focus({preventScroll:true});
  document.addEventListener('pointerdown',event => {
    if (!panel.hasAttribute('data-keep-picker') && event.target instanceof Element && event.target.closest('[data-keep-picker]')) return;
    if (event.target instanceof Node && !panel.contains(event.target) && !anchor.contains(event.target))
      close();
  },{capture:true,signal});
  document.addEventListener('keydown',event => {
    if (!panel.hasAttribute('data-keep-picker') && event.target instanceof Element && event.target.closest('[data-keep-picker]')) return;
    if (event.key !== 'Escape' || (event.isComposing || event.keyCode === 229) || event.defaultPrevented) return;
    event.preventDefault();
    event.stopPropagation();
    close();
    anchor.focus({preventScroll:true});
  },{capture:true,signal});
  return () => controller.abort();
}
