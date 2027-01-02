import { createSignal, Show } from 'solid-js';
import { useSettingChange } from './settingHistory';
import { Appearance } from '../../Auth';
import { api, message, type ScreenProps } from '../../platform';
import { Disclosure, Row } from './Section';
import { NameAppearance } from './NameAppearance';
import css from './page.module.css';
import styles from './settings.module.css';

function roleLabel(role?: string) {
  const normalized = role?.trim().toLowerCase();
  if (normalized === 'admin' || normalized === 'administrator') return '管理者';
  if (normalized === 'user') return '一般';
  return role || '未設定';
}

function authLabel(source?: string) {
  const normalized = source?.trim().toLowerCase();
  if (normalized === 'local') return 'ローカル認証';
  if (normalized === 'active_directory' || normalized === 'ad' || normalized === 'active-directory') {
    return 'Active Directory';
  }
  return source || '未確認';
}

function profileLabel(profile?: string) {
  const normalized = profile?.trim().toLowerCase();
  if (normalized === 'personal') return '個人版';
  if (normalized === 'enterprise') return '法人版';
  return profile || '未確認';
}

function ProfilePicture(props: ScreenProps) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  let picker!: HTMLInputElement;
  async function save(file?: File) {
    if (busy() || !props.user) return;
    setError('');
    if (file && file.size > 5 * 1024 * 1024) return setError('画像は5MB以下にしてください。');
    if (!file && !window.confirm('プロフィール画像を削除しますか？')) return;
    setBusy(true);
    try {
      const headers = { 'X-AoiTalk-Avatar-Owner': props.user.id };
      const form = new FormData();
      if (file) form.set('file', file);
      const result = await api<{ avatar_url: string | null }>(
        '/api/users/me/avatar',
        file ? { method: 'POST', headers, body: form } : { method: 'DELETE', headers },
      );
      props.avatarChanged?.(result.avatar_url);
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <div class={css.inl} aria-busy={busy() ? 'true' : 'false'}>
        <Show when={props.avatarSrc}>
          {src => <img class={styles.portrait} width="48" height="48" src={src()} alt="現在のプロフィール画像" />}
        </Show>
        <input
          hidden
          ref={picker}
          type="file"
          accept="image/png,image/jpeg,image/gif,image/webp"
          aria-label="プロフィール画像ファイル"
          onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) void save(file);
          }}
        />
        <button type="button" class="outline" disabled={busy() || !props.online} onClick={() => picker.click()}>
          {props.avatarSrc ? '画像を変更' : '画像を選択'}
        </button>
        <Show when={props.avatarSrc}>
          <button type="button" class="ghost" disabled={busy() || !props.online} onClick={() => void save()}>
            画像を削除
          </button>
        </Show>
      </div>
      <Show when={error()}><p role="alert">{error()}</p></Show>
    </>
  );
}

export default function Account(props: { screen: ScreenProps }) {
  const record = useSettingChange();
  const user = () => props.screen.user;
  const detailSummary = () =>
    [roleLabel(user()?.role), authLabel(user()?.auth_source), profileLabel(props.screen.capabilities?.profile)]
      .filter(Boolean)
      .join(' ・ ');

  return (
    <div>
      <div class={css.rows}>
        <Row label="プロフィール画像">
          <ProfilePicture {...props.screen} />
        </Row>
        <Row label="表示名">
          <strong>{user()?.display_name || user()?.username || '未設定'}</strong>
        </Row>
        <NameAppearance screen={props.screen} />
        <Row label="外観">
          <Appearance changed={(before, next, save) => record('外観', next === 'light' ? 'ライト' : next === 'dark' ? 'ダーク' : '端末に合わせる',
            async forward => { save(forward ? next : before); return true; })} />
        </Row>
        <Show when={user()?.auth_source === 'local'}>
          <Row label="パスワード">
            <button type="button" class="outline" onClick={() => props.screen.navigate('settings', 'password')}>
              パスワードを変更
            </button>
          </Row>
        </Show>
      </div>

      <Disclosure
        title="アカウントの詳細"
        summary={detailSummary()}
        setting="ログイン名 ユーザー名 権限 認証方式 プロファイル 利用環境"
      >
        <div class={css.rows}>
          <Row label="ログイン名"><span>{user()?.username || '未設定'}</span></Row>
          <Row label="権限"><span>{roleLabel(user()?.role)}</span></Row>
          <Row label="認証方式"><span>{authLabel(user()?.auth_source)}</span></Row>
          <Row label="利用環境"><span>{profileLabel(props.screen.capabilities?.profile)}</span></Row>
        </div>
      </Disclosure>
    </div>
  );
}
