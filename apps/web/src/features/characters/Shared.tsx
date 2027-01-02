import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { dateTime } from '../../shell/Read';
import { stableId } from '../chat/conversation';
import { type Character, createSharedApi, manage, part, type Shared, type SharedSummary, type Version } from './api';
import css from './characters.module.css';

const profileFields = {
  management_name: '管理名', name: '名前', description: '説明', personality_summary: '性格',
  tone: '口調', example_messages: '会話例', appearance: '外見',
};

function blank(): Shared {
  return {
    owner: '41', kind: 'general', management_name: '', name: '', description: '', personality_summary: '',
    aliases: [], tone: '', example_messages: '', appearance: '', representative_asset: null,
    shared_id: stableId(), base_shared_id: null,
  };
}

function ProfileEditor(props: {
  page: ScreenProps;
  client: ReturnType<typeof createSharedApi>;
  all: SharedSummary[];
  initial: Shared;
  version: number;
  disabled: boolean;
  onSaved: (id: string) => void;
}) {
  const draftKey = () => props.version ? 'characters:shared:' + props.initial.shared_id : 'characters:shared:new';
  const profileDraft = createDraft<{ record: Shared; aliases: string }>({
    key: draftKey,
    actor: () => props.page.user?.id,
    initial: () => ({ record: props.initial, aliases: props.initial.aliases.join('、') }),
  });
  const record = () => profileDraft.value().record;
  const aliases = () => profileDraft.value().aliases;
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const dirty = () => profileDraft.dirty();
  const disabled = createMemo(() => props.disabled || busy() || !props.page.online);
  let disposed = false;
  let pending: { key: string; data: string } | undefined;
  let writing = false;
  onSettled(() => () => { disposed = true; });
  function patch(values: Partial<Shared>) {
    profileDraft.set(prev => ({ ...prev, record: { ...prev.record, ...values } }));
  }
  async function save() {
    if (disabled() || writing) return;
    const savedActor = props.page.user?.id;
    const savedKey = draftKey();
    const expectedVersion = props.version;
    writing = true;
    setBusy(true);
    setError('');
    const profile = { ...record(), aliases: aliases().split(/[、,\n]/u).map(v => v.trim()).filter(Boolean) };
    const data = JSON.stringify(profile);
    if (pending?.data !== data) pending = { key: stableId(), data };
    try {
      const result = await props.client.register(json('POST', {
        profile, operation_key: pending.key, ...(expectedVersion ? { expected_revision: expectedVersion } : {}),
      }));
      if (result.shared_id !== profile.shared_id || result.revision !== expectedVersion + 1) {
        throw new ApiError(409, '登録した版を確認できません。履歴を再取得してください。');
      }
      pending = undefined;
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      profileDraft.clear();
      setBusy(false);
      onSettled(() => { if (!disposed) props.onSaved(result.shared_id); });
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      writing = false;
      if (!disposed) setBusy(false);
    }
  }
  async function withdraw() {
    if (disabled() || writing || !window.confirm('共有を撤回しますか？ 過去の版と採用済みの内容は残ります。')) return;
    const savedActor = props.page.user?.id;
    const savedKey = draftKey();
    const targetId = record().shared_id;
    writing = true;
    setBusy(true);
    setError('');
    try {
      await props.client.withdraw(targetId);
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      profileDraft.clear();
      setBusy(false);
      onSettled(() => { if (!disposed) props.onSaved(targetId); });
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      writing = false;
      if (!disposed) setBusy(false);
    }
  }
  return <form class={css.fields} onSubmit={e => { e.preventDefault(); void save(); }}>
    <DraftNotice resumed={profileDraft.resumed()} disabled={disabled()} onDiscard={() => { profileDraft.discard(); setError(''); }} />
    <fieldset disabled={disabled()} class={css.fields}>
      <legend>共有する項目</legend>
      <label>種別
        <select value={record().kind} onChange={e => patch(e.currentTarget.value === 'u1' ? { kind: 'u1' } : { kind: 'general', base_shared_id: null })}>
          <option value="general">一般版</option><option value="u1">U1版</option>
        </select>
      </label>
      <Show when={record().kind === 'u1'}>
        <label>関連する一般版
          <select value={record().base_shared_id || ''} onChange={e => patch({ base_shared_id: e.currentTarget.value || null })}>
            <option value="">関連なし</option>
            <For each={props.all.filter(p => p.kind === 'general' && !p.withdrawn && p.shared_id !== record().shared_id)}>{p =>
              <option value={p.shared_id}>{p.management_name || p.name}</option>
            }</For>
          </select>
        </label>
      </Show>
      <For each={Object.keys(profileFields) as (keyof typeof profileFields)[]}>{key =>
        <label>{profileFields[key]}
          <Show when={key === 'name' || key === 'management_name'} fallback={
            <textarea rows="3" value={record()[key]} onInput={e => patch({ [key]: e.currentTarget.value })} />
          }>
            <input required value={record()[key]} onInput={e => patch({ [key]: e.currentTarget.value })} />
          </Show>
        </label>
      }</For>
      <label>別名（読点区切り）<input value={aliases()} onInput={e => profileDraft.set(prev => ({ ...prev, aliases: e.currentTarget.value }))} /></label>
    </fieldset>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={!props.disabled}>
      <div class={css.line}>
        <button class="primary" disabled={disabled() || !dirty()} type="submit">{props.version ? '新版を登録' : '共有プロフィールを登録'}</button>
        <Show when={props.version}>
          <button class={css.danger} type="button" disabled={disabled() || dirty()} onClick={() => void withdraw()}>共有を撤回</button>
        </Show>
      </div>
    </Show>
  </form>;
}

