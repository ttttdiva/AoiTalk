import { providerName, byEngine, runtimeLabel, type LocalModel } from '../localModels';
import { onCleanup, createMemo, createSignal, For, Show } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { Chunks, Empty, Source, StatusBadge, Table } from './Section';
import css from './page.module.css';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { createCommand, Result } from './Connections';
import styles from './settings.module.css';

type Model = LocalModel & {
  reasoning_effort_options?: string[];
  context_window_tokens?: number;
  installed?: boolean | null;
  local_managed?: boolean;
  runtime?: string;
  downloadable?: boolean;
  installable?: boolean;
  deletable?: boolean;
  download_gb?: number | null;
};

export type CatalogData = {
  current?: { provider: string; model: string };
  local_inventory_pending?: boolean;
  providers: {
    id: string;
    label: string;
    disabled_by?: LocalModel['disabled_by'];
    models: Model[];
    chat_models?: Model[];
    available_models?: Model[];
    configured_model?: string;
    supports_custom_model?: boolean;
    selection_kind?: string;
    availability?: { message?: string };
    chat_status?: { label?: string; message?: string };
    available?: boolean;
    settings?: { api_key_configured?: boolean; key_required?: boolean };
  }[];
  provider_visibility?: { hidden_provider_ids?: string[] };
};

const number = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 8 });

const TASK_STATUS_LABELS: Record<string, string> = {
  queued: '待機中',
  pending: '待機中',
  preparing: '準備中',
  downloading: 'ダウンロード中',
  verifying: '検証中',
  extracting: '展開中',
  running: '実行中',
  completed: '完了',
  failed: '失敗',
};

function runtimeTone(state?: string): 'ok' | 'warn' | 'error' | 'neutral' {
  if (state === 'ready') return 'ok';
  if (state === 'starting') return 'warn';
  if (state === 'failed') return 'error';
  return 'neutral';
}

function LocalModelStatus(props: { model: Model }) {
  return (
    <Show when={props.model.local_managed} fallback={<span class="muted">手動設定</span>}>
      <div class={css.inl}>
        <Show when={props.model.installed === true}><StatusBadge tone="ok">導入済み</StatusBadge></Show>
        <Show when={props.model.installed === false}><StatusBadge tone="neutral">未インストール</StatusBadge></Show>
        <Show when={props.model.installed == null}><StatusBadge tone="warn">確認中</StatusBadge></Show>
        <Show when={props.model.download_gb}><small>約{props.model.download_gb} GB</small></Show>
        <Show when={runtimeLabel(props.model)}>
          {label => <StatusBadge tone={runtimeTone(props.model.runtime_state)}>{label()}</StatusBadge>}
        </Show>
      </div>
    </Show>
  );
}

function LocalModelActions(props: { screen: ScreenProps; model: Model; refresh: () => void }) {
  const command = createCommand();
  const [progress, setProgress] = createSignal('');
  const admin = () => props.screen.user?.role === 'admin' && props.screen.online;

  async function poll(taskId: string) {
    for (let attempt = 0; attempt < 7200; attempt++) {
      await new Promise(resolve => window.setTimeout(resolve, 3000));
      const task = await api<{ done: boolean; status: string; percent?: number; error?: string | null }>(
        '/api/llm/local-runtime/tasks/' + encodeURIComponent(taskId),
      );
      const statusText = TASK_STATUS_LABELS[task.status] ?? task.status;
      setProgress(`インストール中… ${task.percent ?? 0}%（${statusText}）`);
      if (task.done) {
        setProgress('');
        if (task.error) throw new ApiError(500, task.error);
        return;
      }
    }
    throw new Error('インストールが長時間続いています。再読み込みで状態を確認してください。');
  }

  function install() {
    const model = props.model;
    if (!admin() || command.busy()) return;
    const size = model.download_gb ? `（約${model.download_gb} GB）` : '';
    if (!window.confirm(`${model.label || model.id} をインストールしますか？${size}`)) return;
    const refresh = props.refresh;
    void command.invoke(async () => {
      const result = await api<{ task_id?: string | null; done: boolean; status: string; error?: string | null }>(
        '/api/llm/local-runtime/prepare',
        json('POST', { model: model.id, runtime: model.runtime, setup_confirmed: true }),
      );
      if (result.task_id && !result.done) {
        setProgress('インストール中…');
        await poll(result.task_id);
      } else if (result.error) {
        throw new ApiError(500, result.error);
      }
      refresh();
      return 'モデルを選べるようになりました。';
    });
  }

  function remove() {
    const model = props.model;
    if (!admin() || command.busy()) return;
    if (!window.confirm(`${model.label || model.id} のモデルファイルを削除しますか？ チャット一覧からも消えます。`)) return;
    const refresh = props.refresh;
    void command.invoke(async () => {
      await api('/api/llm/local-runtime/delete', json('POST', { model: model.id, confirm: true }));
      refresh();
      return '削除しました。';
    });
  }

  return (
    <Show when={props.model.local_managed} fallback={<span class="muted">—</span>}>
      <div class={css.inl}>
        <Show when={props.screen.user?.role === 'admin'}>
          <Show when={props.model.installable}>
            <button type="button" class="outline" disabled={!admin() || command.busy()} onClick={() => install()}>
              インストール
            </button>
          </Show>
          <Show when={props.model.deletable}>
            <button type="button" class="outline" disabled={!admin() || command.busy()} onClick={() => remove()}>
              削除
            </button>
          </Show>
        </Show>
        <Show when={progress()}><small role="status">{progress()}</small></Show>
        <Result command={command} />
      </div>
    </Show>
  );
}

