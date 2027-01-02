// パラメータ → メッシュ変形。座標は 1984x3172 (Aポーズ画像の 2 倍) で y は下向き。
import { Rope } from "./physics.js";
import { CELLS, SHEET } from "./eyeart.js";

const RAD = Math.PI / 180;
const CX = 993, FOOT = 3110, NECK = 640;
const HC = { x: 993, y: 430, R: 270 }; // 頭の中心
export const PIVOT = [CX, FOOT];

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
export const smooth = (a, b, v) => {
  const t = clamp((v - a) / (b - a), 0, 1);
  return t * t * (3 - 2 * t);
};
const lerp = (a, b, t) => a + (b - a) * t;

/** 全パラメータと初期値。静止時 = Aポーズ画像。 */
export const DEFAULTS = {
  x: 0, y: 0, scale: 1, rot: 0,
  yaw: 0, lean: 0, hip: 0, bow: 0, squat: 0, breath: 0, shrug: 0,
  headX: 0, headY: 0, headZ: 0, headTX: 0, headTY: 0,
  armL: 0, foreL: 0, handL: 0, armR: 0, foreR: 0, handR: 0,
  raise: 0, wave: 0, waveHand: 0,
  eyeL: 1, eyeR: 1, smileL: 0, smileR: 0, lidLow: 0, eyeX: 0, eyeY: 0, iris: 1, eyeBig: 0, lidTilt: 0, star: 0,
  browLY: 0, browRY: 0, browLA: 0, browRA: 0, browIn: 0, browAlpha: 0.34,
  mouthForm: 1, mouthOpen: 0, mouthW: 1, mouthO: 0, mouthWave: 0, mouthX: 0, mouthY: 0, mouthSkew: 0, mouthJoy: 0, mouthOh: 0,
  cheek: 0, hatch: 0, flush: 0, ear: 0,
};

const ARM = {
  L: { S: [786, 790], E: [632, 1190], W: [430, 1480], s: 1 },
  R: { S: [1200, 790], E: [1354, 1190], W: [1556, 1480], s: -1 },
};
const UP = { S: [1200, 790], E: [1345, 1150], W: [1372, 850] };
const EYE = { L: { cx: 905, cy: 474 }, R: { cx: 1086, cy: 470 } };

function gridMesh(l, atlas, step) {
  const k = Math.max(1, Math.round(step / l.cell));
  const nx = Math.ceil(l.gx / k), ny = Math.ceil(l.gy / k);
  const map = new Map(), rest = [], uv = [], idx = [];
  const vert = (i, j) => {
    const key = j * (nx + 1) + i;
    let v = map.get(key);
    if (v === undefined) {
      const px = Math.min(i * k * l.cell, l.w), py = Math.min(j * k * l.cell, l.h);
      v = rest.length / 2;
      rest.push(l.x + px, l.y + py);
      uv.push((l.u + px) / atlas[0], (l.v + py) / atlas[1]);
      map.set(key, v);
    }
    return v;
  };
  for (let j = 0; j < ny; j++)
    for (let i = 0; i < nx; i++) {
      let on = false;
      for (let b = 0; b < k && !on; b++) for (let a = 0; a < k && !on; a++) on = l.occ[j * k + b]?.[i * k + a] === "1";
      if (!on) continue;
      const a = vert(i, j), b = vert(i + 1, j), c = vert(i, j + 1), d = vert(i + 1, j + 1);
      if ((i + j) & 1) idx.push(a, b, c, b, d, c);
      else idx.push(a, b, d, a, d, c);
    }
  return finish(rest, uv, idx);
}

function fineMesh(l, atlas, nx, ny) {
  const rest = [], uv = [], idx = [];
  for (let j = 0; j <= ny; j++)
    for (let i = 0; i <= nx; i++) {
      const px = (l.w * i) / nx, py = (l.h * j) / ny;
      rest.push(l.x + px, l.y + py);
      uv.push((l.u + px) / atlas[0], (l.v + py) / atlas[1]);
      if (i < nx && j < ny) {
        const a = j * (nx + 1) + i, b = a + 1, c = a + nx + 1, d = c + 1;
        idx.push(a, b, d, a, d, c);
      }
    }
  return finish(rest, uv, idx);
}

function finish(rest, uv, idx) {
  const r = new Float32Array(rest);
  return { rest: r, pos: new Float32Array(r), local: new Float32Array(r), uv: new Float32Array(uv), idx: new Uint16Array(idx), n: r.length / 2 };
}

