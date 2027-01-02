import { ApiError } from '../../../platform';
import type { Automation, Schema } from '../../operations/domain';
import { record } from '../../operations/protocol';

export type Input = Schema['AutomationInput'];
type Schedule = Schema['ScheduleTrigger'];
type Event = Schema['EventTrigger'];
type SupportedEvent = Exclude<Event['event_type'], 'external.event'>;
type Mode = Schedule['mode'];
type Method = 'ai' | 'registered_script' | 'jev_decision' | 'jev_browser';

export const modes: Record<Mode, string> = {
  once: '一度だけ', interval: '一定間隔', daily: '毎日', weekly: '毎週', monthly: '毎月', cron: 'Cron',
};
export const weekdays = ['月', '火', '水', '木', '金', '土', '日'] as const;
export const events: Record<SupportedEvent, string> = {
  'chat.message': '会話にメッセージが届いた時',
  'card.started': 'チャットの開始時',
  'card.completed': 'チャットの完了時',
  'card.failed': 'チャットの失敗時',
  'task.changed': 'タスクの変更時',
  'project.changed': 'プロジェクトの変更時',
};
export const filters: Record<SupportedEvent, string[]> = {
  'chat.message': ['conversation_id', 'message_id'],
  'card.started': ['card_id', 'status'],
  'card.completed': ['card_id', 'status'],
  'card.failed': ['card_id', 'status'],
  'task.changed': ['task_id', 'activity_type'],
  'project.changed': ['project_id', 'change'],
};
export const filterTitles: Record<string, string> = {
  conversation_id: '会話 ID', message_id: 'メッセージ ID', card_id: '仕事の ID', status: '状態',
  task_id: 'タスク ID', activity_type: '操作の種類', project_id: 'プロジェクト ID', change: '変更内容',
};
export const methods: Record<Method, string> = {
  ai: 'AIへの指示', registered_script: '登録スクリプト', jev_decision: '選択肢による判定', jev_browser: '専用ブラウザ',
};
export type StepDraft = {
  method: Method;
  instruction: string;
  parameters: string;
};

export type Draft = Omit<Input, 'trigger' | 'steps'> & {
  kind: 'schedule' | 'event';
  mode: Mode;
  timezone: string;
  time: string;
  at: string;
  interval: string;
  days: number[];
  monthDay: string;
  cron: string;
  start: string;
  end: string;
  event: SupportedEvent;
  filters: Record<string, string>;
  semantic: string;
  steps: StepDraft[];
};

/** 60 / 1440 minute multiples read as hours / days; other values keep minutes. */
export function intervalText(minutes?: number | null) {
  const value = Number(minutes);
  if (!Number.isInteger(value) || value < 1) return '';
  if (value % 1440 === 0) return value / 1440 + '日ごと';
  if (value % 60 === 0) return value / 60 + '時間ごと';
  return value + '分ごと';
}

function moment(at: string | null | undefined, timeZone: string) {
  const ms = Date.parse(at ?? '');
  if (!at || !Number.isFinite(ms)) return at ?? '';
  try {
    return new Intl.DateTimeFormat('ja-JP', {
      timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    }).format(ms);
  } catch { return at; }
}

const wall = (ms: number, timeZone: string) => {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
    timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).formatToParts(ms).map(part => [part.type, part.value]));
  return parts.year!.padStart(4, '0') + '-' + parts.month + '-' + parts.day + 'T' + parts.hour + ':' + parts.minute;
};
/** 保存されている日時を、そのタイムゾーンの時計の表示（日時の入力欄の形）にする。 */
export function localAt(at: string | null | undefined, timeZone: string | undefined) {
  const ms = Date.parse(at ?? '');
  if (!Number.isFinite(ms)) return '';
  try { return wall(ms, timeZone || localZone()); } catch { return ''; }
}
/** そのタイムゾーンの時計の日時を、時差つきの日時にする。 */
export function zoned(local: string, timeZone: string) {
  const base = /^\d{4}-\d\d-\d\dT\d\d:\d\d$/u.test(local) ? Date.parse(local + ':00Z') : NaN;
  if (!Number.isFinite(base)) return '';
  let ms = base;
  for (let i = 0; i < 2; i++) ms += base - Date.parse(wall(ms, timeZone) + ':00Z');
  const offset = Math.round((base - ms) / 60000), size = Math.abs(offset);
  return local + ':00' + (offset < 0 ? '-' : '+') + String(Math.floor(size / 60)).padStart(2, '0') + ':' + String(size % 60).padStart(2, '0');
}

