import { createEffect, createSignal, For, Show, untrack } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';

import { api, apiUrl, ApiError, json, message, type ScreenProps } from '../../platform';
import type { components } from '../../openapi';
import { dateTime } from '../../shell/Read';
import { createAutosave } from './autosave';
import { useSettingChange } from './settingHistory';
import css from './page.module.css';
import { Disclosure, Empty, Row, ServiceState, Source, StatusBadge, Switch, Table } from './Section';
import styles from './settings.module.css';

type Schema = components['schemas'];
type Context = { screen: ScreenProps };
type Device = { id: string; name: string; online: boolean; edge_connected: boolean };
type State = { success: boolean; result: { devices: Device[]; selected_device_id: string | null } };
const cliRoot = '/api/cli-sessions';
const bridgeRoot = '/api/pc-bridge';

const CLI_PROVIDER_LABELS: Record<string, string> = {
  claude: 'Claude Code',
  claude_code: 'Claude Code',
  anthropic: 'Claude Code',
  codex: 'Codex',
  openai: 'Codex',
  gemini: 'Gemini CLI',
  gemini_cli: 'Gemini CLI',
  aider: 'Aider',
  opencode: 'OpenCode',
  cursor: 'Cursor',
};

function cliProviderLabel(provider?: string | null): string {
  if (!provider) return '開発CLI';
  const normalized = provider.trim().toLowerCase();
  return CLI_PROVIDER_LABELS[normalized] ?? 'その他CLI';
}

function cliStatusInfo(status?: string | null): { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral' } {
  const normalized = (status ?? '').trim().toLowerCase();
  if (['ready', 'idle', 'connected'].includes(normalized)) return { label: '待機中', tone: 'ok' };
  if (['running', 'active', 'busy', 'working', 'streaming'].includes(normalized)) return { label: '実行中', tone: 'ok' };
  if (['starting', 'initializing', 'reconnecting', 'pending'].includes(normalized)) return { label: '接続中', tone: 'warn' };
  if (['cancelling', 'canceling', 'stopping'].includes(normalized)) return { label: '中止要求中', tone: 'warn' };
  if (['disconnected', 'offline'].includes(normalized)) return { label: '切断', tone: 'warn' };
  if (['cancelled', 'canceled', 'stopped', 'closed', 'completed', 'ended'].includes(normalized)) return { label: '終了', tone: 'neutral' };
  if (['error', 'failed'].includes(normalized)) return { label: 'エラー', tone: 'error' };
  return { label: '状態確認中', tone: 'neutral' };
}

function cliEventInfo(eventType?: string | null): { label: string; tone: 'ok' | 'warn' | 'error' | 'neutral' } {
  const normalized = (eventType ?? '').trim().toLowerCase();
  if (['message', 'user_message'].includes(normalized)) return { label: '送信メッセージ', tone: 'neutral' };
  if (['assistant_message', 'response', 'output', 'stdout'].includes(normalized)) return { label: '応答・出力', tone: 'ok' };
  if (['stderr', 'error', 'failed'].includes(normalized)) return { label: 'エラー出力', tone: 'error' };
  if (['status', 'status_changed', 'state_change'].includes(normalized)) return { label: '状態変更', tone: 'neutral' };
  if (['started', 'session_started', 'connected'].includes(normalized)) return { label: 'セッション開始', tone: 'ok' };
  if (['reconnected', 'reconnect'].includes(normalized)) return { label: '再接続', tone: 'warn' };
  if (['cancelled', 'canceled', 'cancel', 'stopped', 'closed'].includes(normalized)) return { label: '終了・中止', tone: 'warn' };
  if (['tool_call', 'tool_use'].includes(normalized)) return { label: 'ツール実行', tone: 'neutral' };
  if (['tool_result'].includes(normalized)) return { label: 'ツール結果', tone: 'neutral' };
  if (['heartbeat', 'ping'].includes(normalized)) return { label: '接続確認', tone: 'neutral' };
  return { label: 'イベント', tone: 'neutral' };
}

