import { expect, test } from 'vitest';
import { scheduleStamp, stamp } from './model';

function expectedLocalStamp(utcIso: string) {
  const d = new Date(utcIso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

test('stamp は時差表記のない日時文字列を UTC として端末のローカル時刻に変換する', () => {
  const utc = '2026-12-28T17:30:00.123456Z';
  const expected = expectedLocalStamp(utc);
  expect(stamp('2026-12-28T17:30:00.123456')).toBe(expected);
  expect(stamp('2026-12-28T17:30:00')).toBe(expected);
  expect(stamp('2026-12-28 17:30:00')).toBe(expected);
  expect(stamp(utc)).toBe(expected);
});

test('stamp は明示的な時差表記（Z や ±hh:mm）をそのまま解釈する', () => {
  expect(stamp('2026-12-28T17:30:00+09:00')).toBe(expectedLocalStamp('2026-12-28T08:30:00Z'));
  expect(stamp('2026-12-28T03:30:00-05:00')).toBe(expectedLocalStamp('2026-12-28T08:30:00Z'));
});

test('scheduleStamp は予定の壁時計時刻をそのまま表示し UTC 変換しない', () => {
  expect(scheduleStamp('2026-12-28T17:30:00', false)).toBe('2026-12-28 17:30');
  expect(scheduleStamp('2026-12-28', true)).toBe('2026-12-28');
});
