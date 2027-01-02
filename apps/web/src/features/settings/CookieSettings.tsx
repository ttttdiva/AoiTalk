import { useLoad } from './source';
import { createSignal, onSettled, Show } from 'solid-js';
import { cookieStatusLabel, normalizeXCookieStatus, prepareXCookieUpload, type XCookieStatusResponse } from '../../../../../shared/cookie-management';
import { api, ApiError, message, type ScreenProps } from '../../platform';
import { Disclosure, Row, SkeletonRows, StatusBadge } from './Section';
import css from './page.module.css';

const endpoint = '/api/users/me/x-cookie';

export default function CookieSettings(props: { screen: ScreenProps }) {
  const [status, setStatus] = createSignal<XCookieStatusResponse>();
  const [loading, setLoading] = createSignal(true);
  const [busy, setBusy] = createSignal(false);
  const [drag, setDrag] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [retryAction, setRetryAction] = createSignal<(() => void) | undefined>();
  let input!: HTMLInputElement;
  const lifetime = new AbortController();
  const disabled = () => busy() || !props.screen.online;
  const personal = () => status()?.source === 'personal' && status()?.status !== 'unconfigured';

  async function request(method: 'GET' | 'PUT' | 'DELETE', file?: File) {
    if (disabled() || (method === 'PUT' && !file)) return;
    if (method === 'DELETE' && (!personal() || !window.confirm('個人用のXのCookie設定を削除しますか？'))) return;
    setBusy(true);
    setError('');
    setNotice('');
    setRetryAction(undefined);
    const { signal } = lifetime;
    try {
      const options: RequestInit = { method, cache: 'no-store', signal };
      if (file) {
        if (file.size > 2 * 1024 * 1024) {
          setError('X の Cookie ファイルは 2MB 以下を選んでください。');
          return;
        }
        const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
        signal.throwIfAborted();
        options.headers = { 'Content-Type': 'application/octet-stream' };
        options.body = prepareXCookieUpload(text, { filename: file.name }).body;
      }
      const next = normalizeXCookieStatus(await api(endpoint, options));
      if (method === 'PUT' && (next.status !== 'available' || next.source !== 'personal')) {
        throw new ApiError(502, '更新後の状態を確認できませんでした。');
      }
      if (method === 'DELETE' && next.source === 'personal' && next.status !== 'unconfigured') {
        throw new ApiError(502, '削除後の状態を確認できませんでした。');
      }
      setStatus(next);
      if (method !== 'GET') {
        setNotice(method === 'PUT' ? '個人用の X の Cookie 設定を更新しました。' : '個人用の X の Cookie 設定を削除しました。');
      }
    } catch (reason) {
      if (!signal.aborted) {
        const detail = message(reason);
        const prefix = method === 'PUT'
          ? 'X の Cookie を更新できませんでした。'
          : method === 'DELETE'
            ? 'X の Cookie の個人用設定を削除できませんでした。'
            : 'X の Cookie の状態を確認できませんでした。';
        setError(detail.includes('X の Cookie') ? detail : `${prefix}${detail}`);
        setRetryAction(() => (method === 'DELETE' ? () => void request('GET') : () => void request(method, file)));
      }
    } finally {
      if (!signal.aborted) {
        setBusy(false);
        setLoading(false);
      }
    }
  }

  useLoad(() => request('GET'));
  onSettled(() => () => lifetime.abort());
  function select(file?: File) { if (file) void request('PUT', file); }

  const statusTone = (): 'ok' | 'warn' | 'error' | 'neutral' => {
    const cur = status();
    if (!cur) return 'warn';
    return cur.status === 'available' ? 'ok' : cur.status === 'unconfigured' ? 'neutral' : 'warn';
  };
  const updateSummary = () => {
    const cur = status();
    if (!cur) return '未確認';
    if (cur.status === 'unconfigured') return '未設定';
    const sourceText = cur.source === 'personal'
      ? '個人用を適用中'
      : cur.source === 'server_shared'
        ? 'サーバー共有を適用中'
        : '未設定';
    return `${cookieStatusLabel(cur.status)} ・ ${sourceText}`;
  };

  return (
    <div>
      <Show when={!loading() || status()} fallback={<SkeletonRows rows={1} />}>
        <div class={css.rows}>
          <Row
            label="X（旧Twitter）"
            setting="X の Cookie 状態"
          >
            <StatusBadge tone={statusTone()}>
              {updateSummary()}
            </StatusBadge>
            <button
              type="button"
              class="outline"
              disabled={disabled()}
              onClick={() => void request('GET')}
            >
              X の Cookie を確認
            </button>
            <Show when={personal()}>
              <button type="button" class={css.dng} disabled={disabled()} onClick={() => void request('DELETE')}>
                個人用の設定を削除
              </button>
            </Show>
          </Row>
        </div>
      </Show>

      <Show when={error()}>
        <p role="alert" class={css.sourceError}>
          <span>{error()}</span>
          <button
            type="button"
            class="outline"
            disabled={disabled()}
            onClick={() => {
              const retry = retryAction();
              if (retry) retry();
              else void request('GET');
            }}
          >
            X の Cookie を再確認
          </button>
        </p>
      </Show>
      <Show when={busy() && !loading()}><p role="status">確認中…</p></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>

      <Disclosure
        title="X の Cookie ファイルの更新"
        setting="Cookie ファイルの更新"
      >
        <div class={css.rows}>
          <Row label="Cookie ファイル">
            <input
              type="file"
              hidden
              ref={input}
              aria-label="Cookieファイルを選択"
              accept=".txt,.cookies,.har,text/plain,application/octet-stream,application/json"
              onChange={e => { const file = e.currentTarget.files?.[0]; e.currentTarget.value = ''; select(file); }}
            />
            <button
              type="button"
              class="outline"
              data-active={drag() ? 'true' : undefined}
              aria-label="Cookieファイルを選択またはドロップ"
              disabled={disabled()}
              onClick={() => input.click()}
              onDragOver={e => { e.preventDefault(); setDrag(!disabled()); }}
              onDragLeave={() => setDrag(false)}
              onDrop={e => { e.preventDefault(); setDrag(false); select(e.dataTransfer?.files[0]); }}
            >
              ファイルを選択またはドロップして更新
            </button>
          </Row>
        </div>
      </Disclosure>
    </div>
  );
}