export function localZone() { return Intl.DateTimeFormat().resolvedOptions().timeZone; }

/** The time zone is shown only when it differs from this browser's zone. */
export function scheduleText(t: Input['trigger'], zone = localZone()) {
  if (t.kind === 'task') return 'タスクの変更' + (t.task_id ? ' · ' + t.task_id : '');
  if (t.kind === 'event') return t.event_type === 'external.event' ? '外部イベント' : events[t.event_type];
  const details = {
    once: modes.once + ' ' + moment(t.at, t.timezone),
    daily: modes.daily + ' ' + t.time,
    interval: intervalText(t.interval_minutes) || modes.interval,
    weekly: modes.weekly + ' ' + (t.weekdays ?? []).map(d => weekdays[d]).join('・') + ' ' + t.time,
    monthly: modes.monthly + ' ' + (t.month_day === -1 ? '末日' : t.month_day + '日') + ' ' + t.time,
    cron: modes.cron + ' ' + t.cron,
  };
  const window = t.window_start && t.window_end ? t.window_start + '〜' + t.window_end + 'のみ' : '';
  // An interval without a time window does not depend on the zone.
  return [details[t.mode], window, t.timezone !== zone && (t.mode !== 'interval' || window) ? t.timezone : '']
    .filter(Boolean).join(' · ');
}

function problem(text: string): never { throw new ApiError(422, text); }

export function editableAutomation(value: Automation) {
  return !value.system_key && value.trigger.kind !== 'task' &&
    (value.trigger.kind !== 'event' || value.trigger.event_type !== 'external.event') &&
    value.steps?.every(step => step.kind === 'ai' || (!!step.procedure && Object.hasOwn(methods, step.procedure))) !== false;
}

/** Build a detached copy. Ignore no opaque trigger: unsupported system definitions stay read-only. */
export function draftOf(value?: Automation): Draft {
  if (value && !editableAutomation(value)) problem('この自動化は専用の設定画面から管理してください。');
  const t = value?.trigger;
  const schedule = t?.kind === 'schedule' ? t : undefined;
  const event = t?.kind === 'event' ? t : undefined;
  return {
    name: value?.name ?? '', goal: value?.goal ?? '', enabled: value?.enabled ?? true,
    execution_mode: value?.execution_mode ?? 'direct', agent_id: value?.agent_id ?? null,
    project_id: value?.project_id ?? null,
    missed_policy: value?.missed_policy ?? 'skip', overlap_policy: value?.overlap_policy ?? 'skip',
    notify: value?.notify ?? 'failure', kind: event ? 'event' : 'schedule',
    mode: schedule?.mode ?? 'daily', timezone: schedule?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    time: schedule?.time ?? '09:00', at: localAt(schedule?.at, schedule?.timezone), interval: String(schedule?.interval_minutes ?? 60),
    days: schedule?.weekdays ?? [0], monthDay: String(schedule?.month_day ?? 1), cron: schedule?.cron ?? '',
    start: schedule?.window_start ?? '', end: schedule?.window_end ?? '',
    event: event?.event_type && event.event_type !== 'external.event' ? event.event_type : 'chat.message',
    filters: { ...event?.filters }, semantic: event?.semantic_condition ?? '',
    steps: (value?.steps ?? []).map(item => ({
      method: item.kind === 'ai' ? 'ai' : item.procedure as Method,
      instruction: item.instruction ?? '',
      parameters: JSON.stringify(item.parameters ?? {}, null, 2),
    })),
  };
}

