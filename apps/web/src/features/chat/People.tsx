import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError, json, message } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { showModal } from '../../shell/layers';
import { Icon } from '../../Icon';
import { type Conversation, historyPath, path } from './conversation';
import style from './chat.module.css';
import css from './people.module.css';
import { PersonAvatar, PersonName, resolvePerson, type Person } from './person';

interface Candidate {
  id: string;
  username: string;
  display_name: string;
  eligible: boolean;
  ineligible_reason?: string;
}

const PAGE = 500;

const fold = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase();

function Dialog(props: { title: string; busy?: boolean; close: () => void; children: import('@solidjs/web').JSX.Element }) {
  let dialog!: HTMLDialogElement;
  onSettled(() => {
    showModal(dialog);
    dialog.querySelector<HTMLElement>('[data-first]')?.focus();
    return () => dialog.close();
  });
  return <dialog ref={dialog} class={[style.dialog, css.dialog]} aria-label={props.title}
    onCancel={event => { event.preventDefault(); if (!props.busy) props.close(); }}>
    <header class={css.header}>
      <h2>{props.title}</h2>
      <button type="button" class="icon" aria-label="閉じる" title="閉じる" disabled={props.busy} onClick={() => props.close()}>
        <Icon name="close" />
      </button>
    </header>
    {props.children}
  </dialog>;
}

