// 待機・視線・まばたき・表情・モーション・タッチ反応を 1 つのパラメータ列にまとめる。
import { DEFAULTS } from "./rig.js";
import { Spring } from "./physics.js";
import { EXPRESSIONS, FACE_FX, INNER, MOTIONS, REACTIONS } from "./acting.js";

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const rnd = (a, b) => a + Math.random() * (b - a);

// 表情として動かすパラメータと、移り変わりの速さ [w, z]
const FACE = {
  eyeL: [24, 1], eyeR: [24, 1], smileL: [26, 1], smileR: [26, 1], lidLow: [16, 1], lidTilt: [16, 1], eyeBig: [18, 0.75], iris: [18, 0.7], star: [9, 1],
  browLY: [16, 0.8], browRY: [15, 0.8], browLA: [15, 0.9], browRA: [14, 0.9], browIn: [15, 1], browAlpha: [9, 1],
  mouthForm: [18, 0.9], mouthOpen: [19, 0.8], mouthW: [17, 0.9], mouthO: [20, 1], mouthWave: [15, 1], mouthX: [12, 1], mouthSkew: [14, 1], mouthJoy: [19, 1], mouthOh: [19, 1],
  cheek: [6, 1], hatch: [5.5, 1], flush: [4.2, 1], ear: [15, 0.38], shrug: [11, 0.7],
  headX: [8, 0.9], headY: [8, 0.85], headZ: [7, 0.8], eyeX: [14, 1], eyeY: [14, 1],
};

/** 単調な 3 次補間 (行き過ぎずに滑らか)。 */
export function sample(tr, t) {
  const n = tr.length;
  if (t <= tr[0][0]) return tr[0][1];
  if (t >= tr[n - 1][0]) return tr[n - 1][1];
  let i = 0;
  while (t > tr[i + 1][0]) i++;
  const h = tr[i + 1][0] - tr[i][0], u = (t - tr[i][0]) / h;
  const slope = (k) => (tr[k + 1][1] - tr[k][1]) / (tr[k + 1][0] - tr[k][0]);
  const tan = (k) => {
    if (k === 0 || k === n - 1) return 0;
    const a = slope(k - 1), b = slope(k);
    return a * b <= 0 ? 0 : (2 * a * b) / (a + b);
  };
  const u2 = u * u, u3 = u2 * u;
  return (2 * u3 - 3 * u2 + 1) * tr[i][1] + (u3 - 2 * u2 + u) * h * tan(i) + (-2 * u3 + 3 * u2) * tr[i + 1][1] + (u3 - u2) * h * tan(i + 1);
}

export class Director {
  constructor(rig) {
    this.rig = rig;
    this.t = 0;
    this.expression = "normal";
    this.faceNow = "normal";
    this.motions = [];
    this.reaction = null;
    this.touchCount = {};
    this.follow = true;
    this.auto = false;
    this.nextAuto = 6;
    this.pointer = { x: 0, y: 0, last: -99, inside: false };
    this.s = {};
    for (const [k, [w, z]] of Object.entries(FACE)) this.s[k] = new Spring(DEFAULTS[k], w, z);
    const S = (w, z) => new Spring(0, w, z);
    this.g = { ex: S(20, 1), ey: S(20, 1), hx: S(5.5, 0.9), hy: S(5.5, 0.9), hz: S(4, 0.9), by: S(3.2, 1) };
    this.b = { recoil: S(15, 0.5), away: S(12, 0.55), press: S(12, 0.65), push: S(16, 0.6), swing: S(6, 1), shiver: S(12, 1), pz: S(9, 0.7) };
    this.blink = { t: -1, next: 1.6, twice: false };
    this.look = { x: 0, y: 0, next: 0 };
    this.onPetals = () => {};
    this.onEffect = () => {};
    this.onState = () => {};
    this.faceFx = true; // 表情に合わせて演出を出す
  }

  // --- 操作 -------------------------------------------------------------------
  setExpression(name) {
    if (!EXPRESSIONS[name]) return;
    this.expression = name;
    if (name === this.faceNow) this.fireFx(name);
    this.onState();
  }

