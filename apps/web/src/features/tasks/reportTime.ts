import { addDays, localDay, localTime, pad, type TimeEntry, type Workspace, writable } from './model';

export type ReportEntry = TimeEntry & {
  project_color?: string | null;
  original_started_at?: string | null;
  original_ended_at?: string | null;
  source?: string;
};

export type Interval = { start: number; end: number };
export type Segment = Interval & {
  entry: ReportEntry;
  day: string;
  from: number;
  to: number;
  first: boolean;
  last: boolean;
  column: number;
  columns: number;
};

export const dayMinutes = 24 * 60;
export const minute = 60000;
export const step = 15;
export const snap = (value: number) => Math.round(value / step) * step;
export const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(value, max));
export const clock = (value: number) => pad(Math.floor(value / 60)) + ':' + pad(Math.floor(value % 60));
export const dateTime = (value: number) => {
  const date = new Date(value);
  return localDay(date) + 'T' + localTime(date);
};
export const wallMinute = (date: Date) => date.getHours() * 60 + date.getMinutes() + date.getSeconds() / 60;
export const canChange = (ctx: Workspace, entry: ReportEntry) =>
  entry.source !== 'remote' && ctx.projects.some(p => p.id === entry.project_id && p.is_participating !== false) && writable(ctx, entry.project_id);

// A calendar column is a local wall day. 24:00 belongs to the next day,
// including dates on which the UTC offset changes.
export function instant(day: string, minutes: number) {
  const local = minutes === dayMinutes ? addDays(day, 1) + 'T00:00' : day + 'T' + clock(minutes);
  const ms = Date.parse(local);
  return Number.isFinite(ms) && dateTime(ms) === local ? ms : NaN;
}

export function clipToDay(period: Interval, day: string) {
  const begin = instant(day, 0);
  const finish = instant(day, dayMinutes);
  const start = Math.max(begin, period.start);
  const end = Math.min(finish, period.end);
  if (!(start < end)) return;
  const from = start === begin ? 0 : wallMinute(new Date(start));
  const to = end === finish ? dayMinutes : wallMinute(new Date(end));
  return { day, start, end, from, to, first: start === period.start, last: end === period.end };
}

// Consecutive overlaps share one width, even when the first and last entries
// don't touch. Adjacent records can reuse a column immediately.
export function daySegments(day: string, entries: ReportEntry[], now: number): Segment[] {
  const parts: Segment[] = [];
  for (const entry of entries) {
    const piece = clipToDay({start: Date.parse(entry.started_at), end: entry.ended_at ? Date.parse(entry.ended_at) : now}, day);
    if (piece) parts.push({...piece, entry, column: 0, columns: 1});
  }
  return assignColumns(parts);
}

export function assignColumns<T extends {from:number;to:number;column:number;columns:number}>(parts:T[]):T[] {
  parts.sort((a,b) => a.from - b.from || b.to - a.to);
  const ends: number[] = [];
  let first = 0;
  function finish(until: number) {
    for (let i=first; i<until; i++) parts[i]!.columns = ends.length;
    first = until;
    ends.length = 0;
  }
  parts.forEach((part,index) => {
    if (ends.every(end => end <= part.from)) finish(index);
    const free = ends.findIndex(end => end <= part.from);
    part.column = free < 0 ? ends.length : free;
    ends[part.column] = part.to;
  });
  finish(parts.length);
  return parts;
}

export type Gesture =
  | { kind:'create'; day:string; grab:number }
  | { kind:'move'|'start'|'end'; day:string; grab:number; entry:ReportEntry };

export function placement(gesture: Gesture, day: string, cursor: number): Interval | undefined {
  const point = clamp(snap(cursor), 0, dayMinutes);
  const source = gesture.day;
  if (gesture.kind === 'create') {
    const start = instant(source,Math.min(gesture.grab,point));
    const end = instant(source,Math.max(gesture.grab,point));
    return start < end ? {start,end} : undefined;
  }
  const original = Date.parse(gesture.entry.started_at);
  const finish = Date.parse(gesture.entry.ended_at ?? '');
  if (!(original < finish)) return;
  const minimum = step * minute;
  if (gesture.kind === 'start' || gesture.kind === 'end') {
    const when = instant(source,point);
    if (!Number.isFinite(when)) return;
    return gesture.kind === 'start'
      ? {start: Math.min(when, finish - minimum), end: finish}
      : {start: original, end: Math.max(when, original + minimum)};
  }
  // Preserve the exact duration, including seconds and midnight crossings.
  const length = finish - original;
  const origin = new Date(original);
  const sameDay = localDay(origin) === source && finish <= instant(source,dayMinutes);
  const limit = sameDay ? Math.max(0, Math.floor((dayMinutes - length / minute) / step) * step) : dayMinutes;
  const start = localDay(origin) === source
    ? instant(day, clamp(snap(wallMinute(origin) + point - gesture.grab),0,limit))
    : instant(day,point) - (instant(source,gesture.grab) - original);
  return Number.isFinite(start) ? {start,end:start + length} : undefined;
}
