import { createEffect, createMemo, createSignal, createUniqueId, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from './Icon';
import { trackDropdown } from './shell/layers';
import { menuExit, reducedMotion } from './shell/motion';
import s from './Choice.module.css';

export type ChoiceOption = {
  value: string;
  label: string;
  disabled?: boolean | undefined;
  icon?: Parameters<typeof Icon>[0]['name'] | (() => JSX.Element) | undefined;
  color?: string | undefined;
  group?: string | undefined;
  shortcut?: string | undefined;
};

type Props = {
  label: string;
  value: string;
  options: readonly ChoiceOption[];
  onChange: (value: string) => void;
  disabled?: boolean | undefined;
  class?: string | undefined;
  searchLabel?: string | undefined;
  searchable?: boolean | undefined;
  placeholder?: string | undefined;
  name?: string | undefined;
  title?: string | undefined;
  id?: string | undefined;
};

function Mark(props: { option: ChoiceOption }) {
  const content = () => {
    const icon = props.option.icon;
    return typeof icon === 'function' ? icon() : icon ? <Icon name={icon}/> : <i/>;
  };
  return <Show when={props.option.icon || props.option.color}>
    <span aria-hidden="true" class={s.mark} style={{color:props.option.color}}>
      {content()}
    </span>
  </Show>;
}

/** Controlled single selection. The button always reflects the owner's accepted value. */
export function Choice(props: Props) {
  const id = createUniqueId();
  let trigger!: HTMLButtonElement;
  const [open,setOpen] = createSignal(false);
  const [menu,setMenu] = createSignal<{initial:string}>();
  let dismiss: (() => void) | undefined;
  const selected = createMemo(() => props.options.find(row => row.value === props.value));
  const label = () => selected()?.label ?? props.placeholder ?? (props.value || '未選択');

  function close(restore = true) {
    if (!untrack(open)) return;
    setOpen(false);
    if (restore && trigger.isConnected) trigger.focus({preventScroll:true});
    if (dismiss) dismiss();
    else setMenu();
  }
  function show(term = '') {
    if (props.options.length===1) {
      const row=props.options[0]!;
      if (!props.disabled && !row.disabled && !selected()) {
        trigger.dispatchEvent(new Event('change',{bubbles:true}));
        props.onChange(row.value);
      }
      return;
    }
    if (props.disabled || trigger.matches(':disabled')) return;
    setMenu({initial:term});
    setOpen(true);
  }
  function choose(row: ChoiceOption) {
    if (!open() || props.disabled || trigger.matches(':disabled') || row.disabled) return;
    close();
    if (row.value === props.value) return;
    // Notify enclosing dirty-state guards even when no named form field is needed.
    trigger.dispatchEvent(new Event('change',{bubbles:true}));
    props.onChange(row.value);
  }
  createEffect(() => props.disabled, disabled => { if (disabled) close(false); });

  function Panel(initial: string) {
    let panel!: HTMLDivElement;
    let list!: HTMLDivElement;
    let input: HTMLInputElement | undefined;
    const [query,setQuery] = createSignal(props.searchable ? initial : '');
    const [cursor,setCursor] = createSignal<string>();
    const rows = createMemo(() => {
      const q = query().trim().toLocaleLowerCase();
      return q ? props.options.filter(row => ((row.group ?? '') + ' ' + row.label).toLocaleLowerCase().includes(q)) : props.options;
    });
    const enabled = createMemo(() => rows().filter(row => !row.disabled));
    const active = createMemo(() => enabled().find(row => row.value === (cursor() ?? props.value)) ?? enabled()[0]);
    const activeId = () => active() ? id + '-' + rows().indexOf(active()!) : undefined;
    let prefix = '';
    let lastKey = 0;
    function shortcutMatch(key: string) {
      const upper = key.toLocaleUpperCase();
      return enabled().find(row => row.shortcut?.toLocaleUpperCase() === upper);
    }
    function typeahead(key: string) {
      const now = performance.now();
      prefix = (now - lastKey < 600 ? prefix : '') + key.toLocaleLowerCase();
      lastKey = now;
      const match = enabled().find(row => row.label.toLocaleLowerCase().startsWith(prefix));
      if (match) setCursor(match.value);
    }
    function keydown(event: KeyboardEvent) {
      event.stopPropagation();
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Tab') { close(); return; }
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      const items = enabled();
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        const next = items.indexOf(active()!) + (event.key === 'ArrowDown' ? 1 : -1);
        setCursor(items[(next + items.length) % items.length]?.value);
      } else if (!input && event.key === 'Home') setCursor(items[0]?.value);
      else if (!input && event.key === 'End') setCursor(items.at(-1)?.value);
      else if (event.key === 'Enter' || (!input && event.key === ' ')) {
        const row = active();
        if (row && !event.repeat) choose(row);
      } else if (!input && event.key.length === 1) {
        const match = shortcutMatch(event.key);
        if (match) {
          if (!event.repeat) choose(match);
        } else typeahead(event.key);
      } else return;
      event.preventDefault();
    }
    createEffect(activeId, current => {
      if (current) document.getElementById(current)?.scrollIntoView?.({block:'nearest'});
    });
    onSettled(() => {
      const scope = new AbortController();
      const capture = {capture:true,signal:scope.signal};
      if (typeof panel.showPopover === 'function') {
        panel.popover = 'manual';
        panel.showPopover();
      }
      panel.style.setProperty('--anchor-width',trigger.offsetWidth + 'px');
      trackDropdown(panel,trigger,'bottom',scope.signal);
      (input ?? list).focus({preventScroll:true});
      if (!input && initial) {
        const match = shortcutMatch(initial);
        if (match) setCursor(match.value);
        else typeahead(initial);
      }
      function outside(event: Event) {
        if (event.target instanceof Node && !panel.contains(event.target) && !trigger.contains(event.target)) close(false);
      }
      document.addEventListener('pointerdown',outside,capture);
      document.addEventListener('focusin',outside,capture);
      // Nested dropdowns handle Escape on document capture. Only dismiss this innermost layer.
      window.addEventListener('keydown',event => {
        if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
            !(event.target instanceof Node && panel.contains(event.target))) return;
        event.preventDefault();
        event.stopPropagation();
        if (input && query()) setQuery('');
        else close();
      },capture);
      let exit: Animation | undefined;
      dismiss = () => {
        scope.abort();
        if (!panel.animate || reducedMotion()) {
          setMenu();
          return;
        }
        // Release all interaction immediately, including when another picker opens.
        panel.inert = true;
        panel.style.pointerEvents = 'none';
        exit = panel.animate(...menuExit);
        exit.onfinish = () => { if (!open() && panel.isConnected) setMenu(); };
      };
      return () => {
        scope.abort();
        exit?.cancel();
        dismiss = undefined;
      };
    });

    return <div ref={panel} class={s.panel} onKeyDown={keydown}
      onClick={e => { e.stopPropagation(); e.preventDefault(); }}>
      <Show when={props.searchable}>
        <div class={s.search}>
          <Icon name="search"/>
          <input ref={input} role="combobox" aria-controls={id} aria-expanded="true" aria-autocomplete="list"
            aria-activedescendant={activeId()} placeholder="検索…" aria-label={props.searchLabel ?? props.label + 'を検索'}
            autocomplete="off" value={query()} onChange={e => e.stopPropagation()} onInput={e => {
              e.stopPropagation();
              setQuery(e.currentTarget.value);
              setCursor(undefined);
            }}/>
        </div>
      </Show>
      <div class={s.list} id={id} role="listbox" ref={list} tabindex={-1} aria-label={props.label}
        aria-activedescendant={props.searchable ? undefined : activeId()}>
        <For each={rows()} fallback={<div class={s.empty} role="status">候補がありません</div>}>{(row,index) => <>
          <Show when={row.group && rows()[index()-1]?.group !== row.group}>
            <div class={s.group} aria-hidden="true">{row.group}</div>
          </Show>
          <div class={s.option} role="option" id={id+'-'+index()}
            data-active={active() === row ? 'true' : undefined}
            aria-disabled={row.disabled ? 'true' : undefined} aria-selected={row.value === props.value ? 'true':'false'}
            aria-keyshortcuts={row.shortcut || undefined}
            onMouseDown={e => e.preventDefault()} onPointerMove={() => { if (!row.disabled) setCursor(row.value); }}
            onClick={() => choose(row)}>
            <Mark option={row}/><span class={s.text}>{row.label}</span>
            <Show when={row.value === props.value}>
              <svg aria-hidden="true" width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M3 8l3 3 7-7"/>
              </svg>
            </Show>
            <Show when={row.shortcut}><kbd class={s.key} aria-hidden="true">{row.shortcut}</kbd></Show>
          </div>
        </>}</For>
      </div>
    </div>;
  }

  return <>
    <Show when={open() || props.options.length>1 || (props.options.length===1 && !selected() && !props.options[0]?.disabled)}
      fallback={<span id={props.id} aria-label={props.label} class={s.value}>{label()}</span>}>
    <button type="button" ref={trigger} class={[s.trigger,props.class]} id={props.id}
      disabled={props.disabled} aria-label={props.label} title={props.title ?? label()}
      aria-describedby={id+'-value'} aria-expanded={open() ? 'true':'false'}
      aria-haspopup={props.options.length>1?'listbox':undefined} aria-controls={open() ? id : undefined}
      onClick={() => open() ? close() : show()} onKeyDown={event => {
        if (event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.defaultPrevented) return;
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp' || (!event.altKey && /^[\p{L}\p{N}]$/u.test(event.key))) {
          event.preventDefault();
          event.stopPropagation();
          show(event.key.length === 1 ? event.key : '');
        }
      }}>
      <Show when={selected()}>{row => <Mark option={row()}/>}</Show>
      <span id={id+'-value'} class={s.value}>{props.options.length===1?props.options[0]?.label:label()}</span>
      <Show when={props.options.length>1}><svg class={s.chevron} aria-hidden="true" width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7">
        <path d="M3 6l5 5 5-5"/>
      </svg></Show>
    </button>
    </Show>
    <Show when={props.name}><input type="hidden" name={props.name} disabled={props.disabled} value={props.value}/></Show>
    <Show when={menu()} keyed>{state => Panel(state.initial)}</Show>
  </>;
}
