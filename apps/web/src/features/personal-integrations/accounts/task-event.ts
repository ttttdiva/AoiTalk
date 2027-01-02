import type { TaskDetail } from '../../tasks/model';

type Details = Pick<TaskDetail,'title'|'description'|'project_name'|'all_day'|'start_at'|'end_at'|'reminder_offsets'|'recurrence_rule'>;

function wallTime(raw:string|null) {
  if (!raw) return;
  const parts = /^(\d{4}-\d\d-\d\d)(?:T(\d\d:\d\d)(?::(\d\d)(?:\.\d+)?)?)?(?:Z|[+-]\d\d:\d\d)?$/.exec(raw);
  if (!parts) return;
  // Project schedules store wall times. UTC here provides calendar arithmetic
  // without shifting a local date when the browser is in another time zone.
  const stamp = parts[1] + 'T' + (parts[2] ?? '00:00') + ':' + (parts[3] ?? '00');
  const instant = Date.parse(stamp + 'Z');
  if (!Number.isFinite(instant) || new Date(instant).toISOString().slice(0,19) !== stamp) return;
  return instant;
}

export function eventTemplate(task:Details, includeDetails:boolean) {
  const start = wallTime(task.start_at ?? task.end_at);
  const end = wallTime(task.end_at);
  if (!task.title.trim() || start === undefined || (task.end_at && end === undefined)) return;
  function stamp(time:number) {
    return new Date(time).toISOString().slice(0,task.all_day ? 10 : 19).replace(/[:-]/g,'');
  }
  const first = stamp(start);
  // Google's all-day end is exclusive, including a single-day due date.
  const last = end !== undefined && stamp(end) > first ? stamp(end) : stamp(start + (task.all_day ? 86_400_000 : 3_600_000));
  const url = new URL('https://calendar.google.com/calendar/render');
  url.search = new URLSearchParams({
    action:'TEMPLATE',text:task.title,dates:first + '/' + last,ctz:task.recurrence_rule?.timezone || 'Asia/Tokyo',
  }).toString();
  if (includeDetails) {
    const notes = [
      task.description?.trim(),
      task.project_name && 'プロジェクト　' + task.project_name,
      task.reminder_offsets?.length ? '通知　' + task.reminder_offsets.join('、') + '分前' : '',
    ].filter(Boolean).join('\n\n');
    if (notes) url.searchParams.set('details',notes);
  }
  return url.href;
}

export function eventLink(link?:string|null) {
  if (!link || typeof link !== 'string') return;
  try {
    const url = new URL(link);
    if ((url.origin === 'https://calendar.google.com' || url.origin === 'https://www.google.com') &&
        !url.username && !url.password && /^\/calendar\/(?:u\/\d+\/)?(?:event|r\/eventedit)(?:\/|$)/.test(url.pathname)) return url.href;
  } catch { /* Invalid optional links are never rendered. */ }
}
