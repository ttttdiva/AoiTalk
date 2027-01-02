import { expect, test } from 'vitest';
import {
  advanceLife, chooseActivity, createLife, durations, finishWork, removeWork, restoreLife, workBlob, WORK_LIMIT,
} from './life';

const start = Date.UTC(2026, 6, 21, 12);
const minute = 60_000;

test('聞き入っている時間を除外し、前の活動を手元の進捗から再開する', () => {
  const first = advanceLife(createLife(start), start + 3 * minute, false);
  expect(first.progress).toBe(0.25);
  const listening = advanceLife(first, start + 40 * minute, true);
  expect(listening.progress).toBe(0.25);
  const read = chooseActivity(listening, 'read', start + 40 * minute);
  const resume = chooseActivity(read, 'write', start + 41 * minute);
  expect(resume.progress).toBe(0.25);
  expect(resume.elapsed.read).toBe(minute);
  expect(advanceLife(resume, start + 42 * minute, false).progress).toBeCloseTo(1 / 3);
  expect(first.elapsed.read).toBe(0);
  expect(advanceLife(resume, start, false)).toBe(resume);
});

test('活動が終わるまで目標に割り込ませず、復元後も重複して完成させない', () => {
  const hints = { goal: 'draw', interests: { draw: 1 }, energy: 0.8, mood: 0.2 } as const;
  const boundary = start + durations.write;
  const before = advanceLife(createLife(start), boundary - 1, false, hints);
  expect(before.activity).toBe('write');
  const drawing = advanceLife(before, boundary, false, hints);
  expect(drawing.activity).toBe('draw');
  expect(drawing.progress).toBe(0);
  const done = boundary + durations.draw;
  const saved = restoreLife(JSON.parse(JSON.stringify(drawing)), done);
  expect(saved.works).toMatchObject([{ createdAt: done, kind: 'draw' }]);
  expect(restoreLife(saved, done)).toEqual(saved);
  expect(finishWork(saved, 'draw', done).works).toHaveLength(1);
});

test('同じ活動時間ならタイマー間隔とオフライン復元で同じ状態になる', () => {
  let life = createLife(start);
  for (let i = 1; i <= 720; i++) life = advanceLife(life, start + i * minute, false);
  expect(restoreLife(createLife(start), start + 720 * minute)).toEqual(life);
  const later = restoreLife(life, start + 1000 * 24 * 60 * minute);
  expect(later.progress).toBeGreaterThanOrEqual(0);
  expect(later.progress).toBeLessThan(1);
  expect(later.works.length - life.works.length).toBeLessThanOrEqual(6);
  expect(later.works.slice(-life.works.length)).toEqual(life.works);
});

test('壊れた進捗と重複作品を除外し、時刻が巻き戻っても活動を再開できる', () => {
  const song = finishWork(createLife(start), 'music', start).works[0]!;
  const raw = {
    updatedAt: start + minute, activity: '__proto__', progress: 2,
    elapsed: { write: -1, read: Infinity, music: '1234', rest: durations.rest, draw: minute },
    works: [null, { ...song, id: 'invalid' }, { ...song, html: 'unexpected' }, song],
  };
  const restored = restoreLife(raw, start);
  expect(restored).toEqual({
    ...createLife(start), elapsed: { write: 0, read: 0, music: 0, rest: 0, draw: minute }, works: [song],
  });
  expect(restoreLife(undefined, start)).toEqual(createLife(start));
});

test('作品数が上限に達しても以前の作品を上書きしない', () => {
  let life = createLife(start);
  for (let i = 0; i < WORK_LIMIT; i++) life = finishWork(life, 'draw', start + i);
  expect(life.works).toHaveLength(WORK_LIMIT);
  const full = finishWork(life, 'music', start + WORK_LIMIT);
  expect(full.works).toEqual(life.works);
  const smaller = removeWork(full, full.works[1]!.id);
  expect(smaller.works).toHaveLength(WORK_LIMIT - 1);
  expect(finishWork(smaller, 'music', start + WORK_LIMIT).works[0]?.kind).toBe('music');
});

async function bytes(blob: Blob): Promise<Uint8Array> {
  const reader = new FileReader();
  const data = new Promise<ArrayBuffer>((resolve, reject) => {
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(reader.error);
  });
  reader.readAsArrayBuffer(blob);
  return new Uint8Array(await data);
}

test('曲の実体は無音でないPCM WAVで、保存後も同じ旋律を再現する', async () => {
  const life = finishWork(createLife(start), 'music', start);
  const song = workBlob(life.works[0]!);
  const wav = await bytes(song);
  expect(song.type).toBe('audio/wav');
  expect(new TextDecoder().decode(wav.slice(0, 4))).toBe('RIFF');
  expect(new TextDecoder().decode(wav.slice(8, 12))).toBe('WAVE');
  expect(new DataView(wav.buffer).getUint32(40, true)).toBe(wav.length - 44);
  expect(wav.slice(44).some(byte => byte !== 0)).toBe(true);
  const again = await bytes(workBlob(restoreLife(life, start).works[0]!));
  expect(wav.every((byte, index) => byte === again[index])).toBe(true);
});

test('絵は外部参照や保存した文字列の埋込を含まない独立したSVG', async () => {
  const draw = finishWork(createLife(start), 'draw', start).works[0]!;
  const art = workBlob({ ...draw, title: '<script>bad()</script>' });
  expect(art.type).toBe('image/svg+xml');
  const image = new DOMParser().parseFromString(new TextDecoder().decode(await bytes(art)), 'image/svg+xml');
  expect(image.documentElement.localName).toBe('svg');
  expect(image.querySelector('path')).not.toBeNull();
  expect(image.querySelector('script, image, [href], foreignObject, parsererror')).toBeNull();
});
