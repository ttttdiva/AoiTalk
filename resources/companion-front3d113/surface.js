// 113 の通常表示と動作比較に同じ設定を渡す。比較の WebGL とトラック展開は初回だけ。
import { gripDefaults, gripOptions } from 'soft36/grab.js';
import { createStudy } from 'soft36/view.js';

const el = id => document.getElementById(id);
const params = ['softness', 'amplitude', 'damping'];

function tune(settings) {
  let bake = false;
  gripOptions.forEach((row, group) => {
    params.forEach((key, k) => {
      const value = settings?.['s' + group]?.[key];
      const next = Number.isFinite(value)
        ? Math.max(k === 1 ? 0 : 65, Math.min(145, Math.round(value))) / 100
        : gripDefaults[group][k];
      if (group < 3 && next !== row[k]) bake = true;
      row[k] = next;
    });
  });
  return bake;
}

function shape(meshes, state) {
  const unit = v => Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : 0;
  const a = unit(state.opening), depth = unit(state.depth);
  const half = 1 - Math.abs(2 * a - 1), full = Math.max(0, 2 * a - 1);
  for (const mesh of meshes) {
    const index = mesh.morphTargetDictionary, weights = mesh.morphTargetInfluences;
    if (index?.PelvicOpen === undefined) continue;
    weights[index.PelvicHalf] = half * (1 - depth);
    weights[index.PelvicHalfDeep] = half * depth;
    weights[index.PelvicOpen] = full * (1 - depth);
    weights[index.PelvicDeep] = full * depth;
    weights[index.PelvicRear] = unit(state.rear);
  }
}

export function surfaceControls(stage, grab, root) {
  const box = el('comparisonView'), suit = el('analysisSuit');
  const meshes = [...stage.receivers];
  root.traverse(o => { if (o.isSkinnedMesh && o.morphTargetDictionary) meshes.push(o); });
  let study, loading, disposed = false, paused = false, serial = 0, dirty = false;
  let state = {}, held = false;
  const style = () => suit.checked ? 'suit' : state.style;
  const resize = new ResizeObserver(() => {
    if (api.studying && !paused && box.clientWidth && box.clientHeight) study?.resize();
  });
  const events = new AbortController();
  window.addEventListener('keyup', e => { if (e.code === 'KeyA') held = false; }, { signal: events.signal });
  window.addEventListener('blur', () => { held = false; }, { signal: events.signal });
  suit.onchange = () => { study?.inner.grab.reset(); study?.wardrobe(style()); };

  function show(wasRunning = false) {
    el('style').value = style();
    el('shoes').value = state.bare ? 'off' : 'on';
    if (!study) {
      if (loading) return;
      el('gripStatus').textContent = '動作を準備中…';
      loading = createStudy(root).then(result => {
        if (disposed) { result.dispose(); return; }
        study = result;
        if (api.studying && !paused) show();
      }).catch(error => {
        console.error(error);
        el('gripStatus').textContent = '動作を読み込めませんでした。動作比較をオフにしてください。';
      });
      return;
    }
    if (dirty && wasRunning) study.tune(0);
    study.resume(dirty);
    dirty = false;
  }

  const api = {
    get enabled() { return !!state.enabled; },
    get linked() { return state.linked || held; },
    get depthDrag() { return state.depthDrag; },
    get studying() { return !!state.study; },
    key(down) { held = !!state.enabled && down; },
    apply(data) {
      const next = data.enabled === true ? data : { style: 'dress' };
      const reset = serial !== data.resetSerial;
      serial = data.resetSerial;
      const wasStudying = api.studying;
      if (!next.enabled || reset || state.style !== next.style || wasStudying !== !!next.study) {
        grab.reset();
        study?.inner.grab.reset();
        held = false;
      }
      if (wasStudying !== !!next.study) {
        if (wasStudying) study?.pause();
        else stage.stop();
        suit.checked = false;
        box.hidden = !next.study;
        stage.canvas.hidden = !!next.study;
        paused = false;
      }
      state = next;
      stage.wardrobe(state.style, !!state.bare);
      shape(meshes, state);
      dirty = tune(state.tuning) || dirty;
      if (api.studying) {
        if (paused) return;
        show(wasStudying && !reset);
        if (study && wasStudying) {
          if (reset) study.resetTuning();
          study.wardrobe(style());
        }
      } else if (wasStudying) {
        stage.fit();
        stage.start();
      }
    },
    pause() { paused = true; study?.pause(); },
    resume() { paused = false; show(); },
    dispose() { disposed = true; resize.disconnect(); events.abort(); study?.dispose(); },
  };
  resize.observe(el('study'));
  return api;
}
