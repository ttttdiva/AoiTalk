import { createSignal, For, Show } from 'solid-js';
import { api, json, message, remoteAvailable, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { useSettingChange } from '../settings/settingHistory';
import { createLeaveNotice } from '../settings/autosave';
import css from '../settings/page.module.css';
import { Disclosure, Empty, Row, Source, StatusBadge, Switch, Table } from '../settings/Section';
import { base } from './remote';

interface Profile {
  id: string;
  user_id: string;
  name: string;
  base_url: string;
  enabled: boolean;
  last_checked_at?: string;
  last_status?: string;
}
type Reply = { success: boolean; profile: Profile };

export default function Remote(props: { screen: ScreenProps }) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [retryAction, setRetryAction] = createSignal<(() => void) | undefined>();
  const allowed = () => props.screen.online && remoteAvailable(props.screen) && !busy();

  const record = useSettingChange();
  const leftWith = createLeaveNotice();

  async function operate(target: string, task: () => Promise<string>, retry?: () => void) {
    if (!allowed()) return false;
    setBusy(true);
    setError('');
    setNotice('');
    setRetryAction(undefined);
    try {
      setNotice(await task());
      return true;
    } catch (reason) {
      const detail = message(reason);
      if (leftWith(`${target}に失敗しました。`)) return false;
      setError(detail && detail.includes(target) ? detail : `${target}に失敗しました。設定内容とサーバーの状態を確認してください。`);
      setRetryAction(() => retry);
      return false;
    } finally {
      setBusy(false);
    }
  }

  function change(enabled = !props.screen.remoteEnabled, replay = false): Promise<boolean> {
    const notify = props.screen.remoteChanged;
    return operate(
      '外部への接続設定の変更',
      async () => {
        const result = await api<{ settings: { remote_server_connection_enabled?: boolean } }>(
          '/api/users/me/settings',
          { ...json('PATCH', { remote_server_connection_enabled: enabled }), keepalive: true },
        );
        if (result.settings?.remote_server_connection_enabled !== enabled) throw new Error();
        notify?.(enabled);
        if (!replay) record('外部への接続', enabled ? 'オン' : 'オフ', forward => change(forward ? enabled : !enabled, true));
        return enabled ? '外部接続を有効にしました。' : '外部接続を無効にしました。';
      },
      () => change(enabled),
    );
  }

  function create(form: HTMLFormElement, refresh: () => void) {
    const data = new FormData(form);
    const name = String(data.get('name')).trim();
    const url = String(data.get('url')).trim();
    const token = String(data.get('token') ?? '').trim();
    const owner = props.screen.user?.id;
    if (!owner || !name) return;
    void operate(`「${name}」の登録`, async () => {
      const target = new URL(url);
      if (!['http:', 'https:'].includes(target.protocol) || target.password || target.username || target.search || target.hash) {
        setError('認証情報やクエリを含まないサーバーURLを入力してください。');
        return '';
      }
      const result = await api<Reply>(base, json('POST', { name, base_url: url, auth_token: token || null, enabled: true }));
      if (!result.success || !result.profile?.id || result.profile.user_id !== owner) throw new Error();
      form.reset();
      refresh();
      return `「${name}」を登録しました。`;
    });
  }

  async function update(profile: Profile, kind: 'test' | 'toggle' | 'delete', refresh: () => void, replay = false): Promise<boolean> {
    if (profile.user_id !== props.screen.user?.id || !profile.id) return false;
    if (kind === 'test' && (!props.screen.remoteEnabled || !profile.enabled)) return false;
    if (kind === 'delete' && !window.confirm('「' + profile.name + '」の接続設定を削除しますか？')) return false;
    const path = base + '/' + encodeURIComponent(profile.id);
    const target = kind === 'test'
      ? `「${profile.name}」の接続テスト`
      : kind === 'toggle'
        ? `「${profile.name}」の有効切替`
        : `「${profile.name}」の削除`;
    return operate(
      target,
      async () => {
        if (kind === 'toggle') {
          const result = await api<Reply>(path, { ...json('PATCH', { enabled: !profile.enabled }), keepalive: true });
          if (!result.success || result.profile?.id !== profile.id || result.profile.enabled !== !profile.enabled) throw new Error();
          if (!replay) record(profile.name, result.profile.enabled ? 'オン' : 'オフ',
            forward => update(forward ? profile : result.profile, 'toggle', refresh, true));
        } else {
          const result = await api<{ success: boolean }>(
            path + (kind === 'test' ? '/test' : ''),
            { method: kind === 'test' ? 'POST' : 'DELETE' },
          );
          if (result.success !== true) throw new Error();
        }
        refresh();
        return kind === 'test' ? `「${profile.name}」への接続を確認しました。` : '接続設定を更新しました。';
      },
      kind === 'delete' ? undefined : () => update(profile, kind, refresh),
    );
  }

  return (
    <div>
      <div class={css.rows}>
        <Row label="外部への接続">
          <Switch
            label="外部への接続"
            checked={props.screen.remoteEnabled === true}
            disabled={!allowed()}
            onChange={() => change()}
          />
          <StatusBadge tone={props.screen.remoteEnabled ? 'ok' : 'neutral'}>
            {props.screen.remoteEnabled ? '有効' : '無効'}
          </StatusBadge>
        </Row>
      </div>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show when={error()}>
        <p role="alert" class={css.sourceError}>
          <span>{error()}</span>
          <Show when={retryAction()}>
            <button type="button" class="outline" disabled={!allowed()} onClick={() => retryAction()?.()}>
              再試行
            </button>
          </Show>
        </p>
      </Show>
      <Source<{ profiles: Profile[] }> path={base} label="外部サーバー一覧" rows={2}>
        {(data, refresh) => {
          const ownProfiles = () => data.profiles.filter(profile => profile.user_id === props.screen.user?.id);
          const enabledCount = () => ownProfiles().filter(profile => profile.enabled).length;
          return (
            <>
              <Show
                when={ownProfiles().length > 0}
                fallback={
                  <Empty
                    title="登録された接続先はありません。"
                  />
                }
              >
                <Table xl headings={['表示名', 'サーバーURL', '確認', '', '有効', '']} columns="10rem minmax(0,1fr) 9rem 7rem 3.5rem 32px">
                  <For each={ownProfiles()}>{profile => (
                    <div class={css.tr}>
                      <strong>{profile.name}</strong>
                      <span>{profile.base_url}</span>
                      <span>
                        <StatusBadge tone={profile.last_status === 'ok' ? 'ok' : profile.last_status === 'error' ? 'error' : 'neutral'}>
                          {profile.last_status === 'ok' ? '接続確認済み' : profile.last_status === 'error' ? '接続失敗' : '未確認'}
                        </StatusBadge>
                        <Show when={profile.last_checked_at}>
                          <small>{dateTime(profile.last_checked_at)}</small>
                        </Show>
                      </span>
                      <button
                        type="button"
                        class="outline"
                        disabled={!allowed() || !props.screen.remoteEnabled || !profile.enabled}
                        onClick={() => update(profile, 'test', refresh)}
                      >
                        接続テスト
                      </button>
                      <Switch
                        label={profile.name + 'を有効にする'}
                        checked={profile.enabled}
                        disabled={!allowed()}
                        onChange={() => update(profile, 'toggle', refresh)}
                      />
                        <button type="button" disabled={!allowed()} onClick={() => update(profile, 'delete', refresh)}>削除</button>
                    </div>
                  )}</For>
                </Table>
              </Show>
              <Disclosure
                title="接続先を追加"
                summary={ownProfiles().length
                  ? `登録済み ${ownProfiles().length}件（有効 ${enabledCount()}件）`
                  : '未登録 ・ 外部サーバーのURLとトークンを登録'}
                setting="接続先を追加 サーバーURL トークン"
              >
                <form class={css.rows} onSubmit={event => { event.preventDefault(); create(event.currentTarget, refresh); }}>
                  <Row label="表示名">
                    <input name="name" aria-label="表示名" autocomplete="off" maxlength="200" required />
                  </Row>
                  <Row label="サーバーURL">
                    <input type="url" name="url" aria-label="サーバーURL" autocomplete="off" maxlength="500" required placeholder="https://…" />
                  </Row>
                  <Row label="認証トークン（任意）">
                    <input type="password" name="token" aria-label="認証トークン" autocomplete="new-password" maxlength="4096" />
                  </Row>
                  <Row label="登録">
                    <button type="submit" class="primary" disabled={!allowed()}>{busy() ? '登録中…' : '登録'}</button>
                    <button type="reset" class="outline" disabled={busy()}>クリア</button>
                  </Row>
                </form>
              </Disclosure>
            </>
          );
        }}
      </Source>
    </div>
  );
}
