export const durations = {
  write: 12 * 60_000, read: 18 * 60_000, music: 8 * 60_000, rest: 6 * 60_000, draw: 10 * 60_000,
} as const;
export type Activity = keyof typeof durations;
const activities = Object.keys(durations) as Activity[];
export const WORK_LIMIT = 128;
const day = 24 * 60 * 60_000;

// A compact, reproducible score or illustration. Never load markup, URLs or audio from a snapshot.
export type Work = {
  id: string;
  kind: 'music' | 'draw';
  title: string;
  createdAt: number;
  seed: number;
};
export type Life = {
  activity: Activity;
  updatedAt: number;
  elapsed: Record<Activity, number>;
  progress: number;
  works: Work[];
};

// Read-only hints translated by the character binding. No secondary emotion or relationship state.
export type LifeHints = {
  interests?: Partial<Record<Activity, number>>;
  goal?: Activity;
  mood?: number;
  energy?: number;
};

export function createLife(now: number): Life {
  return {
    activity: 'write', updatedAt: now, progress: 0, works: [],
    elapsed: { write: 0, read: 0, music: 0, rest: 0, draw: 0 },
  };
}

function seedAt(time: number) {
  const x = Math.imul(time ^ Math.floor(time / 0x100000000), 0x9e3779b1);
  return (x ^ (x >>> 16)) & 0x7fffffff;
}

function sequence(seed: number) {
  let state = seed;
  return () => {
    state = (Math.imul(1664525, state) + 1013904223) >>> 0;
    return state / 0x100000000;
  };
}

function decide(previous: Activity, elapsed: Life['elapsed'], time: number, hints: LifeHints): Activity {
  const random = sequence(seedAt(time));
  const hour = new Date(time).getHours();
  const night = hour < 6 || hour >= 22;
  const energy = hints.energy ?? (night ? 0.2 : 0.65);
  const mood = hints.mood ?? 0;
  const needs = {
    rest: (1 - energy) * 0.9,
    music: 0.35 + mood * 0.2,
    write: energy * 0.6,
    draw: energy * 0.5 + mood * 0.2,
    read: (night ? 0.55 : 0.4) - mood * 0.2,
  };
  let best = -Infinity;
  let choice: Activity = 'rest';
  for (const candidate of activities) {
    if (candidate === previous) continue;
    const score = needs[candidate] + random() + elapsed[candidate] / durations[candidate] * 0.6
      + (hints.interests?.[candidate] ?? 0) + (hints.goal === candidate ? 2 : 0);
    if (score > best) {
      best = score;
      choice = candidate;
    }
  }
  return choice;
}

function addWork(works: Work[], kind: Work['kind'], time: number): Work[] {
  const id = `${kind}-${time}`;
  if (works.length >= WORK_LIMIT || works.some(work => work.id === id)) return works;
  const seed = seedAt(time);
  const names = kind === 'music' ? ['小夜曲', '子守唄', '四小節', 'オルゴール'] : ['水鏡', '湖畔', '月影', 'さざ波'];
  const colors = ['茜色', '薄明', '花霞', '群青', '琥珀', '春風', '桜色', '朝露'];
  const title = `${colors[(seed >>> 8) % colors.length]}の${names[(seed >>> 16) % names.length]}`;
  return [{ id, kind, title, createdAt: time, seed }, ...works];
}

export function advanceLife(life: Life, now: number, paused: boolean, hints: LifeHints = {}): Life {
  if (!Number.isFinite(now) || now <= life.updatedAt) return life;
  if (paused) return { ...life, updatedAt: now };
  const elapsed = { ...life.elapsed };
  let { activity, works } = life;
  // Simulate at most a day of missed decisions. A stale snapshot must never flood the room with work.
  let cursor = Math.max(life.updatedAt, now - day);
  while (cursor < now) {
    const remaining = durations[activity] - elapsed[activity];
    if (now - cursor < remaining) {
      elapsed[activity] += now - cursor;
      break;
    }
    cursor += remaining;
    elapsed[activity] = 0;
    if ((activity === 'draw' || activity === 'music') && (!works[0] || cursor - works[0].createdAt >= day / 6)) {
      works = addWork(works, activity, cursor);
    }
    activity = decide(activity, elapsed, cursor, hints);
  }
  return { activity, works, elapsed, updatedAt: now, progress: elapsed[activity] / durations[activity] };
}