export function SharedProfiles(props: { page: ScreenProps }) {
  const [list, setList] = createSignal<SharedSummary[]>([]);
  const [client, setClient] = createSignal<ReturnType<typeof createSharedApi>>();
  const [selected, setSelected] = createSignal<Version>();
  const [pending, setPending] = createSignal(false);
  const [error, setError] = createSignal('');
  const [query, setQuery] = createSignal('');
  const [reload, setReload] = createSignal(0);
  const [notice, setNotice] = createSignal('');
  const current = createMemo(() => list().find(p => p.shared_id === props.page.route.sub));
  const [versionId, setVersionId] = createSignal<string>();
  const visible = createMemo(() => list().filter(p => [p.management_name, p.name, ...p.aliases].some(
    t => t.toLowerCase().includes(query().trim().toLowerCase()),
  )));
  createEffect(() => [props.page.user?.id, reload()] as const, ([actor]) => {
    const controller = new AbortController();
    const c = createSharedApi(actor || '', controller.signal);
    setClient(c);
    setPending(true);
    setError('');
    void c.list().then(items => {
      if (!controller.signal.aborted) setList(items);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(message(reason));
    }).finally(() => {
      if (!controller.signal.aborted) setPending(false);
    });
    return () => controller.abort();
  });
  createEffect(() => ({ row: current(), requested: versionId(), api: client() }), ({ row, requested, api: c }) => {
    setSelected(undefined);
    if (!row || !c) return;
    const revision = requested || row.head_revision_id;
    if (!revision) { setError('最新の版を取得できませんでした。'); return; }
    let active = true;
    setError('');
    void c.revision(revision, row.shared_id).then(data => {
      if (active) setSelected(data);
    }).catch(reason => {
      if (active) setError(message(reason));
    });
    return () => { active = false; };
  });
  function select(id: string) {
    props.page.navigate('characters', 'shared', id);
    setVersionId(undefined);
  }
  function saved(id: string) {
    setNotice('共有プロフィールを更新しました。会話への適用は個別に選択してください。');
    select(id);
    setReload(n => n + 1);
  }
  return <div class={css.grid}>
    <section class={css.rail}>
      <button class="outline" onClick={() => select('new')}><Icon name="add" />共有プロフィールを作成</button>
      <input type="search" value={query()} aria-label="共有プロフィールを検索" placeholder="名前で検索…" onInput={e => setQuery(e.currentTarget.value)} />
      <div class={css.list}>
        <For each={visible()}>{entry =>
          <button class={css.item} aria-current={current()?.shared_id === entry.shared_id ? 'page' : undefined}
            onClick={() => select(entry.shared_id)}>
            <strong>{entry.management_name || entry.name}</strong><small>{entry.name}　{entry.revision}版 {entry.withdrawn ? '撤回済み' : ''}</small>
          </button>
        }</For>
      </div>
    </section>
    <section class={css.content}>
      <Show when={error()}><div role="alert">{error()} <button onClick={() => setReload(n => n + 1)}>再試行</button></div></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show when={!pending() && client()} fallback={<p role="status">共有プロフィールを取得中…</p>}>{connection =>
        <Show when={props.page.route.sub === 'new'} fallback={
          <Show keyed when={selected()} fallback={<p>{current() ? '版を読み込み中…' : '共有プロフィール未選択'}</p>}>{entry =>
            <div class={css.fields}>
              <div class={css.line}>
                <h2>{entry.profile.name}　{entry.revision}版</h2>
                <span>{dateTime(entry.created_at)}</span>
                <Show when={entry.previous_revision_id}>{prev =>
                  <button onClick={() => setVersionId(prev())}>前の版</button>
                }</Show>
                <Show when={current()?.revision !== entry.revision}><button onClick={() => setVersionId(undefined)}>最新版</button></Show>
              </div>
              <Show when={current()?.withdrawn}><p>このプロフィールは撤回済みです。</p></Show>
              <ProfileEditor initial={entry.profile} version={entry.revision} client={connection()} all={list()}
                page={props.page} disabled={!!current()?.withdrawn || entry.revision !== current()?.revision} onSaved={saved} />
            </div>
          }</Show>
        }>
          <ProfileEditor initial={blank()} version={0} disabled={false} client={connection()} all={list()} page={props.page} onSaved={saved} />
        </Show>
      }</Show>
    </section>
  </div>;
}

