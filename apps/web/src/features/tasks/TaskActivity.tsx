import { createSignal, For, Show } from 'solid-js';
import { Icon, type IconName } from '../../Icon';
import { FetchState } from './Controls';
import { useLoad } from './data';
import { duration, pathId, priorities, stamp, statusLabel } from './model';
import { IconButton } from './TaskParts';
import css from './TaskDetail.module.css';

export type ActivityItem = {
  id: string;
  created_at: string;
  activity_type: string;
  username?: string | null;
  display_name?: string | null;
  payload_excerpt?: string | null;
};

type ActivitySummary = {
  icon: IconName;
  text: string;
  detail?: string | undefined;
};

function parsePayload(raw?: string | null): Record<string, unknown> | undefined {
  if (!raw || raw === '{}') return undefined;
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
  } catch { /* 途中で切れたJSONや非JSON */ }
  return undefined;
}

function progressMessage(raw?: string | null): string {
  const text = raw ?? '';
  const parsed = parsePayload(text);
  if (parsed && typeof parsed.message === 'string') return parsed.message.trim();
  const matched = /"message"\s*:\s*"((?:[^"\\]|\\.)*)/.exec(text)?.[1];
  if (matched) return matched.replace(/\\n/g, ' ').replace(/\\"/g, '"').trim();
  return '';
}

const fieldLabels: Record<string, string> = {
  title: 'タイトル',
  description: '説明',
  start_at: 'Start Date',
  end_at: 'Due Date',
  all_day: '終日',
  estimated_hours: '見積工数',
  project_id: 'プロジェクト',
  parent_task_id: '親タスク',
  assignee_ids: '担当者',
  tag_ids: 'タグ',
  reminder_offsets: 'リマインダー',
  notifications_enabled: '通知設定',
  auto_close_on_due: 'Due Dateで自動完了',
  recurrence_rrule: '繰り返し',
  recurrence_timezone: '繰り返し',
  task_metadata: '詳細設定',
  metadata: '詳細設定',
};

function formatUpdateParts(payload: Record<string, unknown>): string[] {
  const parts: string[] = [];
  if (typeof payload.status === 'string' && payload.status) {
    const next = statusLabel(payload.status);
    if (typeof payload.previous_status === 'string' && payload.previous_status) {
      parts.push(`ステータスを ${statusLabel(payload.previous_status)} → ${next}`);
    } else {
      parts.push(`ステータスを ${next} に変更`);
    }
  }
  if (typeof payload.priority === 'string' && payload.priority) {
    parts.push(`優先度を ${priorities[payload.priority] ?? payload.priority} に変更`);
  }
  if (payload.estimated_hours !== undefined && payload.estimated_hours !== null && payload.estimated_hours !== '') {
    parts.push(`見積工数を ${payload.estimated_hours} 時間に変更`);
  }
  if (typeof payload.closed_incomplete_subtask_count === 'number' && payload.closed_incomplete_subtask_count > 0) {
    parts.push(`未完了サブタスク ${payload.closed_incomplete_subtask_count} 件も完了`);
  }
  const touched = new Set<string>();
  for (const key of Object.keys(payload)) {
    if (['status', 'previous_status', 'priority', 'estimated_hours', 'closed_incomplete_subtask_count', 'source', 'occurrence_id'].includes(key)) continue;
    const label = fieldLabels[key];
    if (label) touched.add(label);
  }
  if (touched.size > 0) {
    parts.push([...touched].join('・') + 'を更新');
  }
  return parts;
}

