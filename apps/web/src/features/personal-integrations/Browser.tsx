import { createSignal, Show, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createAutosave } from '../settings/autosave';
import { Disclosure, Row, ServiceState, Source, StatusBadge, Switch } from '../settings/Section';
import css from '../settings/page.module.css';

interface BrowserOptions {
  enabled: boolean;
  jev_enabled: boolean;
  dedicated_enabled: boolean;
  moltskin_enabled: boolean;
  moltskin_launch_backend: 'manager' | 'verified_portable';
  moltskin_profile_id: string;
  moltskin_fallback_to_managed: boolean;
  jev_model: string;
  max_steps: number;
  timeout_seconds: number;
}
interface Snapshot extends BrowserOptions { jev_configured: boolean }

export default function Browser(props: { screen: ScreenProps }) {
  return (
    <Source<{ settings: { browser_agent?: Snapshot } }> path="/api/settings?section=preferences" label="ブラウザ操作の設定" rows={2}>
      {(data, refresh) => (
        <Show
          when={data.settings?.browser_agent}
          fallback={
            <div class={css.rows}>
              <ServiceState
                name="ブラウザ操作"
                status="状態未確認"
                tone="warn"
                error="ブラウザ操作の設定を取得できませんでした。"
                actionLabel="ブラウザ操作を再確認"
                onAction={refresh}
                setting="ブラウザ操作を許可"
              />
            </div>
          }
        >
          {options => <Editor initial={options()} screen={props.screen} />}
        </Show>
      )}
    </Source>
  );
}

