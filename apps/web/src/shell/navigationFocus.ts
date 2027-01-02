/** Move focus without selecting a destination or overriding modified browser shortcuts. */
export function moveNavigationFocus(event: KeyboardEvent, rows: HTMLElement[], horizontal = false) {
  const key = horizontal && event.key==='ArrowLeft' ? 'ArrowUp' : horizontal && event.key==='ArrowRight' ? 'ArrowDown' : event.key;
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
    event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
    !rows.length || !['Home','End','ArrowDown','ArrowUp'].includes(key)) return;
  event.preventDefault();
  event.stopPropagation();
  const index = rows.findIndex(row => row === document.activeElement);
  const next = key === 'Home' ? 0 : key === 'End' ? rows.length - 1 :
    (index + (key === 'ArrowUp' ? -1 : 1) + rows.length) % rows.length;
  rows[next]?.focus();
}