  fireFx(face) {
    if (this.faceFx && FACE_FX[face]) this.onEffect(FACE_FX[face]);
  }

  play(name) {
    const m = MOTIONS[name];
    if (!m) return;
    for (const a of this.motions) a.out ??= this.t;
    this.motions.push({ name, m, t0: this.t, fired: new Set() });
    this.reaction = null;
    this.onState();
  }

  /** zone: 触れた場所, dir: 触れた側 (-1 左, +1 右), kind: 反応名 */
  touch(zone, dir) {
    const kind = zone.replace(/[LR]$/, "");
    const list = REACTIONS[kind === "face" ? "cheek" : kind];
    if (!list) return;
    const c = (this.touchCount[kind] ??= { n: 0, t: -99 });
    c.n = this.t - c.t < 6 ? c.n + 1 : 0;
    c.t = this.t;
    const r = list[Math.min(c.n, list.length - 1)];
    // 手をふっている途中などの大きな動きは、いったん戻してから反応する
    for (const a of this.motions) a.out ??= this.t;
    this.reaction = { kind, dir, r, t0: this.t, len: r.steps.reduce((s, v) => s + v[0], 0) };
    if (kind === "head" && c.n % 3 === 1) this.onPetals(3);
    if (kind === "head" && c.n % 3 === 2 && this.faceFx) this.onEffect("heart");
    this.onState();
  }

  /** なで続けている間、反応を延長する。 */
  stroke(zone, dir) {
    const kind = zone.replace(/[LR]$/, "");
    if (this.reaction?.kind === kind) {
      const e = this.t - this.reaction.t0, hold = this.reaction.len - 0.9;
      if (kind === "head" && e > hold) this.reaction.t0 = this.t - hold;
      this.touchCount[kind].t = this.t;
      this.reaction.dir = dir;
    } else if (kind === "head") this.touch(zone, dir);
  }

  setPointer(x, y) {
    this.pointer.x = x;
    this.pointer.y = y;
    this.pointer.last = this.t;
    this.pointer.inside = true;
  }

  get busy() {
    return this.motions.length > 0 || !!this.reaction;
  }

