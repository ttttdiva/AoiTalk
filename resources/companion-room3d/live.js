// 部屋と人物をつなぐ: 部屋の読み込み、カメラ、歩いて行って座る動き、人物への光の色合い。
// 113 の main.js へは scripts/build_companion_front3d113.mjs が数か所だけ差し込む(113 自体は変えない)。
import * as THREE from 'three';
import data from 'room-data';
import { Room } from './room.js';

const R = Math.PI / 180, S = 0.0005, FOV = 24;
const ease = (x) => { x = Math.min(1, Math.max(0, x)); return x * x * x * (x * (x * 6 - 15) + 10); };
const near = (a) => a - Math.round(a / (2 * Math.PI)) * 2 * Math.PI;
/** 過ごす場所。go: 歩いて行く立ち位置(x, z)、via: 途中で通る所、yaw: そこで向く向き(度。0=正面、90=右の壁)、seat: 腰の高さ、back: 立ち位置から腰を引く量、edge: 座る台の [上の高さ, 腰から前の面まで](長い髪を台の中へ通さない)、cam: カメラの回り込み(度)、up: 見下ろす角度 */
export const SPOTS = {
  home: { label: '部屋の真ん中', go: [0, 0], yaw: 0, cam: 0, up: 0 },
  window: { label: '窓辺に座る', go: [-0.42, -1.74], yaw: 0, seat: 0.485, back: 0.34, edge: [0.48, 0.11], cam: 14, up: 5 },
  bed: { label: 'ベッドに腰かける', go: [1.60, -1.80], via: [[0.8, -1.2]], yaw: -90, seat: 0.50, back: 0.36, edge: [0.47, 0.07], cam: -50, up: 7 },
  desk: { label: '机に向かう', go: [2.42, 0.85], via: [[1.2, 0.2]], yaw: 90, seat: 0.485, back: 0.28, cam: 20, up: 9, work: true },
};

/** 人物の材質に、時間帯の色合いを掛ける */
export const tone = { value: new THREE.Color(1, 1, 1) };
export function tint(m) {
  if (!m?.fragmentShader || m.uniforms.uRoomTone) return m;
  const at = m.fragmentShader.lastIndexOf('}'); m.uniforms.uRoomTone = tone;
  m.fragmentShader = 'uniform vec3 uRoomTone;\n' + m.fragmentShader.slice(0, at) + ' gl_FragColor.rgb *= uRoomTone; }'; return m;
}

export class Live {
  constructor(stage) {
    this.stage = stage; this.fov = FOV; this.spot = 'home'; this.next = null; this.path = []; this.sit = 0; this.want = !stage.ARG.has('embed'); this.shown = false; this.head = 0; this.roam = 0; this.t = 0;
    const low = stage.ARG.has('low') || ((window.AoiTouch || matchMedia('(pointer: coarse)').matches) && !stage.ARG.has('fine')); this.room = new Room(data, { low }); this.phone = low; this.odd = false; this.settle = Infinity;
    // スマホは画面の画素の 2 倍で描き始め、30fps を下回ったら 1.35 倍へ
    if (low) { stage.LEVEL.low = [0.7, 1.35, 1024]; if (stage.qual.mode === 'auto') { stage.qual.level = 'medium'; stage.fit(); } }
    // 見上げる範囲は 113 の POLAR_MAX のまま。床下の遮蔽は Room.update が扱う。
    stage.controls.maxDistance = 14; stage.controls.minPolarAngle = 0.5;
    stage.controls.enabled = true;
    stage.canvas.style.touchAction = 'none';
    stage.canvas.style.cursor = '';
    this.room.enabled = false;
    this.zoomBase = stage.controls.getDistance();
    this.talking = false;
    this._pet();
    const M = stage.motion; M.seat = (p) => this._seat(p); M.lap = () => this._lap(); stage.puppet.ledge = (v, deep) => this._ledge(v, deep); this.hips = stage.puppet.rest[stage.puppet.idx.hips].y;
    this.ready = this.room.load(4).then(() => { stage.scene.add(this.room.group); this.room.update(0.016, stage.camera); this._show(); this.settle = this.t + 3; }).catch((e) => { console.error('部屋を読み込めませんでした', e); this.room = null; });
    stage.run.hooks.push((dt) => this.update(dt));
  }

