import { expect, test } from 'vitest';
import {
  DEFAULT_SCALE,
  alignCloseMarks,
  analyzeLips,
  analyzeVowels,
} from '../../../../../resources/companion-front/lips.js';

const SR = 24000;
const BASE_FORMANTS: Record<'a' | 'i' | 'u' | 'e' | 'o', [number, number]> = {
  a: [780, 1250],
  i: [290, 2300],
  u: [330, 1350],
  e: [480, 1900],
  o: [480, 850],
};

/** 2次共振器で指定フォルマント（F1, F2）を持つ短い母音波形を合成する。 */
function synthVowel(vowel: 'a' | 'i' | 'u' | 'e' | 'o', durationSec: number, scale = DEFAULT_SCALE, f0 = 190): Float32Array {
  const n = Math.round(SR * durationSec);
  const [f1, f2] = BASE_FORMANTS[vowel].map(f => f * scale) as [number, number];
  const f3 = 3300 * (scale / 1.3);
  const out = new Float32Array(n);

  function resonator(input: Float32Array, freq: number, bw: number): Float32Array {
    const r = Math.exp((-Math.PI * bw) / SR);
    const a1 = -2 * r * Math.cos((2 * Math.PI * freq) / SR);
    const a2 = r * r;
    const gain = 1 - r;
    const y = new Float32Array(input.length);
    let y1 = 0;
    let y2 = 0;
    for (let i = 0; i < input.length; i++) {
      const v = gain * input[i]! - a1 * y1 - a2 * y2;
      y[i] = v;
      y2 = y1;
      y1 = v;
    }
    return y;
  }

  // 声帯パルス列（高調波を豊富に含む）
  const period = SR / f0;
  for (let i = 0; i < n; i++) {
    const phase = (i % period) / period;
    out[i] = phase < 0.08 ? 1 : -0.087;
  }

  // 直列フォルマントフィルタ（F1 → F2 → F3）
  const y1 = resonator(out, f1, 85);
  const y2 = resonator(y1, f2, 110);
  const y3 = resonator(y2, f3, 180);

  let peak = 0;
  for (let i = 0; i < n; i++) {
    const a = Math.abs(y3[i]!);
    if (a > peak) peak = a;
  }
  const norm = peak > 0 ? 0.55 / peak : 0;
  const fade = Math.min(Math.round(SR * 0.015), Math.floor(n / 4));
  for (let i = 0; i < n; i++) {
    let env = 1;
    if (i < fade) env = i / fade;
    else if (i >= n - fade) env = (n - 1 - i) / fade;
    y3[i] = y3[i]! * norm * env;
  }
  return y3;
}

function concatSegments(segments: Float32Array[]): Float32Array {
  const total = segments.reduce((acc, s) => acc + s.length, 0);
  const out = new Float32Array(total);
  let offset = 0;
  for (const seg of segments) {
    out.set(seg, offset);
    offset += seg.length;
  }
  return out;
}

function silence(durationSec: number): Float32Array {
  return new Float32Array(Math.round(SR * durationSec));
}

test('合成した 5 母音の波形で あ・い・う・え・お が分かれる', () => {
  const vowels = ['a', 'i', 'u', 'e', 'o'] as const;
  for (let vi = 0; vi < vowels.length; vi++) {
    const v = vowels[vi]!;
    const wave = synthVowel(v, 0.25);
    const tl = analyzeVowels(wave, SR);
    const mid = Math.floor(tl.w.length / 2);
    const weights = tl.w[mid]!;
    const best = weights.indexOf(Math.max(...weights));
    expect(best, `vowel ${v} weights=${weights.map(x => x.toFixed(2)).join(',')}`).toBe(vi);

    const track = analyzeLips(wave, SR);
    const shape = track.at(0.11);
    expect(shape.open).toBeGreaterThan(0.15);
    if (v === 'a') {
      expect(shape.open).toBeGreaterThan(0.6);
      expect(shape.round).toBeLessThan(0.2);
    } else if (v === 'i') {
      expect(shape.wide).toBeGreaterThan(0.5);
      expect(shape.round).toBeLessThan(0.2);
    } else if (v === 'u') {
      expect(shape.wide).toBeLessThan(-0.5);
      expect(shape.round).toBeGreaterThan(0.6);
    } else if (v === 'e') {
      expect(shape.wide).toBeGreaterThan(0.2);
      expect(shape.round).toBeLessThan(0.2);
    } else if (v === 'o') {
      expect(shape.open).toBeGreaterThan(0.45);
      expect(shape.round).toBeGreaterThan(0.6);
    }
  }
});