export function chooseActivity(life: Life, activity: Activity, now: number): Life {
  const next = advanceLife(life, now, false);
  return { ...next, activity, progress: next.elapsed[activity] / durations[activity] };
}

export function finishWork(life: Life, kind: Work['kind'], now: number): Life {
  const next = advanceLife(life, now, false);
  const works = addWork(next.works, kind, next.updatedAt);
  if (works === next.works) return next;
  return {
    ...next, works, elapsed: { ...next.elapsed, [kind]: 0 },
    progress: next.activity === kind ? 0 : next.progress,
  };
}

export function removeWork(life: Life, id: string): Life {
  return { ...life, works: life.works.filter(work => work.id !== id) };
}

function isWork(raw: unknown): raw is Work {
  if (!raw || typeof raw !== 'object') return false;
  const work = raw as Work;
  return (work.kind === 'music' || work.kind === 'draw')
    && Number.isSafeInteger(work.createdAt) && work.createdAt >= 0 && work.createdAt <= 8.64e15
    && work.id === `${work.kind}-${work.createdAt}`
    && Number.isSafeInteger(work.seed) && work.seed >= 0 && work.seed <= 0x7fffffff
    && typeof work.title === 'string' && work.title.length > 0 && work.title.length <= 24;
}

export function restoreLife(raw: unknown, now: number): Life {
  const life = createLife(now);
  if (!raw || typeof raw !== 'object') return life;
  const saved = raw as Partial<Life>;
  if (saved.activity && activities.includes(saved.activity)) life.activity = saved.activity;
  for (const key of activities) {
    const value = saved.elapsed?.[key];
    if (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value < durations[key]) {
      life.elapsed[key] = value;
    }
  }
  life.progress = life.elapsed[life.activity] / durations[life.activity];
  if (Array.isArray(saved.works)) {
    const found = new Set<string>();
    for (const work of saved.works) {
      if (!isWork(work) || found.has(work.id)) continue;
      const { id, kind, seed, createdAt, title } = work;
      life.works.push({ id, kind, seed, createdAt, title });
      found.add(id);
      if (life.works.length === WORK_LIMIT) break;
    }
    life.works.sort((a, b) => b.createdAt - a.createdAt);
  }
  const timestamp = saved.updatedAt;
  if (typeof timestamp === 'number' && Number.isSafeInteger(timestamp) && timestamp >= 0 && timestamp < now) {
    life.updatedAt = timestamp;
  }
  return advanceLife(life, now, false);
}

// Four bars of pentatonic melody over descending bass and a tonic cadence.
function music(seed: number) {
  const random = sequence(seed);
  const rate = 24_000;
  const beat = 60 / (86 + Math.floor(random() * 20));
  const tonic = 60 + Math.floor(random() * 5);
  const samples = new Float32Array(Math.ceil((beat * 16 + 1) * rate));
  function pluck(note: number, start: number, length: number, level: number) {
    const pitch = 2 * Math.PI * 440 * 2 ** ((tonic + note - 69) / 12);
    const offset = Math.round(start * beat * rate);
    const size = Math.min(Math.round(length * beat * rate), samples.length - offset);
    for (let i = 0; i < size; i++) {
      const t = i / rate;
      const envelope = Math.min(1, t * 100, (size - i) / 512) * Math.exp(-3.2 * t);
      const wave = Math.sin(t * pitch) + 0.24 * Math.sin(2.004 * t * pitch) + 0.08 * Math.sin(4 * t * pitch);
      samples[offset + i] = samples[offset + i]! + level * envelope * wave;
    }
  }
  const scale = [0, 2, 4, 7, 9, 12, 14, 16, 19];
  const motif = Array.from({ length: 5 }, () => Math.floor(random() * 5) + 2);
  const chords = [[-12, -5, 4], [-15, -8, 0], [-17, -10, 2], [-12, -5, 4]];
  chords.forEach((chord, bar) => {
    const start = bar * 4;
    chord.forEach((note, i) => pluck(note, start + i / 2, 2.25, i ? 0.09 : 0.18));
    if (bar === 3) {
      pluck(9, start, 1, 0.23);
      pluck(7, start + 1, 1, 0.21);
      pluck(12, start + 2, 3, 0.27);
    } else {
      [0, 0.75, 1, 2, 3].forEach((position, i) => {
        const index = motif[i]! + (bar === 1 ? -2 : bar === 2 && i >= 3 ? 2 : 0);
        pluck(scale[index]!, start + position, 1.7, i === 1 ? 0.13 : 0.24);
      });
    }
  });
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const wav = new DataView(buffer);
  const text = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i++) wav.setUint8(offset + i, value.charCodeAt(i));
  };
  text(0, 'RIFF');
  wav.setUint32(4, buffer.byteLength - 8, true);
  text(8, 'WAVEfmt ');
  wav.setUint32(16, 16, true);
  wav.setUint16(20, 1, true);
  wav.setUint16(22, 1, true);
  wav.setUint32(24, rate, true);
  wav.setUint32(28, rate * 2, true);
  wav.setUint16(32, 2, true);
  wav.setUint16(34, 16, true);
  text(36, 'data');
  wav.setUint32(40, buffer.byteLength - 44, true);
  samples.forEach((sample, i) => wav.setInt16(44 + 2 * i, Math.round(32767 * Math.tanh(sample)), true));
  return new Blob([buffer], { type: 'audio/wav' });
}

