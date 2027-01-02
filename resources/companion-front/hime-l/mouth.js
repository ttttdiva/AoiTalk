// 口は形を連続的に変えるため、曲線で描いて小さなテクスチャにする。
// 静止時の線は Aポーズ、開いた口は素材 (vocal.jpg) と設定シートの色に合わせる。
// mouthJoy を上げると笑った口 (上が平らで丸い U 字、明るい大きな舌)、mouthOh を上げると小さく丸い「おー」の口になる。
// どちらも reference/targets の目標画像の形と色に合わせている。

const LINE = [134, 62, 66];
/** a → b を k で混ぜた色 (a, b は [r, g, b, 透明度]) */
const mix = (a, b, k) => {
  const q = [0, 1, 2, 3].map((i) => (a[i] ?? 1) + ((b[i] ?? 1) - (a[i] ?? 1)) * k);
  return `rgba(${q[0]},${q[1]},${q[2]},${q[3]})`;
};

export class Mouth {
  constructor(rect, scale = 4) {
    this.rect = rect;
    this.scale = scale;
    this.canvas = document.createElement("canvas");
    this.canvas.width = rect.w * scale;
    this.canvas.height = rect.h * scale;
    this.ctx = this.canvas.getContext("2d");
    this.key = "";
  }

  /** 変化があったときだけ描き直し、true を返す。 */
  draw(P) {
    const key = [P.mouthForm, P.mouthOpen, P.mouthW, P.mouthO, P.mouthWave, P.mouthSkew, P.mouthJoy, P.mouthOh].map((v) => v.toFixed(3)).join();
    if (key === this.key) return false;
    this.key = key;
    const c = this.ctx, s = this.scale, r = this.rect;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.clearRect(0, 0, this.canvas.width, this.canvas.height);
    // 原点 = 口の中心
    c.setTransform(s, 0, 0, s, (994.5 - r.x) * s, (564 - r.y) * s);
    const open = Math.max(0, P.mouthOpen), o = Math.max(0, Math.min(1, P.mouthO)), f = P.mouthForm > 1 ? 1 + (P.mouthForm - 1) * 2.5 : P.mouthForm;
    const part = (v) => Math.max(0, Math.min(1, v)) * Math.min(1, open * 2.5);
    const J = part(P.mouthJoy), K = part(P.mouthOh), C = Math.max(J, K);
    const to = (a, b, k = a) => (a + (b - a) * J) * (1 - K) + k * K; // ふつう, 笑った口, 「おー」
    const wide = 27.5 * P.mouthW * (1 - o * 0.58) * (1 + open * 0.06 * (1 - o)), w = to(wide, wide, 8.5 * P.mouthW);
    const cy = to(-2.6 * f * (1 - o * 0.7), -8.4, 4.6);             // 口角
    const sk = P.mouthSkew * 4.5, cl = cy + sk, cr = cy - sk;    // 片方の口角だけ上げる
    const mid = to(3.0 * f * (1 - o) * (1 - open * 0.55) - o * open * 9, -9, -5.4); // 上の線の中央
    const depth = open * (31 + o * 2) * to(1, 1.72, 1.04);         // 開き
    const low = mid + depth;
    const wv = P.mouthWave * 3.2, b = to(0.55 + o * 0.25, 0.55 + o * 0.25, 0.86); // b: 上の線の丸さ
    const upper = (move = true) => {
      if (move) c.moveTo(-w, cl);
      if (wv > 0.05) {
        // もにょっとした口
        const n = 24;
        for (let i = 1; i <= n; i++) {
          const t = i / n, x = -w + 2 * w * t, a = 4 * t * (1 - t);
          c.lineTo(x, cl + (cr - cl) * t + (mid - cy) * a + Math.sin(t * Math.PI * 4) * wv * Math.min(1, a * 1.6));
        }
      } else if (J > 0) {
        // 笑った口: ほぼ平らで、口角の内側だけわずかに下がる
        const n = 24;
        for (let i = 1; i <= n; i++) {
          const t = i / n, q = 1 - t, x = t * t * t - q * q * q + 3 * b * q * t * (t - q);
          c.lineTo(x * w, cl + (cr - cl) * t + (mid - cy) * 4 * t * q + 4.4 * J * x * x * (1 - x * x));
        }
      } else {
        const h = cy + ((mid - cy) * 4) / 3;
        c.bezierCurveTo(-w * b, h + sk * 0.5, w * b, h - sk * 0.5, w, cr);
      }
    };
    const lower = () => {
      const h = cy + ((low - cy) * 4) / 3, k = to(0.72, 0.82, 1.02) + (o * 0.28 + Math.max(0, -f) * 0.1) * (1 - K);
      c.bezierCurveTo(w * k, h - sk * 0.5, -w * k, h + sk * 0.5, -w, cl);
    };
    c.lineCap = "round";
    c.lineJoin = "round";
    const vis = Math.min(1, Math.max(0, (depth - 0.8) / 2.5));
    if (vis > 0) {
      c.save();
      c.globalAlpha = vis;
      c.beginPath();
      upper();
      lower();
      c.closePath();
      c.save();
      c.clip();
      const g = c.createLinearGradient(0, mid - 2, 0, low);
      g.addColorStop(0, mix([184, 82, 90], K > J ? [186, 72, 84] : [196, 86, 101], C));
      g.addColorStop(0.55, mix([207, 106, 105], K > J ? [204, 90, 100] : [212, 102, 114], C));
      g.addColorStop(1, mix([217, 122, 118], [226, 118, 128], C));
      c.fillStyle = g;
      c.fillRect(-60, -60, 120, 140);
      if (J > 0) {
        // 口の奥の端は少し暗い
        const e = c.createLinearGradient(-w, 0, w, 0);
        for (const [t, a] of [[0, 0.75], [0.2, 0], [0.8, 0], [1, 0.75]]) e.addColorStop(t, `rgba(158,62,80,${a * J})`);
        c.fillStyle = e;
        c.fillRect(-60, -60, 120, 140);
      }
      // 舌
      const th = depth * to(0.42, 0.29, 0.2), ty = to(low - depth * (0.2 + 0.06 * o) + depth * 0.147, mid + depth * 0.57, mid + depth * 0.72);
      const tg = c.createLinearGradient(0, ty - th, 0, low);
      tg.addColorStop(0, mix([242, 164, 154], [240, 134, 142], C));
      tg.addColorStop(1, mix([232, 143, 136], [253, 166, 168], C));
      c.fillStyle = tg;
      c.beginPath();
      c.ellipse(0, ty, w * to(0.7, 0.79, 0.98), th, 0, Math.PI, 0);
      c.ellipse(0, ty, w * to(0.7, 0.79, 0.98), depth * to(0.42, 0.6, 0.4), 0, 0, Math.PI);
      c.fill();
      if (J > 0) {
        // 舌のつや
        c.fillStyle = `rgba(255,226,224,${0.6 * J})`;
        for (const [x, y, r, q] of [[-0.24, 0.71, 1.5, 0.5], [-0.14, 0.765, 0.9, 0.3], [0.13, 0.77, 0.9, -0.3]]) {
          c.beginPath();
          c.ellipse(w * x, mid + depth * y, r, r * 0.55, q, 0, 7);
          c.fill();
        }
      }
      // 上の歯
      const teeth = Math.min(1, Math.max(0, open * 2 - 0.35)) * (1 - o * 0.9);
      if (teeth > 0) {
        const tw = w * to(0.72, 0.7), te = cy + (mid - cy) * 0.5 + J - K * 24, tm = mid + to(9, 11) * teeth - K * 12;
        c.fillStyle = "rgba(255,250,248,.96)";
        c.beginPath();
        c.moveTo(-tw, -40);
        c.lineTo(-tw, te);
        c.quadraticCurveTo(0, tm, tw, te);
        c.lineTo(tw, -40);
        c.fill();
      }
      c.restore();
      // 笑った口の縁は、下へ行くほど肌になじんで消える
      const lg = c.createLinearGradient(0, cy, 0, low);
      lg.addColorStop(0, mix([...LINE, 0.95], [141, 51, 67, 0.95], C));
      lg.addColorStop(0.45, mix([...LINE, 0.95], [168, 68, 84, 0.9], C));
      lg.addColorStop(0.8, mix([...LINE, 0.95], [214, 106, 120, 0.8], C));
      lg.addColorStop(1, mix([...LINE, 0.95], [240, 140, 146, 0.6], C));
      c.strokeStyle = lg;
      c.lineWidth = to(2.2, 1.7, 1.4);
      c.beginPath();
      c.moveTo(w, cr);
      lower();
      c.stroke();
      c.restore();
    }
    // 上唇の線: 閉じているときは Aポーズと同じく中央がかすれる
    const l = c.createLinearGradient(-w, 0, w, 0), m = 0.12 + 0.83 * Math.min(1, vis + P.mouthWave + Math.max(0, 0.6 - f) * 1.2);
    const end = mix([...LINE, 0.95], [141, 51, 67, 0.95], C), deep = [150, 60, 70], side = mix([166, 84, 84, 0.5 + 0.45 * m], K > J ? deep : [196, 100, 114, 0.9], C);
    l.addColorStop(0, end);
    l.addColorStop(0.3, side);
    l.addColorStop(0.5, mix([190, 104, 100, m], K > J ? deep : [214, 128, 138, 0.85], C));
    l.addColorStop(0.7, side);
    l.addColorStop(1, end);
    c.strokeStyle = l;
    c.globalAlpha = 0.8 + 0.2 * Math.min(1, vis + P.mouthWave + Math.max(0, 1 - f));
    c.lineWidth = 2.3 + vis * to(0.7, -0.5, -0.85);
    c.beginPath();
    upper();
    c.stroke();
    c.globalAlpha = 1;
    // 下唇の影
    if (vis < 1) {
      c.strokeStyle = `rgba(226,160,146,${0.35 * (1 - vis)})`;
      c.lineWidth = 1.6;
      c.beginPath();
      c.moveTo(-5, mid + 7);
      c.quadraticCurveTo(0, mid + 8.4, 5, mid + 7);
      c.stroke();
    }
    return true;
  }
}
