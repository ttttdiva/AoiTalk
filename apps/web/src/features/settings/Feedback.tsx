import { createMemo, createSignal, For, Show } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import type { components } from '../../openapi';
import { api, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import css from './page.module.css';
import { Chunks, Empty, Source, StatusBadge, Table } from './Section';
import { Sources, useSources } from './source';
import s from './settings.module.css';

const categories: Record<string, string> = {
  incorrect: '不正確',
  incomplete: '不完全',
  slow: '遅い',
  auto_failure: '自動記録',
  other: 'その他',
};
const filters = [['all', 'すべて'], ['manual', '手動'], ['auto', '自動記録']] as const;

type FeedbackList = components['schemas']['FeedbackListResponse'];
const path = (include: boolean) => '/api/feedback?include_resolved=' + include;

export default function Feedback(props: { screen: ScreenProps }) {
  const sources = useSources();
  const [include, setInclude] = createSignal(false);
  const [filter, setFilter] = createSignal<string>('all');

  const [selected, setSelected] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  async function resolve(id: string, list: FeedbackList) {
    if (!props.screen.online || props.screen.user?.role !== 'admin' || busy()) return;
    setBusy(true);
    setError('');
    try {
      const result = await api<components['schemas']['FeedbackResolveResponse']>(
        '/api/feedback/' + encodeURIComponent(id) + '/resolve',
        { method: 'POST' },
      );
      if (!result.success) throw new Error();
      // Remove the action immediately, including while the canonical audit fields reload.
      sources.invalidate(path(!include()));
      const source = sources.get<FeedbackList>(path(include()));
      const feedback = list.feedback.filter(item => item.id !== id);
      source.patch({ ...list, feedback, count: feedback.length });
      source.refresh();
    } catch {
      setError('解決済みにできませんでした。再読み込みして状態を確認してください。');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Sources value={sources}>
      <Source<FeedbackList> path={path(include())} label="フィードバック" rows={4}>
        {(result, refresh) => {
          const entries = createMemo(() =>
            result.feedback.filter(item =>
              filter() === 'all' || (filter() === 'auto') === (item.category === 'auto_failure'),
            ),
          );
          return (
            <>
              <div class={s.toolbar}>
                <For each={filters}>
                  {([key, title]) => (
                    <button
                      type="button"
                      aria-pressed={filter() === key ? 'true' : 'false'}
                      onClick={() => { setFilter(key); }}
                    >
                      {title}
                    </button>
                  )}
                </For>
                <label class={s.check}>
                  <input
                    type="checkbox"
                    disabled={busy()}
                    checked={include()}
                    onChange={e => { setInclude(e.currentTarget.checked); }}
                  />
                  <span>解決済みも含める</span>
                </label>
                <RefreshOnReturn blocked={busy()} run={() => refresh()} />
                <small>{entries().length}件</small>
              </div>
              <Show when={error()}><p role="alert">{error()}</p></Show>
              <Show
                when={entries().length}
                fallback={<Empty title="フィードバックはありません" />}
              >
                <Table columns="9rem 7rem minmax(0,1fr) 9rem" headings={['日時', '種類', '内容', '状態']}>
                  <Chunks items={entries()}>
                    {entry => {
                      const raw = entry.comment || entry.message;
                      let title = raw;
                      let source = entry.user_input;
                      let trace = '';
                      let details = '';
                      try {
                        const parsed = JSON.parse(raw);
                        if (entry.category === 'auto_failure' && typeof parsed?.error_message === 'string') {
                          title = [parsed.error_type, parsed.error_message].filter(Boolean).join(': ');
                          source = [parsed.source, parsed.operation].filter(Boolean).join(' / ');
                          trace = parsed.stack_trace || parsed.traceback || parsed.stack || '';
                          const fields = Object.entries(parsed).filter(([key]) =>
                            !['error_type', 'error_message', 'source', 'operation', 'stack_trace', 'traceback', 'stack'].includes(key),
                          );
                          if (fields.length) details = JSON.stringify(Object.fromEntries(fields), null, 2);
                        }
                      } catch {
                        /* 手動投稿は原文を表示 */
                      }
                      const hasMeta = Boolean(entry.character || details || !categories[entry.category]);
                      return (
                        <div class={css.tr}>
                          <span data-l="日時">{dateTime(entry.timestamp)}</span>
                          <span data-l="種類">
                            <StatusBadge tone={entry.category === 'auto_failure' ? 'warn' : 'neutral'}>
                              {categories[entry.category] || entry.category}
                            </StatusBadge>
                          </span>
                          <div data-l="内容">
                            <strong>{title}</strong>
                            <Show when={source}><br /><small>{source}</small></Show>
                            <Show when={entry.comment && entry.message !== raw}><p>{entry.message}</p></Show>
                            <Show when={entry.user_input && source !== entry.user_input}><p>{entry.user_input}</p></Show>
                            <Show when={hasMeta}>
                              <details class={s.inlineDetails}>
                                <summary>詳細</summary>
                                <div class={s.inlineDetailsBody}>
                                  <Show when={entry.character}><span>キャラクター識別子: <code>{entry.character}</code></span></Show>
                                  <Show when={!categories[entry.category]}><span>種類コード: <code>{entry.category}</code></span></Show>
                                  <Show when={details}><pre>{details}</pre></Show>
                                </div>
                              </details>
                            </Show>
                            <Show when={trace}>
                              <div class={s.inlineDetails}>
                                <button
                                  type="button"
                                  class="outline"
                                  aria-expanded={selected() === entry.id ? 'true' : 'false'}
                                  onClick={() => setSelected(id => (id === entry.id ? '' : entry.id))}
                                >
                                  スタックトレース
                                </button>
                                <Show when={selected() === entry.id}><pre>{trace}</pre></Show>
                              </div>
                            </Show>
                          </div>
                          <span data-l="状態">
                            <Show
                              when={!entry.resolved}
                              fallback={<StatusBadge tone="ok">解決済み {dateTime(entry.resolved_at)}</StatusBadge>}
                            >
                              <button
                                type="button"
                                class="outline"
                                disabled={busy() || !props.screen.online}
                                onClick={() => void resolve(entry.id, result)}
                              >
                                解決済みにする
                              </button>
                            </Show>
                          </span>
                        </div>
                      );
                    }}
                  </Chunks>
                </Table>
              </Show>
            </>
          );
        }}
      </Source>
    </Sources>
  );
}
