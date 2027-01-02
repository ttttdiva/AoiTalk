// 3D ページから 108 AoiMotion のモデル（engine.js / model.js）を動かす薄い層。
// 正面の hime.js と同じ形（dir / point / pick / refuse / play / view / frame）を返すので、
// 台詞・音声・タッチの判定と通知・会話連携は正面と同じ home.js がそのまま受け持つ。
const { Hime, Effects, ACTIVITIES, MOTIONS, PX, FACE_Y, WebGLRenderer, Scene, PerspectiveCamera, Raycaster, Vector2, Vector3,
  Mesh, PlaneGeometry, MeshBasicMaterial, CanvasTexture } = window.AoiHime3D;

// 108 の組み立てのうち、開くたびに何秒もかかる 2 つをここで軽くする。engine.js は取り込み物なので書き換えない。
/**
 * 顔の丸みの奥行き (108 の depthOf と同じ式)。素材の点ごとに顔の全頂点を回るので、
 * 重みが効かないほど遠い頂点は指数を計算せずに飛ばす。
 */
function faceDepth(pos) {
  const kept = [];
  for (let i = 0; i < pos.count; i++) if (pos.getZ(i) >= 0.02) kept.push(pos.getX(i), pos.getY(i), pos.getZ(i));
  const front = Float64Array.from(kept);
  return (x, y) => {
    const X = (x - 993) * PX, Y = FACE_Y + (472 - y) * PX;
    let sum = 0, all = 0;
    for (let i = 0; i < front.length; i += 3) {
      const dx = front[i] - X, dy = front[i + 1] - Y, far = dx * dx + dy * dy;
      if (far > 6e-4) continue;
      const w = Math.exp(-far / 1.8e-5);
      sum += w * front[i + 2];
      all += w;
    }
    return all > 1e-9 ? sum / all / PX : 0;
  };
}
const { materials, settle } = Hime.prototype;
Hime.prototype.materials = function () {
  let face;
  this.root.traverse((o) => { if (o.isSkinnedMesh && o.material.name === 'Face') face = o.geometry.attributes.position; });
  const { setDepth } = this.face;
  this.face.setDepth = () => setDepth.call(this.face, faceDepth(face));
  materials.call(this);
};
// 開いた時の布と房のなじませは 1.6 秒分ではなく、108 が時間の飛んだ時に使う 0.4 秒分にする。
Hime.prototype.settle = function (sec = 0.4) { settle.call(this, sec); };

// 端末はこの画面をタブを離れても動かし続ける。描けなくなった画面は残さず、次に開く時に作り直させる。
const broken = () => window.AoiTouch?.record('front-broken');

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const RAD = Math.PI / 180, FOV = 18, SPREAD = 2 * Math.tan((FOV * RAD) / 2);

/** 表示範囲: 注視点の高さと、画面の高さに収める長さ [m]。部屋全体は斜め上から見る。 */
const VIEWS = {
  full: { y: 1.035, h: 1.98 }, upper: { y: 1.43, h: 1.02 }, face: { y: 1.672, h: 0.46 },
  room: { y: 1.12, h: 2.75, yaw: 0.42, pitch: 0.24 },
};
const NEAR = 0.24, FAR = 4;
// 話の身ぶり。口は音声に合わせるので、元の「おしゃべり」の口ぱくは使わない。
const EXPLAIN = { ...MOTIONS.talk, talk: undefined };

function floorShadow() {
  const c = document.createElement('canvas'), g = c.getContext('2d');
  c.width = c.height = 128;
  const r = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  r.addColorStop(0, 'rgba(84,52,98,.42)');
  r.addColorStop(0.55, 'rgba(84,52,98,.16)');
  r.addColorStop(1, 'rgba(84,52,98,0)');
  g.fillStyle = r;
  g.fillRect(0, 0, 128, 128);
  const mesh = new Mesh(new PlaneGeometry(0.9, 0.62),
    new MeshBasicMaterial({ map: new CanvasTexture(c), transparent: true, depthWrite: false }));
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.y = 0.1795;
  mesh.renderOrder = -1;
  return mesh;
}