export class Rig {
  constructor(model) {
    this.model = model;
    this.P = { ...DEFAULTS };
    this.layers = {};
    this.time = 0;
    this.windGain = 1; // 0 にすると風と布の波打ちが止まる (静止姿勢の比較用)
    const steps = {
      drapeL: 64, drapeR: 64, legL: 64, legR: 64, dress: 32, armL: 32, armR: 32, lockL: 32, lockR: 32,
      backHair: 32, frontHair: 32, face: 32, flush: 32, blush: 32, hatch: 16,
    };
    for (const l of model.layers) {
      const fine = /^(white|iris|low|crease|lash|brow)/.test(l.id);
      const m = fine ? fineMesh(l, model.atlas, 24, 8) : gridMesh(l, model.atlas, steps[l.id] ?? 32);
      this.layers[l.id] = Object.assign(m, { id: l.id, info: l });
    }
    // 口は専用テクスチャを貼る板
    this.mouthRect = { x: 913, y: 516, w: 160, h: 100 };
    const r = this.mouthRect;
    this.layers.mouth = Object.assign(fineMesh({ ...r, u: 0, v: 0 }, [r.w, r.h], 10, 6), { id: "mouth", info: r });

    // 笑い目のまつげと「きらきら」の瞳 (eyeart.js の絵を貼る板)
    for (const [n, q] of Object.entries(CELLS)) this.layers[n] = Object.assign(fineMesh(q, SHEET, 24, 6), { id: n, info: q });

    this.eyes = {};
    for (const s of "LR") {
      const e = model.eyes[s];
      this.eyes[s] = { ...e, up0: Float32Array.from(e.up), lo0: Float32Array.from(e.lo), up: new Float32Array(25), lo: new Float32Array(25), joy: Float32Array.from(model.smile[s]), k: 1, sm: 0, closed: 0 };
      this.eyes[s].y0 = (e.up[0] + e.up[24] + e.lo[0] + e.lo[24]) / 4;
      const w = this.layers["white" + s].info;
      this.eyes[s].mask = {
        map: [1 / model.atlas[0], 1 / model.atlas[1], (w.u - w.x) / model.atlas[0], (w.v - w.y) / model.atlas[1]],
        box: [w.x + 0.5, w.y + 0.5, w.x + w.w - 0.5, w.y + w.h - 0.5],
      };
    }
    this.N = 140;
    this.spine = { cx: new Float64Array(this.N), cy: new Float64Array(this.N), c: new Float64Array(this.N), s: new Float64Array(this.N), k: new Float64Array(this.N) };
    this.tmp = [0, 0];
    this.initRopes();
    this.prepare();
  }

  initRopes() {
    const R = (o) => new Rope(o);
    this.ropes = {
      lockL: R({ n: 9, len: 1900, g: 9500, drag: 1.7, wind: 1.0, seed: 1, max: 48, bend: 0.1 }),
      lockR: R({ n: 9, len: 1900, g: 9500, drag: 1.7, wind: 1.0, seed: 2, max: 48, bend: 0.1 }),
      drapeL: R({ n: 8, len: 2100, g: 9000, drag: 2.6, wind: 1.25, seed: 3, max: 42, bend: 0.1 }),
      drapeR: R({ n: 8, len: 2100, g: 9000, drag: 2.6, wind: 1.25, seed: 4, max: 42, bend: 0.1 }),
      tasL: R({ n: 3, len: 400, g: 6500, drag: 1.5, wind: 0.6, seed: 5, max: 62, bend: 0.12 }),
      tasR: R({ n: 3, len: 400, g: 6500, drag: 1.5, wind: 0.6, seed: 6, max: 62, bend: 0.12 }),
      cord: R({ n: 3, len: 310, g: 6000, drag: 1.8, wind: 0.35, seed: 7, stiff: 45, max: 42, bend: 0.2 }),
      ribbon: R({ n: 2, len: 190, g: 5000, drag: 2.4, wind: 0.25, seed: 8, stiff: 90, max: 32, bend: 0.2 }),
      charm: R({ n: 3, len: 330, g: 6000, drag: 1.6, wind: 0.4, seed: 9, stiff: 45, max: 42, bend: 0.2 }),
      skirtL: R({ n: 3, len: 780, g: 4200, drag: 3.2, stiff: 26, wind: 0.8, seed: 10 }),
      skirtR: R({ n: 3, len: 780, g: 4200, drag: 3.2, stiff: 26, wind: 0.8, seed: 11 }),
      frontC: R({ n: 3, len: 400, g: 2600, drag: 5, stiff: 150, wind: 0.8, seed: 12 }),
      frontL: R({ n: 3, len: 480, g: 2600, drag: 4, stiff: 90, wind: 1.0, seed: 13 }),
      frontR: R({ n: 3, len: 480, g: 2600, drag: 4, stiff: 90, wind: 1.0, seed: 14 }),
      backL: R({ n: 3, len: 480, g: 2600, drag: 3.6, stiff: 80, wind: 1.1, seed: 15 }),
      backR: R({ n: 3, len: 480, g: 2600, drag: 3.6, stiff: 80, wind: 1.1, seed: 16 }),
      upSleeve: R({ n: 3, len: 420, g: 4500, drag: 3, stiff: 40, wind: 0.8, seed: 17 }),
    };
  }

