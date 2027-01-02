import { createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { Icon } from '../../Icon';
import type { components } from './api-types.gen';
import { api, apiUrl, json, message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { Read } from '../../shell/Read';
import { type Character, manage, part } from './api';
import css from './characters.module.css';

export type LoreBook = components['schemas']['LoreBook'];
export type LoreEntry = components['schemas']['LoreBookEntry'];
export const lorebookPath = '/api/character-lorebooks';

/** Vellium LorebooksScreen の位置。原版が扱う作者メモと履歴の前後も選べる。 */
const positions: Record<string, string> = {
  before_system: 'システムの前', after_system: 'システムの後',
  before_jailbreak: '指示の前', after_jailbreak: '指示の後',
  before_char: 'キャラクターの前', after_char: 'キャラクターの後',
  before_author_note: '作者メモの前', after_author_note: '作者メモの後',
  before_scene: '場面の前', after_scene: '場面の後',
  before_history: '履歴の前', after_history: '履歴の後',
};

export const splitKeys = (raw: string) => raw.split(',').map(item => item.trim()).filter(Boolean);
const joinKeys = (keys: string[]) => keys.join(', ');

export function newEntry(index: number): LoreEntry {
  return { id: `entry-${Date.now()}-${index}`, name: '', keys: [], secondaryKeys: [], content: '', enabled: true,
    constant: false, selective: false, selectiveLogic: 'and', position: 'after_char', insertionOrder: (index + 1) * 100 };
}

function Entry(props: { entry: LoreEntry; index: number; change: (patch: Partial<LoreEntry>) => void; remove: () => void }) {
  // The typed text keeps a trailing comma while the saved value is the parsed list.
  const [keys, setKeys] = createSignal(() => joinKeys(props.entry.keys));
  const [secondary, setSecondary] = createSignal(() => joinKeys(props.entry.secondaryKeys));
  const label = () => props.entry.name || `エントリ ${props.index + 1}`;
  return <fieldset class={css.fields}>
    <legend>{label()}{props.entry.constant ? '（常時）' : ''}{props.entry.enabled ? '' : '（無効）'}</legend>
    <div class={css.line}>
      <label>名前<input value={props.entry.name} placeholder={`エントリ ${props.index + 1}`}
        onInput={e => props.change({ name: e.currentTarget.value })} /></label>
      <button type="button" class={css.danger} aria-label={`${label()}を削除`} onClick={() => props.remove()}>削除</button>
    </div>
    <div class={css.pairs}>
      <label>キーワード（カンマ区切り）<input value={keys()}
        onInput={e => { setKeys(e.currentTarget.value); props.change({ keys: splitKeys(e.currentTarget.value) }); }} /></label>
      <label>挿入位置<select value={props.entry.position} onChange={e => props.change({ position: e.currentTarget.value })}>
        <Show when={!(props.entry.position in positions)}><option value={props.entry.position}>{props.entry.position}</option></Show>
        <For each={Object.entries(positions)}>{([value, name]) => <option value={value}>{name}</option>}</For>
      </select></label>
      <label>挿入順<input type="number" step="1" value={props.entry.insertionOrder}
        onInput={e => props.change({ insertionOrder: Math.floor(e.currentTarget.valueAsNumber) || 0 })} /></label>
    </div>
    <div class={css.line}>
      <label class={css.check}><input type="checkbox" checked={props.entry.enabled}
        onChange={e => props.change({ enabled: e.currentTarget.checked })} />有効</label>
      <label class={css.check}><input type="checkbox" checked={props.entry.constant}
        onChange={e => props.change({ constant: e.currentTarget.checked })} />常に送る</label>
      <label class={css.check}><input type="checkbox" checked={props.entry.selective}
        onChange={e => props.change({ selective: e.currentTarget.checked })} />副キーワードで絞り込む</label>
    </div>
    <Show when={props.entry.selective}>
      <div class={css.pairs}>
        <label>副キーワード（カンマ区切り）<input value={secondary()}
          onInput={e => { setSecondary(e.currentTarget.value); props.change({ secondaryKeys: splitKeys(e.currentTarget.value) }); }} /></label>
        <label>副キーワードの条件<select value={props.entry.selectiveLogic}
          onChange={e => props.change({ selectiveLogic: e.currentTarget.value === 'or' ? 'or' : 'and' })}>
          <option value="and">すべて含む（AND）</option><option value="or">いずれかを含む（OR）</option>
        </select></label>
      </div>
    </Show>
    <label>内容<textarea rows={4} value={props.entry.content} onInput={e => props.change({ content: e.currentTarget.value })} /></label>
  </fieldset>;
}

function Editor(props: {
  page: ScreenProps; original: LoreBook; characters: Character[]; announce?: string | undefined; saved: (id?: string) => void;
}) {
  const draftKey = () => 'characters:lorebook:' + props.original.id;
  const bookDraft = createDraft<LoreBook>({
    key: draftKey,
    actor: () => props.page.user?.id,
    initial: () => props.original,
  });
  const draft = () => bookDraft.value();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal(() => props.announce ?? '');
  const dirty = () => bookDraft.dirty();
  const locked = createMemo(() => busy() || !props.page.online);
  const url = () => `${lorebookPath}/${part(props.original.id)}`;
  let disposed = false;
  onSettled(() => () => { disposed = true; });
  const options = createMemo(() => [{ value: '', label: 'なし' },
    ...props.characters.map(row => ({ value: row.id, label: row.name, detail: row.slug }))]);

  // Updates compose on the pending draft: several edits may land before the next flush.
  function patch(fields: Partial<LoreBook> | ((prev: LoreBook) => Partial<LoreBook>)) {
    bookDraft.set(prev => ({ ...prev, ...(typeof fields === 'function' ? fields(prev) : fields) }));
    setNotice('');
  }
  function entry(index: number, fields: Partial<LoreEntry>) {
    patch(prev => ({ entries: prev.entries.map((row, i) => i === index ? { ...row, ...fields } : row) }));
  }
  async function run(intent: 'save' | 'delete') {
    if (locked()) return;
    if (intent === 'delete' && !window.confirm(`「${props.original.name}」を削除しますか？ 会話への紐付けも外れます。`)) return;
    const savedActor = props.page.user?.id;
    const savedKey = draftKey();
    const targetUrl = url();
    const { name, description, entries, source_character_id } = draft();
    setBusy(true); setError(''); setNotice('');
    try {
      if (intent === 'delete') {
        await api(targetUrl, { method: 'DELETE' });
        deleteDraft('session', savedActor, savedKey);
        if (disposed) return;
        bookDraft.clear();
        props.saved();
        return;
      }
      const result = await api<LoreBook>(targetUrl, json('PUT', { name, description, entries, source_character_id }));
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      bookDraft.clear();
      setNotice('保存しました。');
      props.saved(result.id);
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally { if (!disposed) setBusy(false); }
  }
  const skipped = createMemo(() => draft().entries.filter(row => !row.content.trim()).length);

  return <form class={css.fields} onSubmit={e => { e.preventDefault(); void run('save'); }}>
    <h2>{props.original.name}</h2>
    <DraftNotice resumed={bookDraft.resumed()} disabled={busy()} onDiscard={() => { bookDraft.discard(); setError(''); }} />
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={notice()}><p role="status">{notice()}</p></Show>
    <fieldset disabled={busy()} class={css.fields}>
      <label>名前<input required maxlength="200" value={draft().name} onInput={e => patch({ name: e.currentTarget.value })} /></label>
      <label>説明<textarea rows={2} value={draft().description} onInput={e => patch({ description: e.currentTarget.value })} /></label>
      <ComboBox label="キャラクターの既定の本" showLabel value={draft().source_character_id ?? ''} options={options()}
        change={value => patch({ source_character_id: value || null })} />
      <div class={css.line}>
        <h3>エントリ（{draft().entries.length}）</h3>
        <button type="button" class="outline" onClick={() => patch(prev => ({ entries: [...prev.entries, newEntry(prev.entries.length)] }))}>
          <Icon name="add" />エントリを追加</button>
      </div>
      <For each={draft().entries} fallback={<p class="muted">エントリはまだありません。</p>}>{(row, i) =>
        <Entry entry={row} index={i()} change={fields => entry(i(), fields)}
          remove={() => { const at = i(); patch(prev => ({ entries: prev.entries.filter((_, n) => n !== at) })); }} />
      }</For>
      <Show when={skipped()}><p class="muted">保存対象外の空エントリ　{skipped()}件</p></Show>
    </fieldset>
    <div class={css.line}>
      <button class="primary" type="submit" disabled={locked() || !dirty()}>{busy() ? '保存中…' : '保存'}</button>
      <button type="button" disabled={!dirty() || busy()} onClick={() => { bookDraft.discard(); setError(''); }}>元に戻す</button>
      <a href={apiUrl(`${url()}/export/world-info`)} download>World Info を書き出す</a>
      <button type="button" class={css.danger} disabled={locked() || dirty()} onClick={() => void run('delete')}>削除</button>
    </div>
  </form>;
}

/** LoreBook の一覧と編集（Vellium LorebooksScreen）。本は利用者ごとに保存される。 */
export function LorebookScreen(props: { page: ScreenProps }) {
  const [revision, setRevision] = createSignal(0);
  // The editor is rebuilt after a save reloads the book; keep its confirmation here.
  const [announced, setAnnounced] = createSignal<{ id: string; text: string } | null>(null);
  const [search, setSearch] = createSignal('');
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [characters, setCharacters] = createSignal<Character[]>([]);
  const controller = new AbortController();
  let file!: HTMLInputElement;
  const id = createMemo(() => props.page.route.sub);
  onSettled(() => {
    void api<{ characters: Character[] }>(manage, { signal: controller.signal })
      .then(data => setCharacters(data.characters)).catch(() => { /* 既定の本の選択肢がないだけ。 */ });
    return () => controller.abort();
  });
  function open(next?: string, notice: { id: string; text: string } | null = null) {
    // Signal writes are not visible to reads until the next flush; decide from the argument.
    setAnnounced(notice);
    setRevision(n => n + 1);
    props.page.navigate('characters', 'lorebooks', next);
  }
  async function create(init: RequestInit, path = lorebookPath) {
    if (busy()) return;
    setBusy(true); setError('');
    try {
      open((await api<LoreBook>(path, { ...init, signal: controller.signal })).id);
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function upload(item: File) {
    let data: unknown;
    try { data = JSON.parse(await item.text()); } catch { setError('SillyTavern の World Info（JSON）を選択してください。'); return; }
    await create(json('POST', { data }), `${lorebookPath}/import/world-info`);
  }
  const names = createMemo(() => Object.fromEntries(characters().map(row => [row.id, row.name])));

  return <div class={css.grid}>
    <section class={css.rail}>
      <div class={css.line}>
        <button class="outline" disabled={!props.page.online || busy()}
          onClick={() => void create(json('POST', { name: '新しい LoreBook' }))}><Icon name="add" />新規作成</button>
        <button disabled={!props.page.online || busy()} onClick={() => file.click()}>World Info を取込</button>
        <input ref={el => { file = el; }} hidden type="file" accept=".json,application/json" aria-label="World Info"
          onChange={e => { const selected = e.currentTarget.files?.[0]; if (selected) void upload(selected); e.currentTarget.value = ''; }} />
      </div>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <input type="search" name="lorebook-query" aria-label="LoreBook を検索" placeholder="名前で検索…"
        value={search()} onInput={e => setSearch(e.currentTarget.value)} />
      <div class={css.list}>
        <Read<LoreBook[]> path={lorebookPath} reload={revision()}>{books =>
          <For each={books.filter(book => book.name.toLowerCase().includes(search().toLowerCase().trim()))}
            fallback={<p>LoreBook はありません。</p>}>{book =>
            <button class={css.item} aria-current={book.id === id() ? 'page' : undefined}
              onClick={() => props.page.navigate('characters', 'lorebooks', book.id)}>
              <span class={css.label}>
                <strong>{book.name}</strong>
                <small>{`${book.entries.length} 件${book.source_character_id
                  ? `　${names()[book.source_character_id] ?? 'キャラクター'}の既定` : ''}`}</small>
              </span>
            </button>
          }</For>
        }</Read>
      </div>
    </section>
    <section class={css.content}>
      <Switch fallback={<p class="muted">LoreBook 未選択</p>}>
        <Match when={id()} keyed>{book =>
          <Read<LoreBook> path={`${lorebookPath}/${part(book)}`} reload={revision()}>{data =>
            <Editor page={props.page} original={data} characters={characters()}
              announce={announced()?.id === data.id ? announced()?.text : undefined}
              saved={next => open(next, next ? { id: next, text: '保存しました。' } : null)} />
          }</Read>
        }</Match>
      </Switch>
    </section>
  </div>;
}