export default function ModelList(props: { screen: ScreenProps }) {
  let inventoryPolls = 0;
  const [input, setInput] = createSignal('');
  const query = createMemo(() => input().trim().toLowerCase());

  return (
    <>
      <div class={styles.toolbar}>
        <input
          type="search"
          name="model"
          autocomplete="off"
          aria-label="モデルを検索"
          placeholder="提供元・モデル名で検索…"
          value={input()}
          onInput={e => setInput(e.currentTarget.value)}
        />
      </div>
      <Source<CatalogData> path="/api/llm/models" label="モデル一覧" rows={5}>
        {(catalog, refresh) => {
          // First response may precede the filesystem inventory; poll a
          // few times so installed state/buttons settle without a reload.
          if (catalog.local_inventory_pending && inventoryPolls < 12) {
            inventoryPolls++;
            const poll = window.setTimeout(refresh, 2500);
            onCleanup(() => window.clearTimeout(poll));
          }
          const groups = createMemo(() =>
            [...catalog.providers]
              .sort((a, b) => Number(b.id === 'openai_compatible_local') - Number(a.id === 'openai_compatible_local'))
              .map(provider => {
                const matches = [provider.id, providerName(provider.id, provider.label)].some(value =>
                  value.toLowerCase().includes(query()),
                );
                const models = matches
                  ? provider.models
                  : provider.models.filter(model =>
                      [model.id, model.label, model.server_label].some(value => value?.toLowerCase().includes(query())),
                    );
                return { ...provider, matches, models };
              })
              .filter(item => item.matches || item.models.length),
          );

          return (
            <>
              <div class={styles.toolbar}>
                <span class="muted">
                  提供元 {groups().length}件・モデル {groups().reduce((n, item) => n + item.models.length, 0)}件
                </span>
                <Show when={catalog.local_inventory_pending}>
                  <span class="muted">ローカルモデルの状態を確認中…</span>
                </Show>
                <RefreshOnReturn run={() => refresh()} />
              </div>
              <Show
                when={groups().length}
                fallback={<Empty title={query() ? '一致するモデルはありません' : '利用可能なモデルはありません'} />}
              >
                <For each={groups()}>
                  {provider => (
                    <div>
                      <div class={styles.providerHead}>
                        <h4>{providerName(provider.id, provider.label)}</h4>
                        <span class={css.tag}>{provider.models.length}件</span>
                        <Show when={provider.chat_status?.label}>
                          {label => <StatusBadge tone="neutral">{label()}</StatusBadge>}
                        </Show>
                      </div>
                      <Show when={provider.chat_status?.message || provider.availability?.message}>
                        {msg => <p role="status">{msg()}</p>}
                      </Show>
                      <Show
                        when={provider.models.length}
                        fallback={<Empty title="登録されたモデルはありません" />}
                      >
                        <For each={byEngine(provider.id, provider.models)}>
                          {([engine, models]) => (
                            <>
                              <Show when={engine}><h4>{engine}</h4></Show>
                              <Table
                                columns="minmax(0,1.6fr) 7.5rem minmax(0,1fr) minmax(0,0.9fr)"
                                headings={['モデル', 'コンテキスト', '状態', '操作']}
                              >
                                <Chunks items={models} height={44}>
                                  {model => {
                                    const hasRawId = Boolean(model.label && model.label !== model.id);
                                    const hasDetail = hasRawId || Boolean(model.runtime);
                                    return (
                                      <div class={css.tr}>
                                        <div>
                                          <strong>{model.label || model.id}</strong>
                                          <Show when={hasDetail}>
                                            <details class={styles.inlineDetails}>
                                              <summary>詳細</summary>
                                              <div class={styles.inlineDetailsBody}>
                                                <Show when={hasRawId}><span>モデルID: <code>{model.id}</code></span></Show>
                                                <Show when={model.runtime}><span>実行基盤: <code>{model.runtime}</code></span></Show>
                                              </div>
                                            </details>
                                          </Show>
                                        </div>
                                        <span data-l="コンテキスト">
                                          <Show when={model.context_window_tokens} fallback="—">
                                            {size => `${number.format(size())} トークン`}
                                          </Show>
                                        </span>
                                        <span data-l="状態">
                                          <div class={css.inl}>
                                            <Show when={model.id === provider.configured_model}>
                                              <StatusBadge tone="ok">設定中</StatusBadge>
                                            </Show>
                                            <Show
                                              when={provider.id === 'openai_compatible_local'}
                                              fallback={
                                                <Show when={model.installed === true}>
                                                  <StatusBadge tone="ok">導入済み</StatusBadge>
                                                </Show>
                                              }
                                            >
                                              <LocalModelStatus model={model} />
                                            </Show>
                                            <Show when={provider.id !== 'openai_compatible_local' && model.id !== provider.configured_model && model.installed !== true}>
                                              <span class="muted">利用可能</span>
                                            </Show>
                                          </div>
                                        </span>
                                        <span data-l="操作">
                                          <Show when={provider.id === 'openai_compatible_local'} fallback={<span class="muted">—</span>}>
                                            <LocalModelActions screen={props.screen} model={model} refresh={refresh} />
                                          </Show>
                                        </span>
                                      </div>
                                    );
                                  }}
                                </Chunks>
                              </Table>
                            </>
                          )}
                        </For>
                      </Show>
                    </div>
                  )}
                </For>
              </Show>
            </>
          );
        }}
      </Source>
    </>
  );
}