async function load(canvas, fx, _shadow, model, { reduced = false } = {}) {
  const picture = async (src) => { const i = new Image(); i.src = src; await i.decode(); return i; };
  const [atlas, smile, sparkle, sleeve, room] = await Promise.all(['atlas', 'smile', 'sparkle', 'sleeve', 'room'].map((name) => picture(model[name])));
  const glb = Uint8Array.from(atob(model.glb), (c) => c.charCodeAt(0)).buffer;
  canvas.addEventListener('webglcontextlost', broken);
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, stencil: true, powerPreference: 'high-performance' });
  renderer.setClearColor(0, 0);
  const scene = new Scene(), camera = new PerspectiveCamera(FOV, 1, 0.1, 40);
  const body = await Hime.create({ glb, rig: model.rig, art: model.art, atlas, smile, sparkle, sleeve, room }, renderer, { calm: reduced });
  const shadow = floorShadow();
  scene.add(body.object, shadow);
  const { dir, life } = body;
  MOTIONS.explain ??= EXPLAIN;

  // --- 視点
  const cam = { yaw: 0, pitch: 0.02, x: 0, ...VIEWS.full }, goal = { ...cam };
  const right = new Vector3(), target = new Vector3(), v = new Vector3();
  let ratio = 2, middle = 0, wide = false, track = 1;
  // 描く面は部屋の操作欄の裏まで広がることがある。表示範囲は、操作欄を除いた親の範囲に合わせる。
  function layout(dt) {
    const w = Math.max(1, canvas.clientWidth), h = Math.max(1, canvas.clientHeight), inner = Math.max(1, canvas.parentElement.clientHeight);
    ratio = Math.min(2, Math.max(1.5, devicePixelRatio));
    if (canvas.width !== Math.floor(w * ratio) || canvas.height !== Math.floor(h * ratio)) {
      renderer.setPixelRatio(ratio);
      renderer.setSize(w, h, false);
      fx.width = canvas.width;
      fx.height = canvas.height;
      camera.aspect = w / h;
    }
    middle = -canvas.offsetTop + inner / 2;
    camera.setViewOffset(w, h, 0, h / 2 - middle, w, h);
    const k = reduced ? 1 : 1 - Math.exp(-dt * 10);
    for (const a in cam) cam[a] += (goal[a] - cam[a]) * k;
    // 部屋全体を見る時は、歩く本人を追い回さない。縦長の画面には部屋が収まらないので追う
    track += ((wide ? clamp(1.9 - (w / inner) * 1.3, 0.25, 1) : 1) - track) * k;
    life.viewer = Math.atan2(Math.sin(cam.yaw), Math.cos(cam.yaw));
    const dist = (Math.max(cam.h, (cam.h * 0.6 * inner) / w) * h) / inner / SPREAD, { focus } = body;
    target.set(Math.cos(cam.yaw) * cam.x, cam.y, -Math.sin(cam.yaw) * cam.x)
      .addScaledVector(v.copy(focus).setY(focus.y * (1 - 0.5 * clamp(cam.h - 1, 0, 1))), track);
    target.z -= 0.45 * (1 - track);
    camera.position.set(Math.sin(cam.yaw) * Math.cos(cam.pitch), Math.sin(cam.pitch), Math.cos(cam.yaw) * Math.cos(cam.pitch))
      .multiplyScalar(dist).add(target);
    camera.lookAt(target);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
    right.setFromMatrixColumn(camera.matrixWorld, 0);
  }
  /** 世界座標 → canvas の画素。 */
  function project(p) {
    v.copy(p).project(camera);
    return [(v.x * 0.5 + 0.5) * canvas.width, (0.5 - v.y * 0.5) * canvas.height];
  }
  /**
   * 注視点を通る面での、素材と同じ単位の座標（1px = PX m、顔の中心が 993,472）。home.js の距離の基準は
   * この単位で決まっている。頭ではなく視点に固定し、触られて頭が動いても指の移動に数えない。
   */
  const scale = () => (canvas.height / (camera.position.distanceTo(target) * SPREAD)) * PX;
  const toModel = (sx, sy) => {
    const s = scale();
    return [993 + cam.x / PX + (sx - canvas.width / 2) / s, 472 + (FACE_Y - cam.y) / PX + (sy - middle * ratio) / s];
  };
  const toScreen = (x, y) => {
    const s = scale();
    return [(x - 993 - cam.x / PX) * s + canvas.width / 2, (y - 472 - (FACE_Y - cam.y) / PX) * s + middle * ratio];
  };

  // --- 演出は平面に描き、頭の位置に合わせる
  const over = { s: 1, ox: 0, oy: 0 };
  const effects = new Effects(fx, {
    H: { a: 0 },
    head(x, y, z, o) {
      const [sx, sy] = project(body.headPoint(x, y, z));
      o[0] = (sx - over.ox) / over.s;
      o[1] = (sy - over.oy) / over.s;
    },
    world(x, y, o) { o[0] = x; o[1] = y; },
  });
  function draw() {
    body.prepare(camera, clamp(1.15 / Math.max(cam.h, 0.7), 0.6, 1.3));
    const air = clamp((-dir.P.y * PX) / 0.12, 0, 1);
    const { yaw } = life.walker.at, sit = life.still && life.seat ? 0.1 * life.sit : 0;
    shadow.position.x = dir.P.x * PX + dir.P.placeX - Math.sin(yaw) * sit;
    shadow.position.z = dir.P.placeZ - Math.cos(yaw) * sit;
    shadow.rotation.z = yaw;
    shadow.scale.setScalar(1 - air * 0.3);
    shadow.material.opacity = 1 - air * 0.5;
    renderer.render(scene, camera);
    const head = body.headPoint(993, 430), c = project(head), up = project(body.headPoint(993, 130));
    over.s = (canvas.height / (camera.position.distanceTo(head) * SPREAD)) * PX;
    over.ox = c[0] - 993 * over.s;
    over.oy = c[1] - 430 * over.s;
    effects.rig.H.a = Math.atan2(up[0] - c[0], c[1] - up[1]);
    effects.draw(over);
  }
  if (reduced) dir.faceFx = false;
  else {
    dir.onPetals = (n) => effects.burst(n, 993, 260);
    dir.onEffect = (id) => effects.play(id);
  }
  /** 声の大きさ。話していない間は null で、表情の口のまま。 */
  let lips = null, extMouth = null;
  dir.mouth = () => {
    if (extMouth && extMouth.speaking) {
      const open = Math.max(0, Math.min(1, Number(extMouth.open) || 0));
      const form = Math.max(-1, Math.min(1, Number(extMouth.form) || 0));
      return { open: open * 0.9, wide: 1 + form * 0.2, round: Math.max(0, Math.min(1, (-form + 0.2) * 0.6)) };
    }
    return lips === null ? null : { open: lips * 0.9, wide: 1, round: 0.4 * Math.max(0, Math.sin(dir.t * 6.1)) };
  };
  // 視線は顔から見た向き。後ろから見ているときは追わない。
  const look = dir.setPointer.bind(dir);
  dir.setPointer = (x, y) => {
    const side = cam.yaw - life.walker.at.yaw;
    if (Math.cos(side - dir.P.turn * RAD) <= 0.15) { dir.pointer.inside = false; return; }
    const [hx, hy] = toModel(...project(body.headPoint(993, 470)));
    look((x - hx) / 620 + Math.sin(side) * 1.5, (y - hy) / 620 - Math.sin(cam.pitch) * 1.2);
  };

  const ray = new Raycaster(), ndc = new Vector2();
  const hime = {
    dir,
    /** 画面上の位置 (canvas の CSS px) → 素材の単位の座標。 */
    point: (x, y) => toModel(x * (canvas.width / Math.max(1, canvas.clientWidth)), y * (canvas.height / Math.max(1, canvas.clientHeight))),
    /** 触れた場所。side は触れた側 (-1 左, +1 右)。 */
    pick(x, y) {
      const [sx, sy] = toScreen(x, y);
      ray.setFromCamera(ndc.set((sx / canvas.width) * 2 - 1, 1 - (sy / canvas.height) * 2), camera);
      const z = body.hit(ray.ray);
      if (!z) return null;
      const side = z.id.endsWith('L') ? -1 : z.id.endsWith('R') ? 1
        : ray.ray.closestPointToPoint(z.point, new Vector3()).sub(z.point).dot(right) < 0 ? -1 : 1;
      return { zone: z.id, kind: z.id.replace(/[LR]$/, ''), side };
    },
    /** 続けて触られたとき・乱暴なときの、離れてほしいしぐさ。 */
    refuse(kind, side) {
      for (const a of dir.motions) a.out ??= dir.t;
      const steps = [[0.18, 'startled', { recoil: 0.5, away: 0.7 }], [2.4, 'pout', { recoil: 0.6, away: 0.9, look: -1 }]];
      dir.reaction = { kind, dir: side, r: { steps }, t0: dir.t, len: 2.58 };
      (dir.touchCount[kind] ??= { n: 0, t: 0 }).t = dir.t;
    },
    /** 会話のしぐさ。座っている時は、立たずに顔を上げて首を振るだけで応える。 */
    play(name) {
      if (reduced) return;
      const head = name === 'nod' || name === 'shake';
      if (life.seat && !head) dir.play('nod');
      else life.perform(() => dir.play(name), !head);
    },
    ranges: Object.keys(VIEWS),
    /** 向きを戻してから、選んだ範囲を写す。何周していても近い方へ回る。 */
    view(name) {
      const { y, h, yaw = 0, pitch = 0.02 } = VIEWS[name];
      wide = name === 'room';
      Object.assign(goal, { x: 0, y, h, pitch, yaw: yaw + Math.round((goal.yaw - yaw) / (Math.PI * 2)) * Math.PI * 2 });
    },
    /** 全身を 1 とした今の倍率。 */
    level: () => VIEWS.full.h / goal.h,
    /** 倍率を factor 倍する。(x, y) は画面の同じ位置に残る。省略時は顔へ寄る。引くと体の真ん中へ戻っていく。 */
    zoom(factor, x = 993, y = 472) {
      const h = clamp(goal.h / factor, NEAR, FAR), k = h / goal.h;
      if (k < 1) {
        const px = (x - 993) * PX, py = FACE_Y - (y - 472) * PX;
        goal.x = clamp(px + (goal.x - px) * k, -0.8, 0.8);
        goal.y = clamp(py + (goal.y - py) * k, 0.2, 1.9);
      } else if (k > 1) {
        const t = goal.h >= VIEWS.full.h ? 1 : clamp((h - goal.h) / (VIEWS.full.h - goal.h), 0, 1);
        goal.x *= 1 - t;
        goal.y += (VIEWS.full.y - goal.y) * t;
      }
      goal.h = h;
    },
    /** 見る場所を動かす。(dx, dy) は指の動き (CSS px) で、つかんだ所が指についてくる。 */
    pan(dx, dy) {
      const m = (ratio * PX) / scale(), { x, y } = goal;
      goal.x = clamp(x - dx * m, -0.8, 0.8);
      goal.y = clamp(y + dy * m, 0.2, 1.9);
      cam.x += goal.x - x;
      cam.y += goal.y - y;
    },
    /** 背景のドラッグで回す。 */
    turn(dx, dy) {
      goal.yaw -= dx * 0.0085;
      goal.pitch = clamp(goal.pitch + dy * 0.006, -1.35, 1.1);
    },
    /** 過ごし方の一覧と、選ぶ・今を知る。home は部屋を出て会話に戻る。 */
    lives: [{ id: 'home', label: '会話' }, { id: 'auto', label: 'おまかせ' },
      ...Object.entries(ACTIVITIES).filter(([id]) => id !== 'home').map(([id, { label }]) => ({ id, label }))],
    living() {
      if (!life.on || life.activity === 'home') return { now: 'home', doing: '' };
      return { now: life.auto ? 'auto' : life.activity === 'act' ? life.resume : life.activity, doing: ACTIVITIES[life.activity]?.label ?? '' };
    },
    live(id) {
      if (id !== 'auto' && !ACTIVITIES[id]) return;
      life.auto = id === 'auto';
      life.start(life.auto ? life.pickNext() : id);
      hime.onLive?.();
    },
    frame(dt, voice, mouth = null) {
      lips = voice;
      extMouth = mouth;
      layout(dt);
      body.update(dt);
      effects.update(dt);
      draw();
    },
  };
  life.onChange = () => {
    if (!life.on || life.activity === 'home') life.auto = false;
    hime.onLive?.();
  };
  // 触れる場所は描いた姿勢から求めるので、操作を受ける前に一度描いておく
  hime.frame(0.001, null);
  return hime;
}

return { load: (...args) => load(...args).catch((error) => { broken(); throw error; }) };
