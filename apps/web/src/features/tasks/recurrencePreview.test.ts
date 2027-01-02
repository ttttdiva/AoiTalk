import { describe, expect, test } from 'vitest';
import fixture from '../../../../../tests/fixtures/tasks/recurrence_preview_parity.json';
import { japaneseHolidaysForYear } from './japaneseHolidays';
import type { Occurrence } from './model';
import {
  previewMarks,
  previewOccurrences,
  type PreviewInput,
  type PreviewRule,
} from './recurrencePreview';

type FixtureCase = {
  name: string;
  start_at: string;
  rule: PreviewRule;
  through: string;
  occurrences?: Occurrence[];
  saved?: { start_at: string; rule: PreviewRule };
  move?: { original_start_at: string; start_at: string; mode: 'single' | 'future' };
  expected: string[];
};

const cases = fixture.cases as FixtureCase[];
const holidays = fixture.holidays as Record<string, string[]>;

function makeOcc(overrides: Partial<Occurrence>): Occurrence {
  return {
    id: 'occ-1',
    task_id: 'task-1',
    title: 'Task',
    project_id: 'proj-1',
    project_name: 'Project',
    start_at: '2026-05-01T10:00:00',
    end_at: '2026-05-01T11:00:00',
    all_day: false,
    source_kind: 'recurrence',
    is_generated: true,
    status: 'open',
    ...overrides,
  };
}

describe('recurrencePreview parity with server', () => {
  test.each(cases)('$name', (item) => {
    const input: PreviewInput = {
      start_at: item.start_at,
      rule: item.rule,
      through: item.through,
    };
    if (item.occurrences) input.occurrences = item.occurrences;
    if (item.saved) input.saved = item.saved;
    if (item.move) input.move = item.move;
    expect(previewOccurrences(input)).toEqual(item.expected);
  });

  test('2024〜2032年の日本の祝日がサーバー実装と完全一致する', () => {
    for (const [yearStr, expected] of Object.entries(holidays)) {
      const actual = [...japaneseHolidaysForYear(Number(yearStr)).keys()].sort();
      expect(actual, `year ${yearStr}`).toEqual(expected);
    }
  });
});