export function describeActivity(item: Pick<ActivityItem, 'activity_type' | 'payload_excerpt'>): ActivitySummary {
  const payload = parsePayload(item.payload_excerpt);
  switch (item.activity_type) {
    case 'task_created': {
      const st = typeof payload?.status === 'string' && payload.status !== 'open' && payload.status !== 'todo'
        ? `（${statusLabel(payload.status)}）` : '';
      return { icon: 'add', text: 'タスクを作成' + st };
    }
    case 'task_updated': {
      const parts = payload ? formatUpdateParts(payload) : [];
      return { icon: 'edit', text: parts.length ? parts.join('、') : 'タスクを更新' };
    }
    case 'task_deleted':
      return { icon: 'remove', text: 'タスクを削除' };
    case 'task_restored':
      return { icon: 'reload', text: 'タスクを復元' };
    case 'closed_by_parent': {
      const prev = typeof payload?.previous_status === 'string' && payload.previous_status
        ? `（${statusLabel(payload.previous_status)} → 完了）` : '';
      return { icon: 'check', text: '親タスクに合わせて完了' + prev };
    }
    case 'comment_added': {
      const content = typeof payload?.content === 'string' ? payload.content.trim() : '';
      const snippet = content.length > 80 ? content.slice(0, 77) + '…' : content;
      return { icon: 'conversations', text: 'コメントを投稿', detail: snippet || undefined };
    }
    case 'timer_started':
      return { icon: 'time', text: '時間計測を開始' };
    case 'timer_stopped':
      return { icon: 'time', text: '時間計測を停止' };
    case 'timer_stopped_auto':
      return { icon: 'time', text: '時間計測を自動停止' };
    case 'time_logged': {
      let detail: string | undefined;
      if (typeof payload?.started_at === 'string' && typeof payload?.ended_at === 'string') {
        const ms = Date.parse(payload.ended_at) - Date.parse(payload.started_at);
        if (Number.isFinite(ms) && ms > 0) detail = duration(ms / 1000);
      }
      return { icon: 'time', text: '作業時間を記録', detail };
    }
    case 'occurrence_updated': {
      const parts = payload ? formatUpdateParts(payload) : [];
      return { icon: 'calendar', text: parts.length ? '予定の' + parts.join('、') : '予定を更新' };
    }
    case 'occurrence_cancelled':
      return { icon: 'calendar', text: '予定を削除' };
    case 'task_auto_closed_on_due':
      return { icon: 'check', text: 'Due Dateで自動完了' };
    case 'occurrence_auto_closed_on_due':
      return { icon: 'check', text: 'Due Dateで予定を自動完了' };
    case 'job_progress': {
      const msg = progressMessage(item.payload_excerpt);
      return { icon: 'jobs', text: '進捗を記録', detail: msg || undefined };
    }
    default:
      return { icon: 'history', text: '変更' };
  }
}

export function TaskActivity(props: { id: string; active: boolean }) {
  const [offset, setOffset] = createSignal(0);
  const data = useLoad<{ items: ActivityItem[]; has_more: boolean }>(() => props.active
    ? '/api/tasks/' + pathId(props.id) + '?section=activities&limit=30&offset=' + offset() : '');

  return <>
    <FetchState query={data}/>
    <Show when={data.data()}>{page => <>
      <Show when={page().items.length} fallback={<p class={css.emptyHint}>なし</p>}>
        <ol class={css.timeline}>
          <For each={page().items}>{item => {
            const summary = describeActivity(item);
            const actor = item.display_name || item.username || '';
            return <li class={css.timelineItem}>
              <span class={css.timelineMarker} aria-hidden="true"><Icon name={summary.icon}/></span>
              <div class={css.timelineBody}>
                <div class={css.timelineText}>
                  <Show when={actor}><span class={css.timelineActor}>{actor}</span></Show>
                  <span>{summary.text}</span>
                </div>
                <Show when={summary.detail}><p class={css.timelineDetail}>{summary.detail}</p></Show>
                <time class={css.timelineTime}>{stamp(item.created_at)}</time>
              </div>
            </li>;
          }}</For>
        </ol>
      </Show>
      <Show when={offset() > 0 || page().has_more}>
        <div class={css.timelinePager}>
          <Show when={offset() > 0}>
            <IconButton icon="chevronLeft" label="新しい履歴" title="新しい履歴"
              onClick={() => setOffset(n => Math.max(0, n - 30))}/>
          </Show>
          <Show when={page().has_more}>
            <IconButton icon="chevronRight" label="古い履歴" title="古い履歴"
              onClick={() => setOffset(n => n + 30)}/>
          </Show>
        </div>
      </Show>
    </>}</Show>
  </>;
}
