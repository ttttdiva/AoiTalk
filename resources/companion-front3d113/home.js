// 113（ターンテーブル動画方式、骨・表情・物理入り）のページと、部屋（Web の親画面 / Android）の受け渡し。
// 待機・表情・モーション・口パク・タッチは 113 の window.hime API で動かす。台詞は部屋側が決める。
(() => {
  const caption = document.getElementById('caption');
  const embedded = window.parent !== window;
  if (window.AoiTouch) document.documentElement.classList.add('embed');
  let captionTimer, muted = false, ready = false, voicedSay = null, voiceBusy = false, voiceToken = 0;
  // The parent owns persistence. Keep the last complete message across model loading.
  let r18 = false, settings = {};
  function applyR18() {
    window.qa?.inner?.stage?.surface?.apply(settings);
  }
  function receiveR18(data) {
    if (!data || typeof data !== 'object') return;
    r18 = data.enabled === true;
    settings = { ...data, style: ['pattern', 'body'].includes(data.style) ? data.style : 'dress' };
    if (ready) applyR18();
  }
  let thinking = false, wasThinking = false;
  let thinkSeq = 0, activeThink = 0, startingThink = false;
  function startThinkMotion() {
    if (!ready) return;
    const token = ++thinkSeq;
    activeThink = token;
    startingThink = true;
    let done;
    try {
      done = hime().playMotion('think', { hold: 60 });
    } finally {
      startingThink = false;
    }
    if (done && typeof done.then === 'function') {
      done.then(() => {
        if (activeThink === token) activeThink = 0;
      }, () => {
        if (activeThink === token) activeThink = 0;
      });
    }
  }
  function stopThinkMotion() {
    if (!ready || !activeThink) return;
    activeThink = 0;
    hime().stopMotion();
  }
  function showDots(on) {
    if (!caption) return;
    if (on) {
      clearTimeout(captionTimer);
      if (caption.dataset) caption.dataset.thinking = 'true';
      caption.innerHTML = '<span class="dots" aria-label="考え中"><i></i><i></i><i></i></span>';
    } else if (caption.dataset?.thinking) {
      delete caption.dataset.thinking;
      caption.textContent = '';
    }
  }
  function clearOrDots() {
    if (!caption) return;
    if (thinking) {
      showDots(true);
    } else {
      if (caption.dataset) delete caption.dataset.thinking;
      caption.textContent = '';
    }
  }
  function showCaption(text, hold) {
    if (!caption) return;
    voicedSay = null;
    clearTimeout(captionTimer);
    if (text) {
      if (caption.dataset) delete caption.dataset.thinking;
      caption.textContent = text;
      captionTimer = setTimeout(() => {
        if (!caption.dataset?.thinking) clearOrDots();
      }, hold ?? Math.max(3500, 1700 + text.length * 150));
    } else {
      clearOrDots();
    }
  }
  function receiveSaid(data) {
    if (data?.clear) {
      voicedSay = null;
      clearTimeout(captionTimer);
      if (caption && !caption.dataset?.thinking) clearOrDots();
      if (ready) hime().setExpression('neutral');
      return;
    }
    if (!voicedSay) return;
    const active = voicedSay;
    voicedSay = null;
    const remain = Math.max(400, active.hold - (performance.now() - active.at));
    clearTimeout(captionTimer);
    captionTimer = setTimeout(() => {
      clearOrDots();
      if (ready) hime().setExpression('neutral');
    }, remain);
  }
  function receiveState(data) {
    if (room()) room().talking = !!data?.talkingZoom;
    const nextThinking = !!data?.thinking;
    thinking = nextThinking;
    if (nextThinking && !wasThinking) {
      startThinkMotion();
      showDots(true);
    } else if (!nextThinking && wasThinking) {
      stopThinkMotion();
      showDots(false);
    }
    wasThinking = nextThinking;
  }
  const hime = () => window.hime;

  // --- 過ごし方 -------------------------------------------------------------
  const LIVES = [
    { id: 'home', label: '会話' },
    { id: 'wave', label: '手を振る' },
    { id: 'walk', label: '歩く' },
    { id: 'turn', label: 'くるりと回る' },
    { id: 'think', label: '考える' },
    { id: 'listen', label: '聞く' },
  ];
  // 部屋のある時だけ選べる過ごし方。id は room3d の場所の名前。
  const ROOM_LIVES = [
    { id: 'window', label: '窓辺に座る' },
    { id: 'desk', label: '机に向かう' },
    { id: 'bed', label: 'ベッドに腰かける' },
    { id: 'roam', label: '気ままに過ごす' },
  ];
  const room = () => window.room3d;
  const lives = () => room()?.on ? [...LIVES, ...ROOM_LIVES] : LIVES;
  let life = 'home', doing = '';
  function reportLife() {
    if (embedded) parent.postMessage(
      { type: 'companion-life', now: life, doing, choices: lives().map(({ id, label }) => ({ id, label })) }, '*');
  }
  function applyLife(id) {
    const entry = lives().find(l => l.id === id);
    if (!entry || !ready) return;
    life = id; doing = id === 'home' ? '' : entry.label;
    room()?.wander(id === 'roam');
    if (ROOM_LIVES.includes(entry)) {
      activeThink = 0;
      hime().stopMotion();
      if (id !== 'roam') room().go(id);
      return reportLife();
    }
    if (id === 'home' || id === 'walk' || id === 'turn') room()?.go('home');
    activeThink = 0;
    if (id === 'home') { hime().stopMotion(); hime().setExpression('neutral'); }
    else if (id === 'walk') hime().playMotion('walk', { duration: 20 });
    else if (id === 'think' || id === 'listen') hime().playMotion(id, { hold: 12 });
    else hime().playMotion(id);
    reportLife();
  }

  // --- 台詞への反応 ---------------------------------------------------------
  const MOOD_FACE = { happy: 'smile', shy: 'shy', surprised: 'surprised', sad: 'sad', annoyed: 'pout', neutral: 'neutral' };
  const GESTURE_MOTION = { wave: 'wave', highfive: 'palm', touch: 'poke', point: 'explain', give: 'palm', nod: 'nod', pet: 'pat' };
  function mouthFor(text) {
    if (muted || !text) return;
    // 音声の時刻は届かないので、文字数に合わせた口の開きを送る。母音の形は API 側が変える。
    const seconds = Math.min(7, Math.max(0.6, text.length * 0.13));
    const values = [];
    let seed = text.length * 2654435761 >>> 0;
    for (let i = 0; i < seconds * 30; i++) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const wave = Math.sin(i / 30 * Math.PI * 5.2) * 0.5 + 0.5;
      values.push(Math.min(1, (0.25 + wave * 0.75) * (0.55 + (seed >>> 24) / 255 * 0.65)));
    }
    hime().playMouth(values, { fps: 30 });
  }
  function say(data) {
    if (!data || typeof data.text !== 'string') return;
    const isVoiced = !!data.voiced;
    const hold = Math.max(3200, Math.min(12000, 900 + data.text.length * 190));
    if (isVoiced && data.text) {
      showCaption(data.text, 60000);
      voicedSay = { at: performance.now(), hold };
    } else {
      showCaption(data.text);
    }
    if (!ready) return;
    const face = MOOD_FACE[data.mood] || 'neutral';
    const strength = typeof data.strength === 'number' ? data.strength : 0.7;
    if (face !== 'neutral') hime().setExpression(face, Math.max(0.4, Math.min(1, strength + 0.25)), { hold: isVoiced ? 60 : 6 });
    if (!data.captionOnly) {
      const motion = GESTURE_MOTION[data.gesture];
      if (motion) { activeThink = 0; hime().playMotion(motion, { expression: false }); }
      else if (data.text.length > 24) { activeThink = 0; hime().playMotion('explain', { expression: false }); }
    }
    if (!isVoiced && !voiceBusy) mouthFor(data.text);
  }
  // 感情の状態は定期的に届く。変わった時だけ表情へ出す。
  const EMOTION_FACE = {
    happiness: 'smile', excitement: 'grin', embarrassment: 'shy', affection: 'shy',
    anger: 'angry', jealousy: 'pout', frustration: 'troubled',
    sadness: 'sad', loneliness: 'sad', anxiety: 'troubled', fear: 'surprised', stress: 'troubled',
  };
  let lastEmotion = '';
  function reaction(value) {
    if (value?.version !== 1 || !ready) return;
    const emotion = value.emotion ?? '';
    if (!emotion || emotion === lastEmotion) { lastEmotion = emotion; return; }
    lastEmotion = emotion;
    if ((value.strength ?? 0) < 0.5) return;
    const face = EMOTION_FACE[emotion];
    if (face) hime().setExpression(face, 0.85, { hold: 8 });
  }

  // --- タッチ ---------------------------------------------------------------
  // 113 の部位を、部屋が記録する部位へ寄せる。反応の動き自体は 113 が出す。
  const PART = {
    head: 'head', hair: 'lock', horn: 'horn', face: 'cheek', cheek: 'cheek',
    hand: 'hand', arm: 'sleeve', body: 'hip', chest: 'chest', skirt: 'hip', leg: 'hip',
  };
  function touched(detail) {
    const part = PART[detail?.part];
    if (!part) return;
    const reactionName = r18 ? 'accept'
      : detail.motion === 'angry' ? 'avoid'
      : detail.motion === 'refuse' ? 'guard' : 'accept';
    if (r18 && ready) {
      const motion = { head: 'pat', cheek: 'shy', horn: 'shiver', hand: 'poke', sleeve: 'tilt',
        lock: 'fidget_hair', chest: 'shy', hip: 'shiver', skirt: 'shy', leg: 'shiver' }[part];
      if (motion) hime().playMotion(motion, { expression: false });
      hime().setExpression('shy', 0.9, { hold: 4 });
    }
    const reply = { type: 'companion-touch', part, reaction: reactionName };
    tell(reply);
    const line = pickLine(part, reactionName);
    if (!line) return;
    showCaption(line.text);
    if (FACE[line.face]) hime().setExpression(FACE[line.face], 0.9, { hold: 4 });
    tell({ type: 'companion-line-used', id: line.id, text: line.text, recorded: false });
  }
  const tell = value => embedded ? parent.postMessage(value, '*') : window.AoiTouch?.record(JSON.stringify(value));

  // --- ためたセリフ ---------------------------------------------------------
  // 部屋から届いた場面別のセリフから、続けて触った回数に合う物を選ぶ。
  const FACE = { soft: 'smile', smile: 'smile', sparkle: 'grin', surprise: 'surprised', shy: 'shy', pout: 'pout',
    smirk: 'grin', wink: 'smile', sad: 'sad', panic: 'troubled' };
  let stock = {}, streak = { part: '', count: 0, at: 0 }, recent = [];
  function pickLine(part, reaction) {
    const now = performance.now();
    streak = { part, at: now, count: streak.part === part && now - streak.at < 12000 ? streak.count + 1 : 1 };
    const stage = streak.count > 3 ? 'many' : streak.count > 1 ? 'again' : 'first';
    const pool = (r18 ? stock[`r18.touch.${part}.${stage}`] ?? stock[`r18.touch.${part}.first`] : null)
      ?? stock[reaction === 'avoid' ? 'touch.avoid' : `touch.${part}.${stage}`] ?? stock[`touch.${part}.first`] ?? [];
    const fresh = pool.filter(l => !recent.includes(l.text));
    const from = fresh.length ? fresh : pool;
    const line = from[Math.floor(Math.random() * from.length)];
    if (line) recent = [...recent, line.text].slice(-8);
    return line;
  }
  window.receiveLines = value => { stock = value && typeof value === 'object' ? value : {}; };

  // Android から届いた声を鳴らし、その音の大きさで口を動かす。
  let sound, playing;
  function speaking(active) {
    if (voiceBusy === active) return;
    voiceBusy = active;
    window.AoiTouch?.record(JSON.stringify({ type: 'companion-speaking', playing: active }));
  }
  window.giveVoice = async (text, clip) => {
    if (muted) return;
    const token = ++voiceToken;
    speaking(true);
    try { playing?.stop(); } catch { /* 鳴り終わっている */ }
    try {
      sound ??= new AudioContext();
      await sound.resume();
      const buffer = await sound.decodeAudioData(Uint8Array.from(atob(clip), c => c.charCodeAt(0)).buffer);
      if (token !== voiceToken) return;
      const data = buffer.getChannelData(0), step = Math.floor(buffer.sampleRate / 30), values = [];
      for (let i = 0; i < data.length; i += step) {
        let sum = 0;
        for (let k = i; k < Math.min(i + step, data.length); k += 4) sum += data[k] ** 2;
        values.push(Math.min(1, Math.sqrt(sum / (step / 4)) * 9));
      }
      const source = playing = sound.createBufferSource();
      source.buffer = buffer;
      source.connect(sound.destination);
      source.onended = () => {
        if (token === voiceToken) {
          playing = undefined;
          speaking(false);
          receiveSaid({});
        }
      };
      source.start();
      if (ready) hime().playMouth(values, { fps: 30 });
    } catch {
      if (token === voiceToken) {
        speaking(false);
        receiveSaid({});
      }
      /* 声が出なくても、セリフは画面にある */
    }
  };

  // --- 親画面との受け渡し ---------------------------------------------------
  const VIEWS = { full: 'full', knee: 'knee', upper: 'bust', face: 'face', room: 'room' };
  let pendingView;
  function reportView() {
    const live = room();
    if (!live) return;
    const { controls, cam } = live.stage;
    const name = cam.manual ? '' : Object.keys(VIEWS).find(key => VIEWS[key] === cam.kind);
    const distance = cam.tween ? cam.tween.to.p.distanceTo(cam.tween.to.t) : controls.getDistance();
    tell({ type: 'companion-zoom', view: name, zoom: live.zoomBase / distance });
  }
  function view(data) {
    if (!ready) { pendingView = data; return; }
    if (typeof data?.life === 'string') return applyLife(data.life);
    const name = VIEWS[data?.view], live = room();
    if (name) hime().setView(name === 'room' && !live?.on ? 'full' : name);
    else if (live && Number.isFinite(data?.zoom) && data.zoom > 0) {
      const { camera, controls, cam } = live.stage;
      cam.tween = null;
      cam.manual = true;
      camera.position.sub(controls.target).setLength(live.zoomBase / data.zoom).add(controls.target);
      controls.update();
    } else return;
    reportView();
  }
  function layout(data) {
    if (!data || !caption) return;
    caption.style.bottom = `${18 + (Number(data.bottom) || 0)}px`;
  }
  // 部屋の「場所・光・天気」。場所が自宅の時だけ 3D の部屋を出し、ほかは親画面の背景を透かす。
  let wanted = { on: !embedded && !window.AoiTouch };
  function dressRoom(data) {
    if (data) wanted = { on: (data.scene ?? 'home') === 'home', light: data.light, weather: data.weather };
    if (!room()) return;
    if (life !== 'home' && wanted.on === false && ROOM_LIVES.some(l => l.id === life)) { life = 'home'; doing = ''; room().wander(false); }
    room().set(wanted);
    reportLife();
  }
  function receiveMouth(data) {
    if (!ready || muted) return;
    if (data?.speaking) {
      const open = Math.max(0, Math.min(1, Number(data.open) || 0));
      hime().playMouth([open, open], { fps: 30 });
    } else {
      hime().stopMouth();
    }
  }
  window.receiveRoom = dressRoom;
  window.receiveR18 = receiveR18;
  window.receiveLinkKey = down => window.qa?.inner?.stage?.surface?.key(down);
  window.receiveSay = say;
  window.receiveSaid = receiveSaid;
  window.receiveState = receiveState;
  window.receiveView = view;
  window.receiveMouth = receiveMouth;
  window.receiveReaction = reaction;
  window.stopVoice = () => {
    voiceToken++;
    try { playing?.stop(); } catch { /* 鳴り終わっている */ }
    playing = undefined;
    speaking(false);
    if (ready) hime().stopMouth();
  };
  window.receiveVoiceEnabled = enabled => { muted = !enabled; if (muted) window.stopVoice(); };
  // WebGL の描画バッファが破棄される前に採取する。常時保存はしない。
  window.captureRoom = () => new Promise((resolve, reject) => {
    const live = room();
    if (!live || !ready || !live.stage.run.on) return reject(new Error('準備中です。'));
    const previous = live.afterRender;
    live.afterRender = () => {
      live.afterRender = null;
      previous?.();
      live.stage.canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('撮影できませんでした。')));
    };
  });
  addEventListener('message', event => {
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    if (data.type === 'companion-say') say(data);
    else if (data.type === 'companion-said') receiveSaid(data);
    else if (data.type === 'companion-state') receiveState(data);
    else if (data.type === 'companion-view') view(data);
    else if (data.type === 'companion-lines') window.receiveLines(data.lines);
    else if (data.type === 'companion-mouth') receiveMouth(data);
    else if (data.type === 'companion-layout') layout(data);
    else if (data.type === 'companion-room') dressRoom(data);
    else if (data.type === 'companion-r18' && event.source === window.parent) receiveR18(data);
    else if (data.type === 'companion-mute') window.receiveVoiceEnabled(!data.muted);
    else if (data.version === 1) reaction(data);
  });
  // 描画の失敗を読み込み中のままにしない。
  addEventListener('error', event => {
    const load = document.getElementById('load');
    if (load) load.textContent = '3Dモデルを描けませんでした。' + (event.message ? ' (' + event.message + ')' : '');
    document.body.classList.remove('ready');
    window.AoiTouch?.record('front-broken');
  });
  setTimeout(() => {
    if (document.body.classList.contains('ready')) return;
    const load = document.getElementById('load');
    if (load) load.textContent = '3Dモデルを読み込めませんでした。';
    window.AoiTouch?.record('front-broken');
  }, 240000);
  // モデルの読み込みが終わったら、タッチを受け取り、過ごし方を部屋へ知らせる。
  const waitReady = setInterval(() => {
    if (!window.hime) return;
    clearInterval(waitReady);
    window.hime.ready.then(() => {
      ready = true;
      const live = room();
      if (live) {
        live.onpet = () => {
          hime().playMotion('pat');
          touched({ part: 'head', motion: 'pat' });
        };
        live.stage.controls.addEventListener('end', reportView);
        live.onchange = reportView;
        dressRoom();
        live.ready.then(() => { dressRoom(); reportView(); });
      }
      if (pendingView) { view(pendingView); pendingView = null; }
      document.body.classList.add('ready');
      window.hime.on('tap', touched);
      applyR18();
      window.hime.on('motionstart', () => { if (!startingThink) activeThink = 0; });
      window.hime.on('motionend', detail => { if (!startingThink && (!detail?.name || detail.name === 'think')) activeThink = 0; });
      if (thinking) startThinkMotion();
      reportLife();
    }).catch(() => window.AoiTouch?.record('front-broken'));
  }, 100);
})();
