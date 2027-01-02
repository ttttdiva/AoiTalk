import type { ScreenProps, WorkspaceUser } from '../../platform';

export interface Person {
  id?: string;
  user_id?: string;
  username?: string | null;
  display_name?: string | null;
}
export interface Member {
  user_id: string;
  role: string;
  permissions: Record<string, boolean> | null;
  user?: Person;
}
export interface Project {
  updated_at?: string|null;
  id: string;
  name: string;
  description?: string | null;
  owner_id: string;
  slug?: string;
  space_id?: string | null;
  aliases?: string[];
  allow_join_requests?: boolean;
  is_completed: boolean;
  deleted_at?: string | null;
  is_participating?: boolean;
  can_manage_settings?: boolean;
  color?: string|null;
  metadata?: {color?:string|null;purpose?:string|null;focus_task_id?:string|null};
  membership?: Member | null;
  knowledge_node_id?: string | null;
  storage_used_mb?: number;
  storage_quota_mb?: number;
}
export interface Space { id: string; name: string; can_write: boolean; color?: string|null }
export interface Tag { id: string; name: string; color?:string|null }
export interface Schedule {
  start_at: string | null;
  end_at: string | null;
  all_day: boolean;
}
export interface Occurrence extends Schedule {
  tags?:Tag[];
  project_color?:string|null|undefined;
  id: string;
  task_id: string;
  title: string;
  project_id: string;
  project_name: string;
  original_start_at?: string | null;
  source_kind: string;
  is_generated: boolean;
  task_updated_at?: string;
  docsNodeId?:string;
  updated_at?: string;
  status: string;
}
export interface TimeEntry {
  id: string;
  task_id: string;
  task_title: string;
  project_name: string;
  project_id: string;
  user_id: string;
  display_name: string | null;
  username: string | null;
  started_at: string;
  ended_at: string | null;
  duration_seconds: number | null;
  note: string | null;
}
export interface Task extends Schedule {
  project_color?:string|null;
  id: string;
  title: string;
  status: string;
  effective_status?: string;
  priority: string;
  project_id: string;
  project_name: string;
  updated_at: string;
  parent_task_id?: string | null;
  parent_task_title?: string | null;
  has_recurrence?: boolean;
  description_excerpt?: string;
  tracked_seconds?: number;
  effective_start_at?: string | null;
  effective_end_at?: string | null;
  effective_all_day?: boolean;
  active_time_entry?: TimeEntry | null;
  assignees?: Person[];
  tags?: Tag[];
  recurrence?: {
    next_occurrence_at?: string | null;
    current_occurrence_start_at?: string | null;
    current_occurrence_end_at?: string | null;
  } | null;
}
export interface TaskDetail extends Task {
  description: string | null;
  estimated_hours: number | null;
  recurrence_rule?: {
    rrule: string;
    timezone: string;
    skip_weekend: boolean;
    skip_holiday: boolean;
    skip_mode: string;
  } | null;
  notifications_enabled: boolean;
  reminder_offsets: number[];
  auto_close_on_due: boolean;
  knowledge_node_id?: string | null;
  comments: (Person & {id: string; content: string; created_at: string})[];
  subtasks: Task[];
  time_entries: TimeEntry[];
  occurrences: Occurrence[];
  active_time_entry: TimeEntry | null;
}
export interface Workspace extends ScreenProps {
  projects: Project[];
  refreshProjects: () => void;
}
export interface TaskDraft {
  projectId: string;
  parent?: Task;
  day?: string;
  interval?: {start:string;end:string};
}
export const statuses: Record<string,string> = {
  open: 'オープン', in_progress: '進行中', blocked: '保留要因あり',
  on_hold: '保留中', review: 'レビュー中', closed: '完了', cancelled: 'キャンセル',
};
export const priorities: Record<string,string> = {
  low: '低', medium: '通常', high: '高', urgent: '緊急', none: 'なし',
};
export const reminderPresets = [[5,'5分前'],[15,'15分前'],[30,'30分前'],[60,'1時間前'],[1440,'1日前']] as const;
export function canonicalStatus(status: string) {
  return status === 'todo' ? 'open' : status;
}
export function statusLabel(status: string) {
  const key = canonicalStatus(status);
  return key === 'waiting_next_occurrence' ? '次回待ち' : statuses[key] ?? key;
}
export function person(p: Person) {
  return p.display_name || p.username || '名前未設定';
}

