import { createMemo, createSignal, createUniqueId, For, Show } from 'solid-js';
import { trackDropdown } from '../../shell/layers';
import { candidateMatches, commandFragment, commandSuggestions, dateHint, type Suggestion } from './commands';
import { useLoad } from './data';
import { pathId, resourceColor, type Space, type Tag, type Workspace } from './model';
import css from './TaskCompletion.module.css';

type Options = {
  ctx:()=>Workspace;
  project:()=>string;
  selected:()=>string[];
  tags?:()=>Tag[];
  spaces?:()=>Space[];
  move?:()=>boolean;
  accept?:(value:string)=>void;
};

/** Keep focus and IME ownership on the original field, including inside a task dialog. */
export function createTaskCompletion(options:Options) {
  const id = createUniqueId();
  const [field,setField] = createSignal<HTMLInputElement|HTMLTextAreaElement>();
  const [text,setText] = createSignal('');
  const [active,setActive] = createSignal(0);
  const [explicit,setExplicit] = createSignal(false);
  const token = createMemo(() => commandFragment(text()));
  const remoteTags = useLoad<Tag[]>(() => !options.tags && token()?.command === 't' &&
    options.project() ? '/api/projects/' + pathId(options.project()) + '/tags' : '');
  const spaces = useLoad<{spaces:Space[]}>(() => !options.spaces && token()?.command === 'm' &&
    options.move?.() !== false ? '/api/spaces' : '');
  const choices = createMemo(() => {
    const current = token();
    return current ? commandSuggestions(current,options.ctx(),options.tags?.() ?? remoteTags.data() ?? [],
      options.selected(),options.spaces?.() ?? spaces.data()?.spaces ?? [],options.move?.() !== false) : [];
  });
  const hint = createMemo(() => token() && dateHint(token()!));
  const index = () => active() < choices().length ? active() : 0;
  const visible = () => !!field() && (!!choices().length || !!hint() || !!remoteTags.error());
  let panel:HTMLDivElement | undefined;
  function close() { setText(''); setField(undefined); }
  function input(element:HTMLInputElement|HTMLTextAreaElement) {
    setText(element.value);
    setField(element);
    setActive(0);
    setExplicit(false);
  }
  function replace(text:string, accepted?:string) {
    const element = field();
    if (!element) return;
    element.value = text;
    element.dispatchEvent(new Event('input',{bubbles:true}));
    element.focus({preventScroll:true});
    if (accepted) {
      close();
      options.accept?.(accepted);
    }
  }
  function choose(choice:Suggestion) {
    const current = token();
    if (!current) return;
    if (current.value === undefined) {
      replace(current.before + choice.value + ' ');
    } else {
      const prefix = current.before + '/' + current.command + ' ';
      if(current.command==='due' || current.command==='start') replace(prefix + choice.value + ' ');
      else replace(prefix + choice.value,prefix + (choice.id || choice.value));
    }
  }
  function highlight(i:number) {
    setExplicit(true);
    setActive(i);
    panel?.querySelector<HTMLElement>('[data-choice="'+i+'"]')?.scrollIntoView?.({block:'nearest'});
  }
  function key(e:KeyboardEvent) {
    if (e.isComposing || e.keyCode === 229 || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return false;
    const current = token();
    if (!current || !visible()) return false;
    const rows = choices();
    const completion = hint()?.completion;
    if (e.key === 'Escape') close();
    else if (rows.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      highlight((index() + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length);
    } else if (rows.length && (e.key === 'Enter' || e.key === 'Tab')) {
      let selected = rows[index()];
      if (current.value !== undefined && !explicit() && rows.length > 1) {
        const exact = rows.filter(row => candidateMatches(row,current.value!,true));
        selected = exact.length === 1 ? exact[0] : undefined;
      }
      if (selected && !e.repeat) choose(selected);
    } else if (e.key === 'Tab' && completion && text().trim() !== current.before + '/' + current.command + ' ' + completion) {
      if (!e.repeat) replace(current.before + '/' + current.command + ' ' + completion + ' ');
    } else return false;
    e.preventDefault();
    e.stopPropagation();
    return true;
  }
  function attach(el:HTMLDivElement) {
    panel = el;
    const initialAnchor = field();
    if (!initialAnchor) return;
    const controller = new AbortController();
    const width = () => { el.style.width = Math.max(270,initialAnchor.getBoundingClientRect().width) + 'px'; };
    width();
    window.addEventListener('resize',width,{signal:controller.signal});
    trackDropdown(el,initialAnchor,'bottom',controller.signal);
    initialAnchor.setAttribute('aria-controls',id);
    initialAnchor.setAttribute('aria-autocomplete','list');
    return () => {
      controller.abort();
      initialAnchor.removeAttribute('aria-controls');
      initialAnchor.removeAttribute('aria-autocomplete');
      if (panel === el) panel = undefined;
    };
  }
  const menu = () => <Show when={visible()}>
    <div id={id} class={css.menu} ref={attach} onMouseDown={e => e.preventDefault()}>
      <Show when={choices().length}>
        <Show when={token()?.value !== undefined}>
          <div class={css.hint}>{token()?.command === 'm' ? 'プロジェクト選択' : token()?.command === 't' ? 'タグ選択' : '候補'}
            <span>↑↓ 選択　Enter・Tab 確定</span></div>
        </Show>
        <div role="listbox" aria-label="タスクコマンドの候補">
          <For each={choices()}>{(choice,i) =>
            <button type="button" role="option" tabindex="-1" data-choice={i()}
              aria-selected={index() === i() ? 'true' : 'false'}
              onMouseMove={() => {if (index() !== i() || !explicit()) highlight(i());}}
              onClick={() => choose(choice)}>
              <Show when={choice.example}><code>{choice.value}</code></Show>
              <Show when={resourceColor(choice.color)}>{color => <i style={{'background-color':color()}}/>}</Show>
              <span>{choice.label}</span>
              <Show when={choice.checked}><strong>✓</strong></Show>
              <Show when={choice.example}><small>{choice.example}</small></Show>
            </button>}
          </For>
        </div>
      </Show>
      <Show when={hint()}>{value =>
        <div role="status" class={css.hint}>/{token()?.command}　{value().label} → {value().display}
          <Show when={value().completion}><span>Tab　{value().completion}</span></Show>
        </div>}
      </Show>
      <Show when={remoteTags.error()}><p role="alert">{remoteTags.error()}</p></Show>
    </div>
  </Show>;
  return {input,key,close,menu};
}