describe('previewOccurrences edge cases', () => {
  test('末尾の Z やタイムゾーンオフセットを無視して壁時計として解釈する', () => {
    const plain = previewOccurrences({
      start_at: '2026-05-01T00:30:00',
      rule: { rrule: 'FREQ=DAILY;COUNT=3' },
      through: '2026-05-10',
    });
    const withZ = previewOccurrences({
      start_at: '2026-05-01T00:30:00Z',
      rule: { rrule: 'FREQ=DAILY;COUNT=3' },
      through: '2026-05-10',
    });
    const withOffset = previewOccurrences({
      start_at: '2026-05-01T00:30:00+09:00',
      rule: { rrule: 'FREQ=DAILY;COUNT=3' },
      through: '2026-05-10',
    });
    expect(plain).toEqual(['2026-05-01', '2026-05-02', '2026-05-03']);
    expect(withZ).toEqual(plain);
    expect(withOffset).toEqual(plain);
  });

  test.each([
    ['空のrrule', { start_at: '2026-05-01', rule: { rrule: '' }, through: '2026-05-31' }],
    [
      '空のINTERVAL',
      { start_at: '2026-05-01', rule: { rrule: 'FREQ=DAILY;INTERVAL=' }, through: '2026-05-31' },
    ],
    [
      'INTERVAL=0',
      { start_at: '2026-05-01', rule: { rrule: 'FREQ=DAILY;INTERVAL=0' }, through: '2026-05-31' },
    ],
    [
      'COUNT=0',
      { start_at: '2026-05-01', rule: { rrule: 'FREQ=DAILY;COUNT=0' }, through: '2026-05-31' },
    ],
    [
      'COUNTとUNTILの併用',
      {
        start_at: '2026-05-01',
        rule: { rrule: 'FREQ=DAILY;COUNT=3;UNTIL=20260510T000000' },
        through: '2026-05-31',
      },
    ],
    [
      '不正なFREQ',
      { start_at: '2026-05-01', rule: { rrule: 'FREQ=HOURLY' }, through: '2026-05-31' },
    ],
    [
      '未対応のBYSETPOS',
      {
        start_at: '2026-05-01',
        rule: { rrule: 'FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1' },
        through: '2026-05-31',
      },
    ],
    [
      '不正なstart_at日付',
      { start_at: '2026-02-30', rule: { rrule: 'FREQ=DAILY' }, through: '2026-05-31' },
    ],
    [
      '不正なthrough日付',
      { start_at: '2026-05-01', rule: { rrule: 'FREQ=DAILY' }, through: '2026-13-01' },
    ],
    [
      'end_countが0',
      {
        start_at: '2026-05-01',
        rule: { rrule: 'FREQ=DAILY', recur_forever: false, end_count: 0 },
        through: '2026-05-31',
      },
    ],
  ])('入力途中の値や不正値(%s)で例外や無限ループを起こさず undefined を返す', (_label, input) => {
    expect(previewOccurrences(input)).toBeUndefined();
  });

  test('未対応の規則でも saved と一致し move が無ければ occurrences の実際の日を返す', () => {
    const customRule: PreviewRule = { rrule: 'FREQ=MONTHLY;BYDAY=MO;BYSETPOS=1' };
    const occurrences: Occurrence[] = [
      makeOcc({ id: 'o1', start_at: '2026-05-04T09:00:00', source_kind: 'recurrence' }),
      makeOcc({ id: 'o2', start_at: '2026-06-01T09:00:00', source_kind: 'recurrence_skip' }),
      makeOcc({
        id: 'o3',
        start_at: '2026-07-06T09:00:00',
        source_kind: 'ro:20260706T090000000',
      }),
    ];

    expect(
      previewOccurrences({
        start_at: '2026-05-04T09:00:00',
        rule: customRule,
        through: '2026-07-31',
        occurrences,
        saved: { start_at: '2026-05-04T09:00:00', rule: customRule },
      }),
    ).toEqual(['2026-05-04', '2026-07-06']);

    expect(
      previewOccurrences({
        start_at: '2026-05-04T09:00:00',
        rule: { ...customRule, skip_holiday: true },
        through: '2026-07-31',
        occurrences,
        saved: { start_at: '2026-05-04T09:00:00', rule: customRule },
      }),
    ).toBeUndefined();

    expect(
      previewOccurrences({
        start_at: '2026-05-04T09:00:00',
        rule: customRule,
        through: '2026-07-31',
        occurrences,
        saved: { start_at: '2026-05-04T09:00:00', rule: customRule },
        move: {
          original_start_at: '2026-05-04T09:00:00',
          start_at: '2026-05-05T09:00:00',
          mode: 'single',
        },
      }),
    ).toBeUndefined();
  });

  test('10年前に始まった毎日の予定でも軽量に計算できる', () => {
    const t0 = performance.now();
    const days = previewOccurrences({
      start_at: '2016-01-01',
      rule: { rrule: 'FREQ=DAILY', skip_weekend: true, skip_holiday: true },
      through: '2026-12-31',
    });
    const elapsedMs = performance.now() - t0;
    expect(days).toBeDefined();
    expect(days![0]).toBe('2016-01-01');
    expect(days![days!.length - 1]).toBe('2026-12-31');
    expect(elapsedMs).toBeLessThan(500);
  });
});

describe('previewMarks', () => {
  test('開始日以前は印なし、開始日より後かつ今日以降で最初の日を next、その他を later にする', () => {
    const marks = previewMarks(
      ['2026-05-01', '2026-05-03', '2026-05-05', '2026-05-07', '2026-05-09'],
      '2026-05-03',
      '2026-05-06',
    );
    expect([...marks.entries()]).toEqual([
      ['2026-05-05', 'later'],
      ['2026-05-07', 'next'],
      ['2026-05-09', 'later'],
    ]);
  });

  test('今日が開始日と同じ場合も開始日より後の最初の日が next になる', () => {
    const marks = previewMarks(
      ['2026-05-05', '2026-05-06', '2026-05-07'],
      '2026-05-05',
      '2026-05-05',
    );
    expect([...marks.entries()]).toEqual([
      ['2026-05-06', 'next'],
      ['2026-05-07', 'later'],
    ]);
  });

  test('undefined や空配列では空の Map を返す', () => {
    expect(previewMarks(undefined, '2026-05-05', '2026-05-05').size).toBe(0);
    expect(previewMarks([], '2026-05-05', '2026-05-05').size).toBe(0);
  });
});