  /** 頂点ごとに変わらない重みを先に計算しておく。 */
  prepare() {
    const L = this.layers;
    const each = (m, f, size = 1) => {
      const w = new Float32Array(m.n * size);
      for (let i = 0; i < m.n; i++) {
        const v = f(m.rest[i * 2], m.rest[i * 2 + 1]);
        if (size === 1) w[i] = v;
        else for (let k = 0; k < size; k++) w[i * size + k] = v[k];
      }
      return w;
    };
    const zFace = (x, y) => {
      const nx = (x - 993) / 215, ny = (y - 450) / 330;
      return 0.74 * Math.sqrt(Math.max(0.06, 1 - nx * nx * 0.92 - ny * ny * 0.5));
    };
    for (const n of ["face", "flush", "blush", "hatch", "mouth", "whiteL", "whiteR", "irisL", "irisR", "lowL", "lowR", "creaseL", "creaseR", "lashL", "lashR", "browL", "browR", "joyL", "joyR"])
      L[n].z = each(L[n], zFace);
    this.zFace = zFace;
    // 頭頂では前髪と後ろ髪を同じ深さにして、うなずいても分け目が開かないようにする
    const zHair = (x, y) => {
      const nx = (x - 993) / 320, ny = (y - 430) / (y < 430 ? 335 : 700);
      return 0.98 * Math.sqrt(Math.max(0.04, 1 - nx * nx * 0.92 - ny * ny * 0.95));
    };
    L.frontHair.z = each(L.frontHair, zHair);
    L.backHair.z = each(L.backHair, (x, y) => lerp(-0.28 - 0.1 * smooth(120, 330, Math.abs(x - 993)), zHair(x, y), smooth(280, 200, y) * smooth(235, 175, Math.abs(x - 993))));
    for (const n of ["hornL", "hornR"]) L[n].z = each(L[n], (x, y) => 0.08 + 0.22 * smooth(60, 240, y));
    L.clip.z = each(L.clip, () => 0.02);
    // 前髪: 毛先ほど揺れる (中央・左・右で別々)
    L.frontHair.w = each(L.frontHair, (x, y) => {
      const l = smooth(900, 800, x), r = smooth(1086, 1186, x);
      const tipC = Math.pow(smooth(240, 510, y), 1.4), tipS = Math.pow(smooth(260, 690, y), 1.5);
      return [(1 - l - r) * tipC, l * tipS, r * tipS, clamp((y - 220) / 470, 0, 1)];
    }, 4);
    L.backHair.w = each(L.backHair, (x, y) => {
      const l = smooth(1040, 940, x);
      const t = Math.pow(smooth(300, 680, y), 1.3) * (0.45 + 0.55 * smooth(90, 330, Math.abs(x - 993)));
      // 角の横の跳ねっ毛 (犬の垂れ耳) の範囲
      const eL = smooth(760, 700, x) * smooth(445, 385, y), eR = smooth(1226, 1286, x) * smooth(445, 385, y);
      return [t * l, t * (1 - l), clamp((y - 220) / 470, 0, 1), eL, eR];
    }, 5);
    L.clip.w = each(L.clip, (x, y) => Math.pow(smooth(360, 510, y), 1.3));
    for (const s of "LR") {
      L["lock" + s].w = each(L["lock" + s], (x, y) => [smooth(300, 760, y), clamp((y - 220) / 1900, 0, 1)], 2);
      L["drape" + s].w = each(L["drape" + s], (x, y) => clamp((y - 960) / 2100, 0, 1));
      const A = ARM[s];
      // 腕: 上腕 / 前腕 / 手 の重み
      L["arm" + s].w = each(L["arm" + s], (x, y) => {
        const ax = A.W[0] - A.E[0], ay = A.W[1] - A.E[1], bx = A.E[0] - A.S[0], by = A.E[1] - A.S[1];
        const n1 = [ax / Math.hypot(ax, ay) + bx / Math.hypot(bx, by), ay / Math.hypot(ax, ay) + by / Math.hypot(bx, by)];
        const q = Math.hypot(...n1);
        const e = ((x - A.E[0]) * n1[0] + (y - A.E[1]) * n1[1]) / q;
        const h = ((x - A.W[0]) * ax + (y - A.W[1]) * ay) / Math.hypot(ax, ay);
        return [smooth(-110, 110, e), smooth(-6, 60, h)];
      }, 2);
      L["shoulder" + s].w = each(L["shoulder" + s], (x, y) => smooth(150, 250, Math.abs(x - 993)) * smooth(700, 820, y));
    }
    // 服: 胴の丸みとスカートの揺れ
    L.dress.z = each(L.dress, (x, y) => this.bodyZ(x, y));
    L.lining.z = each(L.lining, (x, y) => -40);
    L.dress.w = each(L.dress, (x, y) => [Math.pow(smooth(1020, 1740, y), 1.25), smooth(1090, 890, x), clamp((y - 960) / 780, 0, 1)], 3);
    L.lining.w = each(L.lining, (x, y) => [Math.pow(smooth(1020, 1740, y), 1.25) * 0.8, smooth(1090, 890, x), clamp((y - 960) / 780, 0, 1)], 3);
    L.neck.w = each(L.neck, (x, y) => smooth(672, 610, y));
    for (const [n, y0, len] of [["tasL", 1470, 400], ["tasR", 1470, 400], ["cord", 980, 310], ["ribbon", 735, 190], ["charm", 1715, 330]])
      L[n].w = each(L[n], (x, y) => clamp((y - y0) / len, 0, 1));
    L.upFore.w = each(L.upFore, (x, y) => [smooth(880, 1000, y), clamp((y - 850) / 420, 0, 1)], 2);
    L.upUpper.w = each(L.upUpper, (x, y) => smooth(1000, 1140, y));
  }

  bodyZ(x, y) {
    const rx = lerp(lerp(205, 175, smooth(780, 960, y)), 400, smooth(960, 1700, y));
    const n = clamp((x - 993) / rx, -1, 1);
    return rx * 0.62 * Math.sqrt(Math.max(0.02, 1 - n * n));
  }

