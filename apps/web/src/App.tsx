import { stableId } from './stableId';
import { createSignal, Errored, lazy, Loading, Match, onSettled, Show, Switch } from 'solid-js';

import { Login } from './Auth';
import { checkPush, disablePush, pushAllowed } from './features/notifications/push';
import { api, ApiError, invalidateRequests, message, sessionExpired, type Capabilities, type WorkspaceUser } from './platform';
import { logout } from './workspace';
import { PasswordForm } from './shell/Identity';
import { updateBrand } from './shell/branding';
import { clearDrafts } from './shell/draft';
import { hashFor, loginDestination, currentRoute, routeUrl, requestReset } from './shell/routes';
import './styles/fonts.css';
import './styles/base.css';

const Shell = lazy(() => import('./shell/Shell'));
const sessionEvent = 'aoitalk-workspace-session';
interface Identity { user: WorkspaceUser; capabilities: Capabilities }
interface SessionReply { authenticated: boolean; user: WorkspaceUser }

// Origins that only display the app and never collect passwords.
const DIRECT_ORIGINS: string[] = [
  // edition:personal begin personal
  'https://at.direct.nk-h01.f5.si',
  // edition:personal end personal
];

export default function App() {
  // This origin never collects passwords. Authentication still belongs to
  // the Portal, and navigation there must be an explicit user action.
  const direct = DIRECT_ORIGINS.includes(location.origin);
  const [identity, setIdentity] = createSignal<Identity | null>(null);
  const [loggedOut, setLoggedOut] = createSignal<{ reason: string } | null>(null);
  const [resetToken, setResetToken] = createSignal<string | null>(null);
  const [error, setError] = createSignal('');
  const [initial, setInitial] = createSignal(false);
  const [exiting, setExiting] = createSignal(false);
  let channel: BroadcastChannel | undefined;
  let generation = 0;

  function notifyTabs() {
    if (channel) channel.postMessage('changed');
    else {
      try { localStorage.setItem(sessionEvent, stableId()); } catch { /* 保存領域が無効 */ }
    }
  }

  function clearSession(reason: string) {
    const actor = identity()?.user.id;
    updateBrand();
    clearDrafts();
    generation++;
    invalidateRequests();
    if (actor && !exiting()) void disablePush(actor, 'expired').catch(() => {});
    setIdentity(null);
    setInitial(false);
    setResetToken(null);
    setError('');
    setExiting(false);
    setLoggedOut({ reason });
  }

  async function checkIdentity() {
    invalidateRequests();
    const ticket = ++generation;
    setError('');
    setLoggedOut(null);
    setResetToken(null);
    setInitial(false);
    try {
      const result = await api<SessionReply>('/api/v2/session');
      if (ticket !== generation) return;
      if (!result?.authenticated || !result.user?.id) {
        clearSession('');
        return;
      }
      if (result.user.password_reset_required) {
        setInitial(true);
        return;
      }
      const info = await api<Capabilities & {user?: { id: string }}>('/api/capabilities');
      if (ticket !== generation) return;
      if (info.user?.id && info.user.id !== result.user.id) {
        clearSession('認証状態が変わりました。再度ログインしてください。');
        return;
      }
      if (!info.profile || !info.features) throw new ApiError(502, '利用可能な機能を確認できません。');
      setIdentity({user: result.user, capabilities: info});
      if (pushAllowed(info)) void checkPush(result.user.id, true).catch(() => {});
    } catch (reason) {
      if (ticket !== generation) return;
      if (reason instanceof ApiError && reason.status === 401) clearSession('');
      else setError(message(reason));
    }
  }

  async function signOut() {
    if (exiting()) return;
    const ticket = ++generation;
    setExiting(true);
    clearDrafts();
    invalidateRequests();
    try {
      const actor = identity()?.user.id;
      if (actor) await disablePush(actor, 'logout').catch(() => {});
      if (generation !== ticket) return;
      await logout();
      if (ticket === generation) clearSession('');
    } catch {
      if (ticket === generation) clearSession('全端末のログアウトを確認できません。接続を確かめ、ログイン後に再試行してください。');
    } finally {
      notifyTabs();
    }
  }

  function resetComplete() {
    notifyTabs();
    clearSession('パスワードを変更しました。新しいパスワードでログインしてください。');
  }

  function passwordChanged() {
    notifyTabs();
    invalidateRequests();
    setIdentity(null);
    const destination = currentRoute();
    if (destination.section === 'settings' && destination.id === 'password') {
      history.replaceState(null, '', hashFor('settings'));
    }
    void checkIdentity();
  }

  onSettled(() => {
    const relay = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
      Object.values(import.meta.glob<{relayDriveReturn:()=>boolean}>(
        './features/personal-integrations/drive-return.ts', { eager:true },
      ))[0];
    if (relay?.relayDriveReturn()) return;
    updateBrand();
    function expire() {
      if (!loggedOut()) clearSession('認証状態が変わりました。再度ログインしてください。');
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted) expire();
    }
    function onStorage(event: StorageEvent) {
      if (event.key === sessionEvent) expire();
    }
    if (typeof BroadcastChannel === 'function') {
      channel = new BroadcastChannel(sessionEvent);
      channel.onmessage = expire;
    }
    window.addEventListener('storage', onStorage);
    window.addEventListener('pageshow', restore);
    window.addEventListener(sessionExpired, expire);
    if (location.pathname.endsWith('/login')) {
      const target = loginDestination(new URLSearchParams(location.search).get('next'));
      history.replaceState(null,'',routeUrl(target.section, target.id, target.sub));
    }
    currentRoute(); // Remove legacy Files URLs before session checks or rendering.
    const token = requestReset(location.hash);
    if (token !== null) {
      history.replaceState(null, '', location.pathname);
      setResetToken(token);
    } else {
      void checkIdentity();
    }
    return () => {
      generation++;
      invalidateRequests();
      channel?.close();
      channel = undefined;
      window.removeEventListener('pageshow', restore);
      window.removeEventListener('storage', onStorage);
      window.removeEventListener(sessionExpired, expire);
    };
  });

  return (
    <Switch fallback={<p role="status" class="centered">ログイン状態を確認中…</p>}>
      <Match when={direct && (loggedOut() || initial() || resetToken() !== null)}>
        <main class="centered">
          <p role="status">{loggedOut()?.reason || '直結での利用にはポータルでの認証が必要です。'}</p>
          <a href="https://az-vnetspace.com/" rel="noreferrer">ポータルで AoiTalk を開く</a>
        </main>
      </Match>
      <Match when={resetToken() !== null}>
        <main class="login">
          <PasswordForm mode="reset" token={resetToken() ?? ''} onSuccess={resetComplete}
            onCancel={() => clearSession('')} />
        </main>
      </Match>
      <Match when={loggedOut()}>
        {signedOut => <Login reason={signedOut().reason} onSuccess={() => { notifyTabs(); void checkIdentity(); }} />}
      </Match>
      <Match when={initial()}>
        <main class="login">
          <PasswordForm mode="initial" onSuccess={passwordChanged} onCancel={() => {
            if (window.confirm('すべての端末でAoiTalkからログアウトしますか？')) void signOut();
          }} />
        </main>
      </Match>
      <Match when={error()}>
        <main class="centered">
          <p role="alert">{error()}</p>
          <button class="outline" onClick={() => { void checkIdentity(); }}>再試行</button>
        </main>
      </Match>
      <Match when={identity()}>
        {signedIn => (
          <Show when={!exiting()} fallback={<p role="status" class="centered">ログアウト中…</p>}>
            <Errored fallback={() => <main class="centered">
              <p role="alert">作業画面を開けませんでした。</p>
              <button class="outline" onClick={() => location.reload()}>再試行</button>
            </main>}>
              <Loading fallback={<p role="status" class="centered">作業画面を読み込み中…</p>}>
                <Shell user={signedIn().user} capabilities={signedIn().capabilities}
                  onLogout={() => { void signOut(); }} onPasswordChanged={passwordChanged} />
              </Loading>
            </Errored>
          </Show>
        )}
      </Match>
    </Switch>
  );
}
