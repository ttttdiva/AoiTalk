import { Choice } from '../../Choice';
import { DateRangeField, SingleDateField } from '../../DateField';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, apiUrl, json, message, type ScreenProps } from '../../platform';
import { Feedback, Glyph, createDraftGuard, operations, WindowList } from './Controls';
import { query, size, when } from './locations';
import { UploadButton, useUploads } from './Uploads';
import { Viewer } from './Viewer';
import css from './files.module.css';

type Album = components['schemas']['AlbumSummary'];
type Photo = components['schemas']['AlbumItem'];
type Page = components['schemas']['MediaPage'] | components['schemas']['AlbumPage'];
type Edit = components['schemas']['AlbumEdit'];
type Draft = { note: string; tags: string; place: string; captured_at: string };
type Sorting = 'date_desc' | 'date_asc' | 'name_asc';
const defaults = { q: '', place: '', tags: '', from: '', until: '', favorites: false };
const tags = (text: string) => [...new Set(text.split(/[,、]/).map(tag => tag.trim()).filter(Boolean))];
const key = (item: Photo | Album) => 'id' in item ? item.id : item.node_id;
const media = (id: string) => '/api/docs/album-media/' + encodeURIComponent(id);
const node = (id: string) => '/api/docs/nodes/' + encodeURIComponent(id);
// A shared original can occur under several different ACLs. Address the association only.
const file = (item: Photo, variant: 'thumb' | 'preview' | 'original') => apiUrl(`${media(item.id)}/file/${variant}`);
const draftOf = (item: Photo): Draft => ({
  note: item.note ?? '', tags: item.tags.join(', '), place: item.place ?? '', captured_at: item.captured_at?.slice(0, 16) ?? '',
});

function Thumb(props: { item: Photo }) {
  const [error, setError] = createSignal(false);
  return <Show when={!error()} fallback={<span class={css.missing}>画像を取得できません</span>}>
    <img loading="lazy" decoding="async" width="300" height="300" alt="" src={file(props.item, 'thumb')}
      onError={() => setError(true)}/>
    <Show when={props.item.mime_type === 'video/mp4'}>
      <span class={css.movie} aria-label="動画"><Glyph name="video"/></span>
    </Show>
    <Show when={props.item.favorite}>
      <span class={css.favorite} aria-label="お気に入り"><Glyph name="star" filled/></span>
    </Show>
  </Show>;
}

