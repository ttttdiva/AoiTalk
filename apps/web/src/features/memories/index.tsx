import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { Icon } from '../../Icon';
import { correctMemory, displayTime, label, loadPage, type Page } from '../../workspace';
import { createLibrary, LibraryBar } from '../docs/Library';
import layout from '../docs/library.module.css';
import { Detail, type Editor } from './Detail';
import { ScopeManager } from './ScopeManager';
import './memory.css';

type Search = { query: string; limit: number };
const initial: Search = { query: '', limit: 50 };

export default function Memories(props: ScreenProps) {
  const [manage,setManage]=createSignal(false);
  const [search, setSearch] = createSignal(initial);
  const library = createLibrary(props);
  const [page, setPage] = createSignal<Page>();
  const [busy, setBusy] = createSignal(true);
  const [error, setError] = createSignal('');
  const [selection, setSelection] = createSignal('');
  const [opened, setOpened] = createSignal(false);
  const [draft, setDraft] = createSignal<Editor | null>(null);
  const [creating, setCreating] = createSignal(false);
  const [title, setTitle] = createSignal('');
  const [removing, setRemoving] = createSignal(false);
  const [removeError, setRemoveError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const current = createMemo(() => page()?.items.find(entry => entry.id === selection()));
  const locked = () => !!draft()?.busy || removing();
  let request: AbortController | undefined;
  let disposed = false;
  let pending: {item: string; key: string} | undefined;
  let list!: HTMLDivElement;

  function discard() {
    if (locked()) return false;
    const edit = draft();
    if (edit && (creating() ? title() || edit.content : edit.content !== current()?.body) &&
        !window.confirm('保存していない訂正を破棄しますか？')) return false;
    pending = undefined;
    setDraft(null);
    setCreating(false);
    setRemoveError('');
    return true;
  }

  async function load(next: Search, select = '', saved = '') {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    setSearch(next);
    library.submit(next.query);
    setBusy(true);
    setError('');
    setNotice(saved);
    setPage(undefined);
    setSelection('');
    setOpened(false);
    try {
      const result = await loadPage('memories', next.query, next.limit, controller.signal);
      if (controller.signal.aborted) return;
      setPage(result);
      const match = result.items.find(row => row.id === select);
      if (select && !match) setNotice(saved + '対象の記憶は表示範囲外です。');
      setSelection(match?.id ?? result.items[0]?.id ?? '');
      setOpened(!!select && !!match);
    } catch (reason) {
      if (controller.signal.aborted) return;
      setError(message(reason));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function searchFor(query: string) {
    if (discard()) void load({ ...initial, query: query.trim() });
  }

  function select(id: string) {
    if (id !== selection() || creating()) {
      if (!discard()) return;
      setSelection(id);
      setNotice('');
    }
    setOpened(true);
  }

  function move(event: KeyboardEvent) {
    if (event.altKey || event.metaKey || event.ctrlKey || event.isComposing) return;
    const items = page()?.items;
    if (!items?.length) return;
    const position = items.findIndex(row => row.id === selection());
    let index: number;
    switch (event.key) {
      case 'ArrowDown': index = Math.min(position + 1, items.length - 1); break;
      case 'ArrowUp': index = Math.max(position - 1, 0); break;
      case 'Home': index = 0; break;
      case 'End': index = items.length - 1; break;
      default: return;
    }
    event.preventDefault();
    const row = items[index];
    if (row && discard()) {
      setSelection(row.id);
      setNotice('');
      list.querySelectorAll<HTMLButtonElement>('.row')[index]?.focus();
    }
  }

  async function save() {
    const item = current();
    const edit = draft();
    if (!item || item.version === null || !edit || locked() || !props.online
        || !edit.content.trim() || edit.content === item.body) return;
    setDraft({ ...edit, busy: true, error: '' });
    try {
      const id = await correctMemory(item.id, edit.content, item.version);
      // 別タブで認証が変わった後に、新しいセッションで再取得しない。
      if (disposed) return;
      setDraft(null);
      await load(search(), id, '記憶を訂正しました。');
    } catch (reason) {
      if (disposed) return;
      setDraft({ ...edit, error: reason instanceof ApiError && reason.status === 409
        ? '別の編集が保存されています。訂正内容を控え、キャンセルして一覧を更新してください。'
        : message(reason) });
    }
  }

  async function add() {
    const edit = draft();
    if (!creating() || !edit?.content.trim() || locked() || !props.online) return;
    const payload = { scope:'user', memory_type:'fact', title:title().trim() || null, content:edit.content };
    const item = JSON.stringify(payload);
    if (pending?.item !== item) pending = {item, key:crypto.randomUUID()};
    setDraft({...edit, busy:true, error:''});
    try {
      const result = await api<{ success:boolean; memory:{id:string; status:string; scope_type:string} }>(
        '/api/memories', json('POST', {...payload, idempotency_key:pending.key}));
      if (disposed) return;
      if (!result.success || !result.memory?.id || result.memory.status !== 'active' || result.memory.scope_type !== 'user') {
        throw new ApiError(502, '有効な個人の記憶として登録できませんでした。内容を確認してください。');
      }
      pending = undefined;
      setDraft(null);
      setCreating(false);
      await load(initial, result.memory.id, '記憶を登録しました。');
    } catch (reason) {
      if (!disposed) setDraft({...edit, busy:false, error:message(reason)});
    }
  }

  async function remove(entry: Page['items'][number]) {
    const owner = props.user?.id;
    if (!owner || draft() || locked() || !props.online || entry.status !== 'active' ||
        !window.confirm(`「${(entry.title || entry.body).slice(0, 80)}」を削除しますか？\nこの版は元に戻せません。元の会話と過去の版は残ります。`)) return;
    setRemoving(true);
    setRemoveError('');
    setNotice('');
    try {
      if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(entry.id)) throw new ApiError(400, '無効な記憶です。');
      const path = '/api/memories/' + entry.id;
      let version = entry.version;
      // The workspace omits the correction version for structured facts and experiences.
      if (version === null) {
        const {success, memory} = await api<{success:boolean; memory:{id:string; user_id:string; scope_id:string;
          scope_type:string; status:string; content:string; version:number; updated_at:string}}>(path);
        if (disposed || props.user?.id !== owner) return;
        if (!success || memory?.id !== entry.id || memory.user_id !== owner || memory.scope_type !== 'user' ||
            memory.scope_id !== owner || memory.status !== 'active' || memory.content !== entry.body ||
            memory.updated_at !== entry.updated_at) throw new ApiError(409, '記憶が更新されています。');
        version = memory.version;
      }
      if (!Number.isSafeInteger(version) || version < 1) throw new ApiError(409, '記憶の版を確認できません。');
      const response = await api<{success:boolean; memory_id:string; operation:string; scope:string}>(
        path + '?version=' + version, {method:'DELETE', headers:{'X-AoiTalk-Delete-Personal':owner}});
      if (disposed) return;
      if (!response?.success || response.memory_id !== entry.id || response.operation !== 'hard_deleted' || response.scope !== 'user') {
        throw new ApiError(502, '削除結果を確認できません。');
      }
      await load(search());
      if (!disposed && page()) {
        if (page()?.items.some(row => row.id === entry.id)) setRemoveError('一覧に記憶が残っています。');
        else setNotice('記憶を削除しました。');
      }
    } catch (reason) {
      if (disposed) return;
      // A timeout may follow a successful commit. Reconcile instead of hiding the row locally.
      await load(search());
      if (!disposed) setRemoveError(reason instanceof ApiError && [404,409].includes(reason.status)
        ? '記憶の状態が変わりました。最新の一覧を確認してください。' : message(reason));
    } finally { setRemoving(false); }
  }

  createEffect(() => ({id: props.route.id, query: props.memoryQuery || library.initial}), ({id, query}) => {
    setManage(false);
    void load({ ...initial, query }, id);
  });

  onSettled(() => {
    const removeGuard = props.registerGuard(discard);
    function guard(event: BeforeUnloadEvent) {
      const edit = draft();
      if (locked() || (edit && edit.content !== current()?.body)) event.preventDefault();
    }
    window.addEventListener('beforeunload', guard);
    return () => {
      disposed = true;
      request?.abort();
      removeGuard();
      window.removeEventListener('beforeunload', guard);
    };
  });

  return (
    <Show when={!manage()} fallback={<ScopeManager screen={props} back={()=>{
      setManage(false);void load(search(),selection());
    }}/>}>
    <div class={layout.library}>
      <LibraryBar library={library} disabled={locked()} search={searchFor}/>
    <div class="memories" data-open={opened() ? 'yes' : 'no'}>
      <section class="collection" aria-label="一覧">
        <Show when={notice()}><p role="status" class="notice">{notice()}</p></Show>
        <Show when={removeError()}><p class="notice" role="alert">{removeError()}</p></Show>
        <header>
          <h1>個人の記憶</h1>
          <span class="count" aria-live="polite">
            <Show when={page()}>{result => <>{result().items.length}件{result().has_more ? '以上' : ''}</>}</Show>
          </span>
          <RefreshOnReturn blocked={busy() || locked() || !!draft()} run={()=>void load(search(),selection())}/>
          <button class="icon" aria-label="記憶を追加" title="記憶を追加" disabled={busy() || locked() || !props.online}
            onClick={() => {
              if (!discard()) return;
              setTitle('');
              setDraft({content:'', error:'', busy:false});
              setCreating(true);
              setOpened(true);
              setNotice('');
              onSettled(() => document.getElementById('new-title')?.focus());
            }}>
            <Icon name="add" />
          </button>
        </header>
        <button class="scope-link" disabled={locked() || busy()} onClick={()=>{if(discard())setManage(true);}}>
          範囲別の記憶・履歴 <Icon name="arrow"/>
        </button>
        <Show when={search().query}>
          <button class="filter" title="検索を解除" aria-label="検索を解除"
            onClick={() => searchFor('')} disabled={locked()}>
            <span>{search().query}</span><Icon name="close" />
          </button>
        </Show>
        <div class="results" ref={list} aria-busy={busy() ? 'true' : 'false'}>
          <Switch>
            <Match when={busy()}><p class="empty" role="status">読み込み中…</p></Match>
            <Match when={error()}>
              <div class="empty">
                <p role="alert">{error()}</p>
                <button class="outline" onClick={() => { void load(search()); }}>再試行</button>
              </div>
            </Match>
            <Match when={page()?.items.length === 0}>
              <p class="empty" role="status">
                {search().query ? '表示範囲に一致する項目がありません。' : '表示できる項目がありません。'}
              </p>
            </Match>
            <Match when={page()}>
              {result => (
                <>
                  <For each={result().items}>
                    {item => (
                      <div class="memory-item">
                        <button class="row" aria-current={selection() === item.id ? 'true' : undefined}
                          tabindex={selection() === item.id ? 0 : -1} disabled={locked()}
                          onKeyDown={move} onClick={() => select(item.id)}>
                          <strong>{item.title || '無題'}</strong>
                          <Show when={item.body && item.body !== item.title}>
                            <span class="preview">{item.body}</span>
                          </Show>
                          <span class="meta">
                            <span>{label(item.source)}</span>
                            <span>{displayTime(item.updated_at, true)}</span>
                          </span>
                        </button>
                        <button class="delete-memory" aria-label={`${item.title || '無題'}を削除`}
                          disabled={locked() || !!draft() || !props.online || !props.user?.id}
                          onClick={() => void remove(item)}>削除</button>
                      </div>
                    )}
                  </For>
                  <Show when={result().has_more}>
                    <Show when={search().limit < 100}
                      fallback={<p class="hint">検索条件を絞り込んでください。</p>}>
                      <button class="more" disabled={locked()} onClick={() => {
                        if (discard()) void load({ ...search(), limit: 100 }, selection());
                      }}>100件まで表示</button>
                    </Show>
                  </Show>
                </>
              )}
            </Match>
          </Switch>
        </div>
      </section>
      <section class="memory-detail" tabindex="-1">
        <Show when={creating()}>
          <form class="reader editor" onSubmit={event => {event.preventDefault();void add();}}>
            <h2>記憶を追加</h2>
            <label for="new-title">タイトル（任意）</label>
            <input id="new-title" name="title" maxlength="200" autocomplete="off" disabled={locked()}
              value={title()} onInput={event => setTitle(event.currentTarget.value)} />
            <label for="new-content">記憶の内容</label>
            <textarea id="new-content" name="content" required disabled={locked()} value={draft()?.content ?? ''}
              onInput={event => setDraft({content:event.currentTarget.value, error:'', busy:false})} />
            <Show when={draft()?.error}><p role="alert">{draft()?.error}</p></Show>
            <div class="actions">
              <button type="button" disabled={locked()} onClick={() => { if (discard()) setOpened(false); }}>キャンセル</button>
              <button class="primary" disabled={locked() || !draft()?.content.trim() || !props.online}>
                {locked() ? '登録中…' : '登録'}
              </button>
            </div>
          </form>
        </Show>
        <Show when={!creating()}>
        <Show keyed when={current()} fallback={
          <div class="placeholder">
            <Icon name="memories" />
            <Show when={page()?.items.length}><p>一覧から項目を選択してください。</p></Show>
          </div>
        }>
          {entry => (
            <Detail entry={entry} draft={draft()} screen={props}
              locked={locked() || !props.online} onRemove={() => { void remove(entry); }}
              onSave={() => { void save(); }}
              onEdit={content => { setDraft({ content, busy: false, error: '' }); setNotice(''); }}
              onCancel={() => {
                if (discard()) onSettled(() => document.querySelector<HTMLButtonElement>('.memories .edit')?.focus());
              }}
              onBack={() => {
                if (discard()) {
                  setOpened(false);
                  onSettled(() => list.querySelector<HTMLButtonElement>('[aria-current]')?.focus());
                }
              }} />
          )}
        </Show>
        </Show>
      </section>
    </div>
    </div>
    </Show>
  );
}
