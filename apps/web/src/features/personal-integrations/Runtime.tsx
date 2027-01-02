import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { Empty, Row, Source, StatusBadge, Switch } from '../settings/Section';
import { useSettingChange } from '../settings/settingHistory';
import { createLeaveNotice } from '../settings/autosave';
import css from '../settings/page.module.css';

export default function Runtime(props: { screen: ScreenProps }) {
  return (
    <Source<RuntimeState> path="/api/runtime/features" label="マイク・スピーカー・Discord" rows={4}>
      {(data, refresh) => <RuntimeOptions screen={props.screen} initial={data} refresh={refresh} />}
    </Source>
  );
}

type RuntimeState = {
  status?: string;
  restart_required?: boolean;
  features: Record<string, boolean>;
  application_features: Record<string, boolean>;
  definitions: { key: string; label: string; restart_required: boolean }[];
};
const capability = new Map([
  ['local_mic', 'voice_input'], ['local_speaker', 'tts_output'], ['tts', 'tts_output'],
  ['discord_bot', 'discord_bot'], ['discord_text', 'discord_bot'], ['discord_vc_input', 'discord_bot'], ['discord_vc_output', 'discord_bot'],
]);

function RuntimeOptions(props: { screen: ScreenProps; initial: RuntimeState; refresh: () => void }) {
  const [data, setData] = createSignal(() => props.initial);
  const [busyKey, setBusyKey] = createSignal<string | null>(null);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [retryAction, setRetryAction] = createSignal<(() => void) | undefined>();

  function configurable(key: string) {
    const flag = capability.get(key);
    return key !== 'web_ui' && (!flag || data().application_features?.[flag] === true) &&
      typeof data().features[key] === 'boolean' && props.screen.user?.role === 'admin';
  }
  function writable(key: string) {
    return configurable(key) && props.screen.online;
  }

  const record = useSettingChange();
  const leftWith = createLeaveNotice();
  async function change(def: { key: string; label: string }, enabled: boolean, replay = false): Promise<boolean> {
    if (busyKey() !== null || !writable(def.key)) return false;
    setBusyKey(def.key);
    setNotice('');
    setError('');
    setRetryAction(undefined);
    try {
      const result = await api<RuntimeState>('/api/runtime/features', { ...json('PATCH', { feature: def.key, enabled }), keepalive: true });
      if (result.status !== 'updated' || result.features[def.key] !== enabled) {
        throw new ApiError(502, `「${def.label}」の変更結果を確認できませんでした。`);
      }
      setData(result);
      setNotice(
        result.restart_required
          ? `「${def.label}」を保存しました（再起動待ち）。`
          : `「${def.label}」を更新しました。`,
      );
      if (!replay) record(def.label, enabled ? 'オン' : 'オフ', forward => change(def, forward ? enabled : !enabled, true));
      return true;
    } catch (reason) {
      const detail = message(reason);
      if (leftWith(`「${def.label}」の設定を保存できませんでした。${detail}`)) return false;
      setError(detail.includes(def.label) ? detail : `「${def.label}」の設定を保存できませんでした。${detail}`);
      setRetryAction(() => () => { void change(def, enabled); });
      return false;
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <div data-setting="入出力と連携">
      <Show when={error()}>
        <p role="alert" class={css.sourceError}>
          <span>{error()}</span>
          <Show when={retryAction()}>
            <button type="button" class="outline" disabled={busyKey() !== null || !props.screen.online} onClick={() => retryAction()?.()}>
              再試行
            </button>
          </Show>
        </p>
      </Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show
        when={data().definitions.length > 0}
        fallback={
          <Empty
            title="切り替えられる機能がありません"
            action={
              <button type="button" class="outline" onClick={() => props.refresh()}>
                接続を再試行
              </button>
            }
          />
        }
      >
        <div class={css.rows}>
          <For each={data().definitions.toSorted((a,b) => Number(configurable(b.key)) - Number(configurable(a.key)))}>{def => {
            const current = () => data().features[def.key];
            const known = () => typeof current() === 'boolean';
            return (
              <Row label={def.label} setting={def.label}>
                <Show
                  when={known()}
                  fallback={<StatusBadge tone="warn">状態未確認</StatusBadge>}
                >
                  <Show when={configurable(def.key)}>
                    <Switch
                      label={def.label}
                      checked={Boolean(current())}
                      disabled={busyKey() !== null || !props.screen.online}
                      onChange={checked => { void change(def, checked); }}
                    />
                  </Show>
                  <StatusBadge tone={current() ? 'ok' : 'neutral'}>
                    {busyKey() === def.key ? '更新中…' : current() ? '有効' : '無効'}
                  </StatusBadge>
                </Show>
              </Row>
            );
          }}</For>
        </div>
      </Show>
    </div>
  );
}