export function createCommand() {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [retryAction, setRetryAction] = createSignal<(() => void) | undefined>();
  let active = false;
  async function invoke(
    run: () => Promise<string>,
    options?: { target?: string | undefined; retry?: (() => void) | undefined },
  ) {
    if (active) return;
    active = true;
    setBusy(true);
    setError('');
    setNotice('');
    setRetryAction(undefined);
    try {
      setNotice(await run());
    } catch (reason) {
      const detail = message(reason);
      const target = options?.target;
      setError(target && !detail.includes(target) ? `${target}に失敗しました。${detail}` : detail);
      setRetryAction(() => options?.retry);
    } finally {
      active = false;
      setBusy(false);
    }
  }
  return {
    busy,
    error,
    notice,
    canRetry: () => Boolean(retryAction()),
    retry: () => { retryAction()?.(); },
    invoke,
  };
}

export function Result(props: { command: ReturnType<typeof createCommand> }) {
  return (
    <>
      <Show when={props.command.error()}>
        <p role="alert" class={css.sourceError}>
          <span>{props.command.error()}</span>
          <Show when={props.command.canRetry()}>
            <button type="button" class="outline" disabled={props.command.busy()} onClick={() => props.command.retry()}>
              再試行
            </button>
          </Show>
        </p>
      </Show>
      <Show when={props.command.notice()}><p role="status">{props.command.notice()}</p></Show>
    </>
  );
}

interface Availability { settings: { agents?: { mcp?: { enabled: boolean } }; pc_bridge?: { remote_enabled: boolean } } }

function ServiceToggle(props: Context & {
  setting: string;
  title: string;
  rowSetting?: string | undefined;
  initial: boolean;
  changed: (enabled: boolean, initial?: boolean) => void;
}) {
  let saved = untrack(() => props.initial);
  let wanted = saved;
  const [shown, setShown] = createSignal(saved);
  const [notice, setNotice] = createSignal('');
  createEffect(() => props.initial, value => {
    props.changed(value, true);
  });
  const save = createAutosave(async () => {
    const next = wanted;
    const key = props.setting;
    const notify = props.changed;
    setNotice('');
    try {
      const reply = await api<{ success: boolean; key: string; value: boolean; persisted: boolean }>(
        '/api/settings',
        json('PATCH', { key, value: next, persist: true }),
      );
      if (!reply.success || !reply.persisted || reply.key !== key || reply.value !== next) {
        throw new ApiError(502, `${props.title}の設定の保存結果を確認できませんでした。`);
      }
      saved = next;
      notify(next, false);
      setNotice('サーバー設定を保存しました。');
    } catch (reason) {
      setShown(saved);
      const detail = message(reason);
      const status = reason instanceof ApiError ? reason.status : 0;
      throw new ApiError(status, detail.includes(props.title) ? detail : `${props.title}の設定を保存できませんでした。${detail}`);
    }
  }, undefined, () => {
    const value = wanted;
    return { label: props.title, value, restore: () => apply(value) };
  });

  function apply(next: boolean): void | false {
    if (props.screen.user?.role !== 'admin' || !props.screen.online || save.blocked()) return false;
    const warning = !next ? ' 接続中の処理に影響する場合があります。' : '';
    if (!window.confirm('サーバー全体で' + props.title + (next ? 'を有効にしますか？' : 'を無効にしますか？') + warning)) return false;
    wanted = next;
    setShown(next);
  }

  function toggle(next: boolean) {
    if (apply(next) !== false) queueMicrotask(() => save.change(true));
  }

  return (
    <Row label={props.title} save={save} setting={props.rowSetting ?? props.title}>
      <Switch
        label={props.title}
        checked={shown()}
        disabled={!props.screen.online || save.blocked()}
        onChange={toggle}
      />
      <StatusBadge tone={shown() ? 'ok' : 'neutral'}>{shown() ? '有効' : '無効'}</StatusBadge>
      <Show when={notice()}><span role="status" class={css.sr}>{notice()}</span></Show>
      <Show when={save.error()}>
        <button type="button" class="outline" disabled={!props.screen.online} onClick={() => save.retry()}>
          {props.title}の保存を再試行
        </button>
        <span role="alert" class={css.sr}>{save.error()}</span>
      </Show>
    </Row>
  );
}