  // --- 背骨 ---------------------------------------------------------------
  buildSpine() {
    const P = this.P, { cx, cy, c, s, k } = this.spine, st = 20;
    let X = CX, Y = FOOT;
    for (let i = 0; i < this.N; i++) {
      const y = FOOT - i * st;
      const leg = smooth(FOOT - 60, 2600, y) * (1 - smooth(1750, 1250, y));
      const tor = smooth(1500, 860, y);
      const A = (P.hip / 1500) * leg - (P.hip / 1500) * 0.75 * tor * smooth(1500, 1000, y) + P.lean * RAD * tor + P.lean * RAD * 0.18 * leg;
      let v = 1;
      v -= P.squat * 0.13 * smooth(FOOT - 120, 2700, y) * (1 - smooth(1800, 1500, y));
      v -= P.bow * 0.2 * smooth(1350, 1050, y);
      v += P.breath * 0.007 * smooth(1250, 1000, y) * (1 - smooth(760, 660, y));
      cx[i] = X;
      cy[i] = Y;
      c[i] = Math.cos(A);
      s[i] = Math.sin(A);
      k[i] = 1 + P.breath * 0.009 * smooth(1080, 900, y) * (1 - smooth(760, 700, y)) + P.bow * 0.06 * smooth(1200, 760, y) + P.squat * 0.02 * leg;
      X += Math.sin(A) * st * v;
      Y -= Math.cos(A) * st * v;
    }
    this.sinYaw = Math.sin(P.yaw * RAD);
    this.cosYaw = Math.cos(P.yaw * RAD);
  }

  body(x, y, z, o) {
    const { cx, cy, c, s, k } = this.spine;
    let t = (FOOT - y) / 20, below = 0;
    if (t < 0) {
      below = -t * 20;
      t = 0;
    }
    const i = Math.min(t | 0, this.N - 2), f = t - i;
    const C = c[i] + (c[i + 1] - c[i]) * f, S = s[i] + (s[i + 1] - s[i]) * f;
    const lx = (x - CX) * (k[i] + (k[i + 1] - k[i]) * f) * this.cosYaw + z * this.sinYaw;
    o[0] = cx[i] + (cx[i + 1] - cx[i]) * f + C * lx;
    o[1] = cy[i] + (cy[i + 1] - cy[i]) * f + S * lx + below;
    return o;
  }

  angleAt(y) {
    const i = clamp(Math.round((FOOT - y) / 20), 0, this.N - 1);
    return Math.atan2(this.spine.s[i], this.spine.c[i]);
  }

  // --- 頭 ------------------------------------------------------------------
  buildHead() {
    const P = this.P, o = [0, 0];
    this.body(CX, NECK, 0, o);
    const a = this.angleAt(NECK) * 0.7 + P.headZ * RAD;
    this.H = {
      nx: o[0] + P.headTX + P.bow * 0, ny: o[1] + P.headTY + P.bow * 62,
      c: Math.cos(a), s: Math.sin(a), a,
      cy: Math.cos(P.headX * RAD), sy: Math.sin(P.headX * RAD),
      cp: Math.cos(P.headY * RAD), sp: Math.sin(P.headY * RAD),
      k: 1 + P.bow * 0.05,
    };
  }

  head(x, y, z, o) {
    const h = this.H, R = HC.R;
    const nx = (x - HC.x) / R, ny = (y - HC.y) / R;
    const x1 = nx * h.cy + z * h.sy;
    const z1 = -nx * h.sy + z * h.cy;
    const y1 = ny * h.cp - z1 * h.sp;
    const z2 = ny * h.sp + z1 * h.cp;
    const p = ((1 - 0.13 * z) / (1 - 0.13 * z2)) * h.k;
    const X = HC.x + x1 * R * p - CX;
    const Y = HC.y + y1 * R * p - NECK;
    o[0] = h.nx + h.c * X - h.s * Y;
    o[1] = h.ny + h.s * X + h.c * Y;
    return o;
  }

  // --- 腕 ------------------------------------------------------------------
  buildArms() {
    const P = this.P, o = [0, 0];
    this.arms = {};
    for (const s of "LR") {
      const A = ARM[s], d = s === "L" ? 1 : -1;
      this.body(A.S[0], A.S[1], 0, o);
      const base = this.angleAt(A.S[1]) * 0.45;
      const u = base + d * P["arm" + s] * RAD, f = u + d * P["fore" + s] * RAD, h = f + d * P["hand" + s] * RAD;
      const S = [o[0], o[1] - P.shrug * 16];
      const E = rot(A.E, A.S, u, S), W = rot(A.W, A.E, f, E);
      this.arms[s] = { S, E, W, u, f, h };
    }
    // 手をふる腕
    const A = this.arms.R;
    const e = this.P.raise;
    const fore = lerp(118, 0, e) * RAD + P.wave * RAD * smooth(0.6, 1, e);
    const u = this.angleAt(790) * 0.45 - smooth(0.2, 1, e) * 0.02;
    const E = rot(UP.E, UP.S, u, A.S);
    const f = fore + u;
    const W = rot(UP.W, UP.E, f, E);
    this.upArm = { S: A.S, E, W, u, f, h: f + P.waveHand * RAD };
  }