export default function Photos(props: ScreenProps) {
  const albums = createMemo(() => props.route.sub === 'albums');
  const albumId = createMemo(() => !albums() ? props.route.id : undefined);
  const [records, setRecords] = createSignal<(Photo | Album)[]>([]);
  const photos = createMemo(() => records().filter((item): item is Photo => 'id' in item));
  const [filters, setFilters] = createSignal(defaults);
  const [applied, setApplied] = createSignal(defaults);
  const [sort, setSort] = createSignal<Sorting>('date_desc');
  const [filterPanel, setFilterPanel] = createSignal(false);
  const [availableTags, setAvailableTags] = createSignal<string[]>([]);
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [next, setNext] = createSignal<string | null>(null);
  const [canEdit, setCanEdit] = createSignal(false);
  const [cover, setCover] = createSignal<string | null>(null);
  const [selectedId, setSelected] = createSignal<string>();
  const [draft, setDraft] = createSignal<Draft>();
  let refreshPending = false;
  const uploads = useUploads(target => {
    if (target !== albumId()) return;
    if (selectedId()) refreshPending = true;
    else void load();
  });
  const [suggestions, setSuggestions] = createSignal<string[]>([]);
  const [tagFailure, setTagFailure] = createSignal('');
  const selected = createMemo(() => photos().find(item => item.id === selectedId()));
  const index = createMemo(() => photos().findIndex(item => item.id === selectedId()));
  const writable = createMemo(() => !!albumId() && canEdit() && props.online);
  const edits = operations();
  const waiting = createMemo(() => edits.busy());
  const changes = createMemo((): Edit => {
    const item = selected();
    const value = draft();
    if (!item || !value) return {};
    const previous = draftOf(item);
    return {
      ...(value.note !== previous.note && { note: value.note || null }),
      ...(value.place !== previous.place && { place: value.place || null }),
      ...(value.tags !== previous.tags && { tags: tags(value.tags) }),
      ...(value.captured_at !== previous.captured_at && { captured_at: value.captured_at || null }),
    };
  });
  const dirty = createMemo(() => Object.keys(changes()).length > 0);
  const canLeave = createDraftGuard(fn => props.registerGuard(fn), dirty);
  const params = createMemo(() => {
    const values = applied();
    return {
      q: values.q.trim() || undefined, tags: tags(values.tags), sort: sort(), limit: '60',
      ...(!albums() && {
        place: values.place.trim() || undefined,
        date_from: values.from || undefined, date_to: values.until || undefined,
        favorites: values.favorites ? 'true' : undefined,
      }),
    };
  });
  const path = createMemo(() => {
    const id = albumId();
    return albums() ? '/api/docs/albums' : id ? node(id) + '/album-media' : '/api/docs/album-media';
  });
  const spec = createMemo(() => ({ id: albumId(), url: path(), params: params() }));
  createEffect(() => selectedId() ? undefined : spec(), source => {
    if (source && refreshPending) {
      refreshPending = false;
      void load(undefined, source);
    }
  });
  const [nearEnd, setNearEnd] = createSignal(false);
  let current: AbortController | undefined;
  let approach: number | undefined;
  let observed = new Set<string>();

  function select(item?: Photo) {
    setSelected(item?.id);
    setDraft(undefined);
    setSuggestions([]);
    edits.setError('');
    edits.setNotice('');
    approach = undefined;
  }
  async function load(cursor?: string, source = spec()) {
    if (cursor && (current || observed.has(cursor))) return;
    if (!cursor) {
      current?.abort();
      setRecords([]);
      setCanEdit(false);
      setNext(null);
      setCover(null);
      select();
      observed = new Set();
    }
    const controller = new AbortController();
    current = controller;
    setError('');
    setBusy(true);
    try {
      const { id } = source;
      if (id && !/^[\w-]+$/.test(id)) throw new ApiError(400, 'アルバムを確認してください。');
      const data = await api<Page>(query(source.url, { ...source.params, cursor }), { signal: controller.signal });
      if (current !== controller) return;
      const more = data.next_cursor;
      if (more && (more === cursor || observed.has(more))) throw new ApiError(502, '続きの位置が不正です。');
      if (cursor) observed.add(cursor);
      if ('can_edit' in data) {
        setCanEdit(data.can_edit === true);
        setCover(data.cover_id);
      }
      const previous = cursor ? records() : [];
      const seen = new Set(previous.map(key));
      const rows = [...previous];
      for (const item of data.items) {
        if (!/^[\w-]+$/.test(key(item)) || (id && item.node_id !== id) || seen.has(key(item))) continue;
        seen.add(key(item));
        rows.push(item);
      }
      setRecords(rows);
      setNext(more);
      const target = approach === undefined ? undefined : rows[approach];
      if (target && 'id' in target) select(target);
    } catch (reason) {
      if (controller.signal.aborted) return;
      setError(message(reason));
      approach = undefined;
      if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) {
        setRecords([]); setCanEdit(false); setNext(null); select();
      }
    } finally {
      if (current === controller) { current = undefined; setBusy(false); }
    }
  }
  function more() {
    const cursor = next();
    if (cursor && !error()) void load(cursor);
  }
  function jump(to: number) {
    if (waiting() || to === index() || to < 0 || !canLeave()) return;
    const target = photos()[to];
    if (target) {
      select(target);
      if (photos().length - to <= 4) more();
    } else if (next()) {
      approach = to;
      more();
    }
  }
  function apply() {
    const values = filters();
    if (values.from && values.until && values.from > values.until) {
      setTagFailure('終了日は開始日以降を指定してください。');
      return;
    }
    setTagFailure('');
    setApplied({ ...values });
  }
  createEffect(spec, request => {
    void load(undefined, request);
    return () => current?.abort();
  });
  createEffect(() => {
    const cursor = next();
    return nearEnd() && !selectedId() && cursor && !busy() && !error() ? { cursor, source: spec() } : null;
  }, request => { if (request) void load(request.cursor, request.source); });
  createEffect(() => filterPanel() ? albumId() ?? '' : null, id => {
    if (id === null) return;
    const controller = new AbortController();
    void api<{ tags: string[] }>(query('/api/docs/album-media/tags', { node_id: id || undefined }),
      { signal: controller.signal }).then(result => setAvailableTags(result.tags))
      .catch(() => { if (!controller.signal.aborted) setAvailableTags([]); });
    return () => controller.abort();
  });
  onSettled(() => () => current?.abort());

  async function change(item: Photo, patch: Edit) {
    if (!item.can_edit || !props.online) return;
    await edits.createOperation(async signal => {
      const updated = await api<Photo>(media(item.id), { ...json('PATCH', patch), signal });
      if (updated.id !== item.id || updated.node_id !== item.node_id) throw new ApiError(409, '更新された写真を確認できません。');
      if (applied().favorites && !updated.favorite) {
        setRecords(items => items.filter(row => key(row) !== item.id));
        select();
      } else {
        setRecords(items => items.map(row => key(row) === item.id ? updated : row));
        if (patch.favorite === undefined) {
          setDraft(undefined);
          setSuggestions([]);
        }
      }
      return '写真の情報を保存しました。';
    });
  }
  function setAlbumCover(item: Photo) {
    void edits.createOperation(async signal => {
      const itemId = cover() === item.id ? null : item.id;
      await api(node(item.node_id) + '/album-cover', { ...json('PUT', { item_id: itemId }), signal });
      setCover(itemId);
      return itemId ? '表紙を設定しました。' : '表紙を解除しました。';
    });
  }
  function remove(item: Photo) {
    if (!window.confirm(`「${item.filename}」を「${item.album_title}」から外しますか？ このアルバムでのメモやタグも失われます。`)) return;
    void edits.createOperation(async signal => {
      await api(media(item.id), { method: 'DELETE', signal });
      setRecords(items => items.filter(row => key(row) !== item.id));
      if (cover() === item.id) setCover(null);
      select();
    });
  }
  function edit(item: Photo, patch: Partial<Draft>) {
    setDraft(previous => ({ ...(previous ?? draftOf(item)), ...patch }));
  }

  return <div class={css.pane} onDragOver={event => { event.preventDefault(); }}
    onDrop={event => {
      event.preventDefault();
      if (writable() && !waiting() && !uploads.busy() && event.dataTransfer?.files.length) uploads.start({ items: Array.from(event.dataTransfer.files), target: albumId()! });
    }}>
    <Show when={albumId()}>
      <div class={css.breadcrumb}>
        <strong>{photos()[0]?.album_title || 'アルバムの写真'}</strong>
        <span class={css.spacer}/>
        <button onClick={() => props.navigate('docs', albumId())}>Docsで開く</button>
      </div>
    </Show>
    <form class={css.tools} onSubmit={event => { event.preventDefault(); apply(); }}>
      <div class={css.find}>
        <input type="search" aria-label={albums() ? 'アルバムを検索' : '写真を検索'} placeholder={albums() ? 'アルバムを検索…' : '名前やメモを検索…'}
          value={filters().q} onInput={event => setFilters({ ...filters(), q: event.currentTarget.value })}/>
        <button aria-label="検索" class="icon" title="検索"><Glyph name="search"/></button>
      </div>
      <button type="button" class="outline" aria-expanded={filterPanel() ? 'true' : 'false'} onClick={() => setFilterPanel(value => !value)}>
        <Glyph name="filter"/>絞り込み
      </button>
      <Show when={!albums()}>
        <button type="button" aria-pressed={filters().favorites ? 'true' : 'false'} title="お気に入りのみ" aria-label="お気に入りのみ"
          onClick={() => {
            const favorites = !filters().favorites;
            setFilters({ ...filters(), favorites });
            setApplied({ ...applied(), favorites });
          }}><Glyph name="star" filled={filters().favorites}/></button>
      </Show>
      <Choice label="並び順" value={sort()} onChange={value => setSort(value as Sorting)}
        options={[{value:'date_desc',label:'新しい順'},{value:'date_asc',label:'古い順'},{value:'name_asc',label:'名前順'}]}/>
      <Show when={Object.values(applied()).some(Boolean)}>
        <button type="button" onClick={() => { setFilters(defaults); setApplied(defaults); setTagFailure(''); }}>条件を解除</button>
      </Show>
      <span class={css.spacer}/>

      <Show when={writable()}><UploadButton photo upload={items => uploads.start({ items, target: albumId()! })} disabled={waiting() || uploads.busy()}/></Show>
      <Show when={filterPanel()}>
        <div class={css.filters}>
          <label>タグ<input value={filters().tags} onInput={e => setFilters({ ...filters(), tags: e.currentTarget.value })}/></label>
          <Show when={!albums()}>
            <label>場所<input value={filters().place} onInput={e => setFilters({ ...filters(), place: e.currentTarget.value })}/></label>
            <DateRangeField from={filters().from} to={filters().until} fromLabel="開始日" toLabel="終了日"
              onChange={next => setFilters({ ...filters(), from: next.from, until: next.to })}/>
          </Show>
          <button class="primary">適用</button>
          <Show when={tagFailure()}><p role="alert">{tagFailure()}</p></Show>
          <div class={css.tags}>
            <For each={availableTags().slice(0, 25)}>{tag =>
              <button type="button" aria-pressed={tags(filters().tags).includes(tag) ? 'true' : 'false'}
                onClick={() => {
                  const currentTags = tags(filters().tags);
                  const values = currentTags.includes(tag) ? currentTags.filter(value => value !== tag) : [...currentTags, tag];
                  setFilters({ ...filters(), tags: values.join(', ') });
                }}>{tag}</button>}
            </For>
          </div>
        </div>
      </Show>
    </form>
    <Show when={error()}>
      <p class={css.feedback} role="alert">{error()} <button onClick={() => void load(next() ?? undefined)}>再試行</button></p>
    </Show>
    <Show when={records().length > 0} fallback={
      <Show when={!error()}><div class={css.empty} role="status">
        <Glyph name="image" size={40}/>
        {busy() ? '読み込み中…' : Object.values(applied()).some(Boolean) ? '条件に一致する項目はありません。' :
          albums() ? '表示できるアルバムはありません。' : '表示できる写真はありません。'}
      </div></Show>
    }>
      <WindowList items={records()} tile caption={albums()} label={albums() ? 'アルバム一覧' : '写真一覧'}
        reset={JSON.stringify(params())} nearEnd={setNearEnd}
        render={item => 'id' in item ?
          <button class={css.tile} data-open aria-label={item.filename} title={item.filename}
            onClick={() => { select(item); if (photos().indexOf(item) >= photos().length - 4) more(); }}>
            <Thumb item={item}/>
          </button>
          : <button class={css.album} data-open aria-label={item.title} title={item.title}
              onClick={() => props.navigate('files', item.node_id, 'photos')}>
              <span class={css.albumPicture}>
                <Show when={item.cover} fallback={<Glyph name="image" size={38}/>}>{coverItem =>
                  <Thumb item={coverItem()}/>}</Show>
              </span>
              <span class={css.albumLabel}><b>{item.title}</b><small>{item.count}件</small></span>
            </button>}/>
    </Show>
    <div class={css.bottom}>
      <span>{records().length}件{next() ? 'を表示中' : ''}</span>
      <Show when={albumId() && !canEdit() && !busy()}><span><Glyph name="lock"/>読み取り専用</span></Show>
      <Show when={busy()}><span role="status">読み込み中…</span></Show>
      <Show when={next() && !busy()}><button onClick={() => void load(next() ?? undefined)}>さらに表示</button></Show>
    </div>
    <Show when={selected()}>{item =>
      <Viewer asset={{
        title: item().filename, original: file(item(), 'original'), url: file(item(), 'preview'),
        kind: item().mime_type === 'video/mp4' ? 'video' : 'image',
      }} index={index()} count={photos().length} more={!!next()} jump={jump}
        neighboring={photos().slice(Math.max(0, index() - 1), index() + 2)
          .filter(other => other.id !== item().id && other.mime_type !== 'video/mp4')
          .map(other => file(other, 'preview'))}
        warning={error() || edits.error()} close={() => { if (!waiting() && canLeave()) select(); }}
        actions={<Show when={item().can_edit}>
          <button aria-pressed={item().favorite ? 'true' : 'false'} title="お気に入り" aria-label="お気に入り"
            disabled={!props.online || waiting() || (dirty() && applied().favorites)}
            onClick={() => void change(item(), { favorite: !item().favorite })}><Glyph name="star" filled={item().favorite}/></button>
        </Show>}>
        <p><strong>{item().filename}</strong></p>
        <p>{item().album_title}</p>
        <small>{when(item().captured_at ?? item().created_at)}　{size(item().size_bytes)}</small>
        <Show when={item().width && item().height}><small>{item().width} × {item().height}</small></Show>
        <Show when={item().can_edit} fallback={<>
          <p>{item().note}</p><small>{item().place}</small><p>{item().tags.join('、')}</p>
        </>}>
          <form class={css.form} onSubmit={event => {
            event.preventDefault();
            if (dirty()) void change(item(), changes());
          }}>
            <label>撮影日時<SingleDateField label="撮影日時" withTime value={draft()?.captured_at ?? draftOf(item()).captured_at}
              onChange={captured_at => edit(item(), { captured_at })}/></label>
            <label>場所<input maxlength={1000} value={draft()?.place ?? item().place ?? ''}
              onInput={e => edit(item(), { place: e.currentTarget.value })}/></label>
            <label>メモ<textarea rows={4} maxlength={100000} value={draft()?.note ?? item().note ?? ''}
              onInput={e => edit(item(), { note: e.currentTarget.value })}/></label>
            <label>タグ<input value={draft()?.tags ?? draftOf(item()).tags}
              onInput={e => edit(item(), { tags: e.currentTarget.value })}/></label>
            <Show when={item().mime_type.startsWith('image/')}>
              <button type="button" class="outline" disabled={waiting() || !props.online} onClick={() => void edits.createOperation(async signal => {
                const data = await api<{ tags: string[] }>(media(item().id) + '/suggest-tags', { method: 'POST', signal });
                setSuggestions(data.tags);
                if (!data.tags.length) return 'タグ候補はありません。';
              })}>AIでタグを提案</button>
              <div class={css.tags}><For each={suggestions()}>{tag =>
                <button type="button" onClick={() => edit(item(), {
                  tags: [...new Set([...tags(draft()?.tags ?? draftOf(item()).tags), tag])].join(', '),
                })}>＋{tag}</button>}
              </For></div>
            </Show>
            <button class="primary" disabled={!props.online || waiting() || !dirty()}>変更を保存</button>
          </form>
          <Feedback state={edits}/>
          <Show when={albumId() && writable()}>
            <button class="outline" disabled={waiting()} onClick={() => setAlbumCover(item())}>
              {cover() === item().id ? '表紙を解除' : 'この写真を表紙にする'}
            </button>
          </Show>
          <button class={css.danger} disabled={waiting() || !props.online || dirty()} onClick={() => remove(item())}>
            アルバムから外す
          </button>
        </Show>
      </Viewer>}
    </Show>
  </div>;
}
