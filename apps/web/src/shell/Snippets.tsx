import { createContext, createMemo, createSignal, createUniqueId, For, Show, useContext } from 'solid-js';
import css from './snippets.module.css';

export type Snippet = {prefix:string;body:string;description?:string;quickAccess?:boolean};
export type SnippetStatus = 'loading' | 'ready' | 'error';
export type Library = {
  read: () => Snippet[] | undefined;
  replace: (items: Snippet[]) => void;
  status?: () => SnippetStatus;
  error?: () => string;
  reload?: () => void;
};
export const Snippets = createContext<Library | null>(null);

export function parseSnippets(raw:unknown):Snippet[] | undefined {
  if (raw == null) return [];
  if (!Array.isArray(raw) || !raw.every(item => item && typeof item.prefix === 'string' &&
    typeof item.body === 'string' && (item.description == null || typeof item.description === 'string'))) return undefined;
  return raw as Snippet[];
}

export function inChatCode(el:HTMLTextAreaElement) {
  const {value,selectionStart:cursor} = el;
  if (!value.includes('```')) return false;
  let start = -1;
  for (const line of value.matchAll(/^[ \t]*```([^`\n]*)$/gm)) {
    if (start < 0) start = line.index + line[0].length + 1;
    else if (!line[1]?.trim()) {
      if (cursor >= start && cursor < line.index) return true;
      start = -1;
    }
  }
  return false;
}

export function createCompletion(chat = false) {
  const library = useContext(Snippets);
  const menuId = createUniqueId();
  const [prefix,setPrefix] = createSignal('');
  // Settings may arrive after the user typed or focused a restored draft.
  const choices = createMemo(() => {
    const value = prefix();
    return value ? library?.read()?.filter(item => item.prefix.startsWith(value)) ?? [] : [];
  });
  const [selected,setIndex] = createSignal(0);
  const index = () => selected() < choices().length ? selected() : 0;
  let field:HTMLTextAreaElement | undefined;
  let word = '', end = 0;
  function close() { setPrefix(''); field = undefined; }
  function input(el:HTMLTextAreaElement) {
    if (!library || el.readOnly || el.disabled || el.selectionStart !== el.selectionEnd || (chat && inChatCode(el))) return close();
    end = el.selectionStart;
    let from = end;
    while (from && !/\s/u.test(el.value.charAt(from-1))) from--;
    word = el.value.slice(from,end);
    if (!word || (chat && (word.startsWith('@') || (!from && word.startsWith('/'))))) return close();
    field = el;
    setPrefix(word);
    setIndex(0);
  }
  function valid(el:HTMLTextAreaElement) {
    return field === el && !el.readOnly && !el.disabled && end === el.selectionStart && end === el.selectionEnd &&
      el.value.slice(end-word.length,end) === word && !(chat && inChatCode(el));
  }
  function pick(item:Snippet) {
    const el = field;
    if (!el || !valid(el)) return close();
    const from = end - word.length;
    if (el.maxLength >= 0 && el.value.length - word.length + item.body.length > el.maxLength) return;
    el.setRangeText(item.body,from,end,'end');
    el.dispatchEvent(new Event('input',{bubbles:true}));
    close();
    el.focus();
  }
  function key(e:KeyboardEvent & {currentTarget:HTMLTextAreaElement}) {
    const items = choices();
    if (!items.length || e.defaultPrevented || e.isComposing || e.keyCode === 229 ||
        e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (!valid(e.currentTarget)) return close();
    if (!['Enter','Tab','Escape','ArrowDown','ArrowUp'].includes(e.key)) { if (['Home','End','ArrowLeft','ArrowRight'].includes(e.key)) close(); return; }
    e.preventDefault();
    e.stopPropagation();
    if (e.key === 'Escape') return close();
    if (e.key === 'Enter' || e.key === 'Tab') { if (!e.repeat) pick(items[index()]!); return; }
    const next = (index() + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    setIndex(next);
    listEl?.children[next]?.scrollIntoView?.({block:'nearest'});
  }
  let listEl:HTMLDivElement | undefined;
  function list() {
    return <Show when={choices().length}>
      <div id={menuId} class={css.suggestions} ref={el=>{listEl=el;}} role="listbox" aria-label="スニペット候補">
        <For each={choices()}>{(item,i)=>
          <button id={menuId+'-'+i()} type="button" role="option" tabindex="-1" aria-selected={index()===i()?'true':'false'}
            onMouseDown={e=>e.preventDefault()} onClick={()=>pick(item)}>
            <strong>{item.prefix}</strong><span>{item.description || item.body}</span>
          </button>}
        </For>
      </div>
    </Show>;
  }
  return {input,key,close,list,menu:()=>choices().length?menuId:undefined,
    active:()=>choices().length?menuId+'-'+index():undefined};
}
