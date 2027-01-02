import { createMemo, For, type Component } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { localProvider } from '../localModels';
// edition:personal begin personal
import type { ActiveRun } from '../model-lab/types';
// edition:personal end personal
import { dateTime } from '../../shell/Read';
import { Row } from './Section';
import { useSource } from './source';
import { visibleSections } from './sections';
import { size, total, type TrashView } from './Trash';
import css from './page.module.css';
import styles from './settings.module.css';

/**
 * 管理と記録の入口。各行は 名前・直近の要約・「開く」。
 * 要約は軽い既存APIだけで作り、取得できない時は短く表示して入口は残す。
 * 重い一覧（モデルラボの全試験JSON読込など）は取らない。
 */

function SummaryText(props: { text: string }) {
  return (
    <span class={styles.entrySummary} title={props.text || undefined}>
      {props.text}
    </span>
  );
}

function sourceState<T>(
  source: ReturnType<typeof useSource<T>>,
  format: (data: T) => string,
): string {
  const data = source.data();
  if (data !== undefined) return format(data);
  if (source.failure()) return '取得できませんでした';
  return source.refreshing() ? '確認中…' : '';
}

function LastLoginSummary() {
  // 成功したログインだけを1件。履歴画面が使う limit=100 の一覧は取らない。
  const source = useSource<{ logs?: { created_at?: string }[]; total_count?: number }>(
    '/api/auth/login-history?limit=1&action=login&success=true',
  );
  const text = () => sourceState(source, data => {
    const first = data.logs?.[0];
    if (first?.created_at) return `最終ログイン ${dateTime(first.created_at)}`;
    if (Array.isArray(data.logs) && data.logs.length === 0) return 'ログイン記録なし';
    return '取得できませんでした';
  });
  return <SummaryText text={text()} />;
}

function UserCountSummary() {
  // total_count だけ欲しいので limit=1。
  const source = useSource<{ total_count?: number }>('/api/users?limit=1&offset=0&include_inactive=false');
  const text = () => sourceState(source, data =>
    typeof data.total_count === 'number' ? `利用者 ${data.total_count}人` : '取得できませんでした');
  return <SummaryText text={text()} />;
}

function FeedbackSummary() {
  // 件数専用APIは無いため、未解決の有無だけを limit=1 で軽量判定する。
  const source = useSource<{ count?: number }>('/api/feedback?include_resolved=false&limit=1');
  const text = () => sourceState(source, data =>
    typeof data.count === 'number' ? (data.count > 0 ? '未解決あり' : '未解決なし') : '取得できませんでした');
  return <SummaryText text={text()} />;
}

function LocalModelsSummary() {
  const source = useSource<{ providers?: { id: string; models: { installed?: boolean | null }[] }[] }>('/api/llm/models');
  const text = () => sourceState(source, data => {
    const local = data.providers?.find(provider => provider.id === localProvider);
    if (!local) return 'ローカルモデル未設定';
    const installed = local.models.filter(model => model.installed === true).length;
    return `導入済みモデル ${installed}件`;
  });
  return <SummaryText text={text()} />;
}

function PerformanceSummary() {
  const source = useSource<{ models?: unknown[] }>('/api/model-performance');
  const text = () => sourceState(source, data => {
    if (!Array.isArray(data.models)) return '取得できませんでした';
    return data.models.length ? `実測記録 ${data.models.length}モデル` : '実測記録なし';
  });
  return <SummaryText text={text()} />;
}

function LifecycleSummary() {
  const source = useSource<{ settings?: { job_team?: { model_lifecycle?: { rows?: unknown[] } } } }>(
    '/api/settings?section=models',
  );
  const text = () => sourceState(source, data => {
    const rows = data.settings?.job_team?.model_lifecycle?.rows;
    if (!Array.isArray(rows)) return '取得できませんでした';
    return rows.length ? `採用記録 ${rows.length}件` : '採用記録なし';
  });
  return <SummaryText text={text()} />;
}

// edition:personal begin personal
function LabRunSummary() {
  // 実行中の試験だけ軽く取得する（終了済み試験の全件一覧は重いので取らない）。
  const source = useSource<{ run: ActiveRun | null }>('/api/model-lab/active');
  const text = () => sourceState(source, data => {
    const run = data.run;
    if (!run) return '実行中の試験はありません';
    const name = run.model_label || run.suite_label;
    return name ? `実行中: ${name}` : '試験を実行中';
  });
  return <SummaryText text={text()} />;
}

// edition:personal end personal

function CliSessionsSummary() {
  const source = useSource<{ enabled?: boolean; available?: boolean }>('/api/cli-sessions/status');
  const text = () => sourceState(source, data => {
    if (data.enabled === false) return '無効';
    return data.available ? '利用可能' : '利用不可';
  });
  return <SummaryText text={text()} />;
}

function TrashSummary() {
  const source = useSource<TrashView>('/api/aoidots/trash');
  const text = () => sourceState(source, data => data.entries.length ? `${data.entries.length}件　${size(total(data))}` : '空です');
  return <SummaryText text={text()} />;
}

const summaries: Record<string, Component> = {
  // edition:personal begin personal
  'model-lab': LabRunSummary,
  // edition:personal end personal
  'model-performance': PerformanceSummary,
  'models': LocalModelsSummary,
  'lifecycle': LifecycleSummary,
  'users': UserCountSummary,
  'cli': CliSessionsSummary,
  'trash': TrashSummary,
  'feedback': FeedbackSummary,
  'history': LastLoginSummary,
};

export default function ManagementEntries(props: { screen: ScreenProps }) {
  const entries = createMemo(() => visibleSections(props.screen).filter(item =>
    item.parentPage === 'tools' && item.kind !== 'section'));
  return (
    <div class={css.rows}>
      <For each={entries()}>{entry => {
        const Summary = summaries[entry.key];
        return (
          <Row label={entry.title}>
            <div class={styles.entryControl}>
              <button
                type="button"
                class="outline"
                aria-label={entry.title + 'を開く'}
                onClick={() => entry.kind === 'link'
                  ? props.screen.navigate(entry.key, 'run')
                  : props.screen.navigate('settings', entry.key)}
              >
                開く
              </button>
              {Summary ? <Summary /> : <SummaryText text="" />}
            </div>
          </Row>
        );
      }}</For>
    </div>
  );
}
