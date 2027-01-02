import { createSignal, onSettled, Show } from 'solid-js';

import { Brand, Icon } from './Icon';
import { ApiError } from './platform';
import { login } from './workspace';

const themeKey = 'aoitalk-theme';

export function Appearance(props: {shortcut?: boolean; changed?: (before: string, next: string, save: (value: string) => void) => void}) {
  const [theme, setTheme] = createSignal('system');
  const [systemDark,setSystemDark] = createSignal(false);
  const dark = () => theme() === 'dark' || (theme() === 'system' && systemDark());
  function save(value:string) {
    apply(value);
    try { localStorage.setItem(themeKey, value); } catch { /* セッション内でのみ適用 */ }
  }

  function apply(value: string | null) {
    const next = value === 'dark' || value === 'light' ? value : 'system';
    document.documentElement.dataset.theme = next;
    setTheme(next);
  }

  onSettled(() => {
    try { apply(localStorage.getItem(themeKey)); } catch { apply('system'); }
    function sync(event: StorageEvent) {
      if (event.key === themeKey) apply(event.newValue);
    }
    window.addEventListener('storage', sync);
    const media = window.matchMedia?.('(prefers-color-scheme: dark)');
    const update = () => setSystemDark(media?.matches ?? false);
    update();
    media?.addEventListener('change',update);
    return () => { window.removeEventListener('storage',sync); media?.removeEventListener('change',update); };
  });

  return (
    <>
    <Show when={props.shortcut}>
      <button class="icon theme-toggle" aria-label={dark() ? 'ライトテーマに切り替え' : 'ダークテーマに切り替え'}
        title={dark() ? 'ライトテーマに切り替え' : 'ダークテーマに切り替え'}
        onClick={() => save(dark() ? 'light' : 'dark')}>
        <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" fill="none" aria-hidden="true">
          <path d={dark() ? 'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5' : 'M21 13a9 9 0 0 1-10-11 10 10 0 1 0 10 11Z'}/>
        </svg>
      </button>
    </Show>
    <label class="appearance">
      <Icon name="theme" />
      <select aria-label="外観" value={theme()} onChange={event => {
        const before = theme(), next = event.currentTarget.value;
        save(next);
        if (next !== before) props.changed?.(before, next, save);
      }}>
        <option value="system">端末に合わせる</option>
        <option value="light">ライト</option>
        <option value="dark">ダーク</option>
      </select>
    </label>
    </>
  );
}

export function Login(props: { reason: string; onSuccess: () => void }) {
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [invalid, setInvalid] = createSignal(false);

  let form!: HTMLFormElement;
  let shake: Animation | undefined;
  function showCredentialFailure() {
    shake?.cancel();
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    shake = form.animate?.(
      [0, -6, 6, -4, 4, 0].map(x => ({transform: 'translateX(' + x + 'px)'})),
      {duration: 280, easing: 'ease-out'},
    );
  }

  async function signIn(data: FormData) {
    if (busy()) return;
    const source = data.get('credential_source');
    if (source !== 'local' && source !== 'active_directory') {
      setError('認証方式を選択してください。');
      return;
    }
    setBusy(true);
    setInvalid(false);
    setError('');
    try {
      await login(String(data.get('username')), String(data.get('password')), source);
      props.onSuccess();
    } catch (reason) {
      const rejected = reason instanceof ApiError && reason.status === 401;
      setInvalid(rejected);
      if (rejected) showCredentialFailure();
      setError(rejected
        ? '認証方式、ユーザー名、パスワードを確認してください。'
        : reason instanceof ApiError ? reason.message : 'ログインできません。接続を確かめてください。');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main class="login">
      <div class="login-grid" aria-hidden="true" />
      <form ref={form} onInput={() => {
        if (invalid()) { setInvalid(false); setError(''); }
      }} onSubmit={event => {
        event.preventDefault();
        void signIn(new FormData(event.currentTarget));
      }}>
        <Brand />
        <h1>ログイン</h1>
        <label>ユーザー名
          <input name="username" autocomplete="username" spellcheck="false" required
            aria-invalid={invalid() ? 'true' : undefined} aria-describedby={invalid() ? 'login-message' : undefined}/>
        </label>
        <label>パスワード
          <input name="password" type="password" autocomplete="current-password" required
            aria-invalid={invalid() ? 'true' : undefined} aria-describedby={invalid() ? 'login-message' : undefined}/>
        </label>
        <label>認証方式
          <select name="credential_source" required disabled={busy()} onChange={() => setError('')}>
            <option value="local">ローカル</option>
            <option value="active_directory">Active Directory</option>
          </select>
        </label>
        <div class="login-feedback"><Show when={error() || props.reason}>
          <p id="login-message" role="alert">{error() || props.reason}</p>
        </Show></div>
        <button class="primary" disabled={busy()}>{busy() ? 'ログイン中…' : 'ログイン'}</button>
        <Appearance />
      </form>
    </main>
  );
}
