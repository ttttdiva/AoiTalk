'use strict';
const canvas = document.querySelector('canvas');
const line = document.querySelector('output');
const embedded = parent !== window;
let latest, muted = false;
window.receiveVoiceEnabled = enabled => {
  muted = !enabled;
  if (muted) window.stopVoice?.();
};
window.receiveReaction = value => {
  latest = value?.version === 1 ? value : null;
};
addEventListener('message', event => {
  if (event.source !== parent || !embedded) return;
  if (event.data?.type === 'companion-say') window.receiveSay?.(event.data);
  else if (event.data?.type === 'companion-said') window.receiveSaid?.(event.data);
  else if (event.data?.type === 'companion-lines') window.receiveLines?.(event.data.lines);
  else if (event.data?.type === 'companion-view') window.receiveView?.(event.data);
  else if (event.data?.type === 'companion-mouth') window.receiveMouth?.(event.data);
  else if (event.data?.type === 'companion-state') window.receiveState?.(event.data);
  else if (event.data?.type === 'companion-mute') {
    window.receiveVoiceEnabled(!event.data.muted);
  }
  else if (event.data?.type === 'companion-layout') {
    // The room's bars float over this page: keep the model and the buttons between them.
    const {style} = document.documentElement;
    style.setProperty('--top',(Number(event.data.top) || 0) + 'px');
    style.setProperty('--bottom',(Number(event.data.bottom) || 0) + 'px');
  }
  else window.receiveReaction(event.data);
});
const projection = () => projectReaction(latest);
// The host greets as soon as the page has loaded, which can be before the model is ready.
let early;
window.receiveSay = value => { early = value; };
let extMouth = null;
let roomState = { thinking: false, typing: false, talkingZoom: false };
window.receiveMouth = value => {
  if (!value?.speaking) { extMouth = null; return; }
  const m = { open: Number(value.open) || 0, form: Number(value.form) || 0, speaking: true };
  if (Number.isFinite(value.wide) && Number.isFinite(value.round)) {
    m.wide = Number(value.wide);
    m.round = Number(value.round);
  }
  extMouth = m;
};
window.receiveState = value => {
  roomState = {
    thinking: !!value?.thinking,
    typing: !!value?.typing,
    talkingZoom: !!value?.talkingZoom,
  };
};

// Touch lines come from resources/companion-front/lines.json (injected as window.companionSeeds)
// and are replaced live when the room pushes the user's stocked DB lines via companion-lines.
let stockedLines = null;
window.receiveLines = value => {
  stockedLines = value && typeof value === 'object' ? value : null;
};
// The part remembered by the host for each touchable spot of the model.
const PARTS = {
  head:'head', cheek:'cheek', face:'cheek', nose:'cheek', mouth:'cheek', horn:'horn', hand:'hand',
  sleeve:'sleeve', shoulder:'sleeve', hair:'lock', ear:'lock', body:'chest', belly:'hip', skirt:'hip', leg:'hip',
};
const SPOT_PART = {skirt:'skirt', leg:'leg', shoe:'sleeve'};
const STAGES = ['first', 'again', 'many'];

const unit = value => Math.max(0, Math.min(1, value));
let recent = [], lastPart = '', partStreak = 0, lastPartAt = -1e6;
// Reading of one finished touch. The parts, reactions and limits are the contract
// of the touch endpoint, so they do not follow the model's own reactions.
function respond(key, time, gesture, speed, strength) {
  recent = [...recent.filter(at => time - at < 7000), time].slice(-16);
  const count = recent.length, guard = key === 'chest' || key === 'hip', avoid = count >= 4;
  if (key && key === lastPart && time - lastPartAt < 15000) partStreak = Math.min(3, partStreak + 1);
  else partStreak = 1;
  lastPart = key;
  lastPartAt = time;
  const rough = gesture === 'pull' || speed > .78, stroke = gesture === 'stroke' && !rough;
  return {key, count, stage: partStreak, guard, avoid, rough,
    reaction: avoid ? 'avoid' : guard ? 'guard' : rough || (key === 'cheek' && !stroke) ? 'rough' : 'accept',
    level: unit(strength * (rough ? 1 : stroke ? 1.1 : .85))};
}

