import { presentLayer } from './layerMotion';

const dismissals = new WeakMap<HTMLDialogElement, AbortController>();

function cancel(panel:HTMLDialogElement) {
  if (!panel.open) return;
  const event = new Event('cancel',{cancelable:true});
  if(panel.dispatchEvent(event))panel.close();
}

// Use the same cancellation path as Escape. In particular a busy operation
// or unsaved form can decline the close. Never dismiss on a drag out of a form.
export function showModal(panel:HTMLDialogElement, layer:'modal'|'drawer'='modal') {
  if (layer === 'modal') presentLayer(panel,'modal');
  else panel.dataset.layer = 'drawer';
  if (typeof panel.showModal !== 'function') {panel.setAttribute('open','');return;}
  if ('closedBy' in HTMLDialogElement.prototype) {
    panel.setAttribute('closedby','any');
    panel.showModal();
    return;
  }
  dismissals.get(panel)?.abort();
  const lifetime=new AbortController();
  dismissals.set(panel,lifetime);
  const {signal}=lifetime;
  const outside=(e:MouseEvent)=>{
    const r=panel.getBoundingClientRect();
    return e.target===panel && (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom);
  };
  let pressed=false;
  panel.addEventListener('pointerdown',e=>{pressed=e.button===0 && outside(e);},{signal});
  panel.addEventListener('click',e=>{
    if(pressed && outside(e)){e.stopPropagation();cancel(panel);}
    pressed=false;
  },{capture:true,signal});
  panel.addEventListener('close',()=>lifetime.abort(),{once:true,signal});
  panel.showModal();
}

export function hasOpenModal(ignore?: HTMLDialogElement): boolean {
  for (const dialog of document.querySelectorAll<HTMLDialogElement>('dialog[open]')) {
    if (dialog === ignore || dialog.closest('[hidden],[inert]')) continue;
    try {
      if (dialog.matches(':modal')) return true;
    } catch { /* jsdom may not support :modal */ }
    if (dialog.dataset.layer === 'modal' || dialog.dataset.layer === 'drawer') return true;
  }
  return false;
}

export function showDropdown(
  panel:HTMLDialogElement,
  anchor:HTMLElement,
  side:'bottom'|'bottom-center'|'right'='bottom',
  size?: { width?: string; maxHeight?: string; overflow?: string },
) {
  const controller=new AbortController();
  const {signal}=controller;
  panel.dataset.dropdown='true';
  panel.setAttribute('aria-modal','false');
  Object.assign(panel.style,{position:'fixed',inset:'auto',margin:'0',zIndex:'50',
    width:size?.width ?? 'min(23rem,calc(100vw - 16px))',
    maxHeight:size?.maxHeight ?? 'min(28rem,65dvh)',
    overflow:size?.overflow ?? 'auto',
    boxShadow:'var(--menu-shadow)'});
  if(typeof panel.show==='function')panel.show();else panel.setAttribute('open','');
  trackDropdown(panel,anchor,side,signal);
  document.addEventListener('pointerdown',e=>{
    if(hasOpenModal(panel))return;
    if(e.target instanceof Node && !panel.contains(e.target) && !anchor.contains(e.target))cancel(panel);
  },{signal,capture:true});
  document.addEventListener('keydown',e=>{
    if(!e.isComposing && e.keyCode !== 229 && e.key==='Escape' && !e.defaultPrevented && panel.open) {
      if(hasOpenModal(panel))return;
      const search=e.target;
      if(search instanceof Element && search.closest('[data-combo-popup]'))return;
      if(search instanceof HTMLInputElement && search.hasAttribute('data-escape-clear') && search.value && panel.contains(search)) {
        e.preventDefault();e.stopPropagation();
        search.value='';
        search.dispatchEvent(new Event('input',{bubbles:true}));
        return;
      }
      e.preventDefault();e.stopPropagation();cancel(panel);anchor.focus({preventScroll:true});
    }
  },{signal,capture:true});
  return ()=>{controller.abort();panel.close();};
}

export function trackDropdown(panel:HTMLElement,anchor:HTMLElement,side:'bottom'|'bottom-center'|'bottom-end'|'right',signal:AbortSignal) {
  // Only ComboBox owns its transition. Other menus can contain a listbox.
  if (!panel.hasAttribute('data-combo-popup'))
    presentLayer(panel,'menu',signal);
  const place=()=>{
    const r=anchor.getBoundingClientRect();
    if(side==='right' && r.right+6+panel.offsetWidth<=innerWidth-8) {
      panel.dataset.dropdownSide='right';
      panel.style.left=r.right+6+'px';
      panel.style.top=Math.max(8,Math.min(r.top,innerHeight-panel.offsetHeight-8))+'px';
      return;
    }
    const below=innerHeight-r.bottom-8;
    delete panel.dataset.dropdownSide;
    const top=below>=panel.offsetHeight+5 || below>r.top ? r.bottom+5 : r.top-panel.offsetHeight-5;
    const left=side==='bottom-end' ? r.right-panel.offsetWidth : side==='bottom-center' ? (innerWidth-panel.offsetWidth)/2 : r.left;
    panel.style.top=Math.max(8,Math.min(top,innerHeight-panel.offsetHeight-8))+'px';
    panel.style.left=Math.max(8,Math.min(left,innerWidth-panel.offsetWidth-8))+'px';
  };
  place();
  const observer=typeof ResizeObserver==='undefined'?null:new ResizeObserver(place);
  observer?.observe(panel);
  observer?.observe(anchor);
  window.addEventListener('resize',place,{signal});
  window.addEventListener('scroll',place,{signal,capture:true});
  signal.addEventListener('abort',()=>observer?.disconnect(),{once:true});
}

// Point menus should not make the workspace inert or consume the next outside click.
export function showContextMenu(panel: HTMLDialogElement) {
  const scope = new AbortController();
  const {signal} = scope;
  presentLayer(panel,'menu',signal);
  panel.setAttribute('aria-modal','false');
  panel.style.position = 'fixed';
  panel.style.zIndex = '50';
  if (typeof panel.show === 'function') panel.show();
  else panel.setAttribute('open','');
  const outside = (e: Event) => {
    if (e.target instanceof Node && !panel.contains(e.target)) cancel(panel);
  };
  document.addEventListener('pointerdown',outside,{capture:true,signal});
  document.addEventListener('focusin',outside,{signal});
  document.addEventListener('keydown',e => {
    if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229 || e.defaultPrevented || !panel.open) return;
    e.preventDefault();
    cancel(panel);
  },{signal});
  return () => { scope.abort(); panel.close(); };
}
