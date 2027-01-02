import { createSignal, onSettled, Show } from 'solid-js';
import { type ScreenProps } from '../../platform';
import { checkPush, disablePush, enablePush, pushAllowed, type PushState } from './push';
import styles from './notifications.module.css';

const labels: Record<PushState | 'checking' | 'unconfirmed', string> = {
  checking: '確認中…',
  denied: 'ブロック中',
  unavailable: 'この環境では未対応',
  notConfigured: '利用不可（サーバー側でブラウザ通知が有効になっていません）',
  on: '許可済み（このブラウザで受信中・本文は非表示）',
  off: '未許可',
  unconfirmed: '未確認',
};

export function BrowserPush(props: {screen: ScreenProps; bare?: boolean}) {
  const user = () => props.screen.user?.id;
  const [state, setState] = createSignal<PushState | 'checking' | 'unconfirmed'>('checking');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  let request = 0;
  async function inspect() {
    const actor = user();
    if (!actor || !pushAllowed(props.screen.capabilities) || busy()) return;
    const ticket = ++request;
    try {
      const reply = await checkPush(actor);
      if (request === ticket && actor === user()) setState(reply);
    } catch {
      if (request === ticket && actor === user()) setState('unconfirmed');
    }
  }
  onSettled(() => {
    const controller = new AbortController();
    void inspect();
    for (const event of ['focus','storage','online']) {
      window.addEventListener(event, () => { void inspect(); }, { signal: controller.signal });
    }
    return () => { request++; controller.abort(); };
  });
  async function toggle() {
    const actor = user();
    if (busy() || !actor || !props.screen.online) return;
    if (state() === 'unconfirmed') { await inspect(); return; }
    const remove = state() === 'on';
    const ticket = ++request;
    setBusy(true);
    setError('');
    try {
      const next = remove ? await disablePush(actor, 'button').then(() => 'off' as const) : await enablePush(actor);
      if (request === ticket && actor === user()) setState(next);
    } catch {
      if (ticket !== request || actor !== user()) return;
      setState('unconfirmed');
      setError(remove ? '購読解除の反映を確認できません。' : 'ブラウザ通知を設定できませんでした。');
    } finally {
      if (ticket === request) setBusy(false);
    }
  }
  const canToggle = () => ['off', 'on', 'unconfirmed'].includes(state());
  const actionLabel = () => (state() === 'on' ? '受信を停止' : state() === 'off' ? '受信を開始' : '再確認');
  return <Show when={user() && pushAllowed(props.screen.capabilities)}>
    <Show
      when={!props.bare}
      fallback={(
        <>
          <span class="muted" role="status">{busy() ? '設定を反映中…' : labels[state()]}</span>
          <Show when={canToggle()}>
            <button type="button" class="outline" disabled={busy() || !props.screen.online} onClick={() => { void toggle(); }}>
              {actionLabel()}
            </button>
          </Show>
          <Show when={error()}><span role="alert" class="muted">{error()}</span></Show>
        </>
      )}
    >
      <section class={styles.push} aria-labelledby="notification-delivery">
        <div>
          <strong id="notification-delivery">ブラウザ通知</strong>
          <p class="muted" role="status">{busy() ? '設定を反映中…' : labels[state()]}</p>
          <Show when={error()}><p role="alert">{error()}</p></Show>
        </div>
        <Show when={canToggle()}>
          <button class="outline" disabled={busy() || !props.screen.online} onClick={() => { void toggle(); }}>
            {actionLabel()}
          </button>
        </Show>
      </section>
    </Show>
  </Show>;
}
