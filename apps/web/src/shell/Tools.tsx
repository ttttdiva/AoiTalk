import { showDropdown, showModal } from './layers';
import { createSignal, For, onSettled, Show, type ParentProps } from 'solid-js';
import type { Work } from '../features/work/store';
import { Icon, type IconName } from '../Icon';
import { message, type ScreenProps } from '../platform';
import { loadPage, sections, type Entry, type Kind } from '../workspace';
import type { NavItem } from './routes';
import styles from './shell.module.css';

export function Dialog(props: ParentProps<{ name: string; close: () => void; anchor?: HTMLElement }>) {
  let dialog!: HTMLDialogElement;
  onSettled(() => {
    if (props.anchor) return showDropdown(dialog, props.anchor);
    const before = document.activeElement;
    showModal(dialog);
    dialog.querySelector<HTMLInputElement>('input[type="search"]')?.focus();
    return () => {
      dialog.close();
      if (before instanceof HTMLElement && before.isConnected) before.focus();
    };
  });
  return (
    <dialog ref={dialog} aria-label={props.name} class={styles.overlay}
      onCancel={event => { event.preventDefault(); props.close(); }}>
      <header>
        <h2>{props.name}</h2>
        <button aria-label="閉じる" title="閉じる (Esc)" onClick={() => {
          props.anchor?.focus({preventScroll:true});
          props.close();
        }}><Icon name="close" /></button>
      </header>
      {props.children}
    </dialog>
  );
}

export type Command = {title:string; keywords?:string; icon:IconName; run:()=>void; searchOnly?:boolean; management?:boolean};
type Hit = Pick<Entry,'id'|'title'|'body'> & Partial<Pick<Entry,'source'|'session_id'>>;
type Hits = { kind: Kind; items: Hit[]; error?: string };
const areas = Object.keys(sections) as Kind[];
// The category list is a search filter, not navigation: only screens with a
// searchable workspace kind appear, and picking one scopes the search.
const kindFor: Partial<Record<NavItem['key'], Kind>> = {
  chat: 'conversations', tasks: 'tasks', docs: 'docs',
  projects: 'projects', memories: 'memories',
  // edition:personal begin autonomy-ui
  work: 'cards',
  // edition:personal end autonomy-ui
};

