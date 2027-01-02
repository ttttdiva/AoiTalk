// 演出エフェクト。頭の動きに付いていくように、置き場所は頭の変形を通して決める。
import { star4 } from "./eyeart.js";

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const ease = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);
const pop = (t) => {
  const u = clamp(t, 0, 1) - 1;
  return 1 + 2.7 * u * u * u + 1.7 * u * u; // 少し行き過ぎて戻る
};
const inOut = (t, len, a = 0.18, b = 0.35) => clamp(Math.min(t / a, (len - t) / b), 0, 1);

const PLUM = "#b93557";

export const EFFECTS = {
  sparkle: { label: "きらきら", len: 2.6 },
  heart: { label: "ハート", len: 2.8 },
  sweat: { label: "汗", len: 2.6 },
  anger: { label: "怒り", len: 2.2 },
  surprise: { label: "驚き", len: 1.5 },
};

function heart(c, r) {
  c.beginPath();
  c.moveTo(0, r * 0.95);
  c.bezierCurveTo(-r * 1.5, -r * 0.05, -r * 0.95, -r * 1.15, 0, -r * 0.38);
  c.bezierCurveTo(r * 0.95, -r * 1.15, r * 1.5, -r * 0.05, 0, r * 0.95);
  c.closePath();
}

function drop(c, r) {
  c.beginPath();
  c.moveTo(0, -r * 1.75);
  c.bezierCurveTo(r * 0.3, -r * 0.95, r, -r * 0.45, r, r * 0.12);
  c.arc(0, r * 0.12, r, 0, Math.PI);
  c.bezierCurveTo(-r, -r * 0.45, -r * 0.3, -r * 0.95, 0, -r * 1.75);
  c.closePath();
}

function paintDrop(c, r) {
  drop(c, r);
  const g = c.createLinearGradient(0, -r * 1.6, 0, r);
  g.addColorStop(0, "#eef9ff");
  g.addColorStop(1, "#8fc6f4");
  c.fillStyle = g;
  c.strokeStyle = "#fff";
  c.lineWidth = r * 0.62;
  c.stroke();
  c.fill();
  c.strokeStyle = "#4f86c9";
  c.lineWidth = r * 0.2;
  c.stroke();
  c.fillStyle = "#fff";
  c.beginPath();
  c.ellipse(-r * 0.38, r * 0.15, r * 0.17, r * 0.34, 0.25, 0, 7);
  c.fill();
}

