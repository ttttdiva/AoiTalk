// 声の波形から 5 母音（あいうえお）の口形と、台詞の仮名に基づく閉唇（ま・ば・ぱ行）を作る純粋モジュール。
// DOM・通信・外部ライブラリに依存せず、Web（voice.ts）と正面ページ（home.js）の両方から使う。
//
// Third-party attributions (MIT):
// - LipTrack / VOWEL_SHAPES / vowel formant analysis / kana DP alignment adapted from
//   layered-avatar-studio (https://github.com/ushifuton/layered-avatar-studio,
//   commit c846b19b90e1daff41b18b2ab66abd99eefcdf72: src/engine/lipsync.ts,
//   tools/voice/analyze_vowels.py, tools/voice/add_close_from_text.py).
//   Copyright (c) 2026 Tenshi Hinanawi (MIT License).
// - LPC formant analysis originally ported from Keshin2D
//   (https://github.com/rotejin/Keshin2D, js/lipsync.js).
//   Copyright (c) 2026 ろてじん (MIT License).

const VOWELS = 'aiueo';

/** 基本 5 母音のフォルマント中心 [F1, F2] Hz（標準声域）。 */
const BASE_FORMANTS = [
  [780, 1250], // a
  [290, 2300], // i
  [330, 1350], // u
  [480, 1900], // e
  [480, 850],  // o
];

/** 鳴花ヒメの収録音声（83件）で調整したフォルマント倍率の既定値。 */
export const DEFAULT_SCALE = 1.4;

/** 全音量時の各母音の口形（open: 開き 0..1, wide: 横広がり -1..1, round: すぼめ 0..1）。 */
export const VOWEL_SHAPES = {
  a: { open: 0.95, wide: 0, round: 0 },
  i: { open: 0.32, wide: 1, round: 0 },
  u: { open: 0.46, wide: -1, round: 1 },
  e: { open: 0.56, wide: 0.6, round: 0 },
  o: { open: 0.8, wide: -0.7, round: 1 },
};

const SHAPE_LIST = [VOWEL_SHAPES.a, VOWEL_SHAPES.i, VOWEL_SHAPES.u, VOWEL_SHAPES.e, VOWEL_SHAPES.o];

const GATE = 0.012;
const SIGMA = 0.2;
const RELEASE = 0.076;
const CONTRAST = 3;
const SILENCE = 0.03;

const KANA = Object.create(null);
function addRow(row, cons, vowels = 'aiueo') {
  for (let i = 0; i < row.length; i++) KANA[row[i]] = [cons, vowels[i]];
}
addRow('あいうえお', '');
addRow('かきくけこ', 'k');
addRow('がぎぐげご', 'g');
addRow('さしすせそ', 's');
addRow('ざじずぜぞ', 'z');
addRow('たちつてと', 't');
addRow('だぢづでど', 'd');
addRow('なにぬねの', 'n');
addRow('はひふへほ', 'h');
addRow('ばびぶべぼ', 'b');
addRow('ぱぴぷぺぽ', 'p');
addRow('まみむめも', 'm');
addRow('やゆよ', 'y', 'auo');
addRow('らりるれろ', 'r');
addRow('わを', 'w', 'ao');
KANA['ゔ'] = ['v', 'u'];
KANA['ん'] = ['N', null];
KANA['っ'] = ['Q', null];

