import { expect, test } from 'vitest';
import { greetingFor, idleLine, idleLines } from './lines';

test('時間帯で挨拶が変わる', () => {
  expect(greetingFor(new Date(2026, 11, 22, 7), 0)).toContain('おはよう');
  expect(greetingFor(new Date(2026, 11, 22, 13), 0)).toContain('やっほー');
  expect(greetingFor(new Date(2026, 11, 22, 19), 0)).toContain('こんばんは');
  expect(greetingFor(new Date(2026, 11, 22, 23), 0)).toContain('こんばんは');
  expect(greetingFor(new Date(2026, 11, 22, 2), 0)).toContain('こんな時間');
});
test('放置セリフは循環し直前と重ならない', () => {
  for (let i = 0; i < idleLines.length * 2; i++) {
    expect(idleLine(i)).not.toBe(idleLine(i + 1));
  }
});
