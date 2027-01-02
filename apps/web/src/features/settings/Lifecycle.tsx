import { Choice } from '../../Choice';
import { SingleDateField } from '../../DateField';
import { untrack, createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { Chunks, Empty, Source, Table } from './Section';
import { createAutosave } from './autosave';
import css from './page.module.css';
import styles from './settings.module.css';

interface Reading {
  kind: string;
  measured_on: string | null;
  metrics: string;
  conditions: string;
  source: string;
}
interface Adoption {
  label: string;
  tags: string[];
  usage: string;
  status: string;
  reason: string;
  introduced_on: string | null;
  last_evaluated_on: string | null;
  measurements: Reading[];
  updated_at: string;
}
interface Model {
  id: string;
  label: string;
  executor: string;
  model: string;
  effective_status: string;
  default_reason: string;
  active_uses: string[];
  record: Adoption | null;
  history: Adoption[];
  history_count: number;
}
interface Option { id: string; label: string }
interface LifecycleView {
  rows: Model[];
  statuses: Option[];
  measurement_kinds: Option[];
}

const EXECUTOR_LABELS: Record<string, string> = {
  local_llm: 'ローカルLLM',
  decision: '判断モデル',
  openai: 'OpenAI',
  gemini: 'Gemini',
  gemini_web: 'Gemini Web',
  anthropic: 'Anthropic',
  claude_code: 'Claude Code',
  claude_duet: 'Claude Duet',
  antigravity: 'Antigravity',
  opencode_free: 'OpenCode 無料枠',
  sakana_code: 'Sakana Code',
  sakana_web: 'Sakana Web',
  dola: 'Dola',
  cue: 'Cue',
  pickle: 'Pickle',
  pool: 'プール経路',
};

const executorLabel = (key?: string) => (key ? (EXECUTOR_LABELS[key] ?? key) : '');
const optionLabel = (options: Option[], key: string) => options.find(option => option.id === key)?.label || key;

function saveIndicator(state: string, hasError: boolean) {
  if (hasError) return '!';
  if (state === '保存中' || state === '再試行中') return '…';
  if (state === '✓') return '✓';
  return '';
}

function Lifecycle(props: { view: LifecycleView; screen: ScreenProps; refresh: () => void }) {
  const [query, setQuery] = createSignal('');
  const [filter, setFilter] = createSignal('');
  const models = untrack(() => props.view.rows).map(row => {
    let version = row.record?.updated_at || null;
    const [draft, setDraft] = createSignal({
      label: row.record?.label || '',
      status: row.effective_status,
      usage: row.record?.usage || '',
      reason: row.record?.reason || row.default_reason || '',
      tags: row.record?.tags ?? [],
      introduced_on: row.record?.introduced_on ?? null,
      last_evaluated_on: row.record?.last_evaluated_on ?? null,
      measurements: row.record?.measurements ?? [],
    });
    const snapshot = () => ({ ...draft(), tags: draft().tags.map(t => t?.trim()).filter(Boolean) });
    // Filter against the committed record so a keystroke cannot unmount its focused row.
    const [saved, setSaved] = createSignal(untrack(snapshot));
    const save = createAutosave(async () => {
      const record = snapshot();
      if (JSON.stringify(record) === JSON.stringify(saved())) return;
      if (!props.screen.online || props.screen.user?.role !== 'admin') throw new ApiError(403, '変更できません。');
      if (record.measurements.some(entry => !entry.metrics.trim())) throw new ApiError(400, '測定値を入力してください。');
      const value = { model_id: row.id, record, expected_updated_at: version };
      const result = await api<{ success: boolean; record: Adoption }>(
        '/api/settings',
        json('PATCH', { key: 'agent_jobs.model_lifecycle', persist: true, value }),
      );
      if (!result.success || !result.record?.updated_at) throw new ApiError(502, '保存した管理情報を確認できません。');
      version = result.record.updated_at;
      setSaved(record);
    }, undefined, () => {
      const staticValue = snapshot();
      return {
        label: row.label + 'の採用記録', value: staticValue,
        display: optionLabel(props.view.statuses, staticValue.status),
        restore() { setDraft(staticValue); },
      };
    });
    function patch(changes: Partial<ReturnType<typeof draft>>) {
      setDraft(old => ({ ...old, ...changes }));
    }
    function measure(i: number, change: Partial<Reading>) {
      patch({ measurements: draft().measurements.map((item, index) => (index === i ? { ...item, ...change } : item)) });
    }
    return { row, draft, saved, patch, save, measure };
  });

  const [selected, select] = createSignal(() => props.screen.route.sub);
  createEffect(() => props.screen.route.sub, id => { if (id) select(id); });

  const rows = createMemo(() =>
    models.filter(({ row, saved }) =>
      (!filter() || saved().status === filter()) &&
      [row.label, row.model, row.executor, executorLabel(row.executor), saved().usage, saved().label, ...saved().tags]
        .some(field => field?.toLowerCase().includes(query().trim().toLowerCase())),
    ),
  );

  return (
    <>
      <div class={styles.toolbar}>
        <input
          type="search"
          aria-label="採用記録を検索"
          placeholder="モデル名・用途・タグ…"
          value={query()}
          onInput={e => setQuery(e.currentTarget.value)}
        />
        <Choice
          label="採用状態"
          value={filter()}
          onChange={setFilter}
          options={[{ value: '', label: 'すべての状態' }, ...props.view.statuses.map(entry => ({ value: entry.id, label: entry.label }))]}
        />
        <RefreshOnReturn run={() => props.refresh()} />
      </div>

      <Show
        when={rows().length}
        fallback={<Empty title="一致する採用記録がありません" />}
      >
        <Table
          xl
          columns="minmax(0,1.2fr) 7.5rem minmax(0,1fr) minmax(0,1.3fr) 8.5rem 8.5rem 4rem 32px"
          headings={['モデル', '採用状態', '用途', '採否理由', '導入日', '最終評価日', '測定', '']}
        >
          <Chunks items={rows()}>
            {({ row, draft, patch, save }) => {
              const subtitle = [executorLabel(row.executor), ...row.active_uses].filter(Boolean).join(' ・ ');
              const events = {
                onCompositionStart: () => save.onCompositionStart(),
                onCompositionEnd: () => save.onCompositionEnd(),
                onBlur: () => save.onBlur(),
                onFocusOut: () => save.onBlur(),
              };
              const mark = () => saveIndicator(save.state(), Boolean(save.error()));
              return (
                <div class={css.tr} data-sub={row.id}>
                  <div>
                    <div class={css.inl}>
                      <button type="button" onClick={() => select(row.id)}>{draft().label || row.label}</button>
                      <Show when={mark()}>
                        <span
                          class={css.st}
                          data-state={save.error() ? 'error' : save.state() === '✓' ? 'ok' : 'busy'}
                          title={save.error()}
                        >
                          {mark()}
                        </span>
                      </Show>
                    </div>
                    <Show when={subtitle}><small>{subtitle}</small></Show>
                    <Show when={save.error()}><p role="alert">{save.error()}</p></Show>
                  </div>
                  <span class={css.f} data-l="採用状態">
                    <select
                      aria-label="採用状態"
                      value={draft().status}
                      onChange={e => { patch({ status: e.currentTarget.value }); save.change(true); }}
                    >
                      <For each={props.view.statuses}>
                        {entry => <option value={entry.id} selected={entry.id === draft().status}>{entry.label}</option>}
                      </For>
                    </select>
                  </span>
                  <span class={css.f} data-l="用途">
                    <textarea class={styles.recordText} rows={1}
                      {...events}
                      aria-label="用途"
                      maxlength={200}
                      value={draft().usage}
                      onInput={e => { patch({ usage: e.currentTarget.value }); save.change(); }}
                    />
                  </span>
                  <span class={css.f} data-l="採否理由">
                    <textarea class={styles.recordText} rows={1}
                      {...events}
                      aria-label="採否理由"
                      maxlength={300}
                      value={draft().reason}
                      onInput={e => { patch({ reason: e.currentTarget.value }); save.change(); }}
                    />
                  </span>
                  <span class={css.f} data-l="導入日">
                    <SingleDateField
                      label="導入日"
                      value={draft().introduced_on ?? ''}
                      onChange={v => { patch({ introduced_on: v || null }); save.change(true); }}
                    />
                  </span>
                  <span class={css.f} data-l="最終評価日">
                    <SingleDateField
                      label="最終評価日"
                      value={draft().last_evaluated_on ?? ''}
                      onChange={v => { patch({ last_evaluated_on: v || null }); save.change(true); }}
                    />
                  </span>
                  <span data-l="測定">{draft().measurements.length}件</span>
                    <button type="button" onClick={() => select(row.id)}>測定条件を編集</button>
                </div>
              );
            }}
          </Chunks>
        </Table>
      </Show>

      <h4>選択中の記録</h4>
      <Show
        keyed
        when={models.find(item => item.row.id === selected())}
        fallback={<Empty title="モデルが選択されていません" />}
      >
        {({ row, draft, patch, save, measure }) => {
          const events = {
            onCompositionStart: () => save.onCompositionStart(),
            onCompositionEnd: () => save.onCompositionEnd(),
            onBlur: () => save.onBlur(),
            onFocusOut: () => save.onBlur(),
          };
          return (
            <div class={styles.form}>
              <div>
                <strong>{draft().label || row.label}</strong>
                <details class={styles.inlineDetails}>
                  <summary>詳細（内部識別子）</summary>
                  <div class={styles.inlineDetailsBody}>
                    <span>記録ID: <code>{row.id}</code></span>
                    <Show when={row.executor}>
                      <span>経路: {executorLabel(row.executor)}（<code>{row.executor}</code>）</span>
                    </Show>
                    <Show when={row.model}><span>モデルID: <code>{row.model}</code></span></Show>
                  </div>
                </details>
              </div>
              <label>
                表示名
                <input
                  {...events}
                  maxlength={120}
                  value={draft().label}
                  onInput={e => { patch({ label: e.currentTarget.value }); save.change(); }}
                />
              </label>
              <h4>用途タグ</h4>
              <div class={css.inl}>
                <For each={[0, 1, 2, 3, 4, 5, 6, 7]}>
                  {i => (
                    <input
                      {...events}
                      maxlength={24}
                      aria-label={`タグ${i + 1}`}
                      value={draft().tags[i] ?? ''}
                      onInput={e => {
                        const tags = [...draft().tags];
                        tags[i] = e.currentTarget.value;
                        patch({ tags });
                        save.change();
                      }}
                    />
                  )}
                </For>
              </div>
              <For each={draft().measurements} keyed={false}>
                {(item, index) => (
                  <div class={styles.form}>
                    <h4>測定記録 {index + 1}</h4>
                    <label>
                      記録の種類
                      <select
                        value={item().kind}
                        onChange={e => { measure(index, { kind: e.currentTarget.value }); save.change(true); }}
                      >
                        <For each={props.view.measurement_kinds}>
                          {kind => <option value={kind.id} selected={kind.id === item().kind}>{kind.label}</option>}
                        </For>
                      </select>
                    </label>
                    <label>
                      測定日
                      <SingleDateField
                        label="測定日"
                        value={item().measured_on ?? ''}
                        onChange={v => { measure(index, { measured_on: v || null }); save.change(true); }}
                      />
                    </label>
                    <For each={['metrics', 'conditions', 'source'] as const}>
                      {key => (
                        <label>
                          {{ metrics: '測定値', conditions: '条件', source: '出典' }[key]}
                          <input
                            {...events}
                            maxlength={400}
                            value={item()[key]}
                            onInput={e => { measure(index, { [key]: e.currentTarget.value }); save.change(); }}
                          />
                        </label>
                      )}
                    </For>
                  </div>
                )}
              </For>
              <button
                type="button"
                class="outline"
                disabled={draft().measurements.length >= 12}
                onClick={() => patch({
                  measurements: [
                    ...draft().measurements,
                    { kind: 'measured', measured_on: null, metrics: '', conditions: '', source: '' },
                  ],
                })}
              >
                測定記録を追加
              </button>
              <div class={styles.group}>
                <h4>過去の記録（全{row.history_count}件中 {row.history.length}件）</h4>
                <Show
                  when={row.history.length}
                  fallback={<Empty title="過去の記録はありません" />}
                >
                  <For each={row.history}>
                    {version => (
                      <div class={styles.row}>
                        <div>
                          <strong>{dateTime(version.updated_at)}　{optionLabel(props.view.statuses, version.status)}</strong>
                          <Show when={version.usage}><p>{version.usage}</p></Show>
                          <Show when={version.reason}><p>{version.reason}</p></Show>
                          <For each={version.measurements}>
                            {reading => <p>{reading.metrics}　{reading.conditions}　{reading.source}</p>}
                          </For>
                        </div>
                      </div>
                    )}
                  </For>
                </Show>
              </div>
            </div>
          );
        }}
      </Show>
    </>
  );
}

export default function LifecyclePage(props: { screen: ScreenProps }) {
  return (
    <Source<{ settings: { job_team?: { model_lifecycle?: LifecycleView } } }>
      path="/api/settings?section=models"
      label="採用・評価の記録"
      rows={5}
    >
      {(data, refresh) => (
        <Show
          when={data.settings?.job_team?.model_lifecycle}
          fallback={<Empty title="管理情報を取得できません" />}
        >
          {view => <Lifecycle view={view()} screen={props.screen} refresh={refresh} />}
        </Show>
      )}
    </Source>
  );
}