export function ServiceRow(props: Context & {
  setting: string;
  title: string;
  rowSetting?: string | undefined;
  sourceLabel?: string | undefined;
  value: (data: Availability) => boolean | undefined;
  changed: (enabled: boolean, initial?: boolean) => void;
}) {
  return (
    <Show when={props.screen.user?.role === 'admin'}>
      <Source<Availability>
        path="/api/settings?section=preferences"
        label={props.sourceLabel ?? `${props.title}の設定`}
        rows={1}
      >
        {(data, refresh) => {
          const current = () => props.value(data);
          return (
            <Show
              when={typeof current() === 'boolean'}
              fallback={
                <ServiceState
                  name={props.title}
                  status="状態未確認"
                  tone="warn"
                  error={`${props.title}の設定状態を確認できませんでした。`}
                  actionLabel={`${props.title}を再確認`}
                  onAction={refresh}
                  setting={props.rowSetting ?? props.title}
                />
              }
            >
              <ServiceToggle
                screen={props.screen}
                setting={props.setting}
                title={props.title}
                rowSetting={props.rowSetting}
                initial={current() as boolean}
                changed={props.changed}
              />
            </Show>
          );
        }}
      </Source>
    </Show>
  );
}

export function Bridge(props: Context) {
  const command = createCommand();
  const [enabled, setEnabled] = createSignal<boolean>();
  const [reloadCount, setReloadCount] = createSignal(0);

  function onServiceChanged(next: boolean, initial = false) {
    setEnabled(next);
    if (!initial && next) setReloadCount(n => n + 1);
  }

  const record = useSettingChange();
  function select(device: Device | null, previous: string | null, refresh: () => void) {
    if (!props.screen.online) return;
    const id = device?.id ?? null;
    const target = device ? `「${device.name}」の選択` : '接続先の選択解除';
    async function save(next: string | null) {
      const result = await api<Schema['BridgeReply']>(bridgeRoot + '/selection', json('PUT', { device_id: next }));
      if (!result.success || result.result?.selected_device_id !== next) {
        throw new ApiError(502, '接続先の選択を確認できませんでした。');
      }
      refresh();
      return true;
    }
    void command.invoke(
      async () => {
        await save(id);
        if (previous !== id) record('使うPC', device?.name ?? '未選択', redo => save(redo ? id : previous), () => untrack(enabled) !== false);
        return device ? `「${device.name}」を接続先に選択しました。` : '接続先の選択を解除しました。';
      },
      { target, retry: () => select(device, previous, refresh) },
    );
  }

  return (
    <>
      <div class={css.rows}>
        <ServiceRow
          screen={props.screen}
          setting="pc_bridge.remote_enabled"
          title="他のPCの操作を許可"
          rowSetting="他のPCの制御 他のPCの操作を許可"
          sourceLabel="PC接続設定"
          value={data => data.settings.pc_bridge?.remote_enabled}
          changed={onServiceChanged}
        />
      </div>
      <Show when={enabled() !== false}>
        <Result command={command} />
        <Source<State>
          path={bridgeRoot + '/devices'}
          label="接続中のPC"
          reload={reloadCount()}
          rows={2}
          serviceMessage={e => e.status === 403 && e.message === 'pc_bridge_remote_disabled'
            ? '他のPCの操作は無効です。'
            : undefined}
        >
          {(state, refresh) => {
            const devices = () => state.result.devices;
            const onlineCount = () => devices().filter(d => d.online).length;
            const selectedDevice = () => devices().find(d => d.id === state.result.selected_device_id);
            const selectedStateLabel = () => {
              const chosen = selectedDevice();
              if (!chosen) return devices().length ? `未選択（オンライン ${onlineCount()} / ${devices().length}台）` : '登録なし';
              if (!chosen.online) return `${chosen.name}: オフライン`;
              return chosen.edge_connected ? `${chosen.name}: オンライン ・ Edge接続中` : `${chosen.name}: オンライン`;
            };
            const selectedTone = (): 'ok' | 'warn' | 'neutral' => {
              const chosen = selectedDevice();
              if (!chosen) return onlineCount() > 0 ? 'neutral' : 'neutral';
              return chosen.online ? 'ok' : 'warn';
            };
            return (
              <>
                <div class={css.rows}>
                  <ServiceState
                    name="使うPCの状態"
                    status={selectedDevice() ? `${selectedStateLabel()} ・ オンライン ${onlineCount()} / ${devices().length}台` : selectedStateLabel()}
                    tone={selectedTone()}
                    actionLabel="PCの状態を更新"
                    onAction={refresh}
                    actionDisabled={command.busy()}
                    setting="使うPCの状態 接続中のPC"
                  />
                  <Show when={state.result.selected_device_id}>
                    <Row label="使うPC" setting="使うPC">
                      <span>{selectedDevice()?.name ?? '選択中'}</span>
                      <button
                        type="button"
                        class="outline"
                        disabled={!props.screen.online || command.busy()}
                        onClick={() => select(null, state.result.selected_device_id ?? null, refresh)}
                      >
                        選択を解除
                      </button>
                    </Row>
                  </Show>
                </div>

                <Show
                  when={devices().length > 0}
                  fallback={
                    <Empty
                      title="登録されたPCはありません"
                      action={
                        <a href={apiUrl(bridgeRoot + '/download')} download="AoiTalk-PC-Bridge.exe">
                          PC Bridgeをダウンロード
                        </a>
                      }
                    />
                  }
                >
                  <Table headings={['PC', '状態', 'Edge', '']} columns="minmax(0,1fr) 8rem 9rem 10rem">
                    <For each={devices()}>{device => (
                      <div class={css.tr}>
                        <strong>{device.name}</strong>
                        <span>
                          <StatusBadge tone={device.online ? 'ok' : 'neutral'}>
                            {device.online ? 'オンライン' : 'オフライン'}
                          </StatusBadge>
                        </span>
                        <Show when={device.edge_connected} fallback={<span class="muted">—</span>}>
                          <StatusBadge tone="ok">Edge接続中</StatusBadge>
                        </Show>
                        <Show when={state.result.selected_device_id !== device.id} fallback={<StatusBadge tone="ok">選択中</StatusBadge>}>
                          <button
                            type="button"
                            class="outline"
                            disabled={!props.screen.online || !device.online || command.busy()}
                            onClick={() => select(device, state.result.selected_device_id ?? null, refresh)}
                          >
                            このPCを選択
                          </button>
                        </Show>
                      </div>
                    )}</For>
                  </Table>
                </Show>

                <Disclosure
                  title="PC Bridge の導入・ダウンロード"
                  summary="Windows用クライアント（AoiTalk-PC-Bridge.exe）"
                  setting="PC Bridge ダウンロード"
                >
                  <div class={css.rows}>
                    <Row label="Windowsクライアント">
                      <a href={apiUrl(bridgeRoot + '/download')} download="AoiTalk-PC-Bridge.exe">
                        PC Bridgeをダウンロード
                      </a>
                    </Row>
                  </div>
                </Disclosure>
              </>
            );
          }}
        </Source>
      </Show>
    </>
  );
}

