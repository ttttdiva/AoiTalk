// 112（ノーマルマップ方式、リグ入り）のページと、部屋（Web の親画面 / Android）の受け渡し。
// 待機の呼吸・揺れ、台詞の gesture/mood への反応、タッチ、過ごし方（座る・歩く等）を
// 112 の骨（window.__rig / __motion）とポーズ選択で動かす。表情・口パクのモーフは無い。
(() => {
  const caption = document.getElementById('caption');
  const nav = document.querySelector('nav');
  const poseSelect = document.getElementById('pose');
  const lifeSelect = document.getElementById('life');
  const canvas = document.getElementById('c');
  // Web では親画面が字幕を出すので二重に出さない。Android（AoiTouch）ではこのページだけが字幕を持つ。
  const ownCaption = !!window.AoiTouch || window.parent === window;
  const embedded = window.parent !== window;
  // 部屋の中（Web の iframe / Android）では操作は41側のUIに統一し、このページの操作バーは出さない。
  // ポーズ・過ごし方の select は内部の駆動に使うので、消さずに隠すだけ。
  const ownUi = !embedded && !window.AoiTouch;
  if (!ownUi) { nav.style.display = 'none'; caption.style.bottom = '18px'; }
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
  let captionTimer;
  function showCaption(text) {
    caption.textContent = text;
    clearTimeout(captionTimer);
    if (text) captionTimer = setTimeout(() => { caption.textContent = ''; }, Math.max(3500, 1700 + text.length * 150));
  }

  // --- 姿勢の駆動 -----------------------------------------------------------
  // 基本姿勢（待機・生活・手動ポーズ）へ、反応モーションを割り込ませてから戻る。
  let ready = false, basePose = reduced ? 'rest' : '@idle', programmatic = false;
  let sequenceToken = 0, sequenceTimer, lookTimer, autoTimer;
  let life = 'home', doing = '';

  function goPose(key) {
    if (!ready || !poseSelect) return;
    programmatic = true;
    poseSelect.value = key;
    poseSelect.dispatchEvent(new Event('change'));
    programmatic = false;
  }
  // ポーズ選択に無い姿勢（手を振る等）は骨へ直接入れる。移り方はエンジン側と同じ 0.7 秒。
  function drive(pose) {
    const bones = window.__rig, motion = window.__motion;
    if (!ready || !bones || !motion) return;
    motion.from = bones.local.map(q => q.clone());
    motion.hipsFrom.copy(bones.hips);
    motion.t = 0; motion.live = true; motion.play = null; motion.time = 0;
    bones.setPose(pose);
    motion.to = bones.local.map(q => q.clone());
    motion.hipsTo.copy(bones.hips);
  }
  const WAVE_A = { bones: { rightShoulder: [0, 0, -15], rightUpperArm: [0, 0, -128], rightLowerArm: [0, 0, -34], rightHand: [0, 0, -12], head: [0, 0, 6] } };
  const WAVE_B = { bones: { rightShoulder: [0, 0, -15], rightUpperArm: [0, 0, -128], rightLowerArm: [0, 0, 18], rightHand: [0, 0, 16], head: [0, 0, 6] } };
  const POINT = { bones: { rightUpperArm: [-78, 10, 0], rightLowerArm: [-8, 0, 0], leftUpperArm: [0, 0, 8], head: [0, -6, 0] } };

  function stopLook() { clearInterval(lookTimer); lookTimer = undefined; }
  function startLook() {
    stopLook();
    let side = 'look_left';
    goPose(side);
    lookTimer = setInterval(() => { side = side === 'look_left' ? 'look_right' : 'look_left'; goPose(side); }, 2600);
  }
  function backToBase() {
    if (life === 'look' || (life === 'auto' && doing === 'きょろきょろ')) startLook();
    else goPose(basePose);
  }
  // steps: [ポーズ名または骨の姿勢, 次へ移るまでの ms]。終わったら基本姿勢へ戻る。
  function play(steps) {
    if (!ready) return;
    const token = ++sequenceToken;
    stopLook();
    clearTimeout(sequenceTimer);
    let i = 0;
    const step = () => {
      if (token !== sequenceToken) return;
      if (i >= steps.length) { backToBase(); return; }
      const [pose, hold] = steps[i++];
      if (typeof pose === 'string') goPose(pose); else drive(pose);
      sequenceTimer = setTimeout(step, hold);
    };
    step();
  }
  const wave = () => play([[WAVE_A, 480], [WAVE_B, 480], [WAVE_A, 480], [WAVE_B, 700]]);
  const nodTwice = () => play([['nod', 650], ['tilt', 350], ['nod', 800]]);

  // --- 過ごし方 -------------------------------------------------------------
  const LIVES = [
    { id: 'home', label: '会話', pose: () => reduced ? 'rest' : '@idle' },
    { id: 'auto', label: 'おまかせ' },
    { id: 'sit', label: '座る', pose: () => 'sit' },
    { id: 'walk', label: '歩く', pose: () => reduced ? 'walk' : '@walk' },
    { id: 'look', label: 'きょろきょろ' },
    { id: 'stretch', label: '伸びをする', pose: () => 'arms_up' },
  ];
  function reportLife() {
    if (lifeSelect) lifeSelect.value = life;
    if (embedded) parent.postMessage({ type: 'companion-life', now: life, doing, choices: LIVES.map(({ id, label }) => ({ id, label })) }, '*');
  }
  function applyLife(id) {
    const entry = LIVES.find(l => l.id === id);
    if (!entry) return;
    sequenceToken++; clearTimeout(sequenceTimer); clearTimeout(autoTimer); stopLook();
    if (id === 'auto') {
      const pool = LIVES.filter(l => !['home', 'auto'].includes(l.id) && l.label !== doing);
      const next = pool[Math.floor(Math.random() * pool.length)];
      life = 'auto'; doing = next.label;
      if (next.id === 'look') startLook();
      else { basePose = next.pose(); goPose(basePose); }
      autoTimer = setTimeout(() => { if (life === 'auto') applyLife('auto'); }, 22000);
    } else {
      life = id; doing = id === 'home' ? '' : entry.label;
      if (id === 'look') startLook();
      else { basePose = entry.pose(); goPose(basePose); }
    }
    reportLife();
  }
  if (lifeSelect) {
    for (const { id, label } of LIVES) lifeSelect.add(new Option(label, id));
    lifeSelect.addEventListener('change', () => applyLife(lifeSelect.value));
  }
  // 手動のポーズ選択は基本姿勢として覚える（反応の後はそこへ戻る）。
  poseSelect?.addEventListener('change', () => {
    if (programmatic || !ready) return;
    sequenceToken++; clearTimeout(sequenceTimer); clearTimeout(autoTimer); stopLook();
    life = 'home'; doing = ''; basePose = poseSelect.value;
    reportLife();
  });

  // --- 台詞への反応 ---------------------------------------------------------
  function reactSay(data) {
    const text = typeof data?.text === 'string' ? data.text : '';
    const { mood, gesture, strength = 0 } = data ?? {};
    if (gesture === 'pet') return play([['tilt', 900], ['nod', 700]]);
    if (gesture === 'wave' || gesture === 'highfive') return wave();
    if (gesture === 'give') return play([['arms_front', 1300]]);
    if (gesture === 'point') return play([[POINT, 1200]]);
    if (gesture === 'touch') return play([['hands', 1100]]);
    if (mood === 'surprised') return play([['hands', 900], ['tilt', 700]]);
    if (mood === 'annoyed') return play([['look_right', 650], ['look_left', 650]]);
    if (mood === 'sad') return play([['nod', 1500]]);
    if (mood === 'shy') return play([['tilt', 1200]]);
    if (mood === 'happy' && strength >= .8) return play([['arms_up', 1100]]);
    if (text.length > 24) return play([['elbows', 900], ['arms_front', 900]]);
    if (gesture === 'nod' || text) nodTwice();
  }
  function say(data) {
    if (!data || typeof data.text !== 'string') return;
    if (ownCaption) showCaption(data.text);
    reactSay(data);
  }
  // 感情の状態は定期的に届く。強く変わった時だけ小さく反応する。
  let lastEmotion = '';
  function reaction(value) {
    if (value?.version !== 1) return;
    const emotion = value.emotion ?? '';
    if (!emotion || emotion === lastEmotion) { lastEmotion = emotion; return; }
    lastEmotion = emotion;
    if ((value.strength ?? 0) < .5) return;
    if (emotion === 'happiness' || emotion === 'excitement') play([['tilt', 900]]);
    else if (emotion === 'embarrassment' || emotion === 'affection') play([['tilt', 1100]]);
    else if (emotion === 'anger' || emotion === 'jealousy' || emotion === 'frustration') play([['look_right', 800]]);
    else if (['sadness', 'loneliness', 'anxiety', 'fear', 'stress'].includes(emotion)) play([['nod', 1300]]);
  }

  // --- タッチ ---------------------------------------------------------------
  // 画面位置からの簡易判定（正面の全身表示を基準）。ドラッグ回転とは移動量で分ける。
  const TOUCH_LINES = {
    head: ['ん？ 呼んだ？', 'へへ、気持ちいいな。', 'なでなで、好きだよ。'],
    cheek: ['ぷにっ。', 'ふふ、くすぐったい。'],
    lock: ['髪、気になる？', 'さらさらでしょ。'],
    hand: ['はい、タッチ！', '手、あったかいね。'],
    sleeve: ['この袖、気になる？', 'ひらひらするね。'],
    chest: ['わっ、そこは……恥ずかしいよ。', 'そこはやめてね……。'],
    hip: ['わっ、そこはだめだよ。', 'きゃっ、恥ずかしい……。'],
  };
  const TOUCH_MOTION = {
    head: () => play([['tilt', 900], ['nod', 600]]),
    cheek: () => play([['tilt', 1000]]),
    lock: () => play([['tilt', 900]]),
    hand: () => wave(),
    sleeve: () => play([['elbows', 1000]]),
    chest: () => play([['arms_front', 900], ['look_right', 600]]),
    hip: () => play([['arms_front', 900], ['look_left', 600]]),
  };
  function partAt(x, y) {
    const ny = y / innerHeight, dx = Math.abs(x - innerWidth / 2) / innerHeight;
    if (ny < .03 || ny > .93 || dx > .34) return null;
    if (ny < .13) return 'lock';
    if (ny < .25) return dx < .05 ? 'cheek' : dx < .13 ? 'lock' : null;
    if (ny < .37) return dx < .09 ? 'chest' : dx < .2 ? 'sleeve' : 'hand';
    if (ny < .56) return dx < .12 ? 'hip' : dx < .22 ? 'sleeve' : 'hand';
    return dx < .14 ? 'hip' : null;
  }
  let recentTouches = [], lineIndex = {};
  function touched(part) {
    const now = performance.now();
    recentTouches = [...recentTouches.filter(at => now - at < 7000), now].slice(-16);
    const avoid = recentTouches.length >= 5;
    const guard = part === 'chest' || part === 'hip';
    const reply = { type: 'companion-touch', part, reaction: avoid ? 'avoid' : guard ? 'guard' : 'accept' };
    if (embedded) parent.postMessage(reply, '*');
    else window.AoiTouch?.record(JSON.stringify(reply));
    if (avoid) { showCaption('少し休ませてね。'); play([['look_left', 900]]); return; }
    const lines = TOUCH_LINES[part];
    showCaption(lines[(lineIndex[part] = (lineIndex[part] ?? -1) + 1) % lines.length]);
    TOUCH_MOTION[part]();
  }
  let press = null;
  canvas?.addEventListener('pointerdown', e => { press = { x: e.clientX, y: e.clientY, at: performance.now() }; });
  canvas?.addEventListener('pointerup', e => {
    if (!press) return;
    const moved = Math.hypot(e.clientX - press.x, e.clientY - press.y);
    const held = performance.now() - press.at;
    press = null;
    if (moved > 8 || held > 450) return;
    const part = partAt(e.clientX, e.clientY);
    if (part) touched(part);
  });

  // --- 親画面との受け渡し ---------------------------------------------------
  const views = { full: 'front', upper: 'tq', face: 'face', room: 'front' };
  function view(data) {
    if (typeof data?.life === 'string') return applyLife(data.life);
    const name = data && views[data.view];
    if (name) document.querySelector(`[data-view="${name}"]`)?.click();
  }
  function layout(data) {
    if (!data) return;
    // 部屋の浮くバー（上と下）に角度ボタンと字幕を重ねない。
    if (ownUi) nav.style.bottom = `${14 + (Number(data.bottom) || 0)}px`;
    caption.style.bottom = `${(ownUi ? 64 : 18) + (Number(data.bottom) || 0)}px`;
  }
  window.receiveSay = say;
  window.receiveView = view;
  window.receiveReaction = reaction;
  window.stopVoice = () => {};
  addEventListener('message', event => {
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    if (data.type === 'companion-say') say(data);
    else if (data.type === 'companion-view') view(data);
    else if (data.type === 'companion-layout') layout(data);
    else if (data.version === 1) reaction(data);
  });
  // 描画側の失敗を白い画面のままにしない。
  addEventListener('error', event => {
    const msg = document.getElementById('msg');
    msg.textContent = '3Dモデルを描けませんでした。' + (event.message ? ' (' + event.message + ')' : '');
    document.body.classList.remove('ready');
    window.AoiTouch?.record('front-broken');
  });
  // 読み込みが終わらない・失敗したときは、読み込み中のままにしない。
  setTimeout(() => {
    if (document.body.classList.contains('ready')) return;
    document.getElementById('msg').textContent = '3Dモデルを読み込めませんでした。';
    window.AoiTouch?.record('front-broken');
  }, 240000);
  // エンジンがポーズ選択を用意したら、待機の動きから始める。
  const waitReady = setInterval(() => {
    if (!document.body.classList.contains('ready') || !poseSelect?.options.length || !window.__rig) return;
    clearInterval(waitReady);
    ready = true;
    applyLife('home');
  }, 100);
})();
