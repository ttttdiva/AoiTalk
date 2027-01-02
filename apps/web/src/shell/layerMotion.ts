import '../styles/layers.css';
import { menuExit, reducedMotion, riseExit } from './motion';

type Kind = 'modal' | 'menu';
const modals = new WeakMap<Node, HTMLElement>();
const reduced = reducedMotion;

// Solid owns conditional panels. After disposal keep only the original, inert
// DOM for the last few frames. A manual popover preserves top-layer painting
// without keeping the workspace modal or intercepting the next pointer event.
export function presentLayer(panel: HTMLElement, kind: Kind, signal?: AbortSignal) {
  panel.dataset.layer = kind;
  if (!panel.parentNode || !panel.showPopover || !panel.animate || reduced()) return;
  const parent = panel.parentNode;

  // A loading preview and its resolved dialog occupy one slot in the same
  // Solid commit. Keep the backdrop steady across that replacement.
  const label = panel.getAttribute('aria-label');
  if (kind === 'modal') {
    const previous = modals.get(parent);
    if (label && previous && !previous.isConnected && previous.getAttribute('aria-label') === label)
      panel.dataset.continued = '';
    else delete panel.dataset.continued;
    modals.set(parent,panel);
  }

  let painted = false;
  const frame = requestAnimationFrame(() => { painted = true; });
  const removed = new MutationObserver(() => {
    if (!panel.isConnected) finish();
  });
  removed.observe(parent, {childList:true});
  function finish() {
    removed.disconnect();
    cancelAnimationFrame(frame);
    signal?.removeEventListener('abort', finish);
    panel.removeEventListener('close', finish);
    queueMicrotask(() => {
      if (kind === 'modal') {
        const current = modals.get(parent);
        if (current === panel) modals.delete(parent);
        else if (current?.hasAttribute('data-continued')) return;
      }
      if (!painted || document.hidden || reduced()) return;
      // Persistent panels use native discrete display/overlay transitions.
      if (panel.isConnected || panel.querySelector('iframe,object,embed,video,audio')) return;
      panel.inert = true;
      panel.setAttribute('aria-hidden','true');
      panel.removeAttribute('open');
      panel.popover = 'manual';
      panel.dataset.leaving = '';
      document.body.append(panel);
      try {
        panel.showPopover();
        const exit = panel.animate(...(kind === 'menu' ? menuExit : riseExit));
        const release = () => panel.remove();
        exit.finished.then(release,release);
      } catch {
        panel.remove();
      }
    });
  }
  signal?.addEventListener('abort',finish,{once:true});
  panel.addEventListener('close',finish,{once:true});
}