/** 招待できる利用者を検索して選ぶ。選択は呼び出し元が持つ。 */
function UserPicker(props: {
  projectId: string;
  exclude: ReadonlySet<string>;
  selected: ReadonlyMap<string, string>;
  toggle: (id: string, name: string, chosen: boolean) => void;
  disabled: boolean;
}) {
  const [users, setUsers] = createSignal<Candidate[]>([]);
  const [query, setQuery] = createSignal('');
  const [error, setError] = createSignal('');
  const [loading, setLoading] = createSignal(true);
  const [truncated, setTruncated] = createSignal(false);
  const [unreadable, setUnreadable] = createSignal(false);
  let request: AbortController | undefined;
  async function load(projectId: string) {
    request?.abort();
    const controller = request = new AbortController();
    setLoading(true);
    setError('');
    try {
      const params = new URLSearchParams({ limit: String(PAGE), ...(projectId && { project_id: projectId }) });
      const data = await api<{ users: Candidate[]; has_more?: boolean; project_readable?: boolean }>(
        historyPath + '/participants/users?' + params, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setUsers(data.users);
      setTruncated(!!data.has_more);
      setUnreadable(data.project_readable === false);
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }
  createEffect(() => props.projectId, projectId => {
    void load(projectId);
    return () => request?.abort();
  });
  const rows = createMemo(() => {
    const term = fold(query());
    return users().filter(user => !props.exclude.has(user.id) &&
      (!term || fold(user.display_name + ' ' + user.username).includes(term)));
  });
  return <div class={css.picker}>
    <input data-first type="search" aria-label="利用者を検索" placeholder="名前で検索…" autocomplete="off"
      value={query()} onInput={event => setQuery(event.currentTarget.value)} />
    <Show when={props.selected.size}>
      <ul class={css.chips} aria-label="選択中の利用者">
        <For each={[...props.selected]}>{([id, name]) => <li>
          <button type="button" class="outline" aria-label={name + ' の選択を外す'} disabled={props.disabled}
            onClick={() => props.toggle(id, name, false)}>{name} ×</button>
        </li>}</For>
      </ul>
    </Show>
    <Show when={error()}>
      <p role="alert">{error()} <button type="button" class="outline" onClick={() => void load(props.projectId)}>再試行</button></p>
    </Show>
    <Show when={unreadable()}><p class={css.note}>このプロジェクトは閲覧できないため、招待できる人を判定できません。</p></Show>
    <ul class={css.users} aria-label="利用者の一覧" aria-busy={loading() ? 'true' : 'false'}>
      <For each={rows()} fallback={<li class={css.note}>{loading() ? '読み込み中…' : error() ? '' : '招待できる利用者はいません。'}</li>}>{user =>
        <li>
          <label class={css.user}>
            <input type="checkbox" checked={props.selected.has(user.id)} disabled={props.disabled || !user.eligible}
              onChange={event => props.toggle(user.id, user.display_name, event.currentTarget.checked)} />
            <span class={css.names}>
              <strong>{user.display_name}</strong>
              <small>{user.eligible ? user.username : user.ineligible_reason || user.username}</small>
            </span>
          </label>
        </li>}
      </For>
    </ul>
    <Show when={truncated()}><p class={css.note}>先頭{PAGE}人を表示中</p></Show>
  </div>;
}

function createSelection() {
  const [selected, setSelected] = createSignal<ReadonlyMap<string, string>>(new Map());
  return {
    selected,
    clear: () => setSelected(new Map()),
    toggle(id: string, name: string, chosen: boolean) {
      const next = new Map(selected());
      if (chosen) next.set(id, name); else next.delete(id);
      setSelected(next);
    },
  };
}

/** 人を選んで会話を作る。 */
export function NewPeopleChat(props: { online: boolean; close: () => void; created: (id: string) => void }) {
  const selection = createSelection();
  const [title, setTitle] = createSignal('');
  const [project, setProject] = createSignal('');
  const [projects, setProjects] = createSignal<{ id: string; name: string }[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const abort = new AbortController();
  onSettled(() => {
    void api<{ projects: { id: string; name: string }[] }>('/api/projects', { signal: abort.signal })
      .then(data => { if (!abort.signal.aborted) setProjects(data.projects); })
      .catch(() => { /* プロジェクトなしの会話は作れる。 */ });
    return () => abort.abort();
  });
  async function create() {
    if (busy() || !selection.selected().size) return;
    setBusy(true);
    setError('');
    try {
      const result = await api<{ session: Conversation }>(historyPath + '/group', {
        ...json('POST', {
          user_ids: [...selection.selected().keys()],
          ...(title().trim() && { title: title().trim() }),
          ...(project() && { project_id: project() }),
        }),
        signal: abort.signal,
      });
      if (!result.session?.id) throw new ApiError(502, '会話の作成結果を確認できませんでした。履歴を確認してください。');
      props.created(result.session.id);
    } catch (reason) {
      if (!abort.signal.aborted) {
        setError(message(reason));
        setBusy(false);
      }
    }
  }
  return <Dialog title="人を選んで会話を作る" busy={busy()} close={props.close}>
    <form class={css.form} onSubmit={event => { event.preventDefault(); void create(); }}>
      <UserPicker projectId={project()} exclude={new Set<string>()} selected={selection.selected()}
        toggle={selection.toggle} disabled={busy()} />
      <label class={css.field}>会話の名前
        <input value={title()} maxlength="255" disabled={busy()}
          onInput={event => setTitle(event.currentTarget.value)} />
      </label>
      <Show when={projects().length}>
        <div class={css.field}>
          <ComboBox label="プロジェクト" showLabel value={project()} disabled={busy()}
            change={value => { selection.clear(); setProject(value); }}
            options={[{ value: '', label: 'プロジェクトなし' },
              ...projects().map(row => ({ value: row.id, label: row.name }))]} />
        </div>
      </Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <div class={[style.dialogActions, css.actions]}>
        <button type="button" disabled={busy()} onClick={() => props.close()}>キャンセル</button>
        <button type="submit" class="primary" disabled={busy() || !props.online || !selection.selected().size}>
          {busy() ? '作成中…' : '会話を作る'}
        </button>
      </div>
    </form>
  </Dialog>;
}

interface Participant {
  participant_type: string;
  participant_id: string;
  display_name: string;
  role: string;
  status: string;
}

/** 参加者の確認、招待、退席。 */
export function PeopleMembers(props: {
  people?: readonly Person[]; id: string; actor: string; online: boolean; close: () => void; left: () => void; changed: () => void;
}) {
  const [session, setSession] = createSignal<(Conversation & { user_id?: string; participants?: Participant[] })>();
  const [inviting, setInviting] = createSignal(false);
  const selection = createSelection();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const abort = new AbortController();
  async function load() {
    setError('');
    try {
      const data = await api<{ session: Conversation & { user_id?: string; participants?: Participant[] } }>(
        path(props.id), { signal: abort.signal });
      if (!abort.signal.aborted) setSession(data.session);
    } catch (reason) { if (!abort.signal.aborted) setError(message(reason)); }
  }
  onSettled(() => { void load(); return () => abort.abort(); });
  const members = createMemo(() => (session()?.participants ?? [])
    .filter(row => row.participant_type === 'user' && row.status === 'joined'));
  const me = createMemo(() => members().find(row => row.participant_id === props.actor));
  const creator = createMemo(() => session()?.user_id === props.actor);
  const manages = createMemo(() => creator() || me()?.role === 'owner' || me()?.role === 'admin');
  function fail(reason: unknown) {
    if (abort.signal.aborted) return;
    setError(message(reason));
    setBusy(false);
  }
  async function invite() {
    if (busy()) return;
    setBusy(true);
    setError('');
    try {
      await api(path(props.id) + '/participants/users', {
        ...json('POST', { user_ids: [...selection.selected().keys()] }), signal: abort.signal,
      });
      selection.clear();
      setInviting(false);
      await load();
      setBusy(false);
      props.changed();
    } catch (reason) { fail(reason); }
  }
  async function leave() {
    if (busy() || !window.confirm('この会話から退席しますか？退席すると、この会話は表示されなくなります。')) return;
    setBusy(true);
    setError('');
    try {
      await api(path(props.id) + '/participants/me', { method: 'DELETE', signal: abort.signal });
      props.left();
    } catch (reason) { fail(reason); }
  }
  return <Dialog title={inviting() ? '人を招待' : '参加者'} busy={busy()} close={props.close}>
    <Show when={error()}><p role="alert">{error()} <Show when={!session()}>
      <button type="button" class="outline" onClick={() => void load()}>再試行</button></Show></p></Show>
    <Show when={!inviting()} fallback={
      <form class={css.form} onSubmit={event => { event.preventDefault(); void invite(); }}>
        <UserPicker projectId={session()?.project_id ?? ''} exclude={new Set(members().map(row => row.participant_id))}
          selected={selection.selected()} toggle={selection.toggle} disabled={busy()} />
        <div class={[style.dialogActions, css.actions]}>
          <button type="button" disabled={busy()} onClick={() => { selection.clear(); setInviting(false); }}>戻る</button>
          <button type="submit" class="primary" disabled={busy() || !props.online || !selection.selected().size}>招待する</button>
        </div>
      </form>
    }>
      <ul class={css.users} aria-label="参加者の一覧">
        <For each={members()} fallback={<li class={css.note}>{session() ? '参加者はいません。' : '読み込み中…'}</li>}>{row =>
          <li class={css.member}>
            <PersonAvatar person={resolvePerson(props.people ?? [], row.participant_id, row.display_name)}/><span class={css.names}><PersonName person={resolvePerson(props.people ?? [], row.participant_id, row.display_name)}/></span>
            <span class={css.tags}>
              <Show when={row.participant_id === session()?.user_id}><span>作成者</span></Show>
              <Show when={row.participant_id === props.actor}><span>あなた</span></Show>
            </span>
          </li>}
        </For>
      </ul>
      <div class={[style.dialogActions, css.actions]}>
        <Show when={session() && me() && !creator() && me()?.role !== 'owner'}>
          <button type="button" class={css.leave} disabled={busy() || !props.online} onClick={() => void leave()}>退席する</button>
        </Show>
        <Show when={session() && manages()}>
          <button type="button" class="outline" disabled={busy() || !props.online} onClick={() => setInviting(true)}>人を招待</button>
        </Show>
        <button type="button" class="primary" data-first disabled={busy()} onClick={() => props.close()}>閉じる</button>
      </div>
    </Show>
  </Dialog>;
}
