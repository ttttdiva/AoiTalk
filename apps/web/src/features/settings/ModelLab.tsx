import { createMemo, createSignal, Match, Show, Switch } from 'solid-js';
import { Icon } from '../../Icon';
import { api, json, message, type ScreenProps } from '../../platform';
import {
  cleanCharacterLabel,
  docsStateLabel,
  fmtMetric,
  modelDisplayName,
  type ActiveRun,
  type RunSummary,
} from '../model-lab/types';
import { useLoad } from './source';
import styles from './ModelLab.module.css';

/** 設定画面には専用モデルラボへの入口と直近結果の要約だけを置く。 */
export default function ModelLab(props: { screen: ScreenProps }) {
  const [runs, setRuns] = createSignal<RunSummary[]>([]);
  const [active, setActive] = createSignal<ActiveRun | null>(null);
  const [loading, setLoading] = createSignal(true);
  const [loadError, setLoadError] = createSignal('');
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const [recording, setRecording] = createSignal('');

  const latest = createMemo(() => runs().find(row => row.status === 'completed') ?? runs()[0]);

  async function loadSummary(signal?: AbortSignal) {
    const init = signal ? { signal } : {};
    setLoading(true);
    setLoadError('');
    try {
      const [history, current] = await Promise.all([
        api<{ runs: RunSummary[] }>('/api/model-lab/runs', init),
        api<{ run: ActiveRun | null }>('/api/model-lab/active', init),
      ]);
      if (signal?.aborted) return;
      setRuns(history.runs ?? []);
      setActive(current.run);
    } catch (reason) {
      if (!signal?.aborted) setLoadError(message(reason));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }

  useLoad(signal => loadSummary(signal));

  async function recordAgain(runId: string) {
    if (recording()) return;
    setRecording(runId);
    setError('');
    try {
      await api('/api/model-lab/runs/' + encodeURIComponent(runId) + '/record', json('POST', {}));
      setNotice('Docsへ記録しました。');
      await loadSummary();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setRecording('');
    }
  }

  return (
    <div class={styles.entry}>
      <div class={styles.entryHead}>
        <div class={styles.actions}>
          <button
            type="button"
            class={['primary', styles.primaryAction]}
            onClick={() => props.screen.navigate('model-lab')}
          >
            モデルラボを開く
            <Icon name="arrow" />
          </button>
          <button
            type="button"
            class="outline"
            onClick={() => props.screen.navigate('model-lab', 'result')}
          >
            実行結果
          </button>
          <button
            type="button"
            class="outline"
            onClick={() => props.screen.navigate('model-lab', 'compare')}
          >
            モデル比較
          </button>
        </div>
      </div>

      <Show when={error()}>
        <p role="alert">{error()}</p>
      </Show>
      <Show when={notice()}>
        <p role="status" class={styles.notice}>
          {notice()}
        </p>
      </Show>

      <Switch>
        <Match when={loading()}>
          <p role="status" class="muted">
            直近の計測を読み込み中…
          </p>
        </Match>
        <Match when={loadError()}>
          <div class={styles.summaryRow}>
            <p role="alert">{loadError()}</p>
            <button type="button" class="outline" onClick={() => void loadSummary()}>
              再試行
            </button>
          </div>
        </Match>
        <Match when={active()?.status === 'running'}>
          <section aria-label="実行中の試験" class={styles.summaryRow}>
            <span>
              実行中: <strong>{active()!.suite_label}</strong>（{active()!.model_label}）
            </span>
            <button
              type="button"
              class="outline"
              onClick={() => props.screen.navigate('model-lab')}
            >
              進捗を見る
            </button>
          </section>
        </Match>
        <Match when={latest()}>
          {run => (
            <section aria-label="最新の結果" class={styles.summaryRow}>
              <div class={styles.latestMeta}>
                <strong>{modelDisplayName(run(), runs())}</strong>
                <span>
                  {run().suite_label ?? '試験'}
                  <Show when={run().character_label}>
                    {' '}
                    ・ {cleanCharacterLabel(run().character_label)}
                  </Show>
                  {' '}・ {fmtMetric(run().tokens_per_second, 1, ' tok/s')}
                  <Show when={run().vram_gb != null}>
                    {' '}
                    ・ VRAM {fmtMetric(run().vram_gb, 1, ' GB')}
                  </Show>
                  {' '}・ {docsStateLabel(run())}
                </span>
              </div>
              <div class={styles.actions}>
                <Show when={run().docs_error}>
                  <button
                    type="button"
                    class="outline"
                    disabled={!!recording() || !props.screen.online}
                    onClick={() => void recordAgain(run().run_id)}
                  >
                    Docsへ記録し直す
                  </button>
                </Show>
                <button
                  type="button"
                  class="outline"
                  onClick={() => props.screen.navigate('model-lab', 'result', run().run_id)}
                >
                  結果を見る
                </button>
              </div>
            </section>
          )}
        </Match>
      </Switch>
    </div>
  );
}