const SMALL_VOWEL = {
  'ゃ': 'a', 'ゅ': 'u', 'ょ': 'o',
  'ぁ': 'a', 'ぃ': 'i', 'ぅ': 'u', 'ぇ': 'e', 'ぉ': 'o',
};
const BILABIAL = new Set(['m', 'b', 'p']);
const PUNCT_RE = /^[\s、。，．,.・！？!?…―～~「」『』（）()［］[\]【】〈〉《》"'‘’“”：:;；/／\-－]$/;

/** 台詞を仮名の拍と、読み不明の連続列（漢字・英数字・その他）へ分ける。 */
function parseTextTokens(text) {
  const tokens = [];
  for (const raw of text) {
    let ch = raw;
    if (ch === 'ー') {
      const prev = tokens[tokens.length - 1];
      if (prev && prev.type === 'mora' && prev.vowel) {
        tokens.push({ type: 'mora', cons: '', vowel: prev.vowel });
      } else if (prev && prev.type === 'wild') {
        prev.chars++;
      }
      continue;
    }
    if (ch >= 'ァ' && ch <= 'ヴ') ch = String.fromCharCode(ch.charCodeAt(0) - 0x60);
    if (SMALL_VOWEL[ch]) {
      const prev = tokens[tokens.length - 1];
      if (prev && prev.type === 'mora' && prev.vowel !== null) {
        prev.vowel = SMALL_VOWEL[ch];
      } else {
        tokens.push({ type: 'mora', cons: '', vowel: SMALL_VOWEL[ch] });
      }
      continue;
    }
    if (KANA[ch]) {
      const [cons, vowel] = KANA[ch];
      tokens.push({ type: 'mora', cons, vowel });
      continue;
    }
    if (PUNCT_RE.test(raw)) continue;
    const prev = tokens[tokens.length - 1];
    if (prev && prev.type === 'wild') prev.chars++;
    else tokens.push({ type: 'wild', chars: 1 });
  }
  return tokens;
}

/**
 * 波形から 1 秒 rate コマの母音重みと音量を推定する。
 * 計算を軽くするため 12kHz 前後へ間引いてから LPC で F1/F2 を求める。
 */
export function analyzeVowels(samples, sampleRate, options = {}) {
  if (!samples || typeof samples.length !== 'number') throw new Error('samples must be array-like');
  if (!Number.isFinite(sampleRate) || sampleRate < 4000) throw new Error('invalid sampleRate');
  const minSamples = Math.max(64, Math.floor(sampleRate * 0.02));
  if (samples.length < minSamples) throw new Error('waveform too short');

  const rate = Number.isFinite(options.rate) && options.rate > 0 ? options.rate : 100;
  const scale = Number.isFinite(options.scale) && options.scale > 0 ? options.scale : DEFAULT_SCALE;

  const dec = Math.max(1, Math.round(sampleRate / 12000));
  const fs = sampleRate / dec;
  const P = Math.max(8, Math.round(fs / 1000) + 3);
  const hop = Math.max(1, Math.round(sampleRate / rate));
  const nFrames = Math.ceil(samples.length / hop);

  const decLen = Math.floor(samples.length / dec);
  const decBuf = new Float32Array(decLen);
  if (dec === 1) {
    for (let i = 0; i < decLen; i++) {
      const v = samples[i];
      if (!Number.isFinite(v)) throw new Error('non-finite sample');
      decBuf[i] = v;
    }
  } else {
    const inv = 1 / dec;
    for (let i = 0; i < decLen; i++) {
      let sum = 0;
      const base = i * dec;
      for (let d = 0; d < dec; d++) {
        const v = samples[base + d];
        if (!Number.isFinite(v)) throw new Error('non-finite sample');
        sum += v;
      }
      decBuf[i] = sum * inv;
    }
  }
  for (let i = decLen * dec; i < samples.length; i++) {
    if (!Number.isFinite(samples[i])) throw new Error('non-finite sample');
  }

  const winDec = Math.max(128, Math.round(0.0427 * fs));
  const winOrig = winDec * dec;
  const ham = new Float64Array(winDec);
  const hamDen = Math.max(1, winDec - 1);
  for (let i = 0; i < winDec; i++) ham[i] = 0.54 - 0.46 * Math.cos((2 * Math.PI * i) / hamDen);

  const f1Lo = Math.round(220 * Math.min(Math.max(scale, 0.8), 1.15));
  const f1Hi = Math.round(1200 * Math.max(1, scale * 0.85));
  const f2Hi = Math.min(Math.floor(fs / 2) - 200, Math.round(3000 * Math.max(1, scale)));
  const fStart = 150;
  const fEnd = Math.min(Math.floor(fs / 2) - 100, f2Hi + 100);
  const fStep = 20;
  const nFreq = Math.max(1, Math.floor((fEnd - fStart) / fStep) + 1);
  const cosT = new Float64Array(nFreq * P);
  const sinT = new Float64Array(nFreq * P);
  for (let fi = 0; fi < nFreq; fi++) {
    const w = (2 * Math.PI * (fStart + fi * fStep)) / fs;
    const off = fi * P;
    for (let k = 1; k <= P; k++) {
      cosT[off + k - 1] = Math.cos(k * w);
      sinT[off + k - 1] = Math.sin(k * w);
    }
  }

  const x = new Float64Array(winDec);
  const R = new Float64Array(P + 1);
  const a = new Float64Array(P + 1);
  const tArr = new Float64Array(P + 1);
  const centers = BASE_FORMANTS.map(([f1, f2]) => [f1 * scale, f2 * scale]);

  const dt = 1 / rate;
  const kAtk = 1 - Math.exp(-dt / 0.03);
  const kRel = 1 - Math.exp(-dt / 0.075);
  const kW = 1 - Math.exp(-dt / 0.05);
  const invTwoSig2 = 1 / (2 * SIGMA * SIGMA);

  let stVol = 0;
  let stF1 = 0;
  let stF2 = 0;
  const stW = [0, 0, 0, 0, 0];
  const wOut = new Array(nFrames);
  const volOut = new Array(nFrames);

  for (let frame = 0; frame < nFrames; frame++) {
    const start = frame * hop;
    const end = Math.min(samples.length, start + winOrig);
    let sumSq = 0;
    let zc = 0;
    let prevSign = start < end ? samples[start] >= 0 : false;
    for (let i = start; i < end; i++) {
      const v = samples[i];
      sumSq += v * v;
      const sign = v >= 0;
      if (i > start && sign !== prevSign) zc++;
      prevSign = sign;
    }
    const rms = Math.sqrt(sumSq / winOrig);
    const zcr = (zc * sampleRate) / (2 * winOrig);

    let f1 = 0;
    let f2 = 0;
    if (rms > GATE * 0.6) {
      const dStart = Math.floor(start / dec);
      let prev = 0;
      for (let i = 0; i < winDec; i++) {
        const di = dStart + i;
        const s = di < decLen ? decBuf[di] : 0;
        x[i] = (s - 0.97 * prev) * ham[i];
        prev = s;
      }
      for (let k = 0; k <= P; k++) {
        let acc = 0;
        for (let i = k; i < winDec; i++) acc += x[i] * x[i - k];
        R[k] = acc;
      }
      if (R[0] >= 1e-9) {
        R[0] *= 1.0001;
        a.fill(0);
        a[0] = 1;
        let E = R[0];
        let stable = true;
        for (let i = 1; i <= P; i++) {
          let acc = R[i];
          for (let j = 1; j < i; j++) acc += a[j] * R[i - j];
          const rc = -acc / E;
          for (let j = 1; j < i; j++) tArr[j] = a[j];
          for (let j = 1; j < i; j++) a[j] = tArr[j] + rc * tArr[i - j];
          a[i] = rc;
          E *= 1 - rc * rc;
          if (!(E > 0)) { stable = false; break; }
        }
        if (stable) {
          let p2 = 0;
          let p1 = 0;
          let f2p = -1;
          for (let fi = 0; fi < nFreq; fi++) {
            const off = fi * P;
            let re = 1;
            let im = 0;
            for (let k = 0; k < P; k++) {
              re += a[k + 1] * cosT[off + k];
              im -= a[k + 1] * sinT[off + k];
            }
            const p = 1 / (re * re + im * im);
            const f = fStart + fi * fStep;
            if (p1 > p2 && p1 >= p && f > 190) {
              const pf = f - fStep;
              if (f1 === 0 && pf >= f1Lo && pf <= f1Hi) {
                f1 = pf;
              } else if (f1 > 0) {
                const lo = Math.max(f1 + 250 * Math.min(scale, 1.4), 650 * Math.min(scale, 1.4));
                if (pf >= lo && pf <= f2Hi && p1 > f2p) {
                  f2 = pf;
                  f2p = p1;
                }
              }
            }
            p2 = p1;
            p1 = p;
          }
        }
      }
    }

    const level = Math.min(1, Math.max(0, (rms - GATE) / (GATE * 9)));
    const ok = f1 > 0 && f2 > 0 && zcr < 3000;
    stVol += (level - stVol) * (level > stVol ? kAtk : kRel);
    if (ok && level > 0.02) {
      stF1 = stF1 ? stF1 + (f1 - stF1) * 0.5 : f1;
      stF2 = stF2 ? stF2 + (f2 - stF2) * 0.5 : f2;
      let sum = 0;
      const d = [0, 0, 0, 0, 0];
      for (let k = 0; k < 5; k++) {
        const aa = Math.log(stF1 / centers[k][0]);
        const bb = Math.log(stF2 / centers[k][1]);
        d[k] = Math.exp(-(aa * aa + bb * bb) * invTwoSig2) + 1e-6;
        sum += d[k];
      }
      for (let k = 0; k < 5; k++) stW[k] += (d[k] / sum - stW[k]) * kW;
    }
    wOut[frame] = [stW[0], stW[1], stW[2], stW[3], stW[4]];
    volOut[frame] = stVol;
  }

  return { version: 1, rate, vowels: 'aiueo', w: wOut, vol: volOut };
}

/** 母音重み列から母音核イベント [開始フレーム, 母音文字] を抽出する。 */
function nucleusEvents(w, vol, rate) {
  const n = vol.length;
  const events = [];
  for (let vi = 0; vi < 5; vi++) {
    let f = 0;
    while (f < n) {
      const wf = w[f];
      const mx = Math.max(wf[0], wf[1], wf[2], wf[3], wf[4]);
      if (vol[f] >= 0.2 && wf[vi] >= 0.5 && mx === wf[vi]) {
        const start = f;
        let peak = wf[vi];
        while (f < n && vol[f] > 0.1 && w[f][vi] >= 0.42) {
          if (w[f][vi] > peak) peak = w[f][vi];
          f++;
        }
        if (peak >= 0.5) events.push([start, VOWELS[vi]]);
      } else {
        f++;
      }
    }
  }
  events.sort((a, b) => a[0] - b[0]);
  const merged = [];
  const lastOf = Object.create(null);
  for (const ev of events) {
    const prev = lastOf[ev[1]];
    if (prev) {
      const gap = ev[0] - prev[0];
      const vi = VOWELS.indexOf(ev[1]);
      let hold = gap < rate * 0.09;
      if (!hold && gap <= rate * 0.28) {
        hold = true;
        for (let f = prev[0]; f < ev[0]; f++) {
          if (w[f][vi] < 0.25) { hold = false; break; }
        }
      }
      if (hold) continue;
    }
    merged.push(ev);
    lastOf[ev[1]] = ev;
  }
  const out = [];
  for (const ev of merged) {
    if (!out.length || ev[0] - out[out.length - 1][0] >= rate * 0.05) out.push(ev);
  }
  return out;
}

/**
 * 台詞の仮名と母音タイムラインを DP で対応付け、ま・ば・ぱ行の頭に閉唇印（0/1）を付ける。
 * 漢字・英数字などは長さ不定のワイルドカード拍として扱い、閉唇は付けない。
 * 合い方が悪い台詞では誤閉唇を避けるためすべて 0 を返す。
 */
export function alignCloseMarks(text, timeline) {
  const { w, vol, rate } = timeline;
  const n = vol.length;
  const close = new Array(n).fill(0);
  if (!text || typeof text !== 'string' || !n) return close;

  const tokens = parseTextTokens(text);
  const items = [];
  let wildChars = 0;
  let kanaCount = 0;
  let nonVowelKana = 0;
  let bilabialCount = 0;
  for (let ti = 0; ti < tokens.length; ti++) {
    const tok = tokens[ti];
    if (tok.type === 'wild') {
      items.push({ type: 'wild', chars: tok.chars });
      wildChars += tok.chars;
    } else if (tok.vowel !== null) {
      kanaCount++;
      if (BILABIAL.has(tok.cons)) bilabialCount++;
      items.push({ type: 'vowel', cons: tok.cons, vowel: tok.vowel, vi: VOWELS.indexOf(tok.vowel) });
    } else {
      nonVowelKana++;
    }
  }
  if (bilabialCount === 0 || kanaCount === 0) return close;

  const events = nucleusEvents(w, vol, rate);
  const S = items.length;
  const E = events.length;
  if (E === 0) return close;

  // 発話時間と拍数の整合チェック
  let speechFrames = 0;
  const st = new Int32Array(n);
  for (let f = 0; f < n; f++) {
    if (vol[f] >= 0.05) speechFrames++;
    st[f] = speechFrames;
  }
  const speechSec = speechFrames / rate;
  const minExpMora = kanaCount + nonVowelKana * 0.4 + wildChars * 0.5;
  const maxExpMora = kanaCount + nonVowelKana + wildChars * 3.5;
  if (speechSec < minExpMora * 0.035 || speechSec > maxExpMora * 0.45 + 0.45) return close;
  if (wildChars === 0 && (E > kanaCount * 2.2 + 2 || kanaCount > E * 3.0 + 3)) return close;

  const weights = items.map(it => (it.type === 'wild' ? Math.max(1, it.chars * 1.6) : 1));
  const totalW = weights.reduce((a, b) => a + b, 0);
  const hasWild = wildChars > 0;
  const exp1 = new Float64Array(S);
  let cum = 0;
  for (let i = 0; i < S; i++) {
    const target = ((cum + weights[i] * 0.5) / totalW) * Math.max(speechFrames, 1);
    cum += weights[i];
    let lo = 0;
    let hi = n - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (st[mid] < target) lo = mid + 1;
      else hi = mid;
    }
    exp1[i] = lo;
  }
  const perMora = Math.max(speechFrames, 1) / Math.max(totalW, 1);
  const sig1 = Math.max(perMora * (hasWild ? 1.8 : 1.2), rate * 0.1);

  const evWeights = events.map(([ef]) => {
    const mx = [0, 0, 0, 0, 0];
    const limit = Math.min(n, ef + 5);
    for (let f = ef; f < limit; f++) {
      const wf = w[f];
      for (let k = 0; k < 5; k++) if (wf[k] > mx[k]) mx[k] = wf[k];
    }
    return mx;
  });

  function runDP(expPos, sigma) {
    const INF = 1e9;
    const SKIP_S = 2.6;
    const SKIP_E = 2.6;
    const MISMATCH = 3.0;
    const WILD_ABS = 0.45;
    const WILD_EMPTY = 0.7;
    const dp = Array.from({ length: S + 1 }, () => new Float64Array(E + 1).fill(INF));
    const bp = Array.from({ length: S + 1 }, () => new Int8Array(E + 1));
    dp[0][0] = 0;
    for (let i = 0; i <= S; i++) {
      const it = i < S ? items[i] : null;
      for (let j = 0; j <= E; j++) {
        const cur = dp[i][j];
        if (cur >= INF) continue;
        if (it && it.type === 'wild') {
          if (j < E && cur + WILD_ABS < dp[i][j + 1]) {
            dp[i][j + 1] = cur + WILD_ABS;
            bp[i][j + 1] = 4;
          }
          const doneCost = bp[i][j] === 4 ? 0 : WILD_EMPTY;
          if (cur + doneCost < dp[i + 1][j]) {
            dp[i + 1][j] = cur + doneCost;
            bp[i + 1][j] = 5;
          }
        } else {
          if (it && j < E) {
            const exact = it.vowel === events[j][1];
            const prob = evWeights[j][it.vi];
            const vCost = exact ? 0 : Math.min(MISMATCH, 1.2 + (1 - prob) * 2.2);
            const dev = (events[j][0] - expPos[i]) / sigma;
            const c = vCost + (hasWild ? 0.8 : 1.2) * Math.min(dev * dev, 9);
            if (cur + c < dp[i + 1][j + 1]) {
              dp[i + 1][j + 1] = cur + c;
              bp[i + 1][j + 1] = 1;
            }
          }
          if (it && cur + SKIP_S < dp[i + 1][j]) {
            dp[i + 1][j] = cur + SKIP_S;
            bp[i + 1][j] = 2;
          }
          if (j < E && cur + SKIP_E < dp[i][j + 1]) {
            dp[i][j + 1] = cur + SKIP_E;
            bp[i][j + 1] = 3;
          }
        }
      }
    }
    const matched = new Map();
    let i = S;
    let j = E;
    let exact = 0;
    let mCount = 0;
    let wildEvs = 0;
    let probSum = 0;
    while (i > 0 || j > 0) {
      const b = bp[i][j];
      if (b === 1) {
        const it = items[i - 1];
        const ev = events[j - 1];
        const isExact = it.vowel === ev[1];
        const prob = evWeights[j - 1][it.vi];
        mCount++;
        probSum += prob;
        if (isExact) exact++;
        matched.set(i - 1, { frame: ev[0], exact: isExact, prob });
        i--;
        j--;
      } else if (b === 2) {
        i--;
      } else if (b === 3) {
        j--;
      } else if (b === 4) {
        wildEvs++;
        j--;
      } else if (b === 5) {
        i--;
      } else {
        break;
      }
    }
    return { matched, exact, mCount, wildEvs, avgProb: mCount ? probSum / mCount : 0, cost: dp[S][E] };
  }

  let res = runDP(exp1, sig1);
  if (res.exact >= 2) {
    const exp2 = new Float64Array(S);
    for (let idx = 0; idx < S; idx++) {
      const m = res.matched.get(idx);
      if (m && m.exact) {
        exp2[idx] = m.frame;
        continue;
      }
      let prev = null;
      let next = null;
      for (let k = idx - 1; k >= 0; k--) {
        const mk = res.matched.get(k);
        if (mk && mk.exact) { prev = [k, mk.frame]; break; }
      }
      for (let k = idx + 1; k < S; k++) {
        const mk = res.matched.get(k);
        if (mk && mk.exact) { next = [k, mk.frame]; break; }
      }
      if (prev && next) exp2[idx] = prev[1] + ((next[1] - prev[1]) * (idx - prev[0])) / (next[0] - prev[0]);
      else if (prev) exp2[idx] = prev[1] + (idx - prev[0]) * rate * 0.11;
      else if (next) exp2[idx] = next[1] - (next[0] - idx) * rate * 0.11;
      else exp2[idx] = exp1[idx];
    }
    const res2 = runDP(exp2, Math.max(rate * 0.09, 1));
    if (res2.exact >= res.exact) res = res2;
  }

  const exactRate = res.exact / kanaCount;
  const normCost = res.cost / Math.max(kanaCount + Math.max(0, E - res.wildEvs), 1);
  const minExact = kanaCount <= 2 ? 1 : Math.max(2, Math.ceil(kanaCount * 0.42));
  if (res.exact < minExact || exactRate < 0.42 || res.avgProb < 0.45 || normCost > 0.98) {
    return close;
  }

  for (let idx = 0; idx < S; idx++) {
    const it = items[idx];
    if (it.type !== 'vowel' || !BILABIAL.has(it.cons)) continue;
    const m = res.matched.get(idx);
    let onset = null;
    if (m && (m.exact || m.prob >= 0.28)) {
      onset = m.frame;
    } else {
      let prev = null;
      let next = null;
      for (let k = idx - 1; k >= 0; k--) {
        if (items[k].type === 'wild') break;
        const mk = res.matched.get(k);
        if (mk && mk.exact) { prev = [k, mk.frame]; break; }
      }
      for (let k = idx + 1; k < S; k++) {
        if (items[k].type === 'wild') break;
        const mk = res.matched.get(k);
        if (mk && mk.exact) { next = [k, mk.frame]; break; }
      }
      if (prev && next && next[0] - prev[0] <= 5) {
        onset = prev[1] + ((next[1] - prev[1]) * (idx - prev[0])) / (next[0] - prev[0]);
      } else if (prev && idx - prev[0] <= 2) {
        onset = prev[1] + (idx - prev[0]) * rate * 0.11;
      } else if (next && next[0] - idx <= 2) {
        onset = next[1] - (next[0] - idx) * rate * 0.11;
      }
    }
    if (onset === null) continue;
    const lead = Math.round((it.cons === 'm' ? 0.06 : 0.08) * rate);
    const a = Math.max(0, Math.round(onset) - lead);
    const b = Math.min(n, Math.max(a + 2, Math.round(onset) - Math.round(0.005 * rate)));
    for (let f = a; f < b; f++) close[f] = 1;
  }

  return close;
}

