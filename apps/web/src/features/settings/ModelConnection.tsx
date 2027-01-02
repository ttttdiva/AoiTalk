import { createLocalStartup, modelName } from '../localModels';
import { createMemo, createSignal, For, Show } from 'solid-js';
import css from './page.module.css';
import { Disclosure, Empty, Row, ServiceState, Source, StatusBadge } from './Section';
// edition:personal begin free-team
import { Table } from './Section';
// edition:personal end free-team
import { createAutosave } from './autosave';
import { readableProvider } from './selection';
import type { CatalogData } from './Models';
import { api, json, message, type ScreenProps } from '../../platform';

type Provider = CatalogData['providers'][number];
// edition:personal begin free-team
type Team = {
  profile: { display_name?: string; max_fallbacks?: number };
  candidates: { id: string; provider: string; model: string; status: string; priority: number; enabled: boolean }[];
};
// edition:personal end free-team

// edition:personal begin free-team
function candidateStatus(enabled: boolean, raw: string): { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral' } {
  if (!enabled) return { label: '無効', tone: 'neutral' };
  const key = raw.trim().toLowerCase();
  if (['ready', 'active', 'available', 'ok', 'observed', 'verified'].includes(key)) {
    return { label: '利用可能', tone: 'ok' };
  }
  if (['cooldown', 'rate_limited', 'exhausted', 'budget_exhausted', 'stale'].includes(key)) {
    return { label: '待機中', tone: 'warn' };
  }
  if (['blocked', 'failed', 'error', 'unavailable'].includes(key) || key.startsWith('error:')) {
    return { label: '利用不可', tone: 'error' };
  }
  if (['unverified', 'not_configured', 'pending', 'disabled'].includes(key)) {
    return { label: key === 'disabled' ? '無効' : '未確認', tone: 'neutral' };
  }
  return { label: raw || '未確認', tone: 'neutral' };
}
// edition:personal end free-team

function providerStatus(row: Provider): { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral'; error?: string | undefined } {
  const rawLabel = row.chat_status?.label?.trim() ?? '';
  const detail = row.chat_status?.message || row.availability?.message || '';
  const lower = rawLabel.toLowerCase();
  if (rawLabel) {
    if (/(利用可|接続済|稼働|ok|ready|available)/i.test(rawLabel)) {
      return { label: rawLabel, tone: 'ok' };
    }
    if (/(停止|未起動|制限|待機|注意|warn|paused|stale)/i.test(rawLabel)) {
      return { label: rawLabel, tone: 'warn', error: detail };
    }
    if (/(エラー|失敗|不可|未認証|error|failed|unavailable|denied)/i.test(lower)) {
      return { label: rawLabel, tone: 'error', error: detail || '接続を確認できません。' };
    }
    return { label: rawLabel, tone: 'neutral' };
  }
  const usable = row.models.filter(m => !m.disabled_by && m.runtime_state !== 'not_installed').length;
  if (usable > 0) {
    return {
      label: '利用可能',
      tone: 'ok',
      error: row.disabled_by ? detail : undefined,
    };
  }
  return {
    label: 'モデル未検出',
    tone: 'neutral',
    error: detail,
  };
}

