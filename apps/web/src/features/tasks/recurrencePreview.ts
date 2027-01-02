import type { Occurrence } from './model';
import { japaneseHoliday } from './japaneseHolidays';

export type PreviewRule = {
  rrule:string; recur_forever?:boolean|null; end_count?:number|null; end_date?:string|null;
  skip_weekend?:boolean|null; skip_holiday?:boolean|null; skip_mode?:string|null;
};
export type PreviewInput = {
  start_at:string;
  rule:PreviewRule;
  through:string;
  occurrences?:Occurrence[];
  saved?:{start_at:string;rule:PreviewRule}|undefined;
  move?:{original_start_at:string;start_at:string;mode:'single'|'future'}|undefined;
};

type Freq = 'DAILY' | 'WEEKLY' | 'MONTHLY' | 'YEARLY';
type ByDaySpec = { nth?: number; dow: number };
type ParsedRRule = {
  freq: Freq;
  interval: number;
  wkst: number;
  byday?: ByDaySpec[];
  bymonthday?: number[];
  count?: number;
  until?: number;
};
type ScheduledPair = { canonical: number; actual: number };
type Segment = { effectiveFrom: number; offsetMs: number };

const DAY_MS = 86_400_000;
const SKIP_SHIFT_GUARD_DAYS = 14;
const MAX_EXPANDED = 10_000;
const MAX_YEAR = 9999;

const WEEKDAYS: Record<string, number> = { MO: 0, TU: 1, WE: 2, TH: 3, FR: 4, SA: 5, SU: 6 };
const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const WALL_RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;
const UNTIL_RE = /^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})Z?)?$/i;
const POS_INT_RE = /^[1-9]\d*$/;
const BYDAY_MONTHLY_RE = /^([+-]?[1-5])?(MO|TU|WE|TH|FR|SA|SU)$/;
const BYMONTHDAY_RE = /^([+-]?(?:[1-9]|[12]\d|3[01]))$/;
const COMPACT_OVERRIDE_RE = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(\d{3})Z?$/;