  // --- 更新 -------------------------------------------------------------------
  update(dt) {
    this.t += dt;
    const t = this.t, P = { ...DEFAULTS };

    // 今つかう表情を決める (反応 > モーション > 選択中)
    let face = this.expression, inner = null, body = {};
    let talking = false;
    this.motions = this.motions.filter((a) => t - a.t0 < a.m.len && (a.out === undefined || t - a.out < 0.32));
    for (const a of this.motions) {
      if (a.out !== undefined) continue;
      const e = t - a.t0;
      for (const [s, f, n] of a.m.face ?? []) if (e >= s && e < f) (INNER[n] ? (inner = n) : (face = n));
      for (const b of a.m.blink ?? []) this.once(a, "b" + b, e > b, () => this.startBlink());
      for (const b of a.m.petals ?? []) this.once(a, "p" + b, e > b, () => this.onPetals(7));
      if (a.m.talk && e > a.m.talk[0] && e < a.m.talk[1]) talking = true;
    }
    if (this.reaction) {
      let e = t - this.reaction.t0;
      if (e >= this.reaction.len) this.reaction = null;
      else
        for (const [d, n, b] of this.reaction.r.steps) {
          if (e < d) {
            inner = n;
            body = b;
            break;
          }
          e -= d;
        }
    }
    const src = inner ? INNER[inner] ?? EXPRESSIONS[inner].p : EXPRESSIONS[face].p;
    const key = inner ?? face;
    if (key !== this.faceNow) this.changeFace(key, src);

    for (const [k, sp] of Object.entries(this.s)) P[k] = sp.step(src[k] ?? DEFAULTS[k], dt);

    // --- 待機: 呼吸・重心のゆらぎ
    const br = (t * Math.PI * 2) / 3.9;
    P.breath = 0.5 - 0.5 * Math.cos(br + 0.35 * Math.sin(br));
    const n1 = Math.sin(t * 0.47) + 0.5 * Math.sin(t * 0.91 + 1.3), n2 = Math.sin(t * 0.39 + 2.1) + 0.5 * Math.sin(t * 0.77 + 0.4);
    P.hip += n1 * 6;
    P.lean += n1 * -0.32;
    P.headZ += n2 * 0.95;
    P.headX += Math.sin(t * 0.33 + 0.7) * 1.1;
    P.headTY += -P.breath * 2.2;
    P.headY += P.breath * 0.8 - 0.4;
    P.armL += n1 * 0.5 + P.breath * 0.9;
    P.armR += -n1 * 0.5 + P.breath * 0.9;
    P.foreL += Math.sin(t * 0.61) * 0.9;
    P.foreR += Math.sin(t * 0.57 + 1) * 0.9;

    this.updateGaze(dt, P, body);
    this.updateBody(dt, P, body);

    // --- モーションを足す
    for (const a of this.motions) {
      const e = t - a.t0;
      const w = a.out === undefined ? 1 : clamp(1 - (t - a.out) / 0.32, 0, 1);
      const ws = w * w * (3 - 2 * w);
      for (const [k, tr] of Object.entries(a.m.tracks ?? {})) P[k] += sample(tr, e) * ws;
      if (a.m.fn) for (const [k, v] of Object.entries(a.m.fn(e))) P[k] += v * ws;
    }
    P.raise = clamp(P.raise, 0, 1);

    if (talking) {
      const v = Math.max(0, 0.42 + 0.5 * Math.sin(t * 15.3) * Math.sin(t * 5.1 + 1) + 0.28 * Math.sin(t * 23.7));
      P.mouthOpen = P.mouthOpen + v * 0.62 * (0.65 + 0.35 * Math.sin(t * 2.3));
      P.mouthW *= 0.9 + 0.12 * Math.sin(t * 9.2);
      P.mouthO = clamp(P.mouthO + 0.45 * Math.max(0, Math.sin(t * 6.1 + 2)), 0, 1);
    }

    this.updateBlink(dt, P);
    P.mouthOpen = Math.max(0, P.mouthOpen);
    P.cheek = clamp(P.cheek, 0, 1);
    P.flush = clamp(P.flush, 0, 1);
    P.hatch = clamp(P.hatch, 0, 1);
    Object.assign(this.rig.P, P);

    if (this.auto && !this.busy && t > this.nextAuto) {
      this.nextAuto = t + rnd(7, 13);
      const k = ["nod", "wave", "joy", "think", "talk", "bow", "dance"];
      this.play(k[(Math.random() * k.length) | 0]);
    }
  }

  once(a, k, cond, f) {
    if (cond && !a.fired.has(k)) {
      a.fired.add(k);
      f();
    }
  }

  /** 表情の切り替わり。目の形が大きく変わるときは、まばたきを挟んでつなぐ。 */
  changeFace(name, src) {
    const from = this.s.eyeL.v, to = src.eyeL ?? 1, toR = src.eyeR ?? 1;
    const both = Math.min(to, toR);
    const shape = Math.abs((src.lidTilt ?? 0) - this.s.lidTilt.v) > 0.3 || Math.abs((src.eyeX ?? 0) - this.s.eyeX.v) > 0.3;
    if (from > 0.4 && both > 0.4 && both < 1.15 && (shape || Math.abs(from - to) > 0.18)) this.startBlink();
    this.faceNow = name;
    this.fireFx(name);
    this.onState();
  }