function ProviderEditor(props: { screen: ScreenProps; data: CatalogData; refresh: () => void }) {
  const startup = createLocalStartup();
  const providers = createMemo(() => props.data.providers.filter(row => row.selection_kind !== 'routing_profile'));
  const [id, setId] = createSignal(() => providers().find(row => row.id === props.data.current?.provider)?.id || providers()[0]?.id || '');
  const provider = createMemo(() => providers().find(row => row.id === id()));
  const [saved, setSaved] = createSignal(new Map<string, string>());
  const configured = (row: Provider) => saved().get(row.id) ?? row.configured_model ?? '';
  const [draft, setDraft] = createSignal<string>();
  const [custom, setCustom] = createSignal<boolean>();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const model = () => draft() ?? (provider() ? configured(provider()!) : '');
  const dirty = () => draft() !== undefined && model() !== configured(provider()!);
  const active = () => id() === props.data.current?.provider && id() !== 'openai_compatible_local';
  const locked = () => busy() || !!provider()?.disabled_by || active() || props.screen.user?.role !== 'admin';
  function connectionState(value: string) {
    const staticScope = id();
    return {
      scope: staticScope, label: '既定モデル', value,
      restore(): void | false {
        if (!value || id() !== staticScope || locked() || !props.screen.online) return false;
        setCustom(undefined);
        setDraft(value);
      },
    };
  }
  const auto = createAutosave(save, undefined, () => {
    const row = provider();
    const staticPrevious = row && configured(row);
    return { ...connectionState(model().trim()), before: () => staticPrevious ? connectionState(staticPrevious) : undefined };
  });

  function reset() {
    setDraft(undefined);
    setCustom(undefined);
    setError('');
    setNotice('');
  }

  async function save() {
    const row = provider(), value = model().trim();
    if (!row || locked() || !props.screen.online || !value || !dirty() ||
      (row.supports_custom_model === false && !row.models.some(item => item.id === value))) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await api<{ success: boolean; provider: string; model: string }>('/api/llm/provider-settings',
        json('POST', { provider: row.id, model: value }));
      if (!result.success || result.provider !== row.id || result.model !== value) throw new Error();
      reset();
      setSaved(previous => new Map(previous).set(row.id, value));
      setNotice(props.data.current?.provider === row.id ? '既定モデルを保存しました。チャットで選んだモデルは変わりません。' : '既定モデルを保存しました。');
    } catch (reason) {
      setError(message(reason));
      throw reason;
    } finally { setBusy(false); }
  }

  return (
    <div>
      <div class={css.rows}>
        <Row label="提供元" setting="提供元">
          <select
            aria-label="提供元"
            value={id()}
            disabled={busy()}
            onChange={e => {
              if (dirty()) void auto.flush();
              startup.cancel();
              reset();
              setId(e.currentTarget.value);
            }}
          >
            <For each={providers()}>
              {row => <option value={row.id} selected={id() === row.id}>{readableProvider(row.id, row.label)}</option>}
            </For>
          </select>
        </Row>

        <Show when={provider()} keyed>{row => {
          const manual = () => row.supports_custom_model !== false &&
            (custom() ?? (!!model() && !row.models.some(item => item.id === model())));
          const state = () => providerStatus(row);
          return (
            <>
              <Show
                when={active()}
                fallback={
                  <ServiceState
                    name="提供元の状態"
                    status={state().label}
                    tone={state().tone}
                    error={state().error}
                    actionLabel="接続状態を再確認"
                    onAction={() => props.refresh()}
                    actionDisabled={busy() || !props.screen.online}
                    setting="提供元の状態"
                  />
                }
              >
                <ServiceState
                  name="提供元の状態"
                  status="接続中"
                  error={state().error}
                  tone="ok"
                  actionLabel="チャットを開く"
                  onAction={() => props.screen.navigate('chat')}
                  setting="提供元の状態"
                />
              </Show>

              <Row label="既定モデル" save={auto} setting="既定モデル">
                <select
                  aria-label="既定モデル"
                  disabled={locked()}
                  value={manual() ? '__custom__' : model()}
                  onChange={e => {
                    const value = e.currentTarget.value;
                    startup.select(row.id, row.models.find(item => item.id === value));
                    setCustom(value === '__custom__');
                    setDraft(value === '__custom__' ? '' : value);
                    setNotice('');
                    setError('');
                    if (value !== '__custom__') queueMicrotask(() => auto.change(true));
                  }}
                >
                  <option value="" disabled>モデルを選択</option>
                  <For each={row.models.filter(item => !item.disabled_by || item.id === model())}>
                    {item => (
                      <option value={item.id} disabled={!!item.disabled_by || item.runtime_state === 'not_installed'} selected={!manual() && model() === item.id}>
                        {modelName(row.id, item)}
                      </option>
                    )}
                  </For>
                  <Show when={row.supports_custom_model !== false}>
                    <option value="__custom__" selected={manual()}>カスタム（モデル ID を入力）</option>
                  </Show>
                </select>
              </Row>
            </>
          );
        }}</Show>
      </div>

      <Show when={startup.status()}><p role="status">{startup.status()}</p></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>

      <Show when={provider()} keyed>{row => {
        const manual = () => row.supports_custom_model !== false &&
          (custom() ?? (!!model() && !row.models.some(item => item.id === model())));
        return (
          <Disclosure
            title="カスタムモデル ID"
            summary={manual() ? (model() || '手動入力中') : '標準候補を使用'}
            open={manual()}
            setting="カスタムモデル ID カスタムモデルID"
          >
            <div class={css.rows}>
              <Row label="カスタムモデル ID" save={auto} setting="カスタムモデルID">
                <input
                  aria-label="カスタムモデルID"
                  value={manual() ? model() : ''}
                  disabled={locked() || !manual()}
                  autocomplete="off"
                  onInput={e => { setDraft(e.currentTarget.value); auto.change(); }}
                  onBlur={auto.onBlur}
                  onCompositionStart={auto.onCompositionStart}
                  onCompositionEnd={auto.onCompositionEnd}
                  onKeyDown={e => { if (!e.isComposing && e.key === 'Enter') e.preventDefault(); }}
                />
              </Row>
            </div>
          </Disclosure>
        );
      }}</Show>
    </div>
  );
}

/**
 * 提供元ごとの状態と既定モデル（モデル名の指定なしで呼ばれた時に使う値）。
 * 用途別の選択は「モデル」、読み取りと外部送信は PreferenceModes が持つ。
 */
export default function ModelConnection(props: { screen: ScreenProps }) {
  return (
    <div>
      <Source<CatalogData> path="/api/llm/models" label="提供元と既定モデル" rows={3}>
        {(data, refresh) => <ProviderEditor data={data} screen={props.screen} refresh={refresh} />}
      </Source>

      {/* edition:personal begin free-team */}
      <Show when={props.screen.user?.role === 'admin' && props.screen.capabilities?.profile === 'personal'}>
        <Source<Team> path="/api/free-team/settings" label="Free Team の候補" rows={2}>{team => (
          <Disclosure
            title="Free Team の候補"
            summary={`${team.profile.display_name || 'Free Team'} ・ 候補 ${team.candidates.length}件（予備上限 ${team.profile.max_fallbacks ?? 0}件）`}
            setting="Free Team の候補 Free Team 予備候補"
          >
            <Show
              when={team.candidates.length > 0}
              fallback={<Empty title="登録された候補はありません" />}
            >
              <Table headings={['順', 'モデル', '提供元', '状態']} columns="3rem minmax(0,1fr) 10rem 7.5rem">
                <For each={team.candidates}>{item => {
                  const st = candidateStatus(item.enabled, item.status);
                  return (
                    <div class={css.tr}>
                      <span data-l="順">{item.priority}</span>
                      <strong>{item.model}</strong>
                      <span data-l="提供元">{readableProvider(item.provider)}</span>
                      <span data-l="状態"><StatusBadge tone={st.tone}>{st.label}</StatusBadge></span>
                    </div>
                  );
                }}</For>
              </Table>
            </Show>
          </Disclosure>
        )}</Source>
      </Show>
      {/* edition:personal end free-team */}
    </div>
  );
}