function illustration(seed: number) {
  const random = sequence(seed);
  const int = (size: number) => Math.floor(random() * size);
  const palettes = [
    ['#603d7a', '#ff998a', '#ffe4ad', '#50335c'], ['#314375', '#9b9ed1', '#fcd8cc', '#252b55'],
    ['#825492', '#ffa6c9', '#ffedd6', '#58305e'], ['#142c58', '#3c67a2', '#a3dfee', '#182545'],
    ['#7d4561', '#fe9952', '#fff4cc', '#412a47'], ['#266c75', '#83bfa9', '#fff1c1', '#17425a'],
    ['#825596', '#e09ab2', '#ffe4e6', '#553365'], ['#4c8391', '#e1c4c8', '#faf5d4', '#344760'],
  ];
  const [sky, mist, light, ink] = palettes[(seed >>> 8) % palettes.length]!;
  const x = 320 + int(310);
  const y = 130 + int(120);
  const parts = [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 640" width="900" height="640">`,
    `<defs><linearGradient id="g" x2="0" y2="1"><stop stop-color="${sky}"/><stop offset=".4" stop-color="${mist}"/><stop offset=".64" stop-color="${light}"/><stop offset="1" stop-color="${sky}"/></linearGradient></defs>`,
    '<rect width="900" height="640" fill="url(#g)"/>',
    `<circle cx="${x}" cy="${y}" r="64" fill="${light}" opacity=".15"/><circle cx="${x}" cy="${y}" r="47" fill="${light}"/>`,
  ];
  for (let i = 0; i < 90; i++) {
    parts.push(`<circle cx="${int(900)}" cy="${int(270)}" r="${int(3) + 0.4}" fill="#fff" opacity=".6"/>`);
  }
  for (let layer = 0; layer < 3; layer++) {
    const height = 240 + 52 * layer;
    const ridge = Array.from({ length: 11 }, (_, i) => `L${i * 90} ${height + int(80)}`).join('');
    parts.push(`<path d="M0 416${ridge}V416Z" fill="${ink}" opacity="${0.28 + layer * 0.22}"/>`);
  }
  for (let i = 0; i < 130; i++) {
    const row = int(224);
    const at = i % 2 ? int(900) : x + int(90 + row) - (90 + row) / 2;
    parts.push(`<path d="M${at} ${416 + row}h${int(52) + 4}" stroke="${light}" stroke-width="${1 + row / 130}" opacity="${i % 2 ? 0.25 : 0.7}"/>`);
  }
  parts.push(`<path d="M-20 530Q135 340 86 210T114 -10M92 236Q150 160 291 146M109 90Q181 38 226 38" fill="none" stroke="${ink}" stroke-width="12"/>`);
  for (let i = 0; i < 95; i++) {
    const cx = int(290);
    const cy = i < 45 ? 16 + int(88) : 135 + int(64) + (250 - cx) * 0.24;
    parts.push(`<g transform="translate(${cx} ${cy}) rotate(${int(90)}) scale(${0.4 + int(10) / 10})" fill="${['#ffc6d5', '#ff8ba8', '#fff1eb'][int(3)]}">`);
    for (let angle = 0; angle < 360; angle += 72) {
      parts.push(`<ellipse transform="rotate(${angle})" cy="-9" rx="7" ry="9"/>`);
    }
    parts.push('<circle r="3" fill="#ec9d54"/></g>');
  }
  parts.push('</svg>');
  return new Blob(parts, { type: 'image/svg+xml' });
}

export function workBlob(work: Work): Blob {
  return work.kind === 'music' ? music(work.seed) : illustration(work.seed);
}