export function Jump(props: {
  close: () => void;
  links: readonly NavItem[];
  commands:Command[];
  work:Work|undefined;
  navigate: ScreenProps['navigate'];
  onMemory: (id: string, query: string) => void;
}) {
  const searchable = () => areas.filter(kind => kind !== 'cards' || props.work);
  const filters = () => props.links.flatMap(link => {
    const kind = kindFor[link.key];
    return kind && searchable().includes(kind) ? [{link, kind}] : [];
  });
  const [scope, setScope] = createSignal<Kind>();
  const [input, setInput] = createSignal('');
  const [query, setQuery] = createSignal('');
  const [hits, setHits] = createSignal<Hits[]>([]);
  const [busy, setBusy] = createSignal(false);
  let field!: HTMLInputElement;
  let request: AbortController | undefined;
  onSettled(() => () => request?.abort());

  async function search(value: string, only?: Kind) {
    const q = value.trim();
    request?.abort();
    const controller = new AbortController();
    request = controller;
    setQuery(q);
    setHits([]);
    setBusy(!!q);
    if (!q) return;
    // Only an explicit search asks the owners. Partial errors never hide successful matches.
    const work=props.work;
    await Promise.all((only ? [only] : searchable()).map(async kind => {
      let group: Hits;
      try {
        const limit=only?20:5;
        if(kind==='cards') {
          if(!work)return;
          const page=await work.api.chats({q,limit});
          group={kind,items:page.chats.map(row=>({id:row.id,title:row.title,body:row.line??''}))};
        } else {
          const page = await loadPage(kind, q, limit, controller.signal);
          group = {kind, items: page.items};
        }
      } catch (reason) {
        group = {kind, items: [], error: message(reason)};
      }
      if (!controller.signal.aborted) setHits(groups => [...groups, group].sort((a, b) =>
        areas.indexOf(a.kind) - areas.indexOf(b.kind)));
    }));
    if (!controller.signal.aborted) setBusy(false);
  }

  function toggle(kind: Kind) {
    const next = scope() === kind ? undefined : kind;
    setScope(next);
    field.focus();
    if (input().trim()) void search(input(), next);
  }

  function jump(kind: Kind, item: Hit) {
    if (kind === 'memories') return props.onMemory(item.id, query());
    if (kind === 'conversations') {
      const session = item.session_id || (item.id.startsWith('session:') ? item.id.slice(8) : '');
      props.navigate('chat', session, item.id.startsWith('message:') ? item.id.slice(8) : undefined);
    } else props.navigate(kind === 'cards' ? 'work' : kind, item.id);
  }

  let matches!:HTMLDivElement;
  function keys(event:KeyboardEvent) {
    if(event.isComposing || event.keyCode===229 || event.altKey || event.metaKey || event.ctrlKey ||
      !['ArrowDown','ArrowUp'].includes(event.key))return;
    const rows:HTMLElement[]=[field,...matches.querySelectorAll<HTMLButtonElement>('button:enabled')];
    const index=rows.findIndex(row=>row===document.activeElement);
    event.preventDefault();
    rows[(index+(event.key==='ArrowUp'?-1:1)+rows.length)%rows.length]?.focus();
  }
  function run(item:Command) {
    props.close();
    item.run();
  }
  const term=()=>input().trim().toLowerCase();
  return (
    <Dialog name="検索と移動" close={props.close}>
      <form role="search" class={styles.find} onSubmit={event => {
        event.preventDefault();
        if(!busy())void search(input(), scope());
      }}>
        <input ref={field} type="search" aria-label="横断検索のキーワード" placeholder="画面・操作・キーワード…" maxlength="200"
          onKeyDown={keys} name="q" autocomplete="off" value={input()} onInput={event => {
            setInput(event.currentTarget.value);
            if (query()) void search('');
          }} />
        <button class="primary" disabled={!input().trim() || busy()}>検索</button>
      </form>
      <div class={styles.matches} ref={matches} onKeyDown={keys}>
        <div class={styles.filters}>
          <For each={filters()}>{({link,kind})=>
            <button type="button" aria-label={link.title+'に絞り込む'} aria-pressed={scope()===kind?'true':'false'} onClick={()=>toggle(kind)}>
              {link.title}
            </button>}
          </For>
        </div>
        <Show when={!scope() && !query()}>
          <For each={props.commands.filter(item=>(item.title+(item.keywords??'')).toLowerCase().includes(term()))}>{item=>
            <button data-management={item.management?'yes':undefined} onClick={()=>run(item)}><Icon name={item.icon}/>{item.title}</button>}
          </For>
        </Show>
        <Show when={input().trim() && !scope()}>
          <For each={props.links.filter(link=>link.title.toLowerCase().includes(input().trim().toLowerCase()))}>{link=>
            <button onClick={()=>{props.close();props.navigate(link.key,link.id);}}>
              <Icon name={link.icon}/>{link.title}を開く
            </button>}
          </For>
        </Show>
        <Show when={query()}>
          <For each={hits()}>
            {group => (
              <Show when={group.items.length || group.error}>
                <h3>{group.kind==='cards'?'仕事のチャット':sections[group.kind]}</h3>
                <Show when={group.error}><p role="alert">{group.error}<button disabled={busy()} onClick={()=>void search(query(),scope())}>再試行</button></p></Show>
                <For each={group.items}>{entry => (
                  <button class={styles.hit} onClick={() => jump(group.kind, entry)}>
                    <strong>{entry.title || '無題'}</strong>
                    <span>{entry.body || entry.source}</span>
                  </button>
                )}</For>
              </Show>
            )}
          </For>
          <Show when={!busy() && hits().every(group => !group.items.length && !group.error)}>
            <p>表示できる検索結果がありません。</p>
          </Show>
          <Show when={busy()}><p role="status">検索中…</p></Show>
        </Show>
      </div>
    </Dialog>
  );
}

/** 作り替え前のAoiDots画面にあった物の、今の場所。 */
const places = [
  ['AoiDots › カンバンの一覧', 'チャット › カンバン', 'board'],
  ['AoiDots › 実行中のカード・タイムライン・ログ', 'AoiDots › 右の欄', 'desk'],
  ['AoiDots › カードの詳細・停止・やり直し', 'チャット › 仕事のチャット', 'work'],
  ['AoiDots › カードの道具の記録', '仕事のチャット › 担当 › したことをすべて見る', 'work'],
  ['AoiDots › 同時に進める数・一時停止', 'カンバン、AoiDots › 右の欄 › 実行中', 'board'],
  ['AoiDots › 確認', '今日 › 返事がいる', 'today'],
  ['AoiDots › 設定', '設定 › AoiDots', 'settings', 'assignees'],
  // edition:personal begin personal
  ['AoiDots › 案件探し', 'Apps › 案件探し', 'opportunities'],
  ['AoiDots › SNS', 'Apps › SNS', 'sns'],
  ['Apps › キャラの部屋', 'Apps › キャラクター', 'characters'],
  // edition:personal end personal
] as const;

export function Places(props: { navigate:(section:string,id?:string)=>void; close:()=>void }) {
  return (
    <Dialog name="前の場所と今の場所" close={props.close}>
      <table class={styles.places}>
        <thead><tr><th>前</th><th>今</th></tr></thead>
        <tbody><For each={places}>{([before, now, section, id]) => <tr><td>{before}</td>
          <td><button onClick={() => { props.close(); props.navigate(section, id); }}>{now}</button></td></tr>}</For></tbody>
      </table>
    </Dialog>
  );
}