export function Cli(props: Context) {
  const [selected, setSelected] = createSignal(untrack(() => props.screen.route.sub));
  createEffect(() => props.screen.route.sub, id => { if (id) setSelected(id); });
  return (
    <Source<Schema['CLIDevelopmentSessionStatusResponse']> path={cliRoot + '/status'} label="CLIセッション状態" rows={2}>
      {(status, refreshStatus) => (
        <Show
          when={status.enabled === true && status.available === true}
          fallback={
            <div class={css.rows}>
              <ServiceState
                name="CLIセッション"
                status={status.enabled === false ? 'サーバー設定で無効' : '利用不可'}
                tone="warn"
                actionLabel="CLIセッションの状態を再確認"
                onAction={refreshStatus}
              />
            </div>
          }
        >
          <Source<Schema['CLIDevelopmentSessionListResponse']> path={cliRoot + '?limit=100'} label="CLIセッション一覧" rows={3}>
            {(data, refresh) => {
              const sessions = () => data.sessions ?? [];
              const activeSession = () => sessions().find(item => item.session_id === selected());
              return (
                <>
                  <div class={css.rows}>
                    <ServiceState
                      name="CLIセッション一覧"
                      status={sessions().length ? `${sessions().length}件` : 'なし'}
                      tone={sessions().length ? 'ok' : 'neutral'}
                      actionLabel="CLIセッション一覧を更新"
                      onAction={refresh}
                    />
                  </div>
                  <Show
                    when={sessions().length > 0}
                    fallback={<Empty title="現在のセッションはありません" />}
                  >
                    <Table headings={['種別・モデル', '作業フォルダ', '状態', '']} columns="14rem minmax(0,1fr) 8rem 5rem">
                      <For each={sessions()}>{session => {
                        const info = cliStatusInfo(session.status);
                        const label = [cliProviderLabel(session.provider), session.model].filter(Boolean).join(' / ');
                        return (
                          <div class={css.tr}>
                            <strong>{label}</strong>
                            <span>{session.working_directory || '作業フォルダ未指定'}</span>
                            <span><StatusBadge tone={info.tone}>{info.label}</StatusBadge></span>
                            <button
                              type="button"
                              class="outline"
                              onClick={() => props.screen.navigate('settings', 'cli', session.session_id)}
                            >
                              選択
                            </button>
                          </div>
                        );
                      }}</For>
                    </Table>
                  </Show>
                  <h4 data-sub={selected()}>選択中のセッション</h4>
                  <Show
                    keyed
                    when={activeSession()}
                    fallback={<Empty title="セッションが選択されていません" />}
                  >
                    {session => <Session item={session} screen={props.screen} />}
                  </Show>
                </>
              );
            }}
          </Source>
        </Show>
      )}
    </Source>
  );
}

