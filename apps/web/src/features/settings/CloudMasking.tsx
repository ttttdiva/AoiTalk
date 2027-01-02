import { createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { readableProvider } from './selection';
import { createAutosave } from './autosave';
import css from './page.module.css';
import { Disclosure, Row, ServiceState, Source, Switch } from './Section';

type Status = { enabled: boolean; default: boolean; judge: { configured: boolean; model: string } };
type Settings = { cloud_masking?: Status };
const path = '/api/users/me/settings';

type Work = { mode: string; provider: string; model: string };
type General = { settings?: { cloud_advisor?: Work } };
const workPath = '/api/settings?section=preferences';

const WORK_MODE_LABELS: Record<string, string> = {
  disabled: '使わない',
  manual: '利用者が /cloud などで頼んだ時だけ',
  automatic: 'ローカルのモデルの判断でも使う',
};

const WORK_MODE_SHORT: Record<string, string> = {
  disabled: '使わない',
  manual: '手動依頼時のみ',
  automatic: '自動判断でも使う',
};

export default function CloudMasking(props: { screen: ScreenProps }) {
  return (
    <div>
      <Source<Settings> path={path} label="クラウド送信" rows={2}>{(result, refresh) =>
        <Show when={result.cloud_masking} fallback={<p role="alert">この環境では設定を確認できません。</p>}>
          {status => <Editor screen={props.screen} initial={status()} refresh={refresh} />}
        </Show>}
      </Source>
      <Show when={props.screen.user?.role === 'admin'}>
        <Source<General> path={workPath} label="クラウドへの作業依頼" rows={1}>{result =>
          <Show when={result.settings?.cloud_advisor}>
            {work => <WorkRoute screen={props.screen} initial={work()} />}
          </Show>}
        </Source>
      </Show>
    </div>
  );
}

function WorkRoute(props: { screen: ScreenProps; initial: Work }) {
  const [mode, setMode] = createSignal(() => props.initial.mode);
  const [provider, setProvider] = createSignal(() => props.initial.provider);
  const [model, setModel] = createSignal(() => props.initial.model);

  const providers = createMemo(() => ({
    openai: 'OpenAI API',
    [props.initial.provider]: readableProvider(props.initial.provider),
  }));

  const summary = () => {
    const modeText = WORK_MODE_SHORT[mode()] ?? WORK_MODE_LABELS[mode()] ?? mode();
    if (mode() === 'disabled') return modeText;
    const dest = provider() === 'openai' ? 'OpenAI API' : readableProvider(provider());
    return [modeText, dest, model() || '標準モデル'].join(' ・ ');
  };

  return (
    <Disclosure
      title="クラウドへの作業依頼（管理者・全員に適用）"
      summary={summary()}
      setting="クラウドへの作業依頼 クラウド 作業依頼 送り先 モデル名"
    >
      <div class={css.rows}>
        <WorkField
          screen={props.screen}
          label="作業依頼"
          field="mode"
          initial={props.initial.mode}
          options={WORK_MODE_LABELS}
          onSaved={setMode}
        />
        <Show when={props.initial.provider !== 'openai'} fallback={<Row label="送り先">OpenAI API</Row>}>
          <WorkField
            screen={props.screen}
            label="送り先"
            field="provider"
            initial={props.initial.provider}
            options={providers()}
            onSaved={setProvider}
          />
        </Show>
        <WorkField
          screen={props.screen}
          label="モデル名"
          field="model"
          initial={props.initial.model}
          placeholder="標準モデル"
          onSaved={setModel}
        />
      </div>
    </Disclosure>
  );
}

function WorkField(props: {
  screen: ScreenProps;
  label: string;
  field: keyof Work;
  initial: string;
  options?: Record<string, string>;
  placeholder?: string;
  onSaved?: ((value: string) => void) | undefined;
}) {
  let saved = untrack(() => props.initial);
  let wanted = saved;
  const [shown, setShown] = createSignal(() => props.initial);
  const save = createAutosave(async () => {
    const value = wanted;
    try {
      const reply = await api<{ success: boolean }>('/api/settings',
        json('PATCH', { key: `cloud_advisor.${props.field}`, value, persist: true }));
      if (!reply.success) throw new ApiError(502, '保存した設定を確認できません。');
      saved = value;
      props.onSaved?.(value);
    } catch (reason) {
      setShown(saved);
      wanted = saved;
      throw reason;
    }
  }, undefined, () => {
    const value = wanted;
    return {
      label: props.label, value, display: props.options?.[value] || value || '標準のモデル',
      restore() { wanted = value; setShown(value); },
    };
  });
  function commitImmediate(value: string) {
    if (value === saved && value === shown()) return;
    wanted = value;
    setShown(value);
    save.change(true);
  }
  const disabled = () => !props.screen.online || save.blocked();
  return (
    <Row label={props.label} save={save} setting={props.label}>
      <Show
        when={props.options}
        fallback={
          <input
            type="text"
            aria-label={props.label}
            value={shown()}
            placeholder={props.placeholder}
            autocomplete="off"
            disabled={disabled()}
            onInput={event => {
              const raw = event.currentTarget.value;
              setShown(raw);
              wanted = raw.trim();
              save.change();
            }}
            onBlur={save.onBlur}
            onCompositionStart={save.onCompositionStart}
            onCompositionEnd={save.onCompositionEnd}
          />
        }
      >
        {options => (
          <select aria-label={props.label} disabled={disabled()} value={shown()} onChange={event => commitImmediate(event.currentTarget.value)}>
            <For each={Object.entries(options())}>
              {([key, label]) => <option value={key} selected={key === shown()}>{label}</option>}
            </For>
          </select>
        )}
      </Show>
      <Show when={save.error()}><span role="alert" class={css.sr}>{save.error()}</span></Show>
    </Row>
  );
}

function Editor(props: { screen: ScreenProps; initial: Status; refresh: () => void }) {
  const [status, setStatus] = createSignal(() => props.initial);
  const [shown, setShown] = createSignal(() => props.initial.enabled);
  let wanted = untrack(() => props.initial.enabled);
  const save = createAutosave(async () => {
    const enabled = wanted;
    setShown(enabled);
    try {
      const result = await api<Settings>(path, json('PATCH', { cloud_masking: { enabled } }));
      if (result.cloud_masking?.enabled !== enabled) throw new ApiError(502, '保存した設定を確認できません。');
      setStatus(result.cloud_masking);
    } catch (reason) {
      setShown(status().enabled);
      throw reason;
    }
  }, undefined, () => {
    const value = wanted;
    return { label: 'クラウドへ送る前に機密情報を伏せる', value, restore() { wanted = value; setShown(value); } };
  });

  const judgeStopped = () => status().enabled && !status().judge.configured;
  const judgeStatusText = () => {
    if (!status().enabled) return status().judge.configured ? '待機中（保護オフ）' : '未設定（保護オフ）';
    return status().judge.configured ? '利用可能' : '停止中（未設定）';
  };
  const judgeTone = (): 'ok' | 'warn' | 'error' | 'neutral' => {
    if (!status().enabled) return 'neutral';
    return status().judge.configured ? 'ok' : 'error';
  };

  return (
    <div class={css.rows}>
      <Row
        label="クラウドへ送る前に機密情報を伏せる"
        save={save}
        setting="クラウドへ送る前に機密情報を伏せる"
      >
        <Switch
          label="クラウドへ送る前に機密情報を伏せる"
          checked={shown()}
          disabled={!props.screen.online || save.blocked()}
          onChange={checked => {
            wanted = checked;
            setShown(checked);
            save.change(true);
          }}
        />
        <Show when={save.error()}><span role="alert" class={css.sr}>{save.error()}</span></Show>
      </Row>

      <ServiceState
        name={status().judge.model ? `伏せ字の判断モデル（${status().judge.model}）` : '伏せ字の判断モデル'}
        status={judgeStatusText()}
        tone={judgeTone()}
        error={judgeStopped() ? '判断に使うローカルモデルが未設定で停止中のため、クラウドへは送信されません。' : undefined}
        actionLabel="判断モデルを再確認"
        onAction={() => props.refresh()}
        actionDisabled={!props.screen.online}
        setting="伏せ字の判断モデル"
      />
    </div>
  );
}