// The host keeps what was touched and how it was received. The Web parent listens
// for the message; Android injects AoiTouch because the page has no parent there.
function reportTouch(reply) {
  if (!reply.key) return;
  const touch = {type:'companion-touch', part:reply.key, reaction:reply.reaction};
  if (embedded) parent.postMessage(touch,'*');
  else window.AoiTouch?.record(JSON.stringify(touch));
}
function reportUsed(item) {
  if (!item?.id) return;
  const used = {type:'companion-line-used', id:item.id, text:item.text, recorded:!!window.frontVoice?.[item.text]};
  if (embedded) parent.postMessage(used, '*');
  else window.AoiTouch?.record(JSON.stringify(used));
}

let lastLine = '', recentLines = [];
function poolFor(scene) {
  const live = stockedLines?.[scene];
  if (Array.isArray(live) && live.length) return live;
  const seed = window.companionSeeds?.[scene];
  return Array.isArray(seed) && seed.length ? seed : [];
}
function pickLine(reply, kind) {
  const name = SPOT_PART[kind] ?? reply.key ?? 'head';
  const stage = STAGES[Math.min(Math.max(1, reply.stage || reply.count || 1), 3) - 1];
  const scene = reply.avoid ? 'touch.avoid' : `touch.${name}.${stage}`;
  let pool = poolFor(scene);
  if (!pool.length) pool = poolFor(`touch.${name}.first`);
  if (!pool.length) pool = poolFor('touch.head.first');
  if (!pool.length) return {text:'えへへ！', face:'soft', motion:'none'};
  const unseen = pool.filter(item => item.text !== lastLine && !recentLines.includes(item.text));
  const fresh = unseen.length ? unseen : pool.filter(item => item.text !== lastLine);
  const choice = fresh.length ? fresh : pool;
  const item = choice[Math.floor(Math.random() * choice.length)] ?? pool[0];
  lastLine = item.text;
  recentLines = [...recentLines.filter(t => t !== item.text), item.text].slice(-8);
  return item;
}

// Feeling numbers come from reaction.js, moods from the conversation.
const FEELINGS = {1:'soft', 2:'soft', 3:'shy', 6:'pout', 7:'sad'};
const MOODS = {happy:'soft', shy:'shy', surprised:'surprise', sad:'sad', annoyed:'pout'};
const GESTURES = {wave:'wave', highfive:'wave', touch:'joy', give:'bow', nod:'nod', point:'explain'};
function motionFor({mood, gesture, strength = 0, text}) {
  if (mood === 'surprised') return 'surprise';
  if (mood === 'annoyed') return 'shake';
  if (mood === 'sad' || mood === 'shy') return undefined;
  if (mood === 'happy' && strength >= .8 && gesture !== 'give') return 'joy';
  if (text.length > 24 && (!gesture || gesture === 'nod')) return 'explain';
  return GESTURES[gesture];
}

