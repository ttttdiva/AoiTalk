import { expect, test } from 'vitest';
import { displayTime } from './conversation';

const tokyo = 'Asia/Tokyo';
// 2026-12-19 17:49 JST
const now = new Date('2026-12-19T08:49:00Z');

test('today shows clock only, naive timestamps are UTC not local', () => {
  expect(displayTime('2026-12-19T02:49:00Z', false, now, tokyo)).toBe('11:49');
  expect(displayTime('2026-12-19T02:49:00', false, now, tokyo)).toBe('11:49');
  expect(displayTime('2026-12-19T02:49:00.123456', false, now, tokyo)).toBe('11:49');
  expect(displayTime('2026-12-19T11:49:00+09:00', false, now, tokyo)).toBe('11:49');
  expect(displayTime('2026-12-19T02:49:00Z', false, now, 'UTC')).toBe('02:49');
});

test('other days keep date and time, other years keep the year', () => {
  expect(displayTime('2026-12-18T02:49:00Z', false, now, tokyo)).toBe('12月18日 11:49');
  expect(displayTime('2025-12-18T02:49:00Z', false, now, tokyo)).toBe('2025年12月18日 11:49');
});

test('missing or invalid values show nothing', () => {
  expect(displayTime(undefined, false, now, tokyo)).toBe('');
  expect(displayTime(null, false, now, tokyo)).toBe('');
  expect(displayTime('', false, now, tokyo)).toBe('');
  expect(displayTime('not-a-time', false, now, tokyo)).toBe('');
});

test('full form still carries date and time', () => {
  expect(displayTime('2026-12-19T02:49:00', true, now, tokyo)).toContain('11:49');
});
