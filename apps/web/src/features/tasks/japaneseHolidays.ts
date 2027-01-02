// Japanese national holidays computed purely client-side according to the
// Act on National Holidays (国民の祝日に関する法律), including fixed holidays,
// Happy Mondays, vernal/autumnal equinoxes, substitute holidays (振替休日),
// and citizens' holidays (国民の休日).

const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const yearCache = new Map<number, ReadonlyMap<string, string>>();

function formatUtcDay(year: number, month: number, day: number): string {
  return `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

function parseUtcMs(day: string): number {
  const year = Number(day.slice(0, 4));
  const month = Number(day.slice(5, 7));
  const date = Number(day.slice(8, 10));
  return Date.UTC(year, month - 1, date);
}

function addUtcDays(day: string, offset: number): string {
  const dt = new Date(parseUtcMs(day) + offset * 86_400_000);
  return formatUtcDay(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate());
}

function utcWeekday(day: string): number {
  return new Date(parseUtcMs(day)).getUTCDay();
}

function nthMonday(year: number, month: number, nth: number): number {
  const firstDow = new Date(Date.UTC(year, month - 1, 1)).getUTCDay();
  const firstMonday = 1 + ((8 - firstDow) % 7);
  return firstMonday + (nth - 1) * 7;
}

function vernalEquinoxDay(year: number): number {
  if (year <= 1979) {
    return Math.floor(20.8357 + 0.242194 * (year - 1980) - Math.floor((year - 1983) / 4));
  }
  if (year <= 2099) {
    return Math.floor(20.8431 + 0.242194 * (year - 1980) - Math.floor((year - 1980) / 4));
  }
  return Math.floor(21.851 + 0.242194 * (year - 1980) - Math.floor((year - 1980) / 4));
}

function autumnalEquinoxDay(year: number): number {
  if (year <= 1979) {
    return Math.floor(23.2588 + 0.242194 * (year - 1980) - Math.floor((year - 1983) / 4));
  }
  if (year <= 2099) {
    return Math.floor(23.2488 + 0.242194 * (year - 1980) - Math.floor((year - 1980) / 4));
  }
  return Math.floor(24.2488 + 0.242194 * (year - 1980) - Math.floor((year - 1980) / 4));
}

function buildYearHolidays(year: number): ReadonlyMap<string, string> {
  const base = new Map<string, string>();
  const add = (month: number, day: number, name: string) => {
    base.set(formatUtcDay(year, month, day), name);
  };

  if (year < 1948) return base;

  // Fixed & Happy Monday & Equinox national holidays (国民の祝日)
  add(1, 1, '元日');
  add(1, year >= 2000 ? nthMonday(year, 1, 2) : 15, '成人の日');
  if (year >= 1967) add(2, 11, '建国記念の日');
  if (year >= 2020) add(2, 23, '天皇誕生日');
  add(3, vernalEquinoxDay(year), '春分の日');
  add(4, 29, year >= 2007 ? '昭和の日' : year >= 1989 ? 'みどりの日' : '天皇誕生日');
  add(5, 3, '憲法記念日');
  if (year >= 2007) add(5, 4, 'みどりの日');
  add(5, 5, 'こどもの日');

  if (year >= 1996) {
    const marineDay =
      year === 2020 ? 23 : year === 2021 ? 22 : year >= 2003 ? nthMonday(year, 7, 3) : 20;
    add(7, marineDay, '海の日');
  }

  if (year >= 2016) {
    const mountainDay = year === 2020 ? 10 : year === 2021 ? 8 : 11;
    add(8, mountainDay, '山の日');
  }

  if (year >= 1966) {
    add(9, year >= 2003 ? nthMonday(year, 9, 3) : 15, '敬老の日');
  }
  add(9, autumnalEquinoxDay(year), '秋分の日');

  if (year >= 1966) {
    if (year === 2020) {
      add(7, 24, 'スポーツの日');
    } else if (year === 2021) {
      add(7, 23, 'スポーツの日');
    } else if (year >= 2020) {
      add(10, nthMonday(year, 10, 2), 'スポーツの日');
    } else if (year >= 2000) {
      add(10, nthMonday(year, 10, 2), '体育の日');
    } else {
      add(10, 10, '体育の日');
    }
  }

  add(11, 3, '文化の日');
  add(11, 23, '勤労感謝の日');
  if (year >= 1989 && year <= 2018) add(12, 23, '天皇誕生日');

  const holidays = new Map<string, string>(base);

  // Substitute holidays (振替休日)
  if (year >= 1973) {
    for (const day of base.keys()) {
      if (utcWeekday(day) !== 0) continue;
      let candidate = addUtcDays(day, 1);
      if (year >= 2007) {
        while (base.has(candidate)) {
          candidate = addUtcDays(candidate, 1);
        }
      }
      if (!holidays.has(candidate)) {
        holidays.set(candidate, '振替休日');
      }
    }
  }

  // Citizens' holidays (国民の休日): a weekday sandwiched between two national holidays
  if (year >= 1986) {
    for (const day of base.keys()) {
      const middle = addUtcDays(day, 1);
      const after = addUtcDays(day, 2);
      if (base.has(after) && !holidays.has(middle) && utcWeekday(middle) !== 0) {
        holidays.set(middle, '国民の休日');
      }
    }
  }

  return holidays;
}

/** Returns a map of `YYYY-MM-DD -> holiday name` for the given calendar year. */
export function japaneseHolidaysForYear(year: number): ReadonlyMap<string, string> {
  if (!Number.isInteger(year) || year < 1948 || year > 2150) return new Map();
  let cached = yearCache.get(year);
  if (!cached) {
    cached = buildYearHolidays(year);
    yearCache.set(year, cached);
  }
  return cached;
}

/** Returns the Japanese holiday name for a `YYYY-MM-DD` date, or `undefined`. */
export function japaneseHoliday(day: string): string | undefined {
  const match = DAY_RE.exec(day);
  if (!match) return undefined;
  return japaneseHolidaysForYear(Number(match[1])).get(day);
}
