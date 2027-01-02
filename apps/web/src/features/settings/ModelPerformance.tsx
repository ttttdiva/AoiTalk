import { providerName } from '../localModels';
import { For, Show } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import styles from './settings.module.css';
import css from './page.module.css';
import { Empty, Source, StatusBadge, Table } from './Section';
import { dateTime } from '../../shell/Read';

type PerformanceEntry = {
  provider: string;
  model: string;
  sample_count: number;
  latest: {
    output_tokens?: number | null;
    duration_ms?: number | null;
    ttft_ms?: number | null;
    tokens_per_second?: number | null;
    vram_used_bytes?: number | null;
    vram_scope?: string | null;
    source?: string | null;
    recorded_at?: string | null;
  };
  average: {
    tokens_per_second?: number | null;
    duration_ms?: number | null;
    ttft_ms?: number | null;
    vram_used_bytes?: number | null;
    max_vram_used_bytes?: number | null;
  };
  last_seen_at?: string | null;
};

type PerformanceData = {
  models: PerformanceEntry[];
  retention: { max_samples_per_model: number };
};

const PROVIDER_LABELS: Record<string, string> = {
  openai: 'OpenAI',
  gemini: 'Gemini',
  anthropic: 'Anthropic',
  claude: 'Claude',
  ollama: 'Ollama',
  openrouter: 'OpenRouter',
  'vercel-credits': 'Vercel AI (クレジット)',
  'vercel-gateway': 'Vercel AI Gateway',
  groq: 'Groq',
  deepseek: 'DeepSeek',
  xai: 'xAI',
  opencode: 'OpenCode',
};

const VRAM_SCOPE_LABELS: Record<string, string> = {
  system: 'システム全体',
  process: 'プロセス',
  gpu: 'GPU',
};

const SOURCE_LABELS: Record<string, string> = {
  manual_measurement: '手動実測',
  inference: '通常推論',
};

const perfNumber = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 2 });

function displayProvider(provider: string) {
  return PROVIDER_LABELS[provider] ?? providerName(provider);
}

function perfSeconds(ms: number | null | undefined) {
  return ms == null ? '未記録' : `${perfNumber.format(ms / 1000)} 秒`;
}

function perfSpeed(tps: number | null | undefined) {
  return tps == null ? '未記録' : `${perfNumber.format(tps)} tok/s`;
}

function perfVram(bytes: number | null | undefined) {
  if (bytes == null) return '未記録';
  return `${perfNumber.format(bytes / 1024 ** 3)} GiB`;
}

function scopeLabel(scope: string | null | undefined) {
  if (!scope) return '';
  return VRAM_SCOPE_LABELS[scope] ?? scope;
}

function sourceLabel(source: string | null | undefined) {
  if (!source) return '';
  return SOURCE_LABELS[source] ?? source;
}

// Inference on any model is recorded automatically (generation speed,
// response completion time, TTFT, and VRAM for local models). Detail rows
// are capped per model; averages cover the full history via aggregates.
export default function PerformanceList() {
  return (
    <Source<PerformanceData> path="/api/model-performance" label="モデルベンチマーク" rows={4}>
      {(data, refresh) => (
        <>
          <div class={styles.toolbar}>
            <span class="muted">
              推論するたびに自動記録（明細はモデル別に直近{data.retention.max_samples_per_model}件まで、平均は全期間）
            </span>
            <RefreshOnReturn run={() => refresh()} />
          </div>

          <Show
            when={data.models.length}
            fallback={<Empty title="まだ記録がありません" />}
          >
            <Table
              xl
              headings={['モデル', '提供元', '件数', '生成速度', '応答完了', '初応答 (TTFT)', 'VRAM']}
              columns="minmax(0,1.5fr) minmax(0,0.8fr) 4.5rem repeat(4, minmax(0,1fr))"
            >
              <For each={data.models}>
                {entry => (
                  <div class={css.tr}>
                    <div>
                      <strong>{entry.model}</strong>
                      <div class={css.inl}>
                        <small>{dateTime(entry.last_seen_at)}</small>
                        <Show when={entry.latest.source === 'manual_measurement'}>
                          <StatusBadge tone="neutral">手動実測</StatusBadge>
                        </Show>
                      </div>
                      <details class={styles.inlineDetails}>
                        <summary>詳細</summary>
                        <div class={styles.inlineDetailsBody}>
                          <span>提供元コード: <code>{entry.provider}</code></span>
                          <Show when={entry.latest.source}>
                            <span>記録種別: {sourceLabel(entry.latest.source)}（<code>{entry.latest.source}</code>）</span>
                          </Show>
                          <Show when={entry.latest.output_tokens}>
                            {tokens => <span>最新出力: {tokens()} トークン</span>}
                          </Show>
                          <Show when={entry.latest.vram_scope}>
                            <span>VRAM範囲: {scopeLabel(entry.latest.vram_scope)}（<code>{entry.latest.vram_scope}</code>）</span>
                          </Show>
                        </div>
                      </details>
                    </div>
                    <span data-l="提供元">{displayProvider(entry.provider)}</span>
                    <span data-l="件数">{entry.sample_count}件</span>
                    <span data-l="生成速度" class={styles.metricCell}>
                      <strong>{perfSpeed(entry.latest.tokens_per_second)}</strong>
                      <small>平均 {perfSpeed(entry.average.tokens_per_second)}</small>
                    </span>
                    <span data-l="応答完了" class={styles.metricCell}>
                      <strong>{perfSeconds(entry.latest.duration_ms)}</strong>
                      <small>平均 {perfSeconds(entry.average.duration_ms)}</small>
                    </span>
                    <span data-l="初応答 (TTFT)" class={styles.metricCell}>
                      <strong>{perfSeconds(entry.latest.ttft_ms)}</strong>
                      <small>平均 {perfSeconds(entry.average.ttft_ms)}</small>
                    </span>
                    <span data-l="VRAM" class={styles.metricCell}>
                      <strong>{perfVram(entry.latest.vram_used_bytes)}</strong>
                      <small>
                        平均 {perfVram(entry.average.vram_used_bytes)}
                        <Show when={entry.latest.vram_scope}>（{scopeLabel(entry.latest.vram_scope)}）</Show>
                      </small>
                    </span>
                  </div>
                )}
              </For>
            </Table>
          </Show>
        </>
      )}
    </Source>
  );
}