export function newStep(method: Method = 'ai'): StepDraft {
  const examples = {
    ai: {}, registered_script: { script_id: '', input: {} },
    jev_browser: { goal: '', start_url: '', completion_text: '' },
    jev_decision: { questions: {}, input: {} },
  };
  return { method, instruction: '', parameters: JSON.stringify(examples[method], null, 2) };
}

export function triggerFrom(f: Draft): Input['trigger'] {
  if (f.kind === 'event') {
    const accepted = filters[f.event].flatMap(name => {
      const value = f.filters[name]?.trim();
      return value ? [[name, value]] : [];
    });
    return {
      kind: 'event', event_type: f.event, filters: Object.fromEntries(accepted),
      semantic_condition: f.semantic.trim() || null,
    };
  }
  const spec: Schedule = { kind: 'schedule', mode: f.mode, timezone: f.timezone.trim() };
  if (!spec.timezone) problem('タイムゾーンを入力してください。');
  try { new Intl.DateTimeFormat('ja-JP', { timeZone: spec.timezone }); } catch { problem('タイムゾーンを確認してください。'); }
  if (Boolean(f.start) !== Boolean(f.end)) problem('実行時間帯の開始と終了を両方入力してください。');
  if (f.start && f.end) { spec.window_start = f.start; spec.window_end = f.end; }
  switch (f.mode) {
    case 'once':
      spec.at = zoned(f.at, spec.timezone) || problem('実行日時を入力してください。');
      break;
    case 'interval':
      spec.interval_minutes = Number(f.interval);
      if (!Number.isInteger(spec.interval_minutes) || spec.interval_minutes < 1 || spec.interval_minutes > 525600) problem('間隔は1〜525600分で指定してください。');
      break;
    case 'weekly':
      if (!f.days.length) problem('曜日を選択してください。');
      spec.weekdays = [...new Set(f.days)].sort((a, b) => a - b);
      spec.time = f.time;
      break;
    case 'monthly':
      spec.month_day = Number(f.monthDay);
      if (!Number.isInteger(spec.month_day) || (spec.month_day !== -1 && (spec.month_day < 1 || spec.month_day > 31))) problem('日付を選択してください。');
      spec.time = f.time;
      break;
    case 'daily':
      spec.time = f.time;
      break;
    case 'cron':
      spec.cron = f.cron.trim();
      if (spec.cron.split(/\s+/u).length !== 5) problem('Cronは分・時・日・月・曜日の5項目を指定してください。');
      break;
  }
  return spec;
}

export function payload(f: Draft, admin: boolean): Input {
  if (!f.name.trim() || !f.goal.trim()) problem('名前と作業内容を入力してください。');
  const steps = f.execution_mode !== 'direct' ? [] : f.steps.map((step, i): Schema['AutomationStep'] => {
    if (step.method === 'ai') {
      if (!step.instruction.trim()) problem((i + 1) + '番目の指示を入力してください。');
      return { kind: 'ai', instruction: step.instruction };
    }
    if (step.method === 'registered_script' && !admin) problem('登録スクリプトは管理者専用です。');
    let parameters: unknown;
    try { parameters = JSON.parse(step.parameters); } catch { problem((i + 1) + '番目の設定をJSONで入力してください。'); }
    if (!record(parameters)) problem('手順の設定にはJSONオブジェクトを指定してください。');
    return { kind: 'procedure', procedure: step.method, parameters, instruction: '' };
  });
  return {
    name: f.name.trim(), goal: f.goal, enabled: f.enabled, execution_mode: f.execution_mode,
    agent_id: f.agent_id ?? null, project_id: f.project_id ?? null,
    missed_policy: f.missed_policy, overlap_policy: f.overlap_policy, notify: f.execution_mode === 'direct' ? f.notify : 'none',
    trigger: triggerFrom(f), steps,
  };
}