  /** 部屋を出すか、光、天気 */
  set({ on, light, weather } = {}) { if (on !== undefined) this.want = on; this.room?.set({ ...(light && { light }), ...(weather && { weather }) }); this._show(); }
  get on() { return this.shown; }
  _show() {
    const on = !!(this.want && this.room?.sky); if (on === this.shown) return; this.shown = on; this.room.enabled = this.room.group.visible = on;
    if (!on) {
      tone.value.setRGB(1, 1, 1);
      if (this.spot !== 'home' || this.next) this._put('home');
      if (this.stage.cam.kind === 'room') this.stage.cam.kind = 'full';
    }
    this.stage.place(this.stage.cam.kind, 0); this.onchange?.();
  }
  // 頭の骨と動く髪の当たりを使い、撫で始めた指だけ回転から外す。
  // OrbitControls 自体には両方の指を渡すので、頭から始めてもピンチに移れる。
  _pet() {
    const { canvas, controls, puppet, pick, toNdc, grabbing } = this.stage;
    const clear = () => {
      if (this.petting) controls.enableRotate = true;
      this.petting = null;
    };
    canvas.addEventListener('pointerdown', e => {
      if (this.petting) { clear(); return; }
      if (!e.isPrimary || e.button !== 0 || e.shiftKey || e.ctrlKey || e.metaKey || grabbing() || !controls.enableRotate) return;
      const hit = pick(...toNdc(e.clientX, e.clientY));
      if (!hit || !['head', 'hair', 'face', 'cheek'].includes(hit.part)) return;
      if (hit.part === 'hair' && hit.point.distanceTo(puppet.wp[puppet.idx.head]) > 0.27) return;
      this.petting = { id: e.pointerId, x: e.clientX, y: e.clientY, part: hit.part };
      controls.enableRotate = false;
    }, true);
    canvas.addEventListener('pointermove', e => {
      const p = this.petting;
      if (p?.id === e.pointerId && Math.hypot(e.clientX - p.x, e.clientY - p.y) >= 8) p.stroke = true;
    });
    canvas.addEventListener('pointerup', e => {
      const p = this.petting;
      if (p?.id !== e.pointerId) return;
      clear();
      e.preventDefault(); // api.js の短押し処理との重複を防ぐ
      if (p.stroke || p.part === 'head') this.onpet?.();
      else window.hime.tap(p.x, p.y, { px: true });
    });
    for (const event of ['pointercancel', 'lostpointercapture', 'wheel']) canvas.addEventListener(event, clear);
    window.addEventListener('blur', clear);
  }
  /** スマホでは、キャラの影の図を 2 コマに 1 回だけ描き直す(形をもう一度描く分が半分になる) */
  rest() { return this.phone && (this.odd = !this.odd); }
  /** 影の下描きの間だけ部屋を外す */
  shade(on) { if (this.shown) this.room.group.visible = !on; }

  // ---------------------------------------------------------------- カメラ
  /** 113 の構図を、いま居る場所と向きに合わせて回す */
  place(kind, to) {
    if (kind === 'full') this.zoomBase = to.p.distanceTo(to.t);
    if (!this.shown) return; const P = this.stage.puppet.root, k = SPOTS[this.next ?? this.spot], at = this.next ? k.go : [P.x, P.z];
    if (kind === 'room') { if (this.stage.camera.aspect < 1) { to.t.set(0, 1.30, -1.2); to.p.set(-0.75, 1.62, 3.55); } else { to.t.set(0.12, 1.12, -0.7); to.p.set(-1.75, 1.72, 4.15); } return; }
    const s = k.seat ? this.hips - k.seat - 0.085 : 0, d = (to.p.z - to.t.z) * (kind === 'full' ? (k.seat ? 0.98 : 1.10) : 1), y = to.t.y - s * (kind === 'full' ? 0.62 : 1), a = (k.cam + (kind === 'full' ? 0 : (k.yaw - k.cam) * 0.35)) * R, e = k.up * R, b = k.seat ? k.back : 0;
    to.t.set(at[0] - Math.sin(k.yaw * R) * b, y, at[1] - Math.cos(k.yaw * R) * b); to.p.set(Math.sin(a) * Math.cos(e), Math.sin(e), Math.cos(a) * Math.cos(e)).multiplyScalar(d).add(to.t);
  }