test('無音の波形では全時刻で口が閉じる', () => {
  const track = analyzeLips(silence(0.5), SR, 'まみむめも');
  for (let t = 0; t <= 0.5; t += 0.05) {
    expect(track.at(t).open).toBe(0);
  }
  expect(track.closed.every(v => v === 0)).toBe(true);
});

test('「まみむめも」の各拍の頭で口を閉じる', () => {
  const wave = concatSegments([
    silence(0.08),
    synthVowel('a', 0.16), silence(0.06),
    synthVowel('i', 0.16), silence(0.06),
    synthVowel('u', 0.16), silence(0.06),
    synthVowel('e', 0.16), silence(0.06),
    synthVowel('o', 0.16), silence(0.08),
  ]);
  const track = analyzeLips(wave, SR, 'まみむめも');
  const spans: [number, number][] = [];
  for (let i = 0; i < track.closed.length; i++) {
    if (track.closed[i] && (i === 0 || !track.closed[i - 1])) {
      let j = i;
      while (j < track.closed.length && track.closed[j]) j++;
      spans.push([i / track.rate, j / track.rate]);
    }
  }
  expect(spans.length).toBeGreaterThanOrEqual(4);
  for (const [start, end] of spans) {
    const mid = (start + end) / 2 - track.lead;
    expect(track.at(mid).open).toBeLessThan(0.05);
  }
});

test('漢字・英数字・記号まじりの台詞で例外が出ない', () => {
  const wave = concatSegments([
    silence(0.05),
    synthVowel('o', 0.14), silence(0.04),
    synthVowel('a', 0.14), silence(0.04),
    synthVowel('a', 0.14), silence(0.04),
    synthVowel('e', 0.14), silence(0.05),
  ]);
  const track = analyzeLips(wave, SR, '今日は2026年！また明日ね（AoiTalk）。');
  expect(track.duration).toBeGreaterThan(0.5);
  const shape = track.at(0.2);
  expect(Number.isFinite(shape.open)).toBe(true);
  expect(Number.isFinite(shape.wide)).toBe(true);
  expect(Number.isFinite(shape.round)).toBe(true);
});

test('音声と合わない台詞では誤って閉唇を付けない', () => {
  const wave = concatSegments([
    silence(0.06),
    synthVowel('a', 0.15), silence(0.05),
    synthVowel('a', 0.15), silence(0.05),
    synthVowel('a', 0.15), silence(0.05),
    synthVowel('a', 0.15), silence(0.05),
    synthVowel('a', 0.15), silence(0.06),
  ]);
  const tl = analyzeVowels(wave, SR);
  const wrongVowels = alignCloseMarks('ぷぴぷぴぷ', tl);
  expect(wrongVowels.every(v => v === 0)).toBe(true);

  const wrongLength = alignCloseMarks('むかしむかしあるところにばけものがいましたとさ', tl);
  expect(wrongLength.every(v => v === 0)).toBe(true);
});

test('壊れた波形や極端に短い波形は例外を投げてフォールバックできる', () => {
  expect(() => analyzeLips(new Float32Array(10), SR, 'ま')).toThrow();
  const broken = new Float32Array(2400);
  broken[100] = Number.NaN;
  expect(() => analyzeLips(broken, SR, 'ま')).toThrow();
  expect(() => analyzeLips(new Float32Array(2400), 1000, 'ま')).toThrow();
});
