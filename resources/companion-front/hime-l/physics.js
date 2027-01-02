// 髪・袖・房用のロープ。まっすぐ垂れたロープの「ずれ」だけを求め、絵のメッシュに足す。
// 絵の形は静止時のまま保たれ、動いた分だけ揺れる。

export class Rope {
  /**
   * n: 節の数, len: 長さ(px), g: 重力(px/s^2), drag: 空気抵抗(1/s), stiff: 形を保つ力(1/s^2), wind: 風の受けやすさ,
   * max: 真下からの最大の傾き(度), bend: 折れ曲がりにくさ
   */
  constructor({ n = 6, len = 600, g = 9000, drag = 2.4, stiff = 0, wind = 1, seed = 0, max = 60, bend = 0.05 }) {
    Object.assign(this, { n, len, g, drag, stiff, wind, seed, bend, cot: 1 / Math.tan((max * Math.PI) / 180) });
    this.seg = len / n;
    this.x = new Float64Array(n + 1);
    this.y = new Float64Array(n + 1);
    this.px = new Float64Array(n + 1);
    this.py = new Float64Array(n + 1);
    this.dx = new Float64Array(n + 1); // 静止位置からのずれ
    this.dy = new Float64Array(n + 1);
    this.ready = false;
  }

  reset(ax, ay) {
    for (let i = 0; i <= this.n; i++) {
      this.x[i] = this.px[i] = ax;
      this.y[i] = this.py[i] = ay + i * this.seg;
      this.dx[i] = ax;
      this.dy[i] = ay;
    }
    this.ax = ax;
    this.ay = ay;
    this.ready = true;
  }

  /** ax, ay: 根元のずれ。rot: 根元の傾き(rad)。stiff>0 のとき傾きに沿った形へ戻ろうとする。 */
  step(dt, ax, ay, rot, windAcc) {
    if (!this.ready) this.reset(ax, ay);
    const { n, seg, x, y, px, py } = this;
    // 瞬間移動 (タブ復帰など) は揺らさず追従
    if (Math.hypot(ax - this.ax, ay - this.ay) > 400) this.reset(ax, ay);
    this.ax = ax;
    this.ay = ay;
    const damp = Math.exp(-this.drag * dt);
    const s = Math.sin(rot), c = Math.cos(rot);
    x[0] = px[0] = ax;
    y[0] = py[0] = ay;
    for (let i = 1; i <= n; i++) {
      const u = i / n;
      let fx = windAcc * this.wind * u, fy = this.g;
      if (this.stiff) {
        const k = this.stiff * (1.15 - 0.55 * u);
        fx += k * (ax - s * i * seg - x[i]);
        fy += k * (ay + c * i * seg - y[i]);
      }
      const vx = (x[i] - px[i]) * damp, vy = (y[i] - py[i]) * damp;
      px[i] = x[i];
      py[i] = y[i];
      x[i] += vx + fx * dt * dt;
      y[i] += vy + fy * dt * dt;
    }
    for (let k = 0; k < 6; k++) {
      for (let i = 1; i <= n; i++) {
        let ex = x[i] - x[i - 1], ey = y[i] - y[i - 1];
        const d = Math.hypot(ex, ey) || 1e-6, q = (d - seg) / d;
        if (i === 1) {
          x[i] -= ex * q;
          y[i] -= ey * q;
        } else {
          ex *= q * 0.5;
          ey *= q * 0.5;
          x[i] -= ex;
          y[i] -= ey;
          x[i - 1] += ex;
          y[i - 1] += ey;
          // 折れ曲がりをほどく (3 点に振り分け、全体の勢いは変えない)
          const bx = (x[i - 2] - 2 * x[i - 1] + x[i]) * this.bend * 0.25, by = (y[i - 2] - 2 * y[i - 1] + y[i]) * this.bend * 0.25;
          x[i] -= bx;
          y[i] -= by;
          x[i - 1] += 2 * bx;
          y[i - 1] += 2 * by;
          if (i > 2) {
            x[i - 2] -= bx;
            y[i - 2] -= by;
          }
        }
      }
    }
    // めくれ返らないように傾きを抑える。動かした分は前の位置もずらし、勢いを足さない
    let sx = 0, sy = 0;
    for (let i = 1; i <= n; i++) {
      x[i] += sx;
      y[i] += sy;
      px[i] += sx;
      py[i] += sy;
      const hx = x[i] - x[i - 1], hy = y[i] - y[i - 1];
      if (hy < Math.abs(hx) * this.cot) {
        const h = Math.hypot(1, this.cot);
        const mx = x[i - 1] + (Math.sign(hx || 1) * seg) / h - x[i], my = y[i - 1] + (seg * this.cot) / h - y[i];
        const k = 0.25; // 角がつかないよう何コマかかけて戻す
        x[i] += mx * k;
        y[i] += my * k;
        px[i] = x[i] - (x[i] - mx * k - px[i]) * 0.9;
        py[i] = y[i] - (y[i] - my * k - py[i]) * 0.9;
        sx += mx * k;
        sy += my * k;
      }
    }
    for (let i = 0; i <= n; i++) {
      this.dx[i] = x[i];
      this.dy[i] = y[i] - i * seg;
    }
  }

  /** u(0..1) の位置のずれ。Catmull-Rom で滑らかにつなぐ。out[0], out[1] に書く。 */
  at(u, out) {
    const n = this.n;
    const t = Math.max(0, Math.min(0.99999, u)) * n;
    const i = t | 0, f = t - i;
    const a = i > 0 ? i - 1 : 0, b = i, c = i + 1, d = i + 2 <= n ? i + 2 : n;
    const f2 = f * f, f3 = f2 * f;
    const w0 = -0.5 * f3 + f2 - 0.5 * f, w1 = 1.5 * f3 - 2.5 * f2 + 1, w2 = -1.5 * f3 + 2 * f2 + 0.5 * f, w3 = 0.5 * f3 - 0.5 * f2;
    out[0] = this.dx[a] * w0 + this.dx[b] * w1 + this.dx[c] * w2 + this.dx[d] * w3;
    out[1] = this.dy[a] * w0 + this.dy[b] * w1 + this.dy[c] * w2 + this.dy[d] * w3;
  }
}

/** ばね付きの値。表情や体の向きがカクつかず移るための土台。 */
export class Spring {
  constructor(v = 0, w = 12, z = 1) {
    this.v = v;
    this.d = 0;
    this.w = w;
    this.z = z;
  }
  step(target, dt) {
    const w = this.w;
    // 半陰的オイラー
    this.d += (w * w * (target - this.v) - 2 * this.z * w * this.d) * dt;
    this.v += this.d * dt;
    return this.v;
  }
}