async function start() {
  // Android WebView can resolve 100dvh to zero during Compose measurement.
  function fit() { document.body.style.height = window.innerHeight + 'px'; }
  fit();
  addEventListener('resize',fit);
  // The room around the frame has its own view and voice controls.
  if (embedded) document.body.className = 'embedded';
  const hime = await AoiHime.load(canvas, document.querySelector('#fx'), document.querySelector('#shadow'),
    window.himeModel, {reduced:matchMedia('(prefers-reduced-motion: reduce)').matches});
  // A model that frames itself inside the bars may be drawn behind them.
  if (embedded && hime.zoom) document.body.className = 'embedded behind';
  line.textContent = '';
  let sound, current, serial = 0, clearLine, voicedSay = null;
  let talkingUntil = 0, faceUntil = 0, face = 'normal';
  const audio = new Map();
  const lipTracks = new Map();
  function speaking(playing) {
    window.AoiTouch?.record(JSON.stringify({type:'companion-speaking', playing}));
  }
  function stop() {
    serial++;
    if (current) speaking(false);
    talkingUntil = 0;
    current?.source.stop();
    current = undefined;
  }
  function clearOrDots() {
    if (roomState.thinking) {
      showDots(true);
    } else {
      if (line.dataset) delete line.dataset.thinking;
      line.textContent = '';
    }
  }
  function caption(text, hold = 3200) {
    voicedSay = null;
    clearTimeout(clearLine);
    if (line.dataset) delete line.dataset.thinking;
    line.textContent = text;
    clearLine = setTimeout(() => { if (!line.dataset?.thinking) clearOrDots(); }, hold);
  }
  function showDots(on) {
    if (on) {
      clearTimeout(clearLine);
      if (line.dataset) line.dataset.thinking = 'true';
      line.innerHTML = '<span class="dots" aria-label="考え中"><i></i><i></i><i></i></span>';
    } else if (line.dataset?.thinking) {
      delete line.dataset.thinking;
      line.textContent = '';
    }
  }
  let wasThinking = false;
  window.receiveState = value => {
    const nextThinking = !!value?.thinking;
    roomState = {
      thinking: nextThinking,
      typing: !!value?.typing,
      talkingZoom: !!value?.talkingZoom,
    };
    hime.setTalkingZoom?.(roomState.talkingZoom);
    if (nextThinking && !wasThinking) {
      hime.play('think');
      showDots(true);
    } else if (!nextThinking && wasThinking) {
      showDots(false);
    }
    wasThinking = nextThinking;
  };
  function show(expression, hold) {
    face = expression;
    faceUntil = performance.now() + hold;
  }
  // Parent conversation reply / greeting / idle line: caption, expression, motion
  // and synthetic lip sync on the front model. Parent owns TTS audio.
  window.receiveSay = value => {
    const text = typeof value?.text === 'string' ? value.text : '';
    const customFace = typeof value?.face === 'string' && value.face ? value.face : '';
    const customMotion = typeof value?.motion === 'string' && value.motion && value.motion !== 'none' ? value.motion : '';
    if (!value?.captionOnly) {
      if (value?.gesture === 'pet') hime.dir.touch('head', 1);
      else if (text || value?.gesture || customMotion) {
        const motion = customMotion || motionFor({...value, text});
        if (motion) hime.play(motion);
      }
    }
    if (!text) return;
    stop();
    const hold = Math.max(3200, Math.min(12000, 900 + text.length * 190));
    const expr = customFace || (value.mood === 'happy' && value.strength >= .8 ? 'sparkle' : MOODS[value.mood] ?? 'normal');
    if (value.voiced) {
      caption(text, 60000);
      voicedSay = { at: performance.now(), hold };
      show(expr, 60000);
    } else {
      caption(text, hold);
      show(expr, hold);
    }
    // Mobile has no parent TTS: play the recorded clip for known lines.
    if (value.recorded && window.frontVoice?.[text]) void speak(text, .8, hold * .82);
    else if (!extMouth && !value.voiced) talkingUntil = performance.now() + hold * .82;
  };
  window.receiveSaid = value => {
    if (value?.clear) {
      voicedSay = null;
      clearTimeout(clearLine);
      if (!line.dataset?.thinking) clearOrDots();
      faceUntil = 0;
      stop();
      return;
    }
    if (!voicedSay) return;
    const active = voicedSay;
    voicedSay = null;
    const remain = Math.max(400, active.hold - (performance.now() - active.at));
    clearTimeout(clearLine);
    clearLine = setTimeout(() => { if (!line.dataset?.thinking) clearOrDots(); }, remain);
    faceUntil = performance.now() + remain;
  };
  window.stopVoice = stop;
  // Android hands over her voice for the words on screen: the lips follow that sound.
  window.giveVoice = (text, clip) => {
    (window.frontVoice ??= {})[text] = clip;
    audio.delete(text);
    lipTracks.delete(text);
    // The words may have gone again while her voice was made.
    if (line.textContent !== text && window.roomLine === text) caption(text);
    if (line.textContent === text) void speak(text, .9);
  };
  async function speak(name, level, silent = 0) {
    stop();
    if (muted) return;
    const token = serial;
    try {
      sound ??= new AudioContext();
      const resumed = sound.resume();
      // Before the first touch the platform may hold the sound back: keep the lips moving.
      if (sound.state !== 'running') talkingUntil = performance.now() + silent;
      await resumed;
      if (!audio.has(name)) {
        const clip = window.frontVoice?.[name];
        if (!clip) return;
        const bytes = Uint8Array.from(atob(clip),c=>c.charCodeAt(0));
        audio.set(name,await sound.decodeAudioData(bytes.buffer));
      }
      if (token !== serial) return;
      talkingUntil = 0;
      const buf = audio.get(name);
      if (!lipTracks.has(name)) {
        let track = null;
        if (typeof AoiLips !== 'undefined') {
          try { track = AoiLips.analyzeLips(buf.getChannelData(0), buf.sampleRate, name); } catch {}
        }
        lipTracks.set(name, track);
      }
      const source = sound.createBufferSource();
      source.buffer = buf;
      const volume = Math.max(.15,level), rate = .89 + .11 * volume;
      source.playbackRate.value = rate;
      const gain = sound.createGain();
      gain.gain.value = volume;
      source.connect(gain).connect(sound.destination);
      const start = sound.currentTime + projection().pause;
      current = {source,start,rate,track:lipTracks.get(name) ?? null};
      source.onended = () => {
        if (serial === token) {
          current = undefined;
          speaking(false);
        }
      };
      source.start(start);
      speaking(true);
    } catch {
      if (token === serial) caption('音声を再生できません');
    }
  }
  /** Lip shape or volume, or null while nothing is being said. */
  function voice(now) {
    if (!current) {
      if (now >= talkingUntil) return null;
      return Math.min(1, Math.abs(Math.sin(now / 95)) * (0.55 + 0.45 * Math.sin(now / 310)));
    }
    const {source,start,rate,track} = current;
    const pos = (sound.currentTime-start)*rate;
    if (track) {
      if (pos < 0) return { open: 0, form: 0, wide: 0, round: 0, speaking: true };
      if (pos >= track.duration) return null;
      const s = track.at(pos);
      const form = Math.max(-1, Math.min(1, s.wide));
      return { open: s.open, form, wide: s.wide, round: s.round, speaking: true };
    }
    if (pos < 0) return 0;
    const data = source.buffer.getChannelData(0);
    const from = Math.floor(source.buffer.sampleRate*pos), to = Math.min(from+512,data.length);
    let sum = 0;
    for (let k=from;k<to;k++) sum += data[k]**2;
    return Math.min(1,Math.sqrt(sum/512)*13);
  }
  document.querySelector('#mute').onclick = e => {
    muted = !muted;
    e.currentTarget.setAttribute('aria-pressed',String(muted));
    e.currentTarget.textContent = muted ? '音を出す' : '消音';
    if (muted) stop();
  };
  const views = [...document.querySelectorAll('[data-view]')];
  let range = 'knee';
  /** Shows which range is on screen, here and in the room. An empty name is a free zoom. */
  function framed(name) {
    range = name;
    for (const button of views) button.setAttribute('aria-pressed',String(button.dataset.view === name));
    if (embedded) parent.postMessage({type:'companion-zoom',view:name,zoom:hime.level?.() ?? 1},'*');
  }
  function frameOn(name) {
    hime.view(name);
    framed(name);
  }
  for (const button of views) button.onclick = () => frameOn(button.dataset.view);
  // A model with a room of its own can spend its time there. The host, or the list on this page, chooses how.
  const living = document.querySelector('#life');
  function live(id) {
    const away = hime.living().now === 'home';
    hime.live(id);
    if (id !== 'home' && away) frameOn('room');
    else if (id === 'home' && range === 'room') frameOn('full');
  }
  if (hime.live) {
    hime.onLive = () => {
      const state = hime.living();
      if (living) living.value = state.now;
      if (embedded) parent.postMessage({type:'companion-life',...state,choices:hime.lives},'*');
    };
    if (living) {
      for (const {id,label} of hime.lives) living.add(new Option(label,id));
      living.onchange = () => live(living.value);
    }
    hime.onLive();
  }
  window.receiveView = value => {
    if (typeof value.life === 'string') { if (hime.live) live(value.life); }
    else if ((hime.ranges ?? ['full','knee','upper','face']).includes(value.view)) frameOn(value.view);
    else if (value.zoom > 0 && hime.zoom) {
      hime.zoom(value.zoom / hime.level());
      framed('');
    }
  };
  canvas.onwheel = e => {
    // A browser zoom (Ctrl) stays the browser's.
    if (e.ctrlKey || !hime.zoom) return;
    e.preventDefault();
    const lines = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 100 : 1;
    const step = Math.max(-120,Math.min(120,e.deltaY * lines));
    hime.zoom(Math.exp(-step * .0016),...hime.point(e.offsetX,e.offsetY));
    zoomed();
  };
  /** Zoomed all the way out, the whole figure comes back to the middle. A model in a room can be seen from further away. */
  function zoomed() {
    if (hime.level() < 1.001 && !hime.turn) frameOn('full');
    else framed('');
  }

  // A drag beside the figure moves the view; with the middle or right button, or two fingers, it does so anywhere.
  // A model with a back turns with the first, and moves with the others.
  const fingers = new Map();
  let hit, pan, pinch, pressed = {at:-1e6,x:0,y:0};
  const spread = () => {
    const [a,b] = [...fingers.values()];
    return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,size:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
  };
  const moveView = (dx,dy) => { (pan.turn ? hime.turn : hime.pan)(dx,dy); framed(''); };
  canvas.oncontextmenu = e => e.preventDefault();
  canvas.onpointerdown = e => {
    if (e.button > 2 || pan && e.pointerType === 'mouse') return;
    if (e.button === 1) e.preventDefault();
    fingers.set(e.pointerId,{x:e.offsetX,y:e.offsetY});
    if (fingers.size === 2 && hime.pan) {
      hit = pan = undefined;
      canvas.setPointerCapture(e.pointerId);
      pinch = spread();
      return;
    }
    if (fingers.size > 1 || hit) return;
    const [x,y] = hime.point(e.offsetX,e.offsetY);
    hime.dir.setPointer(x,y);
    const spot = e.button === 0 && hime.pick(x,y);
    if (!spot) {
      if (!hime.pan) return;
      pan = {id:e.pointerId,x:e.offsetX,y:e.offsetY,startX:e.offsetX,startY:e.offsetY,moved:false,turn:e.button === 0 && !!hime.turn};
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    stop();
    // The belly shares the model's body reaction but is remembered separately.
    const kind = spot.kind === 'body' && y > 1000 ? 'belly' : spot.kind;
    hit = {...spot,kind,id:e.pointerId,x,y,lastX:x,lastY:y,at:performance.now(),distance:0,heading:0,turns:0};
    canvas.setPointerCapture(e.pointerId);
    // The body answers at once; the line follows when the touch ends.
    const since = hit.at;
    if (recent.filter(at => since - at < 7000).length >= 3) hime.refuse(spot.kind,spot.side);
    else hime.dir.touch(spot.zone,spot.side);
  };
  canvas.onpointermove = e => {
    if (fingers.has(e.pointerId)) fingers.set(e.pointerId,{x:e.offsetX,y:e.offsetY});
    if (pinch) {
      if (fingers.size < 2) return;
      const now = spread();
      hime.pan(now.x-pinch.x,now.y-pinch.y);
      hime.zoom(now.size/pinch.size,...hime.point(now.x,now.y));
      pinch = now;
      framed('');
      return;
    }
    if (pan?.id === e.pointerId) {
      if (!pan.moved && Math.hypot(e.offsetX-pan.startX,e.offsetY-pan.startY) < 4) return;
      pan.moved = true;
      canvas.style.cursor = 'grabbing';
      moveView(e.offsetX-pan.x,e.offsetY-pan.y);
      pan.x = e.offsetX; pan.y = e.offsetY;
      return;
    }
    const [x,y] = hime.point(e.offsetX,e.offsetY);
    hime.dir.setPointer(x,y);
    if (hit?.id !== e.pointerId) {
      if (!hit && e.pointerType === 'mouse') canvas.style.cursor = hime.pick(x,y) ? 'pointer' : 'grab';
      return;
    }
    const step = x - hit.lastX;
    hit.distance += Math.hypot(step,y-hit.lastY);
    if (Math.abs(step) > 1) {
      const heading = Math.sign(step);
      if (hit.heading && hit.heading !== heading) hit.turns++;
      hit.heading = heading;
    }
    hit.lastX = x; hit.lastY = y;
    const over = hime.pick(x,y);
    if (over && over.kind === hit.kind) hime.dir.stroke(over.zone,over.side);
  };
  /** Ends a drag of the view. Says whether this pointer had one. */
  function released(e) {
    fingers.delete(e.pointerId);
    if (pinch) {
      // The finger that stays goes on moving the view.
      const [rest] = fingers;
      pinch = undefined;
      if (rest) pan = {id:rest[0],...rest[1],startX:rest[1].x,startY:rest[1].y,moved:true};
      return true;
    }
    if (pan?.id !== e.pointerId) return false;
    const {moved,startX:x,startY:y} = pan;
    pan = undefined;
    canvas.style.cursor = '';
    if (!moved && e.type === 'pointerup') {
      if (e.timeStamp-pressed.at < 350 && Math.hypot(x-pressed.x,y-pressed.y) < 24) frameOn('full');
      pressed = {at:e.timeStamp,x,y};
    }
    return true;
  }
  canvas.onpointercancel = canvas.onlostpointercapture = e => { if (hit?.id === e.pointerId) hit = undefined; released(e); };
  canvas.onpointerleave = () => { hime.dir.pointer.inside = false; };
  canvas.onpointerup = e => {
    if (released(e) || hit?.id !== e.pointerId) return;
    const touch = hit, now = performance.now();
    hit = undefined;
    // Limits are in units of a 1024-high figure; the model is about three times that.
    const distance = touch.distance / 3;
    const pulled = Math.hypot(touch.lastX-touch.x,touch.lastY-touch.y) / 3 > 58 && touch.turns === 0;
    const reply = respond(PARTS[touch.kind],now,pulled ? 'pull' : distance > 22 ? 'stroke' : 'press',
      unit(distance / Math.max(100,now-touch.at)),projection().strength);
    reportTouch(reply);
    if (reply.rough && !reply.avoid) hime.refuse(touch.zone.replace(/[LR]$/,''),touch.side);
    const picked = pickLine(reply,touch.kind);
    reportUsed(picked);
    caption(picked.text);
    const defaultFace = reply.avoid || reply.rough ? 'pout' : reply.guard || reply.key === 'cheek' ? 'shy' : 'soft';
    show(picked.face || defaultFace, 2600);
    if (!reply.avoid && !reply.rough && picked.motion && picked.motion !== 'none') hime.play(picked.motion);
    void speak(picked.text,reply.level);
  };

  let last, id, nextIdle = performance.now() + 20000;
  function tick(now) {
    const dt = Math.max(.001,Math.min(.05,last ? (now-last)/1000 : 0));
    last = now;
    const {feeling,strength} = projection(), {dir} = hime, lips = voice(now);
    const activeLip = extMouth?.speaking ? extMouth : (lips && typeof lips === 'object' ? lips : null);
    const want = roomState.thinking ? 'think'
      : now < faceUntil ? face
      : roomState.typing ? 'soft'
      : strength >= .4 && FEELINGS[feeling] || 'normal';
    if (want !== dir.expression) dir.setExpression(want);
    if (dir.busy || lips !== null || activeLip || roomState.thinking || hit || hime.living && hime.living().now !== 'home') nextIdle = now + 20000 + Math.random() * 25000;
    else if (now > nextIdle) hime.play(want === 'sad' || want === 'pout' ? 'think' : ['think','nod','dance'][Math.floor(Math.random()*3)]);
    hime.frame(dt, activeLip ? null : lips, activeLip);
    id = requestAnimationFrame(tick);
  }
  id = requestAnimationFrame(tick);
  if (early) window.receiveSay(early);
  // Backgrounded pages can lose the GPU: start over once it is available again.
  canvas.addEventListener('webglcontextlost',e => { e.preventDefault(); cancelAnimationFrame(id); });
  canvas.addEventListener('webglcontextrestored',() => location.reload());
  document.onvisibilitychange = () => { if (document.hidden) stop(); };
  addEventListener('pagehide',() => {
    removeEventListener('resize',fit);
    stop(); clearTimeout(clearLine); void sound?.close();
    cancelAnimationFrame(id);
  },{once:true});
}
start().catch(error => { line.textContent = '正面の読み込みに失敗しました。' + error.message; });