/** 1 秒 100 コマの口形テーブル。at(t) で滑らかに読む。 */
export class LipTrack {
  constructor(tl, opt = {}) {
    const n = tl.vol.length;
    const rate = tl.rate;
    this.rate = rate;
    this.duration = n / rate;
    this.lead = Number.isFinite(opt.lead) ? opt.lead : 0.02;

    const loud = new Float32Array(n);
    const rawO = new Float32Array(n);
    const rawW = new Float32Array(n);
    const rawR = new Float32Array(n);
    const useVowels = opt.vowels !== false;

    for (let i = 0; i < n; i++) {
      const v = tl.vol[i];
      const falling = i > 0 ? Math.min(0, v - tl.vol[i - 1]) * rate : 0;
      const l = Math.min(1, v + RELEASE * falling);
      loud[i] = l < SILENCE ? 0 : l;
      if (!useVowels) {
        rawO[i] = VOWEL_SHAPES.a.open;
        continue;
      }
      const wi = tl.w[i];
      let sum = 0;
      const e = [0, 0, 0, 0, 0];
      for (let k = 0; k < 5; k++) {
        const val = Math.max(0, wi[k]) ** CONTRAST;
        e[k] = val;
        sum += val;
      }
      if (sum <= 0) {
        rawO[i] = VOWEL_SHAPES.a.open;
        continue;
      }
      let o = 0;
      let w = 0;
      let r = 0;
      for (let k = 0; k < 5; k++) {
        const p = e[k] / sum;
        o += p * SHAPE_LIST[k].open;
        w += p * SHAPE_LIST[k].wide;
        r += p * SHAPE_LIST[k].round;
      }
      rawO[i] = o;
      rawW[i] = w;
      rawR[i] = r;
    }

    const smooth = Number.isFinite(opt.smooth) && opt.smooth > 0 ? opt.smooth : 0.08;
    const half = Math.max(1, Math.round(smooth * rate));
    const winLen = 2 * half - 1;
    const win = new Float64Array(winLen);
    let total = 0;
    for (let k = 0; k < winLen; k++) {
      const g = 0.5 + 0.5 * Math.cos((Math.PI * (k - half + 1)) / half);
      win[k] = g;
      total += g;
    }

    this.open = new Float32Array(n);
    this.wide = new Float32Array(n);
    this.round = new Float32Array(n);
    this.closed = new Uint8Array(n);
    const shut = new Float32Array(n);

    for (let i = 0; i < n; i++) {
      let o = 0;
      let l = 0;
      let w = 0;
      let r = 0;
      for (let k = 0; k < winLen; k++) {
        const j = i + k - half + 1;
        if (j < 0 || j >= n) continue;
        const q = win[k] * loud[j];
        o += q * rawO[j];
        l += q;
        w += q * rawW[j];
        r += q * rawR[j];
      }
      this.open[i] = o / total;
      this.wide[i] = l > 1e-6 ? w / l : i > 0 ? this.wide[i - 1] : 0;
      this.round[i] = l > 1e-6 ? r / l : i > 0 ? this.round[i - 1] : 0;
    }

    if (tl.close) {
      for (let m = 0; m < n; m++) {
        if (!tl.close[m]) continue;
        this.closed[m] = 1;
        const lo = Math.max(0, m - half + 1);
        const hi = Math.min(n, m + half);
        for (let i = lo; i < hi; i++) {
          const g = win[i - m + half - 1];
          if (g > shut[i]) shut[i] = g;
        }
      }
      for (let i = 0; i < n; i++) this.open[i] *= 1 - shut[i];
    }
  }

  /** 音声の時刻 t（秒）での口形を返す。範囲外は閉じる。 */
  at(t) {
    if (!Number.isFinite(t)) return { open: 0, wide: 0, round: 0 };
    const x = (t + this.lead) * this.rate;
    const n = this.open.length;
    if (!(x >= 0) || x >= n) return { open: 0, wide: 0, round: 0 };
    const i = Math.min(n - 1, Math.floor(x));
    const j = Math.min(n - 1, i + 1);
    const f = x - i;
    return {
      open: this.open[i] + (this.open[j] - this.open[i]) * f,
      wide: this.wide[i] + (this.wide[j] - this.wide[i]) * f,
      round: this.round[i] + (this.round[j] - this.round[i]) * f,
    };
  }
}

/** 波形・サンプリング周波数・任意の台詞から LipTrack を一括生成する。 */
export function analyzeLips(samples, sampleRate, text, options = {}) {
  const tl = analyzeVowels(samples, sampleRate, options);
  if (typeof text === 'string' && text.trim()) {
    tl.close = alignCloseMarks(text, tl);
  }
  return new LipTrack(tl, options);
}
