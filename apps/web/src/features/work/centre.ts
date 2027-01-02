/** Keep the column of a conversation in the middle of the window, whatever stands beside it.
 * `--off-centre` says how far the pane's own middle is from it; the stylesheets move the column back as far as there is room. */
export function followCentre(pane: HTMLElement) {
  if (typeof ResizeObserver === 'undefined') return;
  const measure = () => {
    const { left, right } = pane.getBoundingClientRect();
    pane.style.setProperty('--off-centre', Math.round((left + right - window.innerWidth) / 2) + 'px');
  };
  measure();
  const observer = new ResizeObserver(measure);
  observer.observe(pane);
  window.addEventListener('resize', measure);
  return () => { observer.disconnect(); window.removeEventListener('resize', measure); };
}