  // ---------------------------------------------------------------- 行動
  /** 場所へ行く。now: 歩かずに置く */
  go(name, now = false) { const k = SPOTS[name]; if (!k || !this.shown) return false; if (now) return this._put(name), true; if (name === (this.next ?? this.spot)) return true;
    const from = SPOTS[this.spot]; this.path = [...(this.next ? [] : [...(from.via ?? [])].reverse()), ...(k.via ?? []), k.go]; if (this.spot !== 'home' && name !== 'home' && !this.next) this.path.splice((from.via ?? []).length, 0, [0, -0.35]); this.next = name; this.onchange?.(); return true; }
  _put(name) { const k = SPOTS[name], P = this.stage.puppet.root; this.spot = name; this.next = null; this.path = []; P.x = k.go[0]; P.z = k.go[1]; this.stage.motion.heading = k.yaw * R; this.sit = k.seat ? 1 : 0; this.stage.motion.base = 'idle'; this.stage.place(this.stage.cam.kind, 0); this.onchange?.(); }
  /** 気ままに過ごす: ときどき場所を変える */
  wander(on) { this.roam = on ? this.t + 4 : 0; }

  _turn(to, dt, rate = 3.4) { const M = this.stage.motion, d = near(to - (M.heading ?? 0)), s = Math.sign(d) * Math.min(Math.abs(d), rate * dt * Math.min(1, 0.25 + Math.abs(d) * 1.6)); M.heading = (M.heading ?? 0) + s; return Math.abs(d); }
  update(dt) {
    this.t += dt; if (this.room && this.t < this.settle) this.stage.qual.sum = this.stage.qual.n = 0; // 読み込みの引っかかりで画質を下げない
    const { stage } = this, M = stage.motion, P = stage.puppet.root, cam = stage.cam; if (!this.room) return;
    if (this.shown && this.next) {
      const x = P.x, z = P.z;
      if (this.sit > 0) { const was = this.sit, k = SPOTS[this.spot]; this.sit = Math.max(0, was - dt / 1.0); M.base = 'idle'; if (!cam.tween && cam.kind !== 'room') { const up = (this.hips - k.seat - 0.085) * (cam.kind === 'full' ? 0.62 : 1) * (ease(was) - ease(this.sit)); stage.controls.target.y += up; stage.camera.position.y += up; stage.camera.position.sub(stage.controls.target).multiplyScalar(1 + (cam.kind === 'full' ? 0.15 : 0.04) * (ease(was) - ease(this.sit))).add(stage.controls.target); } }
      else if (this.path.length) {
        const [gx, gz] = this.path[0], dx = gx - x, dz = gz - z, D = Math.hypot(dx, dz), last = this.path.length === 1, off = this._turn(Math.atan2(dx, dz), dt); M.base = 'walk';
        const v = 0.66 * Math.min(1, M.walkW * 1.3) * Math.max(0, 1 - off / 1.1) * (last ? Math.min(1, 0.25 + D * 2.2) : 1), step = Math.min(D, v * dt); if (D > 1e-4) { P.x += (dx / D) * step; P.z += (dz / D) * step; }
        if (D < (last ? 0.012 : 0.16)) { this.path.shift(); if (!this.path.length) { M.base = 'idle'; stage.place(cam.kind, 2.0); } }
      } else if (this._turn(SPOTS[this.next].yaw * R, dt, 2.6) < 0.02) { this.spot = this.next; this.next = null; this.onchange?.(); }
      if (!cam.tween && cam.kind !== 'room') { const ox = P.x - x, oz = P.z - z; stage.controls.target.x += ox; stage.controls.target.z += oz; stage.camera.position.x += ox; stage.camera.position.z += oz; }
    } else if (SPOTS[this.spot].seat && this.sit < 1) this.sit = Math.min(1, this.sit + dt / 1.25);
    if (this.roam && this.t > this.roam && !this.next && !M.busy) { const o = Object.keys(SPOTS).filter((k) => k !== this.spot); this.go(o[Math.floor(Math.random() * o.length)]); this.roam = this.t + 45 + 50 * Math.random(); }
    if (this.shown) { const g = stage.controls.target, c = stage.camera.position, x = g.x, y = g.y, z = g.z; g.set(Math.min(2.6, Math.max(-2.6, x)), Math.min(2.1, Math.max(0.15, y)), Math.min(2.2, Math.max(-2.2, z))); c.x += g.x - x; c.y += g.y - y; c.z += g.z - z; }
    const camera = stage.camera;
    const normal = this.shown && cam.kind === 'room' ? Math.min(72, Math.max(44, 2 * Math.atan(Math.tan(29 * R) / camera.aspect) / R)) : FOV;
    const target = normal * (this.talking ? 0.94 : 1), delta = target - this.fov;
    if (Math.abs(delta) > 0.01) {
      this.fov = cam.tween || cam.last === cam.kind ? this.fov + delta * Math.min(1, dt * 4.5) : target;
      camera.fov = this.fov;
      camera.updateProjectionMatrix();
    }
    cam.last = cam.kind;
    this.room.update(dt, stage.camera);
    if (this.shown) { const [a, b, c] = this.room.tone; tone.value.setRGB(a + b + c * 0.80, a + b * 0.945 + c * 0.80, a + b * 0.89 + c * 0.91); this._bodies(); }
  }

