import { createSignal, For, Show, untrack } from 'solid-js';
import { Portal } from '@solidjs/web';
import { Icon } from '../../Icon';
import { sessionSignal, type ScreenProps } from '../../platform';
import { routeUrl } from '../../shell/routes';
import shell from '../../shell/shell.module.css';
import s from './library.module.css';

const tabs = [
  ['docs','項目'], ['memories','記憶'], ['minutes','議事録'], ['clips','クリップ'],
] as const;

// Search text stays inside the authenticated session and never enters browser history.
const queries = new WeakMap<AbortSignal, { actor:string; text:string }>();

export function createLibrary(screen:ScreenProps) {
  const session = sessionSignal();
  const actor = untrack(()=>screen.user?.id);
  const saved = queries.get(session);
  const initial = untrack(()=>screen.memoryQuery) || (actor && saved?.actor === actor ? saved.text : '');
  const [input, setInput] = createSignal(initial);
  const [request, setRequest] = createSignal({text:initial});
  function submit(value:string) {
    const text = value.trim();
    if (actor) queries.set(session, {actor,text});
    setInput(text);
    setRequest({text});
  }
  const tab = () => screen.route.section === 'memories' ? 'memories' :
    screen.route.sub === 'minutes' || screen.route.sub === 'clips' ? screen.route.sub : 'docs';
  return {screen, initial, tab, input, setInput, request, submit};
}
export type Library = ReturnType<typeof createLibrary>;

export function LibraryBar(props:{library:Library; disabled?:boolean; search?:(value:string)=>void}) {
  const library = untrack(()=>props.library);
  let field!:HTMLInputElement;
  let composing = false;
  function submit(value:string) {
    if (props.disabled) return;
    if (props.search) props.search(value);
    else library.submit(value);
  }
  const Bar = () => <>
    <nav class={shell.subnav} aria-label="Docsの切り替え">
      <For each={tabs}>{([key,title]) => {
        const section = key==='memories' ? key : 'docs';
        const sub = key==='minutes'||key==='clips' ? key : undefined;
        return <a href={routeUrl(section,undefined,sub)} aria-current={key===library.tab()?'page':undefined}
          onKeyDown={event=>{
            if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
            const links = event.currentTarget.parentElement!.querySelectorAll('a');
            const offset = event.key==='ArrowLeft' ? -1 : event.key==='ArrowRight' ? 1 : 0;
            if (!offset) return;
            event.preventDefault();
            links[([...links].indexOf(event.currentTarget)+offset+links.length)%links.length]?.focus();
          }}
          onClick={event=>{
            if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            if (key!==library.tab()) library.screen.navigate(section,undefined,sub);
          }}>{title}</a>;
      }}</For>
    </nav>
    <form role="search" class={s.search} onSubmit={event=>{event.preventDefault();if (composing) return;
      if (!field.value.trim() && !library.request().text) { field.focus(); return; }
      submit(field.value);}}>
        <input ref={field} type="search" name="q" maxlength="200" autocomplete="off" aria-label="Docsを検索"
          placeholder={library.tab()==='memories' ? '記憶を検索' : 'Docsを検索…'} disabled={props.disabled} value={library.input()}
          onCompositionStart={()=>{composing=true;}} onCompositionEnd={()=>{composing=false;}}
          onInput={event=>{
            const text = event.currentTarget.value;
            library.setInput(text);
            if (!event.isComposing && !text && (library.request().text || library.tab()==='docs')) submit('');
          }}
          onKeyDown={event=>{
            if (event.isComposing || event.keyCode===229) return;
            if (event.key==='Escape') {event.preventDefault();submit('');}
          }}/>
        <button class="icon" disabled={props.disabled} aria-label="検索" title="検索"><Icon name="search"/></button>
    </form>
  </>;
  // The shared header holds these on a wide screen, so the tabs never stand in a second row.
  return <Show when={library.screen.headerTools} fallback={<div class={s.bar}><Bar/></div>}>{place=>
    <Portal mount={place()}><Bar/></Portal>}
  </Show>;
}