export function Adoption(props: { page: ScreenProps; character: Character; reload: () => void }) {
  const [items, setItems] = createSignal<SharedSummary[]>([]);
  const [choice, setChoice] = createSignal('');
  const [preview, setPreview] = createSignal<Version>();
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [loading, setLoading] = createSignal(true);
  const [revision, setRevision] = createSignal(0);
  const link = createMemo(() => props.character.shared_link);
  const blocked = createMemo(() => !!props.character.shared_character_id && link()?.managed_by_other_user !== false);
  const selected = createMemo(() => items().find(p => p.shared_id === choice()));
  const controller = new AbortController();
  let client: ReturnType<typeof createSharedApi> | undefined;
  onSettled(() => () => controller.abort());
  createEffect(() => [props.page.user?.id, blocked(), revision()] as const, ([actor, denied]) => {
    if (denied) { setLoading(false); return; }
    const scoped = createSharedApi(actor ?? '', controller.signal);
    client = scoped;
    let current = true;
    setError('');
    setLoading(true);
    void scoped.list().then(list => {
      if (!current) return;
      setItems(list.filter(row => !row.withdrawn));
      setChoice(props.character.shared_character_id || '');
    }).catch(reason => { if (current) setError(message(reason)); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  });
  createEffect(() => selected(), item => {
    let current = true;
    setPreview(undefined);
    if (item?.head_revision_id && client) {
      void client.revision(item.head_revision_id, item.shared_id)
        .then(data => { if (current) setPreview(data); })
        .catch(reason => { if (current) setError(message(reason)); });
    }
    return () => { current = false; };
  });

  async function update(remove: boolean) {
    if (blocked() || busy() || !props.page.online) return;
    const candidate = preview();
    if (!remove && (!candidate || candidate.shared_id !== choice())) return;
    if (remove && !window.confirm('共有リンクを解除しますか？ 採用中の設定は会話キャラクターに残ります。')) return;
    const url = `${manage}/${part(props.character.id)}/shared-link` + (!remove && link() ? '/apply' : '');
    setError('');
    setBusy(true);
    try {
      await api(url, { ...(remove ? { method: 'DELETE' } : json('POST', { revision_id: candidate?.revision_id })), signal: controller.signal });
      if (!controller.signal.aborted) props.reload();
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <section class={css.fields}>
    <h3>共有プロフィールの適用</h3>
    <p class="muted">{link() ? `現在は${link()?.revision}版を採用しています。` : '共有版未適用'}</p>
    <Show when={blocked()} fallback={<>
      <Show when={error()}><p role="alert">{error()} <button onClick={() => setRevision(v => v + 1)}>再試行</button></p></Show>
      <Show when={link()?.withdrawn}><p>共有撤回済み・採用版を使用中</p></Show>
      <Show when={!link()}>
        <label>共有プロフィール
          <select disabled={loading() || busy()} value={choice()} onChange={e => setChoice(e.currentTarget.value)}>
            <option value="">選択してください</option>
            <For each={items()}>{row => <option value={row.shared_id}>{row.management_name}　{row.revision}版</option>}</For>
          </select>
        </label>
      </Show>
      <Show when={preview()}>{entry =>
        <div class={css.fields}>
          <h3>{entry().profile.name}　{entry().revision}版</h3>
          <For each={['description', 'personality_summary', 'tone', 'example_messages'] as const}>{key =>
            <div class={css.compare}>
              <strong>{profileFields[key]}</strong>
              <span>{(key === 'tone' ? props.character.shared_profile_snapshot?.profile?.tone : props.character[key]) || '未設定'}</span>
              <span>{entry().profile[key] || '未設定'}</span>
            </div>
          }</For>
          <button class="primary" disabled={busy() || !props.page.online || link()?.revision === entry().revision}
            onClick={() => void update(false)}>{link() ? 'この版を適用' : 'この版とリンク'}</button>
        </div>
      }</Show>
      <Show when={link()}>
        <button class="outline" disabled={busy() || !props.page.online} onClick={() => void update(true)}>リンクを解除</button>
      </Show>
    </>}>
      <p>別の利用者が管理するか、所有者を確認できないため、採用中の設定は読み取り専用です。</p>
    </Show>
  </section>;
}