  updateGaze(dt, P, body) {
    const p = this.pointer, t = this.t;
    const active = this.follow && p.inside && t - p.last < 5;
    let gx, gy, k = 1;
    if (active) {
      gx = clamp((p.x - 993) / 620, -1.15, 1.15);
      gy = clamp((p.y - 470) / 620, -1, 1.15);
    } else {
      // ひとりで視線を動かす: ほとんど正面、ときどきよそ見
      if (t > this.look.next) {
        const away = Math.random() < 0.38;
        this.look = { x: away ? rnd(-0.75, 0.75) : rnd(-0.12, 0.12), y: away ? rnd(-0.35, 0.4) : rnd(-0.08, 0.08), next: t + (away ? rnd(0.8, 2) : rnd(1.8, 4.2)) };
        if (away && Math.random() < 0.5) this.startBlink();
      }
      gx = this.look.x;
      gy = this.look.y;
      k = 0.62;
    }
    if (body.look && this.reaction) {
      const s = this.reaction.dir * body.look;
      gx = active && body.look > 0 ? gx : s * 0.8;
      if (body.down) gy = 1;
    }
    const g = this.g, hw = this.reaction ? 0.35 : 1;
    // 目が先に動き、頭、体の順に遅れて付いてくる
    P.eyeX = clamp(P.eyeX + g.ex.step(clamp(gx * 1.05, -1, 1), dt), -1.1, 1.1);
    P.eyeY = clamp(P.eyeY + g.ey.step(clamp(gy, -0.9, 0.9), dt), -1, 1);
    P.headX += g.hx.step(gx * 15 * k * hw, dt);
    P.headY += g.hy.step(-gy * 10 * k * hw, dt);
    P.headZ += g.hz.step(gx * 3.2 * k * hw, dt);
    P.yaw += g.by.step(gx * 5 * k, dt);
    P.lean += g.by.v * 0.12;
  }

  updateBody(dt, P, body) {
    const b = this.b, d = this.reaction?.dir ?? 0, t = this.t;
    const r = b.recoil.step(body.recoil ?? 0, dt), a = b.away.step(-(body.away ?? 0) * d, dt);
    const pr = b.press.step(body.press ?? 0, dt), pu = b.push.step(body.push ?? 0, dt);
    const sw = b.swing.step(body.swing ?? 0, dt), sh = b.shiver.step(body.shiver ?? 0, dt);
    // 身の引き: 上体を反らし、少し下がって、触られた側から離れる
    P.bow -= r * 0.15;
    P.scale -= r * 0.026;
    P.y -= r * 10;
    P.shrug += r * 0.6;
    P.headY += r * 3 - pu * 1.5;
    P.headTY += -r * 5;
    P.armL += r * 9;
    P.armR += r * 9;
    P.foreL += r * 15;
    P.foreR += r * 15;
    P.lean += a * 4.6;
    P.hip += a * 20;
    P.headZ += a * 6;
    P.headX += a * 11;
    P.yaw += a * 4;
    // なでられて頭をあずける
    const px = this.reaction && this.pointer.inside ? clamp((this.pointer.x - 993) / 230, -1, 1) : 0;
    const z = b.pz.step((body.press ?? 0) * px, dt);
    P.headZ += z * 6;
    P.headTX += z * 7;
    P.headTY += pr * 9;
    P.headY -= pr * 6;
    P.squat += pr * 0.12;
    // 手を振り返す・ぶるっとする
    P.armL += sw * (5 + 4 * Math.sin(t * 7));
    P.armR += sw * (5 + 4 * Math.sin(t * 7 + 1));
    P.headX += sh * Math.sin(t * 31) * 1.4;
    P.ear += sh * Math.sin(t * 27) * 0.55;
  }

  startBlink() {
    if (this.blink.t < 0) this.blink.t = 0;
  }

  updateBlink(dt, P) {
    const b = this.blink;
    if (b.t < 0) {
      b.next -= dt;
      if (b.next <= 0) b.t = 0;
      else return;
    }
    b.t += dt;
    const c = 0.075, h = 0.035, o = 0.17, t = b.t;
    let v;
    if (t < c) v = 1 - Math.pow(t / c, 1.6);
    else if (t < c + h) v = 0;
    else if (t < c + h + o) v = 1 - Math.pow(1 - (t - c - h) / o, 2);
    else {
      v = 1;
      b.t = -1;
      b.twice = !b.twice && Math.random() < 0.16;
      b.next = b.twice ? 0.09 : rnd(2.2, 5.8);
    }
    P.eyeL *= v;
    P.eyeR *= v;
    P.browLY -= (1 - v) * 0.18;
    P.browRY -= (1 - v) * 0.18;
  }
}
