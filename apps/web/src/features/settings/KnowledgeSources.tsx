import { createEffect, createSignal, For, Show, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { createAutosave } from './autosave';
import css from './page.module.css';
import { Disclosure, Empty, MoreMenu, Row, ServiceState, Source, StatusBadge, Switch, Table } from './Section';

type KnowledgeSource = {
  id: string;
  name: string;
  source_type: string;
  status: string;
  document_count: number;
  chunk_count: number;
  last_synced_at?: string;
};
type Hit = {
  source: KnowledgeSource;
  document: { path: string; title?: string };
  chunk: { heading_path?: string[]; text: string };
  score: number;
  url?: string;
};
type Settings = { settings: { search?: { knowledge_enabled?: boolean }; knowledge?: { enabled?: boolean } } };

const statusLabels: Record<string, string> = {
  created: '未同期',
  syncing: '同期中',
  synced: '同期済み',
  error: '要確認',
};
const sourceTypeLabels: Record<string, string> = {
  project_workspace: 'プロジェクト作業領域',
  growi: 'GROWI（社内Wiki）',
  local: 'ローカル資料',
};
const listPath = '/api/knowledge/sources';

const sourceTypeLabel = (type: string) => sourceTypeLabels[type] ?? 'その他の資料';
const statusLabel = (status: string) => statusLabels[status] ?? '状態確認中';
const statusTone = (status: string): 'ok' | 'warn' | 'error' | 'neutral' =>
  status === 'synced' ? 'ok' : status === 'error' ? 'error' : status === 'syncing' ? 'warn' : 'neutral';

function KnowledgeToggle(props: { screen: ScreenProps; initial: boolean }) {
  let saved = untrack(() => props.initial);
  let wanted = saved;
  const [enabled, setEnabled] = createSignal(saved);
  const save = createAutosave(async () => {
    const value = wanted;
    try {
      const response = await api<{ success: boolean }>(
        '/api/settings',
        json('PATCH', { key: 'search.knowledge_enabled', value, persist: true }),
      );
      if (!response.success) {
        throw new ApiError(502, '会話でナレッジ検索を使用する設定の保存結果を確認できませんでした。');
      }
      saved = value;
    } catch (reason) {
      setEnabled(saved);
      const detail = message(reason);
      const status = reason instanceof ApiError ? reason.status : 0;
      throw new ApiError(status, detail.includes('ナレッジ検索') ? detail : `ナレッジ検索の設定を保存できませんでした。${detail}`);
    }
  }, undefined, () => {
    const value = wanted;
    return { label: '会話でのナレッジ検索', value, restore() { wanted = value; setEnabled(value); } };
  });

  return (
    <div class={css.rows}>
      <Row
        label="会話で参照資料を検索"
        save={save}
        setting="会話でナレッジ検索を使用する 会話で使う"
      >
        <Switch
          label="会話でナレッジ検索を使用する"
          checked={enabled()}
          disabled={!props.screen.online || save.blocked()}
          onChange={value => {
            wanted = value;
            setEnabled(value);
            queueMicrotask(() => save.change(true));
          }}
        />
        <StatusBadge tone={enabled() ? 'ok' : 'neutral'}>{enabled() ? '有効' : '無効'}</StatusBadge>
        <Show when={save.error()}>
          <button type="button" class="outline" disabled={!props.screen.online} onClick={() => save.retry()}>
            再試行
          </button>
          <span role="alert" class={css.sr}>{save.error()}</span>
        </Show>
      </Row>
    </div>
  );
}

function CountSync(props: { sources: KnowledgeSource[]; onChange: (counts: { total: number; growi: number }) => void }) {
  createEffect(
    () => props.sources,
    list => {
      props.onChange({
        total: list.length,
        growi: list.filter(item => item.source_type === 'growi').length,
      });
    },
  );
  return null;
}

export default function KnowledgeSources(props: { screen: ScreenProps }) {
  const [revision, refresh] = createSignal(0);
  const [busy, setBusy] = createSignal(false);
  const [notice, setNotice] = createSignal('');
  const [error, setError] = createSignal('');
  const [retryAction, setRetryAction] = createSignal<(() => void) | undefined>();
  const [counts, setCounts] = createSignal<{ total: number; growi: number }>();
  const [query, setQuery] = createSignal('');
  const [result, setResult] = createSignal<{ project: string | undefined; query: string; hits: Hit[] }>();
  let name!: HTMLInputElement;
  let base!: HTMLInputElement;
  let token!: HTMLInputElement;
  const disabled = () => busy() || !props.screen.online;

  async function run(target: string, action: () => Promise<string>, retry?: () => void) {
    if (disabled()) return;
    setBusy(true);
    setNotice('');
    setError('');
    setRetryAction(undefined);
    try {
      setNotice(await action());
    } catch (reason) {
      const detail = message(reason);
      setError(detail.includes(target) ? detail : `${target}に失敗しました。${detail}`);
      setRetryAction(() => retry);
    } finally {
      setBusy(false);
    }
  }

  function reload() {
    refresh(n => n + 1);
    setResult(undefined);
  }

  function registerWorkspace() {
    const projectId = props.screen.projectId;
    if (!projectId) return;
    const workspaceName = props.screen.projectName
      ? `${props.screen.projectName}の作業領域`
      : '選択中のプロジェクトの作業領域';
    void run(
      `${workspaceName}の登録`,
      async () => {
        await api(listPath, json('POST', {
          name: workspaceName,
          project_id: projectId,
          source_type: 'project_workspace',
          write_policy: 'propose_patch',
          auto_sync: true,
        }));
        reload();
        return `${workspaceName}を登録しました。`;
      },
      () => registerWorkspace(),
    );
  }

  function manage(source: KnowledgeSource, action: 'delete' | 'organize' | 'sync') {
    if (action === 'delete' && !window.confirm(`「${source.name}」のナレッジソース登録を削除しますか？`)) return;
    const target = action === 'delete'
      ? `「${source.name}」の削除`
      : action === 'sync'
        ? `「${source.name}」の同期`
        : `「${source.name}」の整備候補作成`;
    void run(
      target,
      async () => {
        const url = listPath + '/' + encodeURIComponent(source.id);
        if (action === 'delete') await api(url, { method: 'DELETE' });
        else if (action === 'sync') await api(url + '/sync', { method: 'POST' });
        else {
          const data = await api<{ suggestion_count: number }>(url + '/organize', json('POST', { dry_run: false }));
          reload();
          return `「${source.name}」の整備候補を${data.suggestion_count}件作成しました。`;
        }
        reload();
        return action === 'sync' ? `「${source.name}」を同期しました。` : `「${source.name}」の登録を削除しました。`;
      },
      action === 'delete' ? undefined : () => manage(source, action),
    );
  }

  function connect(test: boolean) {
    if (!base.reportValidity() || !token.reportValidity()) return;
    const payload = { base_url: base.value.trim(), api_token: token.value.trim() };
    const displayName = name.value.trim() || '社内Wiki (GROWI)';
    const target = test ? 'GROWIへの接続テスト' : `「${displayName}」の登録`;
    void run(
      target,
      async () => {
        if (test) {
          const status = await api<{ ok: boolean }>(listPath + '/growi/test', json('POST', payload));
          if (!status.ok) throw new ApiError(502, 'GROWIへの接続を確認できませんでした。URLとAPIトークンを確認してください。');
          return 'GROWIへの接続を確認しました。';
        }
        await api(listPath, json('POST', { ...payload, name: displayName, source_type: 'growi', auto_sync: true }));
        token.value = '';
        name.value = '';
        base.value = '';
        reload();
        return `「${displayName}」を登録しました。`;
      },
      () => connect(test),
    );
  }

  function search() {
    const text = query().trim();
    const project = props.screen.projectId;
    if (!text || disabled()) return;
    setResult(undefined);
    void run(
      'ナレッジの試験検索',
      async () => {
        const data = await api<{ results: Hit[] }>('/api/knowledge/search', json('POST', { query: text, project_id: project, top_k: 5 }));
        setResult({ query: text, project, hits: data.results });
        return '';
      },
      () => search(),
    );
  }

  const searchSummary = () => {
    const cur = counts();
    if (!cur) return '未確認';
    return cur.total > 0 ? `登録済み ${cur.total}件` : '未登録';
  };
  const growiSummary = () => {
    const cur = counts();
    if (!cur) return '未確認';
    return cur.growi > 0 ? `GROWI ${cur.growi}件を登録済み` : '未登録';
  };

  return (
    <div>
      <Show when={props.screen.user?.role === 'admin'}>
        <Source<Settings> path="/api/settings?section=preferences" label="ナレッジ検索の設定" rows={1}>{data => {
          const initial = () => data.settings.search?.knowledge_enabled ?? data.settings.knowledge?.enabled;
          return (
            <Show when={typeof initial() === 'boolean'}>
              <KnowledgeToggle screen={props.screen} initial={initial() as boolean} />
            </Show>
          );
        }}</Source>
      </Show>

      <Show when={error()}>
        <p role="alert" class={css.sourceError}>
          <span>{error()}</span>
          <Show when={retryAction()}>
            <button type="button" class="outline" disabled={disabled()} onClick={() => retryAction()?.()}>
              再試行
            </button>
          </Show>
        </p>
      </Show>
      <Show when={busy() || notice()}><p role="status">{busy() ? '処理中…' : notice()}</p></Show>

      <Source<{ sources: KnowledgeSource[] }> path={listPath} label="参照資料一覧" reload={revision()} rows={2}>{data => {
        const syncedCount = () => data.sources.filter(item => item.status === 'synced').length;
        const errorCount = () => data.sources.filter(item => item.status === 'error').length;
        return (
          <>
            <CountSync sources={data.sources} onChange={setCounts} />
            <div class={css.rows}>
              <ServiceState
                name="登録済みの参照資料"
                status={data.sources.length ? `${data.sources.length}件（同期済み ${syncedCount()}件）` : '未登録'}
                tone={errorCount() > 0 ? 'warn' : syncedCount() > 0 ? 'ok' : 'neutral'}
                error={errorCount() > 0 ? `要確認の資料 ${errorCount()}件` : undefined}
                actionLabel="一覧の取得を再試行"
                onAction={reload}
                actionDisabled={busy()}
                setting="登録済みの参照資料"
              />
              <Show when={data.sources.length > 0}>
                <Row
                  label="プロジェクト作業領域"
                  setting="プロジェクト作業領域を登録"
                >
                  <button
                    type="button"
                    class="outline"
                    disabled={disabled() || !props.screen.projectId}
                    onClick={registerWorkspace}
                  >
                    {props.screen.projectName || '選択中のプロジェクト'}を登録
                  </button>
                </Row>
              </Show>
            </div>
            <Show
              when={data.sources.length > 0}
              fallback={
                <Empty
                  title="参照資料がありません"
                  action={
                    <button
                      type="button"
                      class="outline"
                      disabled={disabled() || !props.screen.projectId}
                      onClick={registerWorkspace}
                    >
                      {props.screen.projectName || '選択中のプロジェクト'}を登録
                    </button>
                  }
                />
              }
            >
              <Table xl headings={['名前', '種類', '文書数', '状態', '', '']} columns="minmax(0,1fr) 10rem 8.5rem 10rem 4.5rem 32px">
                <For each={data.sources}>{source => (
                  <div class={css.tr}>
                    <strong>{source.name}</strong>
                    <span>{sourceTypeLabel(source.source_type)}</span>
                    <span data-l="文書数">
                      {source.document_count}件
                      <Show when={source.chunk_count > 0}>
                        <small class="muted">（検索単位 {source.chunk_count}）</small>
                      </Show>
                    </span>
                    <span>
                      <StatusBadge tone={statusTone(source.status)}>
                        {statusLabel(source.status)}
                      </StatusBadge>
                      <Show when={source.last_synced_at}>
                        <small>{dateTime(source.last_synced_at)}</small>
                      </Show>
                    </span>
                    <button
                      type="button"
                      class="outline"
                      disabled={disabled() || source.status === 'syncing'}
                      onClick={() => manage(source, 'sync')}
                    >
                      同期
                    </button>
                    <MoreMenu label={source.name + 'の操作'}>
                      <button type="button" disabled={disabled()} onClick={() => manage(source, 'organize')}>整備候補を作成</button>
                      <button type="button" disabled={disabled()} onClick={() => manage(source, 'delete')}>削除</button>
                    </MoreMenu>
                  </div>
                )}</For>
              </Table>
            </Show>
          </>
        );
      }}</Source>

      <Disclosure title="参照資料の検索を試す" summary={searchSummary()} setting="ナレッジを検索 検索">
        <form
          class={css.rows}
          onKeyDown={e => {
            if (e.key === 'Enter' && e.repeat && !e.isComposing && e.keyCode !== 229) e.preventDefault();
          }}
          onSubmit={e => { e.preventDefault(); search(); }}
        >
          <Row label="検索キーワード">
            <input
              type="search"
              name="knowledge-search"
              aria-label="ナレッジを検索"
              placeholder="文書、見出し、固有名詞を検索"
              value={query()}
              onInput={e => setQuery(e.currentTarget.value)}
            />
            <button type="submit" class="primary" disabled={!query().trim() || disabled()}>検索</button>
          </Row>
        </form>
        <Show when={result()?.query === query().trim() && result()?.project === props.screen.projectId && result()}>{current => (
          <Show
            when={current().hits.length > 0}
            fallback={<Empty title="一致する文書はありません" />}
          >
            <div class={css.rows}>
              <For each={current().hits}>{hit => {
                const heading = hit.chunk.heading_path?.filter(Boolean).join(' / ');
                return (
                  <div class={css.cell}>
                    <strong>{hit.document.title || hit.document.path}</strong>
                    <small>
                      {[hit.source.name, heading, `一致度 ${hit.score.toFixed(2)}`].filter(Boolean).join(' ・ ')}
                    </small>
                    <p>{hit.chunk.text}</p>
                    <Show when={hit.url && /^https?:\/\//i.test(hit.url)}>
                      <a target="_blank" rel="noopener noreferrer" href={hit.url}>原文を開く</a>
                    </Show>
                  </div>
                );
              }}</For>
            </div>
          </Show>
        )}</Show>
      </Disclosure>

      <Disclosure title="GROWI（社内Wiki）を追加" summary={growiSummary()} setting="GROWI 追加 URL APIトークン">
        <div class={css.rows}>
          <Row label="表示名"><input disabled={busy()} aria-label="GROWIの名前" ref={name} placeholder="社内Wiki (GROWI)" /></Row>
          <Row label="GROWIのURL"><input disabled={busy()} aria-label="GROWIのURL" ref={base} type="url" required placeholder="https://…" /></Row>
          <Row label="APIトークン"><input disabled={busy()} aria-label="GROWI APIトークン" ref={token} type="password" required pattern=".*\S.*" autocomplete="off" placeholder="APIトークン" /></Row>
          <Row label="登録">
            <button type="button" class="outline" disabled={disabled()} onClick={() => connect(true)}>接続テスト</button>
            <button type="button" class="primary" disabled={disabled()} onClick={() => connect(false)}>登録して同期</button>
          </Row>
        </div>
      </Disclosure>
    </div>
  );
}