  _bodies() {
    const P = this.stage.puppet, X = P.idx, g = (n) => P.wp[X[n]], v = (p, r) => new THREE.Vector4(p.x, p.y, p.z, r), mid = (a, b, k = 0.5) => a.clone().lerp(b, k); if (!g('hips')) return;
    this.room.bodies([v(g('head').clone().add(new THREE.Vector3(0, 0.08, 0)), 0.15), v(g('chest'), 0.13), v(g('hips'), 0.15), v(mid(mid(g('hips'), g('shin_R')), mid(g('hips'), g('shin_L'))), 0.19), v(g('shin_R'), 0.085), v(g('shin_L'), 0.085), v(g('foot_R'), 0.085), v(g('foot_L'), 0.085), v(mid(g('foot_R'), g('foot_L')).setY(g('foot_R').y + 0.18), 0.12)]);
  }

  // ---------------------------------------------------------------- 腰かける
  _seat(p) {
    const w = ease(this.sit); if (w <= 0) return; const k = SPOTS[this.spot].seat ? SPOTS[this.spot] : null, seat = (this._k = k ?? this._k); if (!seat) return;
    const id = new THREE.Quaternion(); p.q.hips.slerp(id, w * 0.75); p.q.spine.slerp(id, w * 0.4); p.hips.x *= 1 - w * 0.85;
    const lean = Math.sin(Math.PI * w) * 16; p.rot('hips', lean * 0.6 - 3 * w); p.rot('spine', lean * 0.6 + 3 * w + (seat.work ? 3 * w : 0)); p.rot('head', -lean * 0.4 + (seat.work ? 5 * w : 0));
    p.hips.y -= (this.hips - seat.seat - 0.085) * w; p.hips.z -= seat.back * ease(Math.min(1, this.sit * 1.15));
    const sway = Math.sin(this.t * 0.9) * 0.006 * w; for (const s of 'RL') { const f = p.foot[s], g = s === 'R' ? -1 : 1; f[0] -= g * 0.012 * w; f[2] += (0.045 + g * 0.018) * w + (seat.work ? 0 : sway * g); }
    p.plant = Math.max(p.plant, w);
  }
  /** 座っている台に入った長い髪の節を、前の面の手前へ出す。上の縁より 26cm 上から少しずつ前へ寄せ、縁に沿って垂らす。deep: 束の厚みの中での前後(つぶさない)。動かしたら true */
  _ledge(v, deep) {
    const k = SPOTS[this.spot]; if (!k.edge || this.next || this.sit < 0.3) return false; const P = this.stage.puppet.root, w = ease(Math.min(1, Math.max(0, (k.edge[0] + 0.26 - v.y) / 0.26))) * ease((this.sit - 0.3) / 0.7); if (w <= 0) return false;
    const s = Math.sin(k.yaw * R), c = Math.cos(k.yaw * R), f = ((k.edge[1] + deep * 0.6 + 0.35) * w - 0.35) - k.back - ((v.x - P.x) * s + (v.z - P.z) * c); if (f <= 0) return false;
    v.x += s * f; v.z += c * f; return true;
  }
  /** 手をももの上(机では机の上)に置く */
  _lap() {
    const M = this.stage.motion, w = ease((this.sit - 0.35) / 0.65) * (1 - (this._busy = Math.min(1, Math.max(0, (this._busy ?? 0) + (M.busy || M.face?.talk.on > 0.4 ? 0.04 : -0.03))))); if (w <= 0.001) return;
    const P = this.stage.puppet, X = P.idx, px = (v, x, y, z) => [v.x / S + x, 3044 - v.y / S + y, v.z / S + z];
    for (const s of 'RL') { const g = s === 'R' ? -1 : 1, th = P.rest[X['thigh_' + s]], kn = P.rest[X['shin_' + s]], q = th.clone().lerp(kn, 0.62); M.reach({ s, kind: 'at', on: 'thigh_' + s, r: 110, p: px(q, -g * 25, 0, 150), f: [-g * 0.45, -0.9, 0.12], n: [0, 0.05, -1], pole: [g * 0.75, 0.1, -0.55] }, w); }
  }
}