  arm(s, x, y, w1, w2, o) {
    const A = ARM[s], T = this.arms[s];
    const ang = T.u + (T.f - T.u) * w1;
    // 上腕と前腕をなめらかに混ぜる
    let c = Math.cos(T.u), n = Math.sin(T.u), dx = x - A.S[0], dy = y - A.S[1];
    let X = T.S[0] + c * dx - n * dy, Y = T.S[1] + n * dx + c * dy;
    if (w1 > 0) {
      c = Math.cos(ang);
      n = Math.sin(ang);
      dx = x - A.E[0];
      dy = y - A.E[1];
      const X2 = T.E[0] + c * dx - n * dy, Y2 = T.E[1] + n * dx + c * dy;
      X += (X2 - X) * w1;
      Y += (Y2 - Y) * w1;
    }
    if (w2 > 0) {
      const a2 = T.f + (T.h - T.f) * w2;
      c = Math.cos(a2);
      n = Math.sin(a2);
      dx = x - A.W[0];
      dy = y - A.W[1];
      const X3 = T.W[0] + c * dx - n * dy, Y3 = T.W[1] + n * dx + c * dy;
      X += (X3 - X) * w2;
      Y += (Y3 - Y) * w2;
    }
    o[0] = X;
    o[1] = Y;
    return o;
  }

  // --- ルート移動 (物理に渡すとき用) ----------------------------------------
  world(x, y, o) {
    const P = this.P, c = Math.cos(P.rot * RAD), s = Math.sin(P.rot * RAD);
    const dx = (x - PIVOT[0]) * P.scale, dy = (y - PIVOT[1]) * P.scale;
    o[0] = c * dx - s * dy + PIVOT[0] + P.x;
    o[1] = s * dx + c * dy + PIVOT[1] + P.y;
    return o;
  }

  stepPhysics(dt) {
    this.time += dt;
    const o = [0, 0], q = [0, 0], T = this.time, r = this.ropes, P = this.P;
    const wind = (seed) => 260 * (Math.sin(T * 0.83 + seed * 0.35) + 0.6 * Math.sin(T * 1.61 + seed * 0.9)) + 90 * Math.sin(T * 3.1 + seed * 1.7);
    const rootRot = P.rot * RAD;
    const run = (name, fx, fy, x, y, rot) => {
      this.world(fx, fy, q);
      r[name].step(dt, q[0] - x, q[1] - y, rot + rootRot, wind(r[name].seed) * this.windGain);
    };
    for (const s of "LR") {
      const rx = s === "L" ? 868 : 1140;
      this.head(rx, 240, 0.62, o);
      run("lock" + s, o[0], o[1], rx, 240, 0);
      const A = ARM[s];
      this.arm(s, A.S[0] + (s === "L" ? -40 : 40), 1000, 0, 0, o);
      const ex = this.arms[s].E[0] - A.E[0], ey = this.arms[s].E[1] - A.E[1];
      const px = A.S[0] + (s === "L" ? -40 : 40);
      run("drape" + s, lerp(o[0], px + ex, 0.35), lerp(o[1], 1000 + ey, 0.35), px, 1000, 0);
      const tx = s === "L" ? 456 : 1530;
      this.arm(s, tx, 1480, 1, 0, o);
      run("tas" + s, o[0], o[1], tx, 1480, 0);
      const hx = s === "L" ? 830 : 1156;
      this.head(hx, 300, 0.7, o);
      run("front" + s, o[0], o[1], hx, 300, this.H.a);
      const bx = s === "L" ? 740 : 1246;
      this.head(bx, 330, -0.3, o);
      run("back" + s, o[0], o[1], bx, 330, this.H.a);
      const sx = s === "L" ? 830 : 1156;
      this.body(sx, 1000, 60, o);
      run("skirt" + s, o[0], o[1], sx, 1000, this.angleAt(1100) * 0.6);
    }
    this.head(993, 280, 0.95, o);
    run("frontC", o[0], o[1], 993, 280, this.H.a);
    this.body(993, 985, 118, o);
    run("cord", o[0], o[1], 993, 985, 0);
    this.body(993, 745, 128, o);
    run("ribbon", o[0], o[1], 993, 745, 0);
    this.body(750, 1750, 60, o);
    run("charm", o[0], o[1], 750, 1750, 0);
    run("upSleeve", this.upArm.W[0], this.upArm.W[1], UP.W[0], UP.W[1], this.upArm.f * 0.35);
  }

  resetPhysics() {
    for (const r of Object.values(this.ropes)) r.ready = false;
  }

  // --- 目 -------------------------------------------------------------------
  buildEyes() {
    const P = this.P;
    for (const s of "LR") {
      const e = this.eyes[s], sm = clamp(P["smile" + s], 0, 1), y0 = e.y0;
      const inner = s === "L" ? 1 : -1; // +1: 右端が目頭
      let k = clamp(P["eye" + s], 0, 1.3);
      // 笑い目は、薄く開いた状態で止まると瞳だけが細く覗いて怖い。少し閉じたら閉じきる
      if (k < 1) k = lerp(k, Math.max(0, (k - 0.32) / 0.68), smooth(0.15, 0.6, sm));
      const closed = clamp(1 - k, 0, 1), fall = lerp(1.6, 4.5, sm);
      Object.assign(e, { k, sm, closed });
      for (let i = 0; i < 25; i++) {
        const t = i / 24, arc = 4 * t * (1 - t);
        const slp = y0 + 5 + 14 * arc;                    // 眠るように閉じた線 (下向きの弧)
        const line = lerp(slp, e.joy[i], sm);
        const u0 = e.up0[i], l0 = e.lo0[i];
        // 目尻・目頭の傾き (怒り / 困り)
        const tilt = P.lidTilt * (inner > 0 ? t - 0.42 : 0.58 - t) * 20 * k;
        let up = lerp(u0, line, closed) + tilt;
        if (k > 1) up = u0 - (k - 1) * 26 * Math.sqrt(arc + 0.05) + tilt;
        let lo = l0 - P.lidLow * 13 * arc * (0.3 + 0.7 * k) + Math.max(0, k - 1) * 10 * arc;
        lo = lerp(lo, line, Math.pow(closed, fall));
        e.up[i] = up;
        e.lo[i] = Math.max(lo, up - 0.5);
      }
    }
  }

