import { createEffect, createMemo, useContext, untrack, createSignal, For, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { Priority, useSources } from './source';
import { Disclosure, Empty, SkeletonRows, Table } from './Section';
import { createAutosave } from './autosave';
import css from './page.module.css';
import styles from './settings.module.css';

interface User {
  id: string;
  username: string;
  role: 'admin' | 'user';
  auth_source: string;
  display_name?: string | null;
  email?: string | null;
  last_login?: string | null;
  is_active: boolean;
  is_password_reset_required: boolean;
}
type UsersResponse = { users: User[]; total_count: number };
type Account = { success: boolean; user: User };
type Patch = components['schemas']['UpdateUserPayload'];
type Context = { screen: ScreenProps };
const size = 50;

function authSourceLabel(source?: string) {
  const normalized = source?.trim().toLowerCase();
  if (normalized === 'local') return 'ローカル認証';
  if (normalized === 'active_directory' || normalized === 'ad' || normalized === 'active-directory') {
    return 'Active Directory';
  }
  return source || '未確認';
}

function saveIndicator(state: string, hasError: boolean) {
  if (hasError) return '!';
  if (state === '保存中' || state === '再試行中') return '…';
  if (state === '✓') return '✓';
  return '';
}

export default function Users(props: Context) {
  const [all, setAll] = createSignal(() => !!props.screen.route.sub);
  const sources = useSources();
  const priority = useContext(Priority);
  const path = (offset: number, includeInactive: boolean) =>
    `/api/users?limit=${size}&offset=${offset}&include_inactive=${includeInactive}`;
  const source = createMemo(() => sources.get<UsersResponse>(path(0, all()), priority));
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  function updated(user: User, created = false) {
    // The API orders newest first. Keep the loaded prefix and its offset in sync.
    sources.invalidate(path(0, !all()));
    const current = source();
    const list = current.data();
    if (!list) { current.refresh(); return; }
    const present = list.users.some(row => row.id === user.id);
    if (created && !present) {
      current.patch({ users: [user, ...list.users], total_count: list.total_count + 1 });
    } else if (present && !all() && !user.is_active) {
      current.patch({ users: list.users.filter(row => row.id !== user.id), total_count: list.total_count - 1 });
    } else if (present) {
      current.patch({ ...list, users: list.users.map(row => (row.id === user.id ? user : row)) });
    } else {
      current.refresh();
    }
  }

  async function more() {
    const current = source();
    const list = current.data();
    if (busy() || !list) return;
    setBusy(true);
    try {
      const next = await api<UsersResponse>(path(list.users.length, all()));
      // A concurrent create/deactivation changes every subsequent page boundary.
      if (current === source() && current.data() === list) {
        current.patch({ ...next, users: [...list.users, ...next.users] });
      }
      setError('');
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  createEffect(
    () => ({ id: props.screen.route.sub, list: source().data() }),
    ({ id, list }) => {
      if (list && id && id !== 'new' && list.users.length < list.total_count && !list.users.some(user => user.id === id)) {
        void more();
      }
    },
  );

  const errorText = () => {
    const raw = source().error() || error();
    if (!raw) return '';
    return raw.includes('利用者') ? raw : `利用者一覧を取得できませんでした。${raw}`;
  };

  return (
    <>
      <div class={styles.toolbar}>
        <label class={styles.check}>
          <input
            type="checkbox"
            checked={all()}
            disabled={busy()}
            onChange={e => setAll(e.currentTarget.checked)}
          />
          <span>無効なユーザーも表示</span>
        </label>
        <Show when={source().data()}>
          {list => <span class="muted">全 {list().total_count}人中 {list().users.length}人を表示</span>}
        </Show>
      </div>
      <Show when={errorText()}>
        <p role="alert" class={css.sourceError}>
          <span>{errorText()}</span>
          <button type="button" class="outline" onClick={() => (source().error() ? source().refresh() : void more())}>
            利用者一覧を再試行
          </button>
        </p>
      </Show>
      <Show when={source().data()} fallback={<Show when={source().refreshing()}><SkeletonRows rows={4} /></Show>}>
        {list => (
          <>
            <Show
              when={list().users.length}
              fallback={<Empty title="利用者が見つかりません" />}
            >
              <Table
                xl
                columns="minmax(0,8.5rem) minmax(0,1fr) minmax(0,1.1fr) 7rem 3.5rem 6.5rem 8.5rem 24px"
                headings={['ユーザー名', '表示名', 'メールアドレス', '権限', '有効', '次回パスワード変更', '最終ログイン', '']}
              >
                <For each={list().users} keyed={user => user.id}>
                  {user => <UserRow screen={props.screen} user={user()} updated={updated} />}
                </For>
              </Table>
            </Show>
            <Show when={list().users.length < list().total_count}>
              <div class={styles.tableFooter}>
                <button type="button" class="outline" disabled={busy()} onClick={() => void more()}>
                  次の50件を下に追加
                </button>
              </div>
            </Show>
          </>
        )}
      </Show>
      <Create screen={props.screen} created={user => updated(user, true)} />
    </>
  );
}

function UserRow(props: Context & { user: User; updated: (user: User) => void }) {
  const user = untrack(() => props.user);
  let saved = user;
  const self = untrack(() => user.id === props.screen.user?.id);
  const local = user.auth_source === 'local';
  let display!: HTMLInputElement;
  let email!: HTMLInputElement;
  let role!: HTMLSelectElement;
  let active!: HTMLInputElement;
  let reset!: HTMLInputElement;

  const save = createAutosave(async () => {
    if (!props.screen.online || props.screen.user?.role !== 'admin') throw new ApiError(403, '変更できません。');
    if (!email.checkValidity()) throw new ApiError(400, 'メールアドレスを確認してください。');
    const changes: Patch = {};
    const name = display.value.trim() || null;
    const address = email.value.trim() || null;
    if (name !== (saved.display_name || null)) changes.display_name = name;
    if (address !== (saved.email || null)) changes.email = address;
    if (!self && role.value !== saved.role) changes.role = role.value === 'admin' ? 'admin' : 'user';
    if (!self && active.checked !== saved.is_active) changes.is_active = active.checked;
    if (!self && local && reset.checked !== saved.is_password_reset_required) {
      changes.is_password_reset_required = reset.checked;
    }
    if (!Object.keys(changes).length) return;
    const result = await api<Account>('/api/users/' + encodeURIComponent(user.id), json('PATCH', changes));
    if (!result.success || result.user?.id !== user.id) throw new ApiError(502, '保存結果を確認できません。');
    saved = result.user;
    props.updated(saved);
  }, undefined, () => {
    const value = {
      name: display.value, email: email.value, role: role.value,
      active: active.checked, reset: reset?.checked,
    };
    const access = value.role !== saved.role;
    const enabled = value.active !== saved.is_active;
    const password = value.reset !== undefined && value.reset !== saved.is_password_reset_required;
    return {
      label: user.username + (access ? 'の利用権限' : enabled ? 'の有効状態' : password ? 'の次回パスワード変更' : 'のアカウント情報'),
      value,
      display: access ? (value.role === 'admin' ? '管理者' : '一般') : enabled ? (value.active ? '有効' : '無効')
        : password ? (value.reset ? '必須' : '任意') : '新しい内容',
      restore(): void | false {
        if (value.role !== saved.role && !confirm(user.username + ' の利用権限を変更しますか？')) return false;
        if (value.active !== saved.is_active && !confirm(user.username + ' の有効状態を変更しますか？')) return false;
        display.value = value.name;
        email.value = value.email;
        role.value = value.role;
        active.checked = value.active;
        if (reset) reset.checked = value.reset;
      },
    };
  });

  const events = {
    onCompositionStart: () => save.onCompositionStart(),
    onCompositionEnd: () => save.onCompositionEnd(),
    onBlur: () => save.onBlur(),
    onInput: () => save.change(),
  };

  const mark = () => saveIndicator(save.state(), Boolean(save.error()));

  return (
    <div class={css.tr} data-sub={user.id}>
      <div>
        <strong>{user.username}</strong>
        <br />
        <small>{authSourceLabel(user.auth_source)}</small>
        <details class={styles.inlineDetails}>
          <summary>詳細</summary>
          <div class={styles.inlineDetailsBody}>
            <span>利用者ID: <code>{user.id}</code></span>
            <span>認証元: <code>{user.auth_source}</code></span>
          </div>
        </details>
        <Show when={save.error()}><p role="alert">{save.error()}</p></Show>
      </div>
      <span class={css.f} data-l="表示名">
        <input
          {...events}
          ref={display}
          aria-label={user.username + 'の表示名'}
          maxlength="100"
          defaultValue={user.display_name ?? ''}
        />
      </span>
      <span class={css.f} data-l="メールアドレス">
        <input
          {...events}
          ref={email}
          type="email"
          aria-label={user.username + 'のメールアドレス'}
          maxlength="255"
          defaultValue={user.email ?? ''}
        />
      </span>
      <span data-l="権限">
        <select
          ref={role}
          aria-label={user.username + 'の権限'}
          disabled={self || save.blocked()}
          onChange={() => {
            if (confirm(user.username + ' の利用権限を変更しますか？')) save.change(true);
            else role.value = saved.role;
          }}
        >
          <option value="user" defaultSelected={user.role === 'user'}>一般</option>
          <option value="admin" defaultSelected={user.role === 'admin'}>管理者</option>
        </select>
      </span>
      <span data-l="有効">
        <input
          ref={active}
          type="checkbox"
          aria-label={user.username + 'を有効にする'}
          defaultChecked={user.is_active}
          disabled={self || save.blocked()}
          onChange={() => {
            if (confirm(user.username + ' の有効状態を変更しますか？')) save.change(true);
            else active.checked = !active.checked;
          }}
        />
      </span>
      <span data-l="次回パスワード変更">
        <Show when={!self && local} fallback="—">
          <input
            ref={reset}
            type="checkbox"
            aria-label={user.username + 'の次回パスワード変更'}
            defaultChecked={user.is_password_reset_required}
            onChange={() => save.change(true)}
          />
        </Show>
      </span>
      <span data-l="最終ログイン">{dateTime(user.last_login)}</span>
      <span
        class={css.st}
        data-state={save.error() ? 'error' : save.state() === '✓' ? 'ok' : save.state() ? 'busy' : undefined}
        title={save.error()}
      >
        {mark()}
      </span>
    </div>
  );
}

function Create(props: Context & { created: (user: User) => void }) {
  const [busy, setBusy] = createSignal(false);
  const [notice, setNotice] = createSignal('');

  async function submit(form: HTMLFormElement) {
    if (busy() || !props.screen.online || props.screen.user?.role !== 'admin') return;
    const data = new FormData(form);
    const role = data.get('role') === 'admin' ? 'admin' : 'user';
    if (role === 'admin' && !confirm('管理者として登録しますか？')) return;
    setBusy(true);
    try {
      const result = await api<Account>('/api/users', json('POST', {
        username: String(data.get('username')).trim(),
        password: String(data.get('password')),
        role,
        display_name: String(data.get('display')).trim() || null,
        email: String(data.get('email')).trim() || null,
        require_password_change: data.has('requireChange'),
      }));
      if (!result.success || !result.user?.id) throw new ApiError(502, '作成結果を確認できません。');
      props.created(result.user);
      form.reset();
      setNotice('ユーザーを作成しました。');
    } catch (reason) {
      setNotice(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Disclosure
      title="ローカルユーザーを作成"
      defaultOpen={props.screen.route.sub === 'new'}
      sub="new"
      setting="ローカルユーザーを作成"
    >
      <form data-sub="new" class={styles.form} onSubmit={e => { e.preventDefault(); void submit(e.currentTarget); }}>
        <label>ユーザー名<input name="username" required maxlength="100" autocomplete="off" /></label>
        <label>初期パスワード<input type="password" name="password" autocomplete="new-password" minlength="6" maxlength="1024" required /></label>
        <label>表示名<input name="display" maxlength="100" /></label>
        <label>メールアドレス<input name="email" type="email" maxlength="255" /></label>
        <label>権限<select name="role"><option value="user">一般</option><option value="admin">管理者</option></select></label>
        <label class={styles.check}><input type="checkbox" name="requireChange" defaultChecked />次回ログイン時にパスワード変更を求める</label>
        <button type="submit" class="primary" disabled={busy() || !props.screen.online}>作成</button>
        <span role="status">{notice()}</span>
      </form>
    </Disclosure>
  );
}
