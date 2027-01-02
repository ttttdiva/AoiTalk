// 正面ページから 111 AoiRig のモデル（hime-l/）を動かす薄い層。
// hime-l/ は取り込み元の写しなので直接直さず、AoiTalk 側の都合はここに書く。
import { Renderer } from "./gl.js";
import { Rig, PIVOT } from "./rig.js";
import { Mouth } from "./mouth.js";
import { Director } from "./director.js";
import { MOTIONS, ZONES } from "./acting.js";
import { Effects } from "./effects.js";
import { drawEyeArt } from "./eyeart.js";

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);

/** 表示範囲: 中心と、画面の高さに収める範囲 (モデル座標)。 */
const VIEWS = {
  full: { x: 993, y: 1586, h: 3330 },
  knee: { x: 993, y: 1210, h: 2450 },
  upper: { x: 993, y: 760, h: 1640 },
  face: { x: 993, y: 390, h: 840 },
};
// 話の身ぶり。口は音声に合わせるので、元の「おしゃべり」の口ぱくは使わない。
const EXPLAIN = { ...MOTIONS.talk, talk: undefined };

export async function load(canvas, fx, shadow, { model, smile, atlas, smileArt, sparkle }, { reduced = false } = {}) {
  model.smile = smile;
  const loadImg = async (src) => { const i = new Image(); i.src = src; await i.decode(); return i; };
  const [img, smileImg, sparkleImg] = await Promise.all([loadImg(atlas), loadImg(smileArt), loadImg(sparkle)]);
  const art = await createImageBitmap(img, { premultiplyAlpha: "premultiply", colorSpaceConversion: "none" }).catch(() => img);
  const gl = new Renderer(canvas);
  const rig = new Rig(model);
  const dir = new Director(rig);
  const mouth = new Mouth(rig.mouthRect);
  const effects = new Effects(fx, rig);
  for (const m of Object.values(rig.layers)) gl.mesh(m);
  const tex = gl.texture(art);
  mouth.draw(rig.P);
  const mtex = gl.texture(mouth.canvas), atex = gl.texture(drawEyeArt(smileImg, sparkleImg));
  gl.shape(tex);
  MOTIONS.explain ??= EXPLAIN;
  if (reduced) {
    rig.windGain = 0;
    dir.faceFx = false;
  } else {
    dir.onPetals = (n) => effects.burst(n, 993, 260);
    dir.onEffect = (id) => effects.play(id);
  }

  const cam = { ...VIEWS.knee }, goal = { ...VIEWS.knee }, view = { s: 1, ox: 0, oy: 0 };
  let talkZoom = false;
  let ratio = 2;
  // 拡大した絵が部屋の操作欄の手前で切れないよう、描く面は親（操作欄を除いた範囲）より広いことがある。
  // 全身などの表示範囲は、親の範囲に合わせる。
  const inner = () => ({ h: canvas.parentElement.clientHeight, top: -canvas.offsetTop });
  function layout(dt) {
    // 細い線がちらつかないよう、画面の倍率によらず 2 倍で描く
    const w = Math.max(1, Math.round(canvas.clientWidth * 2)), h = Math.max(1, Math.round(canvas.clientHeight * 2));
    if (canvas.width !== w || canvas.height !== h) for (const c of [canvas, fx]) (c.width = w), (c.height = h);
    ratio = w / Math.max(1, canvas.clientWidth);
    const targetH = talkZoom ? clamp(goal.h * 0.86, 560, VIEWS.full.h) : goal.h;
    const targetY = talkZoom ? goal.y + (VIEWS.face.y - goal.y) * 0.24 : goal.y;
    const k = reduced ? 1 : 1 - Math.exp(-dt * 9);
    cam.x += (goal.x - cam.x) * k;
    cam.y += (targetY - cam.y) * k;
    cam.h += (targetH - cam.h) * k;
    const area = inner();
    view.s = Math.min((area.h * ratio) / cam.h, w / (cam.h * 0.62));
    view.ox = w / 2 - cam.x * view.s;
    view.oy = (area.top + area.h / 2) * ratio - cam.y * view.s;
  }
  /**
   * 視点の範囲。拡大では描いた範囲の外へ出さず、動かす時（loose）は姿が画面から消えない所まで許す。
   * 動かして外にある視点を、拡大・縮小だけで急に引き戻さない。
   */
  function confine(loose = false, wasX = 0, wasY = 0) {
    const shape = canvas.clientWidth / Math.max(1, inner().h), { full } = VIEWS;
    goal.h = clamp(goal.h, 560, full.h);
    const wide = Math.max(goal.h * shape, goal.h * 0.62), tall = Math.max(goal.h, (goal.h * 0.62) / Math.max(0.01, shape));
    const free = (n, was) => (loose ? Math.max(0, n) : Math.min(Math.max(0, n), was));
    const x = Math.max(Math.max(0, 2080 - wide) / 2, free(wide / 2 - 160, wasX)), y = Math.max(Math.max(0, full.h - tall) / 2, free(tall / 2 - 160, wasY));
    goal.x = clamp(goal.x, full.x - x, full.x + x);
    goal.y = clamp(goal.y, full.y - y, full.y + y);
  }
  function draw() {
    const P = rig.P, W = canvas.width, H = canvas.height, s = view.s;
    if (mouth.draw(P)) gl.upload(mtex, mouth.canvas, true);
    rig.deform();
    gl.begin([(2 * s) / W, (-2 * s) / H, (2 * view.ox) / W - 1, 1 - (2 * view.oy) / H], [P.x, P.y, P.scale, (P.rot * Math.PI) / 180], PIVOT);
    for (const [m, o] of rig.drawList()) gl.draw(m, { ...o, tex: o.mouth ? mtex : o.art ? atex : tex });
    effects.draw(view);
    const air = clamp(-P.y / 160, 0, 1), k = s / ratio;
    shadow.style.width = `${1000 * k * (1 - air * 0.3)}px`;
    shadow.style.height = `${96 * k * (1 - air * 0.3)}px`;
    shadow.style.left = `${((993 + P.x) * s + view.ox) / ratio}px`;
    shadow.style.top = `${(3098 * s + view.oy) / ratio - inner().top}px`;
    shadow.style.opacity = String(1 - air * 0.55);
  }

  const pt = [0, 0], rp = [0, 0];
  let lipBlend = 0;
  const lastLip = { open: 0, o: 0, w: 1 };
  const hime = {
    dir,
    /** 画面上の位置 (canvas の CSS px) → モデル座標。 */
    point: (x, y) => [(x * ratio - view.ox) / view.s, (y * ratio - view.oy) / view.s],
    /** 触れた場所。side は触れた側 (-1 左, +1 右)。 */
    pick(x, y) {
      for (const z of ZONES) {
        if (z.on === "head") rig.head(z.at[0], z.at[1], z.z, pt);
        else if (z.on === "body") rig.body(z.at[0], z.at[1], 0, pt);
        else rig.arm(z.on === "armL" ? "L" : "R", z.at[0], z.at[1], z.at[1] > 1400 ? 1 : 0.5, 0, pt);
        rig.world(pt[0], pt[1], rp);
        const dx = (x - rp[0]) / z.r[0], dy = (y - rp[1]) / z.r[1];
        if (dx * dx + dy * dy >= 1) continue;
        // 左右の部位はその側から、真ん中の部位は押した位置から触られたとみなす
        const side = z.id.endsWith("L") ? -1 : z.id.endsWith("R") ? 1 : x < rp[0] ? -1 : 1;
        return { zone: z.id, kind: z.id.replace(/[LR]$/, ""), side };
      }
      return null;
    },
    /** 続けて触られたとき・乱暴なときの、離れてほしいしぐさ。 */
    refuse(kind, side) {
      for (const a of dir.motions) a.out ??= dir.t;
      const steps = [[0.18, "startled", { recoil: 0.5, away: 0.7 }], [2.4, "pout", { recoil: 0.6, away: 0.9, look: -1 }]];
      dir.reaction = { kind, dir: side, r: { steps }, t0: dir.t, len: 2.58 };
      (dir.touchCount[kind] ??= { n: 0, t: 0 }).t = dir.t;
    },
    play(name) {
      if (!reduced) dir.play(name);
    },
    view: (name) => Object.assign(goal, VIEWS[name]),
    ranges: ['full', 'knee', 'upper', 'face'],
    setTalkingZoom: (active) => { talkZoom = !!active; },
    /** 全身を 1 とした今の倍率。 */
    level: () => VIEWS.full.h / goal.h,
    /** 倍率を factor 倍する。(x, y) のモデル座標は画面の同じ位置に残る。省略時は顔へ寄る。 */
    zoom(factor, x = VIEWS.face.x, y = VIEWS.face.y) {
      const h = clamp(goal.h / factor, 560, VIEWS.full.h), k = h / goal.h;
      const wasX = Math.abs(goal.x - VIEWS.full.x), wasY = Math.abs(goal.y - VIEWS.full.y);
      goal.x = x + (goal.x - x) * k;
      goal.y = y + (goal.y - y) * k;
      goal.h = h;
      confine(false, wasX, wasY);
    },
    /** 視点を動かす。(dx, dy) は指の動き (CSS px) で、つかんだ所が指についてくる。 */
    pan(dx, dy) {
      const x = goal.x, y = goal.y;
      goal.x -= (dx * ratio) / view.s;
      goal.y -= (dy * ratio) / view.s;
      confine(true);
      cam.x += goal.x - x;
      cam.y += goal.y - y;
    },
    /** voice: 声の大きさ 0〜1。mouth: 親画面または lips.js から届く { open, form, wide?, round?, speaking }。 */
    frame(dt, voice, mouth = null) {
      layout(dt);
      dir.update(dt);
      const P = rig.P;
      if (mouth && mouth.speaking) {
        const open = clamp(Number(mouth.open) || 0, 0, 1);
        if (Number.isFinite(mouth.wide) && Number.isFinite(mouth.round)) {
          const wide = clamp(Number(mouth.wide), -1, 1);
          const round = clamp(Number(mouth.round), 0, 1);
          lastLip.open = open * 0.96;
          lastLip.o = clamp(round * 0.92, 0, 1);
          lastLip.w = clamp(0.95 + wide * 0.25, 0.65, 1.24);
        } else {
          const form = clamp(Number(mouth.form) || 0, -1, 1);
          lastLip.open = open * 0.9;
          lastLip.o = clamp((-form + 0.2) * 0.55, 0, 1);
          lastLip.w = clamp(0.85 + form * 0.25, 0.55, 1.18);
        }
        lipBlend = reduced ? 1 : Math.min(1, lipBlend + dt / 0.04);
      } else if (voice !== null) {
        lipBlend = 0;
        P.mouthOpen = voice * 0.85;
        P.mouthO = clamp(P.mouthO * 0.4 + 0.4 * Math.max(0, Math.sin(dir.t * 6.1)), 0, 1);
        P.mouthWave *= 1 - voice;
      } else if (lipBlend > 0) {
        lipBlend = reduced ? 0 : lipBlend * Math.exp(-dt * 10);
        if (lipBlend < 0.002) lipBlend = 0;
      }
      if (lipBlend > 0) {
        const k = lipBlend;
        P.mouthOpen += (lastLip.open - P.mouthOpen) * k;
        P.mouthO += (lastLip.o - P.mouthO) * k;
        P.mouthW += (lastLip.w - P.mouthW) * k;
        P.mouthWave *= 1 - k;
        P.mouthOh *= 1 - k;
        P.mouthJoy *= 1 - k * (0.72 + 0.28 * lastLip.o);
      }
      const n = Math.max(1, Math.round(dt * 240));
      rig.pose();
      for (let i = 0; i < n; i++) rig.stepPhysics(dt / n);
      effects.update(dt);
      draw();
    },
  };
  // 触れる場所は描いた姿勢から求めるので、操作を受ける前に一度描いておく
  hime.frame(0.001, null);
  return hime;
}