  eyeCurve(e, arr, x) {
    const t = ((x - e.x0) / (e.x1 - e.x0)) * 24;
    if (t <= 0) return arr[0] + (arr[1] - arr[0]) * Math.max(t, -3) * 0.6;
    if (t >= 24) return arr[24] + (arr[24] - arr[23]) * Math.min(t - 24, 3) * 0.6;
    const i = Math.min(t | 0, 23);
    return arr[i] + (arr[i + 1] - arr[i]) * (t - i);
  }

  // --- 全レイヤー更新 ----------------------------------------------------------
  pose() {
    this.buildSpine();
    this.buildHead();
    this.buildArms();
    this.buildEyes();
  }

  deform() {
    const L = this.layers, P = this.P, o = this.tmp, d = [0, 0], g = [0, 0], T = this.time;
    const each = (n, f) => {
      const m = L[n], { rest, pos } = m;
      for (let i = 0; i < m.n; i++) {
        f(rest[i * 2], rest[i * 2 + 1], i, m);
        pos[i * 2] = o[0];
        pos[i * 2 + 1] = o[1];
      }
    };
    const rp = this.ropes;
    // 物理のずれ (ワールド) から剛体としての動きを引いて「揺れ」だけにする
    const sway = (rope, u, out) => {
      rope.at(u, out);
      out[0] -= rope.ax - Math.sin(0) * u;
      out[1] -= rope.ay;
      return out;
    };
    const rigid = (rope, a, u, out) => {
      // 根元の傾きに沿った形との差
      rope.at(u, out);
      const h = u * rope.len;
      out[0] -= rope.ax - Math.sin(a) * h;
      out[1] -= rope.ay + (Math.cos(a) - 1) * h;
      return out;
    };

    each("legL", (x, y) => this.body(x, y, 0, o));
    each("legR", (x, y) => this.body(x, y, 0, o));
    const wave = (x, y, w) => {
      o[0] += Math.sin(T * 1.5 + x * 0.011 + y * 0.004) * 3.2 * w * this.windGain;
      o[1] += Math.sin(T * 1.9 + x * 0.017) * 2.0 * w * this.windGain;
    };
    const skirtRot = this.angleAt(1100) * 0.6 + P.rot * RAD;
    for (const n of ["dress", "lining"])
      each(n, (x, y, i, m) => {
        this.body(x, y, m.z[i], o);
        const w = m.w[i * 3];
        if (w > 0) {
          const l = m.w[i * 3 + 1], u = m.w[i * 3 + 2];
          rigid(rp.skirtL, skirtRot, u, d);
          rigid(rp.skirtR, skirtRot, u, g);
          o[0] += (d[0] * l + g[0] * (1 - l)) * w * 0.8;
          o[1] += (d[1] * l + g[1] * (1 - l)) * w * 0.8;
          wave(x, y, w);
        }
        if (y < 860 && P.shrug) o[1] -= P.shrug * 9 * smooth(860, 720, y) * smooth(60, 160, Math.abs(x - 993));
      });
    each("neck", (x, y, i, m) => {
      this.body(x, y, 20, o);
      const X = o[0], Y = o[1];
      this.head(x, y, 0.1, o);
      const w = m.w[i];
      o[0] = lerp(X, o[0], w);
      o[1] = lerp(Y, o[1], w);
    });
    for (const s of "LR") {
      each("shoulder" + s, (x, y, i, m) => {
        this.body(x, y, 0, o);
        const X = o[0], Y = o[1] - P.shrug * 14 * smooth(120, 200, Math.abs(x - 993));
        this.arm(s, x, y, 0, 0, o);
        const w = m.w[i];
        o[0] = lerp(X, o[0], w);
        o[1] = lerp(Y, o[1], w);
      });
      each("arm" + s, (x, y, i, m) => this.arm(s, x, y, m.w[i * 2], m.w[i * 2 + 1], o));
    }

    // 頭まわり
    each("backHair", (x, y, i, m) => {
      const w = m.w, k = i * 5;
      let X = x, Y = y;
      for (const [e, px, sg] of [[w[k + 3], 770, 1], [w[k + 4], 1216, -1]])
        if (e > 0) {
          const flutter = P.ear * 13 + Math.sin(T * 2.1 + px) * 0.8 * this.windGain;
          const a = sg * flutter * RAD * e, dx = x - px, dy = y - 280;
          X = px + Math.cos(a) * dx - Math.sin(a) * dy;
          Y = 280 + Math.sin(a) * dx + Math.cos(a) * dy;
        }
      this.head(X, Y, m.z[i], o);
      rigid(rp.backL, this.H.a, w[k + 2], d);
      rigid(rp.backR, this.H.a, w[k + 2], g);
      o[0] += d[0] * w[k] + g[0] * w[k + 1];
      o[1] += d[1] * w[k] + g[1] * w[k + 1];
    });
    each("hornL", (x, y, i, m) => this.head(x, y, m.z[i], o));
    each("hornR", (x, y, i, m) => this.head(x, y, m.z[i], o));
    each("clip", (x, y, i, m) => {
      this.head(x, y, m.z[i], o);
      rigid(rp.backL, this.H.a, 0.8, d);
      o[0] += d[0] * m.w[i] * 0.7;
      o[1] += d[1] * m.w[i] * 0.7;
    });
    each("frontHair", (x, y, i, m) => {
      this.head(x, y, m.z[i], o);
      const w = m.w, k = i * 4, u = w[k + 3];
      if (w[k]) {
        rigid(rp.frontC, this.H.a, u, d);
        o[0] += d[0] * w[k];
        o[1] += d[1] * w[k];
      }
      if (w[k + 1]) {
        rigid(rp.frontL, this.H.a, u, d);
        o[0] += d[0] * w[k + 1];
        o[1] += d[1] * w[k + 1];
      }
      if (w[k + 2]) {
        rigid(rp.frontR, this.H.a, u, d);
        o[0] += d[0] * w[k + 2];
        o[1] += d[1] * w[k + 2];
      }
    });
    const jaw = P.mouthOpen * 5;
    each("face", (x, y, i, m) => this.head(x, y + jaw * smooth(560, 620, y) * smooth(150, 60, Math.abs(x - 993)), m.z[i], o));
    for (const n of ["flush", "blush", "hatch"]) each(n, (x, y, i, m) => this.head(x, y, m.z[i], o));
    each("mouth", (x, y, i, m) => this.head(x + P.mouthX, y + P.mouthY + jaw * 0.3, m.z[i], o));

    for (const s of "LR") {
      const e = this.eyes[s], c = EYE[s], big = 1 + P.eyeBig * 0.07;
      const zoom = (x, y, z) => this.head(c.cx + (x - c.cx) * big, c.cy + (y - c.cy) * big, z, o);
      each("white" + s, (x, y, i, m) => zoom(x, y, m.z[i]));
      const ir = e.iris, gx = P.eyeX * 13, gy = P.eyeY * 8.5;
      for (const n of ["iris", "star"]) each(n + s, (x, y, i, m) => {
        const X = ir[0] + (x - ir[0]) * P.iris + gx, Y = ir[1] + (y - ir[1]) * P.iris + gy;
        m.local[i * 2] = X;
        m.local[i * 2 + 1] = Y;
        zoom(X, Y, this.zFace(X, Y));
      });
      each("joy" + s, (x, y, i, m) => zoom(x, y + this.eyeCurve(e, e.up, x) - this.eyeCurve(e, e.joy, x), m.z[i]));
      const k = e.k, th = lerp(lerp(0.78, 1, e.sm), 1, Math.min(k, 1));
      each("lash" + s, (x, y, i, m) => {
        const u0 = this.eyeCurve(e, e.up0, x), u1 = this.eyeCurve(e, e.up, x), r = y - u0;
        const Y = r < 0 ? u1 + r * th : u1 + r * Math.max(0.1, Math.min(k, 1));
        zoom(x, Y, m.z[i]);
      });
      each("crease" + s, (x, y, i, m) => {
        const dy = this.eyeCurve(e, e.up, x) - this.eyeCurve(e, e.up0, x);
        zoom(x, y + dy * 0.42, m.z[i]);
      });
      each("low" + s, (x, y, i, m) => {
        const dy = this.eyeCurve(e, e.lo, x) - this.eyeCurve(e, e.lo0, x);
        zoom(x, y + dy, m.z[i]);
      });
      const bc = s === "L" ? 902 : 1086, inner = s === "L" ? 1 : -1;
      each("brow" + s, (x, y, i, m) => {
        const a = -P["brow" + s + "A"] * RAD * inner, dx = x - bc, dy = y - 366;
        // 眉頭側を寄せる・持ち上げる
        const X = bc + Math.cos(a) * dx - Math.sin(a) * dy + P.browIn * 7 * inner;
        const Y = 366 + Math.sin(a) * dx + Math.cos(a) * dy - P["brow" + s + "Y"] * 10;
        this.head(X, Y, m.z[i], o);
      });
      // 長いもの (ワールド座標)
      const lk = rp["lock" + s];
      each("lock" + s, (x, y, i, m) => {
        const w = m.w[i * 2];
        this.head(x, y, lerp(0.62, 0.5, smooth(240, 700, y)), o);
        this.world(o[0], o[1], o);
        if (w > 0) {
          lk.at(m.w[i * 2 + 1], d);
          o[0] = lerp(o[0], x + d[0], w);
          o[1] = lerp(o[1], y + d[1], w);
        }
      });
      const dr = rp["drape" + s];
      each("drape" + s, (x, y, i, m) => {
        dr.at(m.w[i], d);
        const u = m.w[i];
        o[0] = x + d[0] + Math.sin(T * 0.9 + y * 0.0022 + x * 0.003) * 7 * u * this.windGain;
        o[1] = y + d[1] + Math.sin(T * 1.1 + x * 0.008) * 4 * u * this.windGain;
      });
      const ts = rp["tas" + s];
      each("tas" + s, (x, y, i, m) => {
        ts.at(m.w[i], d);
        o[0] = x + d[0];
        o[1] = y + d[1];
      });
    }
    for (const n of ["cord", "ribbon", "charm"])
      each(n, (x, y, i, m) => {
        rp[n].at(m.w[i], d);
        o[0] = x + d[0];
        o[1] = y + d[1];
      });

    if (P.raise > 0.01) {
      const U = this.upArm;
      const by = (p, piv, a, q) => {
        const c = Math.cos(a), s = Math.sin(a), dx = p[0] - piv[0], dy = p[1] - piv[1];
        o[0] = q[0] + c * dx - s * dy;
        o[1] = q[1] + s * dx + c * dy;
      };
      each("upUpper", (x, y) => by([x, y], UP.S, U.u, U.S));
      each("upHand", (x, y) => by([x, y], UP.W, U.h, U.W));
      each("upFore", (x, y, i, m) => {
        by([x, y], UP.E, U.f, U.E);
        const w = m.w[i * 2];
        if (w > 0) {
          // 垂れた袖は腕より遅れて付いてくる
          rp.upSleeve.at(m.w[i * 2 + 1], d);
          const k = w * 0.55 * smooth(0.75, 1, P.raise);
          const wx = x + d[0], wy = y + d[1];
          this.unworld(wx, wy, g);
          o[0] = lerp(o[0], g[0], k);
          o[1] = lerp(o[1], g[1], k);
        }
      });
    }
  }