// それぞれ (描画先, 経過秒, 長さ, put)。put(x, y, z, 描く関数) は頭の上の点へ原点を移す。
const DRAW = {
  sparkle(c, t, len, put) {
    const P = [[700, 210, 34], [1292, 160, 40], [640, 480, 26], [1352, 440, 32], [930, 60, 26], [1080, 95, 20], [742, 640, 22], [1262, 620, 26], [560, 300, 20], [1420, 280, 22]];
    P.forEach(([x, y, r], i) => {
      const u = t - i * 0.11, cyc = 1.05, k = u < 0 ? 0 : Math.pow(Math.sin((Math.PI * (u % cyc)) / cyc), 0.8) * inOut(t, len, 0.05, 0.3);
      if (k < 0.02) return;
      put(x, y - u * 10, 0.1, () => {
        c.rotate(0.12 * Math.sin(u * 3 + i));
        star4(c, 0, 0, r * k * 1.15, 0.3);
        c.lineJoin = "round";
        c.strokeStyle = "#e9a23c";
        c.lineWidth = 5;
        c.stroke();
        c.fillStyle = i % 3 === 1 ? "#ffd3e1" : "#fff0a8";
        c.fill();
        star4(c, 0, 0, r * k * 0.6, 0.3);
        c.fillStyle = "#fff";
        c.fill();
      });
    });
  },
  heart(c, t, len, put) {
    const P = [[740, 470, 30, 0], [1256, 440, 36, 0.18], [690, 330, 22, 0.5], [1310, 300, 25, 0.72], [800, 200, 28, 0.95], [1190, 170, 22, 1.15]];
    P.forEach(([x, y, r, d], i) => {
      const u = t - d, life = 1.55;
      if (u <= 0 || u >= life) return;
      put(x + Math.sin(u * 3.4 + i * 2) * 14, y - ease(u / life) * 150, 0.1, () => {
        c.globalAlpha = clamp((life - u) / 0.4, 0, 1);
        c.rotate((i % 2 ? 0.2 : -0.2) + 0.1 * Math.sin(u * 4));
        const s = pop(u / 0.3) * (1 + 0.06 * Math.sin(u * 11));
        c.scale(s, s);
        heart(c, r);
        c.lineJoin = "round";
        c.strokeStyle = "#fff";
        c.lineWidth = r * 0.42;
        c.stroke();
        c.fillStyle = "#f7799c";
        c.fill();
        c.strokeStyle = PLUM;
        c.lineWidth = r * 0.12;
        c.stroke();
        c.fillStyle = "rgba(255,255,255,.85)";
        c.beginPath();
        c.ellipse(-r * 0.46, -r * 0.3, r * 0.15, r * 0.25, 0.6, 0, 7);
        c.fill();
      });
    });
  },
  sweat(c, t, len, put) {
    // こめかみを伝う大きなしずく
    const k = inOut(t, len, 0.16, 0.4);
    put(1078, 292 + 62 * Math.pow(clamp(t / (len - 0.3), 0, 1), 1.6), 0.75, () => {
      c.globalAlpha = k;
      const s = pop(t / 0.25);
      c.scale(s, s);
      paintDrop(c, 23);
    });
    // 頭の横へ飛ぶ小さなしずく
    for (let i = 0; i < 6; i++) {
      const side = i % 2 ? 1 : -1, u = t - 0.1 - (i >> 1) * 0.14 - (t > 1.25 ? 1.15 : 0), life = 0.75;
      if (u <= 0 || u >= life) continue;
      const v = u / life, a = [0.35, 0.8, 1.25][i >> 1];
      put(993 + side * (285 + Math.cos(a) * 105 * ease(v)), 250 - Math.sin(a) * 100 * ease(v) + 60 * v * v, 0, () => {
        c.globalAlpha = clamp(Math.min(v * 8, (1 - v) * 3), 0, 1);
        c.rotate(side * (Math.PI / 2 - a));
        paintDrop(c, 12);
      });
    }
  },
  anger(c, t, len, put) {
    const mark = (x, y, r, d) => {
      const u = t - d;
      if (u <= 0) return;
      put(x, y, 0.8, () => {
        c.globalAlpha = clamp((len - t) / 0.3, 0, 1);
        const s = pop(u / 0.22) * (1 + 0.1 * Math.max(0, Math.sin(u * 9)));
        c.scale(s, s);
        c.rotate(0.14);
        c.lineCap = "round";
        c.lineJoin = "round";
        for (const [col, w] of [["#fff", r * 0.56], ["#d8263f", r * 0.27]]) {
          c.strokeStyle = col;
          c.lineWidth = w;
          for (let i = 0; i < 4; i++) {
            c.save();
            c.rotate((i * Math.PI) / 2);
            c.beginPath();
            c.moveTo(r * 0.3, -r);
            c.quadraticCurveTo(r * 0.3, -r * 0.3, r, -r * 0.3);
            c.stroke();
            c.restore();
          }
        }
      });
    };
    mark(1086, 238, 36, 0);
    mark(852, 214, 21, 0.28);
  },
  surprise(c, t, len, put) {
    put(993, 62, 0.3, () => {
      c.globalAlpha = clamp((len - t) / 0.3, 0, 1);
      const s = pop(t / 0.2);
      c.scale(s, s);
      c.lineCap = "round";
      c.lineJoin = "round";
      const bang = () => {
        c.beginPath();
        c.moveTo(-10, -62);
        c.quadraticCurveTo(0, -70, 10, -62);
        c.lineTo(5, -8);
        c.quadraticCurveTo(0, -4, -5, -8);
        c.closePath();
        c.moveTo(8.5, 13);
        c.arc(0, 13, 8.5, 0, 7);
      };
      bang();
      c.strokeStyle = "#fff";
      c.lineWidth = 15;
      c.stroke();
      c.strokeStyle = c.fillStyle = PLUM;
      c.lineWidth = 3;
      c.stroke();
      c.fill();
      // 左右に開く線
      const g = ease(t / 0.28), f = clamp(1 - (t - 0.5) / 0.4, 0, 1);
      c.globalAlpha *= f;
      for (const [w, col] of [[14, "#fff"], [6, "#f0a33a"]]) {
        c.strokeStyle = col;
        c.lineWidth = w;
        for (const a of [-1.15, -0.72, 0.72, 1.15]) {
          const r0 = 48 + 14 * g, r1 = r0 + 26 * g;
          c.beginPath();
          c.moveTo(Math.sin(a) * r0, -22 - Math.cos(a) * r0 * 0.8);
          c.lineTo(Math.sin(a) * r1, -22 - Math.cos(a) * r1 * 0.8);
          c.stroke();
        }
      }
    });
  },
};