function Editor(props: { screen: ScreenProps; initial: Snapshot }) {
  const [active, setActive] = createSignal(() => props.initial.enabled);
  const [automatic, setAutomatic] = createSignal(() => props.initial.jev_enabled);
  const [steps, setSteps] = createSignal(() => String(props.initial.max_steps));
  const [seconds, setSeconds] = createSignal(() => String(props.initial.timeout_seconds));
  const [moltskin, setMoltskin] = createSignal(() => props.initial.moltskin_enabled ?? false);
  const [moltskinBackend, setMoltskinBackend] = createSignal<'manager' | 'verified_portable'>(() => props.initial.moltskin_launch_backend ?? 'manager');
  const [profile, setProfile] = createSignal(() => props.initial.moltskin_profile_id ?? '');
  const [fallback, setFallback] = createSignal(() => props.initial.moltskin_fallback_to_managed ?? true);
  const [busy, setBusy] = createSignal(false);
  let saved: BrowserOptions = untrack(() => props.initial);
  const save = createAutosave(submit, undefined, () => {
    const staticValue = { active: active(), automatic: automatic(), steps: steps(), seconds: seconds(), moltskin: moltskin(), moltskinBackend: moltskinBackend(), profile: profile(), fallback: fallback() };
    const [label, display] = saved.enabled !== staticValue.active ? ['ブラウザ操作', staticValue.active ? '許可' : '無効'] as const
      : saved.jev_enabled !== staticValue.automatic ? ['Jevによる自動操作', staticValue.automatic ? '許可' : '無効'] as const
      : saved.moltskin_enabled !== staticValue.moltskin ? ['Moltskin', staticValue.moltskin ? '許可' : '無効'] as const
      : saved.moltskin_launch_backend !== staticValue.moltskinBackend ? ['Moltskin起動経路', staticValue.moltskinBackend === 'verified_portable' ? '検証済みPortable' : 'Manager'] as const
      : saved.moltskin_profile_id !== staticValue.profile ? ['Moltskin profile ID', staticValue.profile] as const
      : saved.moltskin_fallback_to_managed !== staticValue.fallback ? ['Moltskin fallback', staticValue.fallback ? '許可' : '無効'] as const
      : saved.max_steps !== Number(staticValue.steps) ? ['最大ステップ数', staticValue.steps] as const
      : ['制限時間', staticValue.seconds + '秒'] as const;
    return {
      label, display, value: staticValue,
      restore() {
        if (!writable()) return false;
        setActive(staticValue.active);
        setAutomatic(staticValue.automatic);
        setSteps(staticValue.steps);
        setSeconds(staticValue.seconds);
        setMoltskin(staticValue.moltskin);
        setMoltskinBackend(staticValue.moltskinBackend);
        setProfile(staticValue.profile);
        setFallback(staticValue.fallback);
      },
    };
  });
  const writable = () => props.screen.user?.role === 'admin' && props.screen.online && !busy();

  async function submit() {
    if (!writable()) return;
    const value: BrowserOptions = {
      enabled: active(),
      jev_enabled: automatic(),
      max_steps: Number(steps()),
      timeout_seconds: Number(seconds()),
      dedicated_enabled: props.initial.dedicated_enabled,
      moltskin_enabled: moltskin(),
      moltskin_launch_backend: moltskinBackend(),
      moltskin_profile_id: profile().trim(),
      moltskin_fallback_to_managed: fallback(),
      jev_model: props.initial.jev_model,
    };
    if (!Number.isInteger(value.max_steps) || value.max_steps < 1 || value.max_steps > 60 || !Number.isInteger(value.timeout_seconds) || value.timeout_seconds < 15 || value.timeout_seconds > 900) {
      throw new ApiError(400, '最大ステップ数（1〜60）と制限時間（15〜900秒）を確認してください。');
    }
    if (typeof value.dedicated_enabled !== 'boolean' || !value.jev_model ||
      typeof value.enabled !== 'boolean' || typeof value.jev_enabled !== 'boolean') {
      throw new ApiError(400, 'ブラウザ操作の設定内容が不足しています。再読み込みしてください。');
    }
    setBusy(true);
    try {
      const result = await api<{ success: boolean; value: BrowserOptions; key: string; persisted: boolean }>(
        '/api/settings',
        json('PATCH', { key: 'browser_agent', value, persist: true }),
      );
      if (!result.success || !result.persisted || result.key !== 'browser_agent' ||
        !Object.entries(value).every(([key, entry]) => result.value?.[key as keyof BrowserOptions] === entry)) {
        throw new ApiError(502, '保存したブラウザ操作の設定を確認できませんでした。再読み込みしてください。');
      }
      saved = result.value;
    } catch (reason) {
      const detail = message(reason);
      const status = reason instanceof ApiError ? reason.status : 0;
      throw new ApiError(status, detail.includes('ブラウザ') || detail.includes('最大ステップ') ? detail : `ブラウザ操作の設定を保存できませんでした。${detail}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <Show when={save.error()}>
        <p role="alert" class={css.sourceError}>
          <span>{save.error()}</span>
          <button type="button" class="outline" disabled={!props.screen.online || busy()} onClick={() => save.retry()}>
            保存を再試行
          </button>
        </p>
      </Show>
      <div class={css.rows}>
        <Row label="ブラウザ操作を許可" save={save}>
          <Switch
            label="ブラウザ操作を許可"
            checked={active()}
            disabled={!writable()}
            onChange={checked => { setActive(checked); queueMicrotask(() => save.change(true)); }}
          />
          <StatusBadge tone={active() ? 'ok' : 'neutral'}>{active() ? '許可' : '無効'}</StatusBadge>
        </Row>
        <Row label="Jevによる自動操作を許可" save={save}>
          <Switch
            label="Jevによる自動操作を許可"
            checked={automatic()}
            disabled={!writable()}
            onChange={checked => { setAutomatic(checked); queueMicrotask(() => save.change(true)); }}
          />
          <StatusBadge tone={active() && automatic() ? 'ok' : 'neutral'}>
            {active() && automatic() ? '設定で許可' : '無効'}
          </StatusBadge>
        </Row>
      </div>

      <Disclosure
        title="詳細設定・動作状態"
        summary={`最大 ${steps()} ステップ ・ 制限時間 ${seconds()} 秒 ・ APIキー ${props.initial.jev_configured ? '設定済み' : '未設定'}`}
        setting="最大ステップ数 制限時間 Jevモデル APIキー 従来のBridge専用経路"
      >
        <div class={css.rows}>
          <Row label="最大ステップ数" save={save}>
            <input
              name="steps"
              aria-label="最大ステップ数"
              type="number"
              min="1"
              max="60"
              required
              disabled={!writable()}
              value={steps()}
              onInput={e => { setSteps(e.currentTarget.value); save.change(); }}
              onBlur={save.onBlur}
            />
            <span class={css.unit}>ステップ</span>
          </Row>
          <Row label="制限時間（秒）" save={save}>
            <input
              name="seconds"
              aria-label="制限時間（秒）"
              type="number"
              min="15"
              max="900"
              required
              disabled={!writable()}
              value={seconds()}
              onInput={e => { setSeconds(e.currentTarget.value); save.change(); }}
              onBlur={save.onBlur}
            />
            <span class={css.unit}>秒</span>
          </Row>
          <Row label="Moltskin 独立ブラウザ（準備設定）" save={save}>
            <Switch label="Moltskinを許可" checked={moltskin()} disabled={!writable()}
              onChange={checked => { setMoltskin(checked); queueMicrotask(() => save.change(true)); }} />
            <StatusBadge tone="warn">{moltskinBackend() === 'verified_portable' ? 'Gatewayの所有・接続検証が必要' : 'Managerの隔離未確認'}</StatusBadge>
          </Row>
          <Row label="Moltskin 起動経路" save={save}>
            <select aria-label="Moltskin 起動経路" disabled={!writable()} value={moltskinBackend()}
              onChange={e => {
                if (e.currentTarget.value !== 'manager' && e.currentTarget.value !== 'verified_portable') return;
                setMoltskinBackend(e.currentTarget.value); queueMicrotask(() => save.change(true));
              }}>
              <option value="manager">Manager（隔離未確認・利用不可）</option>
              <option value="verified_portable">検証済みPortable（Gatewayで明示許可）</option>
            </select>
          </Row>
          <Row label="Moltskin profile ID" save={save}>
            <input aria-label="Moltskin profile ID" maxlength={128} disabled={!writable()}
              value={profile()} onInput={e => { setProfile(e.currentTarget.value); save.change(); }} onBlur={save.onBlur} />
          </Row>
          <Row label="接続障害時のみ従来の専用Chromiumへ" save={save}>
            <Switch label="Moltskin接続障害時のフォールバック" checked={fallback()} disabled={!writable()}
              onChange={checked => { setFallback(checked); queueMicrotask(() => save.change(true)); }} />
          </Row>
          <Row label="Jevモデル">
            <span>{props.initial.jev_model || '未設定'}</span>
          </Row>
          <Row label="Jev APIキー">
            <StatusBadge tone={props.initial.jev_configured ? 'ok' : 'warn'}>
              {props.initial.jev_configured ? '設定済み' : '未設定'}
            </StatusBadge>
          </Row>
          <Row label="従来のBridge専用経路">
            <StatusBadge tone={props.initial.dedicated_enabled ? 'ok' : 'neutral'}>
              {props.initial.dedicated_enabled ? '有効' : '無効'}
            </StatusBadge>
          </Row>
        </div>
      </Disclosure>
    </div>
  );
}