  unworld(x, y, o) {
    const P = this.P, c = Math.cos(-P.rot * RAD), s = Math.sin(-P.rot * RAD);
    const dx = x - PIVOT[0] - P.x, dy = y - PIVOT[1] - P.y;
    o[0] = (c * dx - s * dy) / P.scale + PIVOT[0];
    o[1] = (s * dx + c * dy) / P.scale + PIVOT[1];
    return o;
  }

  /** 描画順。返り値はそのまま Renderer.draw に渡す設定。 */
  drawList() {
    const P = this.P, L = this.layers, out = [];
    const add = (n, o = {}) => out.push([L[n], o]);
    const armA = 1 - smooth(0.42, 0.6, P.raise), upA = smooth(0.36, 0.52, P.raise);
    add("drapeL", { world: true });
    add("drapeR", { world: true });
    add("lining");
    add("legL");
    add("legR");
    add("backHair");
    add("neck");
    add("shoulderL");
    add("shoulderR");
    add("armL");
    add("armR", { alpha: armA });
    add("dress");
    add("charm", { world: true });
    add("cord", { world: true });
    add("ribbon", { world: true });
    add("tasL", { world: true });
    add("tasR", { world: true, alpha: armA });
    add("hornL");
    add("hornR");
    add("clip");
    add("face");
    add("flush", { alpha: P.flush });
    add("blush", { alpha: P.cheek });
    add("hatch", { alpha: P.hatch });
    for (const s of "LR") {
      const e = this.eyes[s], lid = { x0: e.x0, x1: e.x1, up: e.up, lo: e.lo };
      const vis = 1 - smooth(0.9, 0.985, e.closed);
      const joy = (e.joyA = smooth(0.72, 0.96, e.closed) * smooth(0.5, 0.85, e.sm)), lash = (e.lashA = 1 - smooth(0.25, 0.7, joy));
      add("white" + s, { mode: 1, lid, alpha: vis });
      add("iris" + s, { mode: 2, lid, mask: e.mask, alpha: vis, localDirty: true });
      add("star" + s, { mode: 2, lid, mask: e.mask, alpha: vis * P.star, localDirty: true, art: true });
      add("low" + s, { alpha: 1 - smooth(0.5, 0.9, e.closed) });
      add("crease" + s, { alpha: 1 - 0.5 * joy });
      add("lash" + s, { alpha: lash });
      add("joy" + s, { alpha: smooth(0.1, 0.45, joy), art: true });
    }
    add("mouth", { mouth: true });
    add("frontHair");
    // 目尻のまつげは髪に透けて見える (Aポーズ準拠)
    for (const [s, fade] of [["L", [884, 862]], ["R", [1106, 1128]]]) {
      const e = this.eyes[s];
      add("lash" + s, { mode: 3, fade, alpha: e.lashA });
      add("joy" + s, { mode: 3, fade, alpha: smooth(0.1, 0.45, e.joyA), art: true });
    }
    add("browL", { alpha: P.browAlpha });
    add("browR", { alpha: P.browAlpha });
    add("lockL", { world: true });
    add("lockR", { world: true });
    if (upA > 0) {
      add("upUpper", { alpha: upA });
      add("upHand", { alpha: upA });
      add("upFore", { alpha: upA });
    }
    return out;
  }
}

function rot(p, piv, a, q) {
  const c = Math.cos(a), s = Math.sin(a), dx = p[0] - piv[0], dy = p[1] - piv[1];
  return [q[0] + c * dx - s * dy, q[1] + s * dx + c * dy];
}
