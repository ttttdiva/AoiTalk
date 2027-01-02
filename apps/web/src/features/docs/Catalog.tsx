import { showModal } from '../../shell/layers';
import { createSignal, For, Match, onSettled, Show, Switch, type Component } from 'solid-js';
import type { components } from '../../openapi';
import type { ScreenProps } from '../../platform';
import { useCommand, useGuard, useLoad } from '../tasks/data';
import { idPart } from './api';
import css from './catalog.module.css';
import { Notice } from './CatalogNotice';

// Some distributions do not ship the music and shared-image views.
const Music = Object.values(import.meta.glob<{default: Component<{open:(id:string)=>void}>}>(
  '../personal-integrations/MusicLibrary.tsx', { eager: true }))[0]?.default;
const SharedImages = Object.values(import.meta.glob<{default: Component<{id:string; ready:boolean; online:boolean;
  write:ReturnType<typeof useCommand>; setDirty:(value:boolean)=>void}>}>(
  '../personal-integrations/SharedImages.tsx', { eager: true }))[0]?.default;

const base = '/api/docs/supertag-apps';
type App = components['schemas']['SupertagAppSummary'];
type Detail = components['schemas']['ContactAppDetail'];
type Props = {screen:ScreenProps; open:(id:string)=>void; close:()=>void; project:string|null};

function Contact(props:{id:string; screen:ScreenProps; open:Props['open']; back:()=>void}) {
  const info=useLoad<Detail>(() => base+'/contact/records/'+idPart(props.id));
  const owner=()=>info.data()?.contact.id === props.id ? info.data() : undefined;
  const write=useCommand(()=>props.screen);
  const [dirty,setDirty]=createSignal(false);
  const allow=()=>!write.busy() && (!dirty() || window.confirm('入力した画像情報を破棄しますか？'));
  useGuard(()=>props.screen,allow,dirty);
  return <>
    <button onClick={()=>{if(allow())props.back();}}>連絡先一覧へ</button>
    <Notice query={info}/>
    <Show when={info.data() && !owner()}><p role="alert">連絡先の一致を確認できません。</p></Show>
    <Show when={owner()}>{person => <>
      <h3>{person().contact.title}</h3><p>{person().contact.description}</p>
      <button class="outline" onClick={()=>props.open(props.id)}>Docsで開く</button>
      <For each={['accounts','interactions'] as const}>{key => <>
        <h4>{key==='accounts'?'アカウント':'やり取り'}</h4>
        <For each={person()[key]} fallback={<small>記録はありません。</small>}>{row=>
          <button class={css.row} onClick={()=>props.open(row.id)}>
            <span>{row.title}<small>{row.description}</small></span>
          </button>}
        </For>
      </>}</For>
      <Show when={SharedImages}>{SharedImages && <SharedImages id={props.id} ready={!!owner()}
        online={props.screen.online} write={write} setDirty={setDirty}/>}</Show>
    </>}</Show>
  </>;
}

function Contacts(props:Props) {
  const [query,setQuery]=createSignal('');
  const [selected,setSelected]=createSignal('');
  const items=useLoad<components['schemas']['SupertagAppRecordList']>(()=>selected()?'':base+'/contact/records?'+
    new URLSearchParams({limit:'500',q:query(),...(props.project && {project:props.project})}));
  return <Show when={selected()} keyed fallback={<>
    <form onSubmit={e=>{e.preventDefault();setQuery(String(new FormData(e.currentTarget).get('q')).trim());}}>
      <input name="q" type="search" placeholder="連絡先を検索" aria-label="連絡先を検索" defaultValue={query()}
        onInput={e=>{if(!e.currentTarget.value)setQuery('');}}/><button>検索</button>
    </form>
    <Notice query={items}/>
    <Show when={items.data()}>{data=>
      <For each={data().items} fallback={<p>該当する連絡先はありません。</p>}>{item=>
        <button class={css.row} onClick={()=>setSelected(item.id)}>
          <span>{item.title}<small>{item.description}</small></span>
        </button>}
      </For>}
    </Show>
  </>}>{id=><Contact id={id} screen={props.screen} open={props.open} back={()=>setSelected('')}/>}</Show>;
}

export default function Catalog(props:Props) {
  const available=useLoad<{apps:App[]}>(()=>base);
  const [selected,setSelected]=createSignal<App>();
  let dialog!:HTMLDialogElement;
  const checks=new Set<()=>boolean>();
  const screen:ScreenProps = {
    get route(){return props.screen.route;}, get online(){return props.screen.online;},
    navigate:(...args)=>props.screen.navigate(...args),
    registerGuard(fn) {
      checks.add(fn);
      const release=props.screen.registerGuard(fn);
      return ()=>{checks.delete(fn);release();};
    },
  };
  const leave=()=>[...checks].every(check=>check());
  const close=()=>{if(leave())props.close();};
  onSettled(()=>{
    const before=document.activeElement;
    showModal(dialog);
    return ()=>{dialog.close();if(before instanceof HTMLElement && before.isConnected) before.focus();};
  });
  return <dialog ref={dialog} aria-label="Supertag アプリ" class={css.catalog}
    onCancel={e=>{e.preventDefault();close();}}>
    <header>
      <h2>{selected()?.name || 'Supertag アプリ'}</h2>
      <Show when={selected()}><button onClick={()=>{if(leave())setSelected(undefined);}}>アプリ一覧へ</button></Show>
      <button onClick={close}>閉じる</button>
    </header>
    <section>
      <Notice query={available}/>
      <Switch fallback={<For each={available.data()?.apps}>{app=>
        <button class={css.row} onClick={()=>{
          if(app.id==='photo')props.screen.navigate('files',undefined,'photos');
          else if(app.id==='ledger')props.screen.navigate('personal','finance');
          else setSelected(app);
        }}>
          <span>{app.name}</span>
        </button>}
      </For>}>
        <Match when={Music && selected()?.id==='music'}>{Music && <Music open={props.open}/>}</Match>
        <Match when={selected()?.id==='contact'}><Contacts {...props} screen={screen}/></Match>
      </Switch>
    </section>
  </dialog>;
}
