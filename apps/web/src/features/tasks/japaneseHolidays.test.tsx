import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Route, WorkspaceUser } from '../../platform';
import Screen from './index';
import type { Project } from './model';
import { japaneseHoliday, japaneseHolidaysForYear } from './japaneseHolidays';

const user: WorkspaceUser = {
  id: 'me',
  username: 'me',
  display_name: '田中',
  role: 'user',
  auth_source: 'local',
};
const project: Project = { id: 'p1', owner_id: 'me', name: '開発', is_completed: false };
const ok = (value: unknown, status = 200) => Response.json(value, { status });

type Stub = (url: URL, init: RequestInit) => Response | Promise<Response> | undefined;

function mountCalendar(route: Route, stub?: Stub) {
  const calls = vi.fn<typeof fetch>(async (raw, init) => {
    const url = new URL(String(raw), location.origin);
    const reply = stub?.(url, init ?? {});
    if (reply) return reply;
    switch (url.pathname) {
      case '/api/users/me/settings':
        return ok({ settings: {} });
      case '/api/projects':
        return ok({ projects: [project] });
      case '/api/spaces':
        return ok({ spaces: [] });
      case '/api/tasks':
        return ok([]);
      case '/api/task-occurrences':
        return ok([]);
      default:
        return ok({ detail: '予期しないリクエスト ' + url.pathname }, 500);
    }
  });
  vi.stubGlobal('fetch', calls);
  const navigate = vi.fn<(section: string, id?: string, sub?: string) => void>();
  render(() => {
    const [current, setCurrent] = createSignal(route);
    navigate.mockImplementation((section, id, sub) => {
      setCurrent({ section, ...(id && { id }), ...(sub && { sub }) });
    });
    return (
      <Screen
        route={current()}
        online
        user={user}
        navigate={navigate}
        registerGuard={() => () => {}}
      />
    );
  });
  return { calls, navigate };
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('japaneseHolidays', () => {
  test('2026年の通常祝日・ハッピーマンデー・春分秋分・振替休日・国民の休日を算出する', () => {
    const holidays = japaneseHolidaysForYear(2026);
    expect(holidays.get('2026-01-01')).toBe('元日');
    expect(holidays.get('2026-01-12')).toBe('成人の日');
    expect(holidays.get('2026-02-11')).toBe('建国記念の日');
    expect(holidays.get('2026-02-23')).toBe('天皇誕生日');
    expect(holidays.get('2026-03-20')).toBe('春分の日');
    expect(holidays.get('2026-04-29')).toBe('昭和の日');
    expect(holidays.get('2026-05-03')).toBe('憲法記念日');
    expect(holidays.get('2026-05-04')).toBe('みどりの日');
    expect(holidays.get('2026-05-05')).toBe('こどもの日');
    expect(holidays.get('2026-05-06')).toBe('振替休日');
    expect(holidays.get('2026-07-20')).toBe('海の日');
    expect(holidays.get('2026-08-11')).toBe('山の日');
    expect(holidays.get('2026-09-21')).toBe('敬老の日');
    expect(holidays.get('2026-09-22')).toBe('国民の休日');
    expect(holidays.get('2026-09-23')).toBe('秋分の日');
    expect(holidays.get('2026-10-12')).toBe('スポーツの日');
    expect(holidays.get('2026-11-03')).toBe('文化の日');
    expect(holidays.get('2026-11-23')).toBe('勤労感謝の日');
    expect(holidays.size).toBe(18);
  });

  test('年をまたいだ春分の日・秋分の日・振替休日・国民の休日を正しく計算する', () => {
    expect(japaneseHoliday('2024-03-20')).toBe('春分の日');
    expect(japaneseHoliday('2024-09-22')).toBe('秋分の日');
    expect(japaneseHoliday('2024-09-23')).toBe('振替休日');
    expect(japaneseHoliday('2025-02-24')).toBe('振替休日');
    expect(japaneseHoliday('2027-03-21')).toBe('春分の日');
    expect(japaneseHoliday('2027-03-22')).toBe('振替休日');
    expect(japaneseHoliday('2028-09-22')).toBe('秋分の日');
    expect(japaneseHoliday('2032-09-20')).toBe('敬老の日');
    expect(japaneseHoliday('2032-09-21')).toBe('国民の休日');
    expect(japaneseHoliday('2032-09-22')).toBe('秋分の日');
    expect(japaneseHoliday('2050-03-20')).toBe('春分の日');
    expect(japaneseHoliday('2050-09-23')).toBe('秋分の日');
  });

  test('2020年・2021年の特例および平日・不正入力を正しく扱う', () => {
    expect(japaneseHoliday('2020-07-23')).toBe('海の日');
    expect(japaneseHoliday('2020-07-24')).toBe('スポーツの日');
    expect(japaneseHoliday('2020-08-10')).toBe('山の日');
    expect(japaneseHoliday('2021-07-22')).toBe('海の日');
    expect(japaneseHoliday('2021-07-23')).toBe('スポーツの日');
    expect(japaneseHoliday('2021-08-08')).toBe('山の日');
    expect(japaneseHoliday('2021-08-09')).toBe('振替休日');
    expect(japaneseHoliday('2026-06-15')).toBeUndefined();
    expect(japaneseHoliday('2026-12-24')).toBeUndefined();
    expect(japaneseHoliday('')).toBeUndefined();
    expect(japaneseHoliday('invalid')).toBeUndefined();
  });
});

describe('Calendar 日本の祝日表示', () => {
  test('月表示で同期完了を待たずに振替休日を含む祝日名を表示する', async () => {
    const pendingOccurrences = Promise.withResolvers<Response>();
    const pendingTasks = Promise.withResolvers<Response>();
    const { artifact } = await captureArtifact(async () => {
      mountCalendar({ section: 'calendar', id: '2026-05-06', sub: 'p1' }, url => {
        if (url.pathname === '/api/task-occurrences') return pendingOccurrences.promise;
        if (url.pathname === '/api/tasks') return pendingTasks.promise;
      });
      const substituteBtn = await screen.findByRole('button', {
        name: /2026\/05\/06 水曜日 振替休日/,
      });
      expect(within(substituteBtn).getByText('振替休日')).toBeVisible();
      expect(substituteBtn.parentElement).toHaveAttribute('data-holiday', 'true');
      expect(screen.getByText('憲法記念日')).toBeVisible();
      expect(screen.getByText('みどりの日')).toBeVisible();
      expect(screen.getByText('こどもの日')).toBeVisible();

      pendingOccurrences.resolve(ok([]));
      pendingTasks.resolve(ok([]));
      await Promise.all([pendingOccurrences.promise, pendingTasks.promise]);
      flush();
    }, { scenario: 'calendar-holidays-month-immediate' });
    expectNoDiagnostics(artifact);
  });

  test('月表示・日別パネル・週表示・リスト表示で国民の休日を含む祝日名を一貫して表示する', async () => {
    const { artifact } = await captureArtifact(async () => {
      mountCalendar({ section: 'calendar', id: '2026-09-22', sub: 'p1' });
      const citizensBtn = await screen.findByRole('button', {
        name: /2026\/09\/22 火曜日 国民の休日/,
      });
      expect(within(citizensBtn).getByText('国民の休日')).toBeVisible();
      expect(screen.getByText('敬老の日')).toBeVisible();
      expect(screen.getByText('秋分の日')).toBeVisible();

      // 日別詳細パネルを開いて祝日バッジが表示されること
      fireEvent.click(within(citizensBtn).getByText('国民の休日'));
      flush();
      const detailHeading = screen.getByRole('heading', { level: 2 });
      expect(detailHeading).toHaveTextContent('2026/09/22（火）');
      expect(detailHeading).toHaveTextContent('国民の休日');

      // 週表示ヘッダに祝日名が表示されること
      fireEvent.click(screen.getByRole('button', { name: '週' }));
      flush();
      const weekCitizensBtn = screen.getByRole('button', {
        name: /2026\/09\/22 火曜日 国民の休日/,
      });
      expect(within(weekCitizensBtn).getByText('国民の休日')).toBeVisible();
      expect(weekCitizensBtn).toHaveAttribute('data-holiday', 'true');
      expect(screen.getByRole('button', { name: /2026\/09\/21 月曜日 敬老の日/ })).toBeVisible();
      expect(screen.getByRole('button', { name: /2026\/09\/23 水曜日 秋分の日/ })).toBeVisible();

      // リスト表示に祝日名が表示されること
      fireEvent.click(screen.getByRole('button', { name: 'リスト' }));
      flush();
      expect(screen.getByRole('heading', { level: 3, name: /2026\/09\/21（月）.*敬老の日/ })).toBeVisible();
      expect(screen.getByRole('heading', { level: 3, name: /2026\/09\/22（火）.*国民の休日/ })).toBeVisible();
      expect(screen.getByRole('heading', { level: 3, name: /2026\/09\/23（水）.*秋分の日/ })).toBeVisible();
    }, { scenario: 'calendar-holidays-all-views' });
    expectNoDiagnostics(artifact);
  });
});
