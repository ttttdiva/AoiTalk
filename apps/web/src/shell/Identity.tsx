import { createSignal, Show } from 'solid-js';
import { api, json, message } from '../platform';
import { Brand } from '../Icon';

export function PasswordForm(props: {
  mode: 'reset' | 'change' | 'initial';
  token?: string;
  onSuccess: () => void;
  onCancel?: () => void;
}) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  async function save(form: HTMLFormElement) {
    if (busy()) return;
    const data = new FormData(form);
    const password = String(data.get('password'));
    if (password !== data.get('repeat')) {
      setError('新しいパスワードが一致しません。');
      return;
    }
    const reset = props.mode === 'reset';
    const payload = reset ? { token: props.token, password } : {
      new_password: password,
      ...(props.mode === 'change' && { current_password: data.get('current') }),
    };
    if (reset && !props.token) return;
    setBusy(true);
    setError('');
    try {
      const result = await api<{success: boolean}>(reset ? '/api/auth/reset-password' : '/api/auth/change-password',
        json('POST', payload));
      if (!result?.success) {
        setError('変更結果を確認できません。再ログインして状態を確認してください。');
        return;
      }
      form.reset();
      props.onSuccess();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form class="password-form" onSubmit={event => {
      event.preventDefault();
      void save(event.currentTarget);
    }}>
      <Show when={props.mode !== 'change'}><Brand /></Show>
      <h1>{props.mode === 'reset' ? 'パスワードの再設定' : props.mode === 'initial' ? '初回パスワードの設定' : 'パスワードの変更'}</h1>
      <Show when={props.mode !== 'reset' || !!props.token} fallback={<p role="alert">再設定リンクが無効です。</p>}>
        <Show when={props.mode === 'change'}>
          <label>現在のパスワード
            <input type="password" name="current" autocomplete="current-password" required />
          </label>
        </Show>
        <label>新しいパスワード
          <input type="password" name="password" autocomplete="new-password" required minlength="6" maxlength="1024" />
        </label>
        <label>新しいパスワードの確認
          <input type="password" name="repeat" autocomplete="new-password" required minlength="6" maxlength="1024" />
        </label>
        <Show when={error()}><p role="alert">{error()}</p></Show>
        <button class="primary" disabled={busy()}>{busy() ? '更新中…' : 'パスワードを更新'}</button>
      </Show>
      <Show when={props.onCancel}>
        <button type="button" disabled={busy()} onClick={() => props.onCancel?.()}>ログインへ戻る</button>
      </Show>
    </form>
  );
}