function Session(props: Context & { item: Schema['CLIDevelopmentSessionSummary'] }) {
  const path = () => cliRoot + '/' + encodeURIComponent(props.item.session_id);
  const [after, setAfter] = createSignal('');
  const [draft, setDraft] = createSignal('');
  const [revision, setRevision] = createSignal(0);
  const command = createCommand();
  let pending: { message: string; idempotency_key: string } | undefined;
  const sessionTitle = () => [cliProviderLabel(props.item.provider), props.item.model].filter(Boolean).join(' / ');

  function operate(mode: 'messages' | 'reconnect' | 'cancel') {
    if (!props.screen.online || command.busy()) return;
    if (mode === 'cancel' && !window.confirm('選択したセッションに中止を要求しますか？')) return;
    if (mode === 'messages' && !draft().trim()) return;
    const input = draft();
    if (mode === 'messages' && pending?.message !== input) {
      pending = { message: input, idempotency_key: crypto.randomUUID() };
    }
    const url = path() + '/' + mode;
    const target = mode === 'cancel'
      ? 'セッションの中止要求'
      : mode === 'reconnect'
        ? 'セッションの再接続要求'
        : 'セッションへのメッセージ送信';
    void command.invoke(
      async () => {
        const result = await api<Schema['CLIDevelopmentSessionResponse']>(
          url,
          mode === 'messages' ? json('POST', pending) : { method: 'POST' },
        );
        if (!result.success || result.accepted === false) {
          throw new ApiError(502, `${target}の結果を確認できませんでした。`);
        }
        if (mode === 'messages') {
          pending = undefined;
          setDraft('');
        }
        setRevision(value => value + 1);
        return mode === 'cancel' ? '中止を要求しました。' : mode === 'reconnect' ? '再接続を要求しました。' : 'メッセージを送信しました。';
      },
      { target, retry: mode === 'cancel' ? undefined : () => operate(mode) },
    );
  }

  return (
    <>
      <Source<Schema['CLIDevelopmentSessionResponse']> path={path()} label="セッション詳細" reload={revision()} rows={2}>
        {data => {
          const info = () => cliStatusInfo(data.status || data.session?.status || props.item.status);
          const dir = () => data.working_directory || props.item.working_directory || '作業フォルダ未指定';
          return (
            <div class={css.rows}>
              <Row label={sessionTitle()}>
                <Show when={dir()}><span>{dir()}</span></Show>
                <StatusBadge tone={info().tone}>{info().label}</StatusBadge>
                <button type="button" class="outline" disabled={command.busy()} onClick={() => setRevision(v => v + 1)}>
                  セッション状態を更新
                </button>
                <button type="button" class="outline" disabled={command.busy() || !props.screen.online} onClick={() => operate('reconnect')}>
                  再接続
                </button>
                <button type="button" class={css.dng} disabled={command.busy() || !props.screen.online} onClick={() => operate('cancel')}>
                  中止
                </button>
              </Row>
            </div>
          );
        }}
      </Source>
      <form class={css.rows} onSubmit={event => { event.preventDefault(); operate('messages'); }}>
        <Row label="メッセージ" top wide>
          <textarea
            rows="4"
            name="message"
            aria-label="メッセージ"
            maxlength="100000"
            required
            value={draft()}
            readonly={command.busy()}
            onInput={e => setDraft(e.currentTarget.value)}
          />
          <button type="submit" class="primary" disabled={command.busy() || !draft().trim() || !props.screen.online}>
            送信
          </button>
        </Row>
      </form>
      <Result command={command} />
      <Source<Schema['CLIDevelopmentSessionEventsResponse']>
        path={path() + '/events?limit=50' + (after() ? '&after=' + encodeURIComponent(after()) : '')}
        label="イベント履歴"
        reload={revision()}
        rows={2}
      >
        {(events, refresh) => (
          <>
            <div class={styles.toolbar}>
              <RefreshOnReturn run={refresh} />
              <Show when={after()}><button type="button" class="outline" onClick={() => setAfter('')}>最初に戻る</button></Show>
              <Show when={events.has_more && events.next_cursor}>
                <button type="button" class="outline" onClick={() => setAfter(events.next_cursor ?? '')}>次の50件</button>
              </Show>
            </div>
            <Show
              when={(events.events?.length ?? 0) > 0}
              fallback={<Empty title="イベント履歴はありません" />}
            >
              <div class={css.rows}>
                <For each={events.events}>{event => {
                  const info = cliEventInfo(event.event_type);
                  const body = event.payload?.text || event.message || (event.status ? cliStatusInfo(event.status).label : '');
                  return (
                    <div class={css.cell}>
                      <div class={css.inl}>
                        <StatusBadge tone={info.tone}>{info.label}</StatusBadge>
                        <small>{dateTime(event.created_at)}</small>
                      </div>
                      <Show when={body}><p class={styles.output}>{body}</p></Show>
                    </div>
                  );
                }}</For>
              </div>
            </Show>
          </>
        )}
      </Source>
    </>
  );
}