const permissions = ['read', 'write', 'delete', 'manage_settings', 'manage_members'] as const;
export function owner(p: Project | undefined, user: WorkspaceUser | undefined) {
  return !!p && !!user?.id && (user.role === 'admin' || p.owner_id === user.id);
}
// The UI can suppress an unavailable command. Every operation still needs a
// fresh server-side decision, including ones submitted from a stale dialog.
export function allowed(p: Project | undefined, user: WorkspaceUser | undefined,
                        permission: typeof permissions[number] = 'write') {
  if (owner(p, user)) return true;
  if (!p?.membership || !user?.id || p.membership.user_id !== user.id) return false;
  const acl = p.membership.permissions;
  return !!acl && Object.entries(acl).every(([key, value]) =>
    permissions.some(k => k === key) && typeof value === 'boolean') && acl[permission] === true;
}
export function writable(ctx: Workspace, id: string) {
  return allowed(ctx.projects.find(p => p.id === id), ctx.user);
}
export function defaultTaskProject(ctx: Workspace, scope: string) {
  const available = ctx.projects.filter(p => !p.is_completed && p.is_participating !== false &&
    (!scope || scope === p.id || scope === 'space:' + p.space_id) && writable(ctx, p.id));
  return available.find(p => p.id === ctx.projectId) ?? available[0];
}
export function scopeQuery(scope: string) {
  const params = new URLSearchParams();
  if (scope.startsWith('space:')) params.set('space_id', scope.slice(6));
  else if (scope) params.set('project_id', scope);
  return params;
}
export function pathId(id: string) {
  if (!id || id === '.' || id === '..' || /[/\\]/.test(id) || id.includes('\0')) throw new Error('invalid id');
  return encodeURIComponent(id);
}
export const pad = (n: number) => String(n).padStart(2, '0');
export const localDay = (dt = new Date()) =>
  `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`;
export const localTime = (dt: Date) => `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
export function validDay(day?: string): day is string {
  return !!day && /^\d{4}-\d\d-\d\d$/.test(day) && localDay(new Date(day + 'T12:00')) === day;
}
export function addDays(day: string, count: number) {
  const dt = new Date(day + 'T12:00');
  dt.setDate(dt.getDate() + count);
  return localDay(dt);
}
export function monday(day: string) {
  return addDays(day, -((new Date(day + 'T12:00').getDay() + 6) % 7));
}
export function shiftMonth(day: string, count: number) {
  const dt = new Date(day + 'T12:00');
  const last = new Date(dt.getFullYear(), dt.getMonth() + count + 1, 0);
  dt.setMonth(dt.getMonth() + count, Math.min(dt.getDate(), last.getDate()));
  return localDay(dt);
}
export function monthStart(day: string) { return day.slice(0, 7) + '-01'; }
export function weekday(day: string) {
  return '日月火水木金土'.charAt(new Date(day + 'T12:00').getDay());
}
const naiveIsoDateTime = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
export function stamp(value?: string | null) {
  if (!value) return '';
  const trimmed = value.trim();
  const normalized = naiveIsoDateTime.test(trimmed) ? trimmed.replace(' ', 'T') + 'Z' : trimmed;
  const date = new Date(normalized);
  return Number.isNaN(date.getTime()) ? '' : scheduleDisplay(`${localDay(date)} ${localTime(date)}`, false);
}
// Schedules are wall times. Timer stamps instead identify an instant and
// carry an offset. Parsing a calendar day as UTC shifts it in some locales.
export function scheduleStamp(value?: string | null, allDay = false) {
  return value?.slice(0, allDay ? 10 : 16).replace('T', ' ') ?? '';
}
export function scheduleDisplay(value?: string | null, allDay = false) {
  const raw = scheduleStamp(value, allDay);
  return raw ? raw.slice(0, 10).replaceAll('-', '/') + raw.slice(10) : '';
}
export function schedule(row: Schedule) {
  const from = scheduleDisplay(row.start_at, row.all_day);
  let to = scheduleDisplay(row.end_at, row.all_day);
  if (!from) return to && 'Due Date ' + to;
  if (!to || from === to) return from;
  if (!row.all_day && from.slice(0, 10) === to.slice(0, 10)) to = to.slice(11);
  return from + ' 〜 ' + to;
}
export function duration(seconds: number) {
  const value = Math.max(0, Math.floor(seconds));
  return `${Math.floor(value / 3600)}:${pad(Math.floor(value / 60) % 60)}:${pad(value % 60)}`;
}
export function singleAppointment(task: Task): Occurrence | null {
  if (task.recurrence || !(task.start_at || task.end_at)) return null;
  return {
    id: task.id, task_id: task.id, title: task.title, project_id: task.project_id,
    project_name: task.project_name, project_color:task.project_color, tags:task.tags??[], start_at: task.start_at, end_at: task.end_at,
    status: task.status, all_day: task.all_day, source_kind: 'task',
    is_generated: false, task_updated_at: task.updated_at,
  };
}
export function occursOn(row: Occurrence, day: string) {
  if (row.source_kind === 'recurrence_skip') return false;
  const start = row.start_at?.slice(0, 10) || row.end_at?.slice(0, 10);
  const end = row.end_at?.slice(0, 10) || start;
  if (!start || !end || day < start || day > end) return false;
  return row.all_day || start === day || end !== day || row.end_at?.slice(11,19) !== '00:00:00';
}
export function field(data: FormData, name: string) {
  return String(data.get(name) ?? '').trim();
}
export const today = () => localDay();

export function resourceColor(value:string|null|undefined) {
  return value && /^#[0-9a-f]{6}$/i.test(value) ? value : undefined;
}