function daysInMonth(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function validDate(year: number, month: number, day: number): boolean {
  return month >= 1 && month <= 12 && day >= 1 && day <= daysInMonth(year, month);
}

function parseWallClock(raw: string | null | undefined): number | null {
  if (!raw) return null;
  const m = WALL_RE.exec(raw.trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  const hour = m[4] ? Number(m[4]) : 0;
  const minute = m[5] ? Number(m[5]) : 0;
  const second = m[6] ? Number(m[6]) : 0;
  const ms = m[7] ? Number(m[7].slice(0, 3).padEnd(3, '0')) : 0;
  if (!validDate(year, month, day) || hour > 23 || minute > 59 || second > 59) return null;
  return Date.UTC(year, month - 1, day, hour, minute, second, ms);
}

function parseDayNumber(raw: string): number | null {
  const m = DAY_RE.exec(raw.trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  if (!validDate(year, month, day)) return null;
  return Math.floor(Date.UTC(year, month - 1, day) / DAY_MS);
}

function dayOf(ms: number): number {
  return Math.floor(ms / DAY_MS);
}

function formatDay(dayNum: number): string {
  const d = new Date(dayNum * DAY_MS);
  const y = String(d.getUTCFullYear()).padStart(4, '0');
  const mo = String(d.getUTCMonth() + 1).padStart(2, '0');
  const da = String(d.getUTCDate()).padStart(2, '0');
  return `${y}-${mo}-${da}`;
}

function weekdayMon(dayNum: number): number {
  return (new Date(dayNum * DAY_MS).getUTCDay() + 6) % 7;
}

function normalizeSkipMode(mode: string | null | undefined): 'shift_forward' | 'omit' {
  return mode === 'omit' ? 'omit' : 'shift_forward';
}

function parseUntil(raw: string): number | null {
  const m = UNTIL_RE.exec(raw);
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  const hour = m[4] ? Number(m[4]) : 0;
  const minute = m[5] ? Number(m[5]) : 0;
  const second = m[6] ? Number(m[6]) : 0;
  if (!validDate(year, month, day) || hour > 23 || minute > 59 || second > 59) return null;
  return Date.UTC(year, month - 1, day, hour, minute, second);
}

function parseRRule(raw: string): ParsedRRule | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const body = trimmed.replace(/^RRULE:/i, '');
  if (!body) return null;

  const parts = new Map<string, string>();
  for (const token of body.split(';')) {
    const eq = token.indexOf('=');
    if (eq <= 0) return null;
    const key = token.slice(0, eq).trim().toUpperCase();
    const val = token.slice(eq + 1).trim().toUpperCase();
    if (!key || !val || parts.has(key)) return null;
    parts.set(key, val);
  }

  for (const key of parts.keys()) {
    if (
      key !== 'FREQ' &&
      key !== 'INTERVAL' &&
      key !== 'BYDAY' &&
      key !== 'BYMONTHDAY' &&
      key !== 'COUNT' &&
      key !== 'UNTIL' &&
      key !== 'WKST'
    ) {
      return null;
    }
  }

  const freq = parts.get('FREQ');
  if (freq !== 'DAILY' && freq !== 'WEEKLY' && freq !== 'MONTHLY' && freq !== 'YEARLY') {
    return null;
  }

  let interval = 1;
  const intervalRaw = parts.get('INTERVAL');
  if (intervalRaw !== undefined) {
    if (!POS_INT_RE.test(intervalRaw)) return null;
    interval = Number(intervalRaw);
    if (!Number.isSafeInteger(interval) || interval < 1 || interval > 100_000) return null;
  }

  let wkst = 0;
  const wkstRaw = parts.get('WKST');
  if (wkstRaw !== undefined) {
    const mapped = WEEKDAYS[wkstRaw];
    if (mapped === undefined) return null;
    wkst = mapped;
  }

  let count: number | undefined;
  const countRaw = parts.get('COUNT');
  if (countRaw !== undefined) {
    if (!POS_INT_RE.test(countRaw)) return null;
    count = Number(countRaw);
    if (!Number.isSafeInteger(count) || count < 1) return null;
  }

  let until: number | undefined;
  const untilRaw = parts.get('UNTIL');
  if (untilRaw !== undefined) {
    const parsedUntil = parseUntil(untilRaw);
    if (parsedUntil === null) return null;
    until = parsedUntil;
  }

  if (count !== undefined && until !== undefined) return null;

  let byday: ByDaySpec[] | undefined;
  const bydayRaw = parts.get('BYDAY');
  if (bydayRaw !== undefined) {
    if (freq !== 'WEEKLY' && freq !== 'MONTHLY') return null;
    const items = bydayRaw.split(',');
    if (!items.length) return null;
    byday = [];
    for (const item of items) {
      if (freq === 'WEEKLY') {
        const dow = WEEKDAYS[item];
        if (dow === undefined) return null;
        byday.push({ dow });
      } else {
        const m = BYDAY_MONTHLY_RE.exec(item);
        if (!m) return null;
        const dow = WEEKDAYS[m[2]!];
        if (dow === undefined) return null;
        const nth = m[1] ? Number(m[1]) : undefined;
        byday.push(nth === undefined ? { dow } : { nth, dow });
      }
    }
  }

  let bymonthday: number[] | undefined;
  const bymonthdayRaw = parts.get('BYMONTHDAY');
  if (bymonthdayRaw !== undefined) {
    if (freq !== 'MONTHLY') return null;
    const items = bymonthdayRaw.split(',');
    if (!items.length) return null;
    bymonthday = [];
    for (const item of items) {
      if (!BYMONTHDAY_RE.test(item)) return null;
      bymonthday.push(Number(item));
    }
  }

  const parsed: ParsedRRule = { freq, interval, wkst };
  if (byday) parsed.byday = byday;
  if (bymonthday) parsed.bymonthday = bymonthday;
  if (count !== undefined) parsed.count = count;
  if (until !== undefined) parsed.until = until;
  return parsed;
}

function monthlyCandidateDays(
  year: number,
  month: number,
  defaultDay: number,
  byday: ByDaySpec[] | undefined,
  bymonthday: number[] | undefined,
): number[] {
  const dim = daysInMonth(year, month);
  if (!byday && !bymonthday) {
    return defaultDay <= dim ? [defaultDay] : [];
  }

  let mdSet: Set<number> | null = null;
  if (bymonthday) {
    mdSet = new Set<number>();
    for (const md of bymonthday) {
      const resolved = md > 0 ? md : dim + 1 + md;
      if (resolved >= 1 && resolved <= dim) mdSet.add(resolved);
    }
  }

  let bdSet: Set<number> | null = null;
  if (byday) {
    bdSet = new Set<number>();
    const firstDayNum = Math.floor(Date.UTC(year, month - 1, 1) / DAY_MS);
    const firstDow = weekdayMon(firstDayNum);
    for (const spec of byday) {
      const firstMatch = 1 + ((spec.dow - firstDow + 7) % 7);
      const matches: number[] = [];
      for (let d = firstMatch; d <= dim; d += 7) matches.push(d);
      if (spec.nth === undefined) {
        for (const d of matches) bdSet.add(d);
      } else if (spec.nth > 0) {
        const picked = matches[spec.nth - 1];
        if (picked !== undefined) bdSet.add(picked);
      } else {
        const picked = matches[matches.length + spec.nth];
        if (picked !== undefined) bdSet.add(picked);
      }
    }
  }

  const result: number[] = [];
  if (mdSet && bdSet) {
    for (const d of mdSet) {
      if (bdSet.has(d)) result.push(d);
    }
  } else {
    const only = mdSet ?? bdSet!;
    for (const d of only) result.push(d);
  }
  result.sort((a, b) => a - b);
  return result;
}

function expandCanonical(
  startMs: number,
  parsed: ParsedRRule,
  limitMs: number,
  overrideCount?: number,
): number[] | null {
  const effectiveLimit = parsed.until !== undefined ? Math.min(limitMs, parsed.until) : limitMs;
  const maxCount =
    overrideCount !== undefined
      ? parsed.count !== undefined
        ? Math.min(parsed.count, overrideCount)
        : overrideCount
      : parsed.count;

  const starts: number[] = [];
  const startDay = dayOf(startMs);
  const startTime = startMs - startDay * DAY_MS;

  const push = (ms: number): boolean => {
    if (ms > effectiveLimit) return false;
    starts.push(ms);
    if (starts.length > MAX_EXPANDED) return false;
    if (maxCount !== undefined && starts.length >= maxCount) return false;
    return true;
  };

  if (parsed.freq === 'DAILY') {
    for (let day = startDay; ; day += parsed.interval) {
      const ms = day * DAY_MS + startTime;
      if (ms > effectiveLimit) break;
      if (!push(ms)) break;
    }
  } else if (parsed.freq === 'WEEKLY') {
    if (!parsed.byday) {
      const step = parsed.interval * 7;
      for (let day = startDay; ; day += step) {
        const ms = day * DAY_MS + startTime;
        if (ms > effectiveLimit) break;
        if (!push(ms)) break;
      }
    } else {
      const offsets = [...new Set(parsed.byday.map((s) => (s.dow - parsed.wkst + 7) % 7))].sort(
        (a, b) => a - b,
      );
      const startDow = weekdayMon(startDay);
      const week0 = startDay - ((startDow - parsed.wkst + 7) % 7);
      const step = parsed.interval * 7;
      let done = false;
      for (let weekStart = week0; !done; weekStart += step) {
        if (weekStart * DAY_MS + startTime > effectiveLimit) break;
        for (const off of offsets) {
          const ms = (weekStart + off) * DAY_MS + startTime;
          if (ms < startMs) continue;
          if (ms > effectiveLimit) {
            done = true;
            break;
          }
          if (!push(ms)) {
            done = true;
            break;
          }
        }
      }
    }
  } else if (parsed.freq === 'MONTHLY') {
    const startDate = new Date(startDay * DAY_MS);
    const y0 = startDate.getUTCFullYear();
    const m0 = startDate.getUTCMonth();
    const d0 = startDate.getUTCDate();
    let done = false;
    for (let step = 0; !done; step++) {
      const totalMonths = y0 * 12 + m0 + step * parsed.interval;
      const year = Math.floor(totalMonths / 12);
      const month = (totalMonths % 12) + 1;
      if (year > MAX_YEAR || Date.UTC(year, month - 1, 1) > effectiveLimit) break;
      const days = monthlyCandidateDays(year, month, d0, parsed.byday, parsed.bymonthday);
      for (const d of days) {
        const ms = Date.UTC(year, month - 1, d) + startTime;
        if (ms < startMs) continue;
        if (ms > effectiveLimit) {
          done = true;
          break;
        }
        if (!push(ms)) {
          done = true;
          break;
        }
      }
    }
  } else {
    const startDate = new Date(startDay * DAY_MS);
    const y0 = startDate.getUTCFullYear();
    const m0 = startDate.getUTCMonth() + 1;
    const d0 = startDate.getUTCDate();
    for (let step = 0; ; step++) {
      const year = y0 + step * parsed.interval;
      if (year > MAX_YEAR || Date.UTC(year, 0, 1) > effectiveLimit) break;
      if (d0 > daysInMonth(year, m0)) continue;
      const ms = Date.UTC(year, m0 - 1, d0) + startTime;
      if (ms > effectiveLimit) break;
      if (!push(ms)) break;
    }
  }

  if (starts.length > MAX_EXPANDED) return null;
  return starts;
}

function shouldSkipDay(dayNum: number, skipWeekend: boolean, skipHoliday: boolean): boolean {
  if (skipWeekend && weekdayMon(dayNum) >= 5) return true;
  if (skipHoliday && japaneseHoliday(formatDay(dayNum)) !== undefined) return true;
  return false;
}

function applySkip(
  ms: number,
  skipWeekend: boolean,
  skipHoliday: boolean,
  skipMode: 'shift_forward' | 'omit',
): number | null {
  if (!skipWeekend && !skipHoliday) return ms;
  const startDay = dayOf(ms);
  if (!shouldSkipDay(startDay, skipWeekend, skipHoliday)) return ms;
  if (skipMode === 'omit') return null;

  const time = ms - startDay * DAY_MS;
  let shiftedDay = startDay;
  for (let i = 0; i < SKIP_SHIFT_GUARD_DAYS; i++) {
    shiftedDay += 1;
    if (!shouldSkipDay(shiftedDay, skipWeekend, skipHoliday)) {
      return shiftedDay * DAY_MS + time;
    }
  }
  return shiftedDay * DAY_MS + time;
}

function buildSchedule(
  startMs: number,
  rule: PreviewRule,
  limitMs: number,
): ScheduledPair[] | null {
  const parsed = parseRRule(rule.rrule);
  if (!parsed) return null;

  let endCount: number | undefined;
  let endDateMs: number | undefined;
  if (rule.recur_forever === false) {
    if (rule.end_count !== undefined && rule.end_count !== null) {
      if (!Number.isInteger(rule.end_count) || rule.end_count < 1) return null;
      endCount = rule.end_count;
    }
    if (rule.end_date !== undefined && rule.end_date !== null && rule.end_date !== '') {
      const parsedEnd = parseWallClock(rule.end_date);
      if (parsedEnd === null) return null;
      endDateMs = parsedEnd;
    }
  }

  const starts = expandCanonical(startMs, parsed, limitMs, endCount);
  if (!starts) return null;

  if (!starts.includes(startMs) && startMs <= limitMs) {
    starts.unshift(startMs);
  }

  const filtered =
    endDateMs !== undefined ? starts.filter((canonical) => canonical <= endDateMs) : starts;

  const skipWeekend = Boolean(rule.skip_weekend);
  const skipHoliday = Boolean(rule.skip_holiday);
  const skipMode = normalizeSkipMode(rule.skip_mode);

  const adjusted: ScheduledPair[] = [];
  for (const canonical of filtered) {
    if (canonical === startMs) {
      adjusted.push({ canonical, actual: canonical });
      continue;
    }
    const actual = applySkip(canonical, skipWeekend, skipHoliday, skipMode);
    if (actual !== null) {
      adjusted.push({ canonical, actual });
    }
  }

  adjusted.sort((a, b) => a.actual - b.actual);
  const unique: ScheduledPair[] = [];
  const seen = new Set<number>();
  for (const pair of adjusted) {
    if (seen.has(pair.actual)) continue;
    seen.add(pair.actual);
    unique.push(pair);
  }
  return unique;
}

function isOverrideSourceKind(sourceKind: string | undefined): boolean {
  return Boolean(
    sourceKind && (sourceKind.startsWith('ro:') || sourceKind.startsWith('recurrence_override:')),
  );
}

function parseOverrideOriginalStart(sourceKind: string | undefined): number | null {
  if (!sourceKind) return null;
  if (sourceKind.startsWith('recurrence_override:')) {
    return parseWallClock(sourceKind.slice('recurrence_override:'.length));
  }
  if (sourceKind.startsWith('ro:')) {
    const m = COMPACT_OVERRIDE_RE.exec(sourceKind.slice('ro:'.length));
    if (!m) return null;
    const year = Number(m[1]);
    const month = Number(m[2]);
    const day = Number(m[3]);
    const hour = Number(m[4]);
    const minute = Number(m[5]);
    const second = Number(m[6]);
    const ms = Number(m[7]);
    if (!validDate(year, month, day) || hour > 23 || minute > 59 || second > 59) return null;
    return Date.UTC(year, month - 1, day, hour, minute, second, ms);
  }
  return null;
}

function canonicalStartOf(occ: Occurrence): number | null {
  const fromOriginal = parseWallClock(occ.original_start_at);
  if (fromOriginal !== null) return fromOriginal;
  const fromSource = parseOverrideOriginalStart(occ.source_kind);
  if (fromSource !== null) return fromSource;
  return parseWallClock(occ.start_at);
}

function resolveSegment(segments: Segment[], canonical: number): Segment | undefined {
  let chosen: Segment | undefined;
  for (const seg of segments) {
    if (seg.effectiveFrom <= canonical) chosen = seg;
    else break;
  }
  return chosen;
}

function reconstructSegments(
  saved: { start_at: string; rule: PreviewRule } | undefined,
  occurrences: Occurrence[] | undefined,
  throughEndMs: number,
): Segment[] {
  if (!saved || !occurrences?.length) return [];
  const savedStartMs = parseWallClock(saved.start_at);
  if (savedStartMs === null) return [];

  const recurrenceRows: { canonical: number; actual: number }[] = [];
  let maxCanonical = throughEndMs;
  for (const occ of occurrences) {
    if (occ.source_kind !== 'recurrence') continue;
    const canonical = canonicalStartOf(occ);
    const actual = parseWallClock(occ.start_at);
    if (canonical === null || actual === null) continue;
    recurrenceRows.push({ canonical, actual });
    if (canonical > maxCanonical) maxCanonical = canonical;
  }
  if (!recurrenceRows.length) return [];

  const savedSchedule = buildSchedule(savedStartMs, saved.rule, maxCanonical);
  if (!savedSchedule) return [];

  const baseByCanonical = new Map<number, number>();
  for (const pair of savedSchedule) {
    baseByCanonical.set(pair.canonical, pair.actual);
  }

  recurrenceRows.sort((a, b) => a.canonical - b.canonical);
  const segments: Segment[] = [];
  let prevOffset = 0;
  for (const row of recurrenceRows) {
    const base = baseByCanonical.get(row.canonical);
    if (base === undefined) continue;
    const offsetMs = row.actual - base;
    if (offsetMs !== prevOffset) {
      segments.push({ effectiveFrom: row.canonical, offsetMs });
      prevOffset = offsetMs;
    }
  }
  return segments;
}

function sameRule(a: PreviewRule, b: PreviewRule): boolean {
  return (
    a.rrule.trim() === b.rrule.trim() &&
    (a.recur_forever ?? null) === (b.recur_forever ?? null) &&
    (a.end_count ?? null) === (b.end_count ?? null) &&
    (a.end_date ?? null) === (b.end_date ?? null) &&
    Boolean(a.skip_weekend) === Boolean(b.skip_weekend) &&
    Boolean(a.skip_holiday) === Boolean(b.skip_holiday) &&
    normalizeSkipMode(a.skip_mode) === normalizeSkipMode(b.skip_mode)
  );
}

function sameStart(a: string, b: string): boolean {
  const ma = parseWallClock(a);
  const mb = parseWallClock(b);
  if (ma !== null && mb !== null) return ma === mb;
  return a.trim() === b.trim();
}

function fallbackDaysFromOccurrences(
  occurrences: Occurrence[] | undefined,
  through: string,
): string[] {
  const days = new Set<string>();
  for (const occ of occurrences ?? []) {
    if (occ.source_kind === 'recurrence_skip') continue;
    const actual = parseWallClock(occ.start_at);
    if (actual === null) continue;
    const day = formatDay(dayOf(actual));
    if (day <= through) days.add(day);
  }
  return [...days].sort();
}

/** 実際に作られる回の開始日(YYYY-MM-DD)を重複なし・昇順で返す（最初の回も含む）。計算できない規則なら undefined */
export function previewOccurrences(input: PreviewInput): string[] | undefined {
  const throughDay = parseDayNumber(input.through);
  if (throughDay === null) return undefined;
  const throughStr = formatDay(throughDay);
  const throughEndMs = throughDay * DAY_MS + DAY_MS - 1;

  const startMs = parseWallClock(input.start_at);
  if (startMs === null) return undefined;

  const parsed = parseRRule(input.rule.rrule);
  if (!parsed) {
    if (
      input.saved &&
      !input.move &&
      sameStart(input.start_at, input.saved.start_at) &&
      sameRule(input.rule, input.saved.rule)
    ) {
      return fallbackDaysFromOccurrences(input.occurrences, throughStr);
    }
    return undefined;
  }

  const skippedCanonicals = new Set<number>();
  const overrideActuals = new Map<number, number>();
  for (const occ of input.occurrences ?? []) {
    if (occ.source_kind === 'recurrence_skip') {
      const c = canonicalStartOf(occ);
      if (c !== null) skippedCanonicals.add(c);
    } else if (isOverrideSourceKind(occ.source_kind)) {
      const c = canonicalStartOf(occ);
      if (c !== null) {
        skippedCanonicals.add(c);
        const a = parseWallClock(occ.start_at);
        if (a !== null) overrideActuals.set(c, a);
      }
    }
  }

  let segments = reconstructSegments(input.saved, input.occurrences, throughEndMs);

  if (input.move) {
    const origMs = parseWallClock(input.move.original_start_at);
    const newMs = parseWallClock(input.move.start_at);
    if (origMs === null || newMs === null) return undefined;

    if (input.move.mode === 'single') {
      skippedCanonicals.add(origMs);
      overrideActuals.set(origMs, newMs);
    } else {
      skippedCanonicals.delete(origMs);
      overrideActuals.delete(origMs);
      const baseLimit = Math.max(throughEndMs, origMs);
      const baseSchedule = buildSchedule(startMs, input.rule, baseLimit);
      if (!baseSchedule) return undefined;
      const matched = baseSchedule.find((p) => p.canonical === origMs);
      const baseStart = matched ? matched.actual : origMs;
      const offsetMs = newMs - baseStart;
      segments = segments.filter((seg) => seg.effectiveFrom < origMs);
      segments.push({ effectiveFrom: origMs, offsetMs });
    }
  }

  const envelopeMs = segments.reduce((max, seg) => Math.max(max, Math.abs(seg.offsetMs)), 0);
  const schedule = buildSchedule(startMs, input.rule, throughEndMs + envelopeMs);
  if (!schedule) return undefined;

  const resultDays = new Set<string>();
  for (const pair of schedule) {
    if (skippedCanonicals.has(pair.canonical)) continue;
    const seg = resolveSegment(segments, pair.canonical);
    const actualMs = seg ? pair.actual + seg.offsetMs : pair.actual;
    const dayStr = formatDay(dayOf(actualMs));
    if (dayStr <= throughStr) resultDays.add(dayStr);
  }
  for (const overrideMs of overrideActuals.values()) {
    const dayStr = formatDay(dayOf(overrideMs));
    if (dayStr <= throughStr) resultDays.add(dayStr);
  }

  return [...resultDays].sort();
}

/** 次回＝開始日より後かつ今日以降で最初の日。ほかの開始日より後の日は later。開始日以前は印なし */
export function previewMarks(
  days: string[] | undefined,
  startDay: string,
  today: string,
): Map<string, 'next' | 'later'> {
  const marks = new Map<string, 'next' | 'later'>();
  if (!days?.length) return marks;

  let nextDay: string | undefined;
  for (const day of days) {
    if (day > startDay && day >= today && (nextDay === undefined || day < nextDay)) {
      nextDay = day;
    }
  }
  for (const day of days) {
    if (day > startDay) {
      marks.set(day, day === nextDay ? 'next' : 'later');
    }
  }
  return marks;
}