export class Effects {
  constructor(canvas, rig) {
    this.c = canvas.getContext("2d");
    this.rig = rig;
    this.petals = [];
    this.list = [];
  }

  play(id) {
    if (!EFFECTS[id]) return;
    // 同じものは重ねず、最初からやり直す
    this.list = this.list.filter((e) => e.id !== id);
    this.list.push({ id, t: 0 });
  }

  playing(id) {
    return this.list.some((e) => e.id === id);
  }

  burst(n, x, y) {
    for (let i = 0; i < n; i++)
      this.petals.push({ x: x + (Math.random() - 0.5) * 560, y: y + (Math.random() - 0.5) * 200, vx: (Math.random() - 0.5) * 420, vy: -260 - Math.random() * 260, r: 15 + Math.random() * 20, a: Math.random() * 6, va: (Math.random() - 0.5) * 4, t: 0, life: 1.7 + Math.random() * 0.9, w: Math.random() < 0.35 });
  }

  /** 1 つの演出を、その瞬間の姿で描く。 */
  paint(c, id, t, view) {
    const o = [0, 0], rig = this.rig;
    DRAW[id](c, t, EFFECTS[id].len, (x, y, z, f) => {
      rig.head(x, y, z, o);
      rig.world(o[0], o[1], o);
      c.save();
      c.setTransform(view.s, 0, 0, view.s, view.ox + o[0] * view.s, view.oy + o[1] * view.s);
      c.rotate(rig.H.a);
      f();
      c.restore();
    });
  }

  update(dt) {
    this.list = this.list.filter((e) => (e.t += dt) < EFFECTS[e.id].len);
    this.petals = this.petals.filter((p) => (p.t += dt) < p.life);
    for (const p of this.petals) {
      p.vy += 430 * dt;
      p.vx *= 1 - 0.9 * dt;
      p.vy *= 1 - 1.1 * dt;
      p.x += (p.vx + Math.sin(p.t * 5 + p.a) * 50) * dt;
      p.y += p.vy * dt;
    }
  }

  draw(view) {
    const c = this.c, cv = c.canvas;
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.clearRect(0, 0, cv.width, cv.height);
    for (const e of this.list) this.paint(c, e.id, e.t, view);
    for (const p of this.petals) {
      c.setTransform(view.s, 0, 0, view.s, view.ox + p.x * view.s, view.oy + p.y * view.s);
      c.rotate(p.a + p.va * p.t);
      c.globalAlpha = Math.min(1, p.t * 8, (p.life - p.t) * 2.2);
      plum(c, p.r, p.w);
    }
    c.globalAlpha = 1;
  }
}

function plum(c, r, white) {
  c.fillStyle = white ? "#fff" : "#f27a9b";
  c.strokeStyle = white ? "#e98aa5" : "#c9405f";
  c.lineWidth = r * 0.09;
  for (let i = 0; i < 5; i++) {
    const a = (i / 5) * Math.PI * 2 - Math.PI / 2;
    c.beginPath();
    c.arc(Math.cos(a) * r * 0.52, Math.sin(a) * r * 0.52, r * 0.44, 0, 7);
    c.fill();
    c.stroke();
  }
  c.fillStyle = white ? "#fff" : "#f27a9b";
  c.beginPath();
  c.arc(0, 0, r * 0.42, 0, 7);
  c.fill();
  c.strokeStyle = "#f7d08a";
  c.beginPath();
  for (let i = 0; i < 5; i++) {
    const a = (i / 5) * Math.PI * 2 - Math.PI / 2;
    c.moveTo(0, 0);
    c.lineTo(Math.cos(a) * r * 0.36, Math.sin(a) * r * 0.36);
  }
  c.stroke();
}
