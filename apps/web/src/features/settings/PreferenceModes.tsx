import { createSignal, For } from 'solid-js';
import { api, json, type ScreenProps } from '../../platform';
import { createAutosave } from './autosave';
import css from './page.module.css';
import { Row, Source } from './Section';
import { readableProvider } from './selection';

type ClassSettings = { provider?: string; model?: string; engine?: string };
type Routing = { classes?: Record<string, ClassSettings>; media?: Record<string, string> };
type Preferences = { settings: { model_routing?: Routing; external_model_privacy?: Record<string, string> } };

const path = '/api/settings?section=preferences';

const classes = {
  audio: '音声認識',
  video: '動画認識',
};

const PRIVACY_MODE_LABELS: Record<string, string> = {
  direct: '直接送信',
  protected: '保護して送信',
  local_only: 'ローカルのみ',
};

const REVIEW_POLICY_LABELS: Record<string, string> = {
  never: '確認しない',
  high_risk: '高リスク時',
  always: '毎回',
};

const MEDIA_MODE_LABELS: Record<string, string> = {
  auto: '自動',
  always: '常に使用',
  off: '無効',
};

function Mode(props: {
  name: string;
  setting: string;
  settingAttr?: string | undefined;
  value: string | undefined;
  options: Record<string, string>;
  screen: ScreenProps;
}) {
  const [draft, setDraft] = createSignal(() => props.value ?? '');
  const save = createAutosave(async () => {
    const result = await api<{ success: boolean }>('/api/settings', json('PATCH', { key: props.setting, value: draft(), persist: true }));
    if (!result.success) throw new Error();
  }, undefined, () => {
    const staticValue = draft();
    return {
      label: props.name, value: staticValue, display: props.options[staticValue] ?? staticValue,
      restore(): void | false {
        if (staticValue === 'direct' && !confirm('外部へ直接送信しますか？')) return false;
        setDraft(staticValue);
      },
    };
  });
  return (
    <Row label={props.name} save={save} setting={props.settingAttr ?? props.name}>
      <select
        aria-label={props.name}
        disabled={!props.value || !props.screen.online || props.screen.user?.role !== 'admin' || save.blocked()}
        value={draft()}
        onChange={e => {
          const next = e.currentTarget.value;
          if (next === 'direct' && !confirm('外部へ直接送信しますか？')) {
            e.currentTarget.value = draft();
            return;
          }
          setDraft(next);
          queueMicrotask(() => save.change(true));
        }}
      >
        <For each={Object.entries(props.options)}>
          {([key, label]) => <option value={key} selected={key === draft()}>{label}</option>}
        </For>
      </select>
    </Row>
  );
}

/** 「モデル」ページの「読み取り」。画像・動画を読む条件と、音声・動画の認識に使うモデル。 */
export function MediaReading(props: { screen: ScreenProps }) {
  return (
    <Source<Preferences> path={path} label="読み取りの設定" rows={4}>{data => (
      <div class={css.rows}>
        <Mode
          screen={props.screen}
          name="画像の読み取り"
          setting="model_routing.media.image_mode"
          value={data.settings.model_routing?.media?.image_mode}
          options={MEDIA_MODE_LABELS}
        />
        <Mode
          screen={props.screen}
          name="動画の読み取り"
          setting="model_routing.media.video_mode"
          value={data.settings.model_routing?.media?.video_mode}
          options={{ auto: '自動', off: '無効' }}
        />
        <For each={Object.entries(classes)}>{([key, label]) => {
          const route = data.settings.model_routing?.classes?.[key];
          return (
            <Row label={label} setting={label}>
              <span class="muted">
                {[route?.provider && readableProvider(route.provider), route?.model].filter(Boolean).join(' ・ ') || '標準設定を使用'}
              </span>
            </Row>
          );
        }}</For>
      </div>
    )}</Source>
  );
}

/** 「機密保護」ページの「外部送信」。サーバー全体の送信方針と、送信前の確認。 */
export function ExternalSending(props: { screen: ScreenProps }) {
  return (
    <Source<Preferences> path={path} label="外部送信の設定" rows={2}>{data => (
      <div class={css.rows}>
        <Mode
          screen={props.screen}
          name="送信方針"
          settingAttr="外部送信"
          setting="external_model_privacy.mode"
          value={data.settings.external_model_privacy?.mode}
          options={PRIVACY_MODE_LABELS}
        />
        <Mode
          screen={props.screen}
          name="送信前の確認"
          setting="external_model_privacy.review_policy"
          value={data.settings.external_model_privacy?.review_policy}
          options={REVIEW_POLICY_LABELS}
        />
      </div>
    )}</Source>
  );
}
