export function changeHeading(el: HTMLTextAreaElement, event: KeyboardEvent, update:(value:string)=>void) {
  if (event.defaultPrevented || !event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey || event.isComposing ||
    event.keyCode === 229 || el.readOnly || !['BracketRight','BracketLeft'].includes(event.code)) return;
  const {value,selectionStart:pos} = el;
  const start = pos ? value.lastIndexOf('\n',pos-1)+1 : 0;
  const line = value.slice(start).split('\n',1)[0] || '';
  const previous = line.match(/^(#{1,6})(?:[ \t]+|$)/);
  const level = previous?.[1]?.length ?? 0;
  const next = level + (event.code === 'BracketRight' ? 1 : -1);
  event.preventDefault();
  if (next < 0 || next > 6) return;
  const replacement = next ? '#'.repeat(next) + ' ' : '';
  el.setRangeText(replacement,start,start+(previous?.[0].length ?? 0),'preserve');
  el.setSelectionRange(Math.max(start,pos + replacement.length - (previous?.[0].length ?? 0)),
    Math.max(start,pos + replacement.length - (previous?.[0].length ?? 0)));
  update(el.value);
}
