import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { ApiError } from '../../platform';
import type { VoicePlayback } from './playback';
import type { ConversationState, Host, Mode, PlaybackSettings, Preferences } from './rig-runtime';
import { failure, loadRig, saveSettings } from './rig-runtime';
import css from './rig.module.css';

/** One expression name, or several with the preferred one first. */
type Face = string | readonly string[] | undefined;

interface Controls {
  expression?: Face; state: ConversationState;
  view: string; zoom: number; paused: boolean; follow: boolean; speech: boolean; meter?: VoicePlayback;
}

/** One canvas, one immutable model. The parent keys this component to the
 * authenticated owner, character, revision, mode and explicit reload. */
export function RigStage(props: {
  character: string; slug: string; build: string; mode: Mode; playback: VoicePlayback;
  state: ConversationState; expression?: Face; preview?: boolean;
  ready?: (success: boolean) => void; dirty?: (changed: boolean) => void;
  retry: () => void;
}) {
  const [host, setHost] = createSignal<Host>();
  const [error, setError] = createSignal('');
  const [view, setView] = createSignal('');
  const [zoom, setZoom] = createSignal(1);
  const [expression, setExpression] = createSignal('');
  const [paused, setPaused] = createSignal(false);
  const [follow, setFollow] = createSignal(true);
  const controller = new AbortController();
  const signal = controller.signal;
  const capabilities = createMemo(() => host()?.runtime.capabilities);
  let canvas!: HTMLCanvasElement;
  let instance: Host | undefined;
  let inputs: Controls = { state: 'idle', view: '', zoom: 1, paused: false, follow: true, speech: false };
  let visible = true;
  let frame = 0;
  let previous = 0;
  let drawOnce: (() => void) | undefined;

  function react() {
    if (!instance || !visible || paused() || document.hidden || signal.aborted) return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      canvas.focus({preventScroll:true});
      return;
    }
    canvas.animate?.([{translate:'0 0'},{translate:'0 -4px',offset:0.38},{translate:'0 0'}],
      {duration:280,easing:'ease-out'});
  }

  function release() {
    controller.abort();
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    instance?.runtime.dispose();
    instance = undefined;
    drawOnce = undefined;
  }

  function fail(reason: unknown) {
    if (signal.aborted) return;
    release();
    setHost(undefined);
    setError(failure(reason));
    props.ready?.(false);
  }

  function draw(dt: number) {
    if (!instance) return;
    const runtime = instance.runtime;
    const caps = runtime.capabilities;
    if (inputs.view && caps.views.includes(inputs.view)) {
      runtime.setView(inputs.view, { zoomScale: (inputs.view === 'face' ? 0.72 : 1) * inputs.zoom });
    }
    const face = [inputs.expression ?? []].flat().find(name => caps.expressions.includes(name));
    runtime.setExpression(face ?? null);
    const mouth = inputs.speech && caps.mouth && inputs.meter ? inputs.meter.sample() : { open: 0, speaking: false };
    runtime.setConversation(mouth.speaking ? 'speaking' : inputs.state);
    if (caps.mouth) runtime.setMouth(mouth);
    runtime.step(dt);
  }

  function tick(now: number) {
    frame = 0;
    if (!instance || signal.aborted || !visible || inputs.paused || document.hidden) return;
    try {
      const elapsed = previous ? now - previous : 1000 / 60;
      if (elapsed >= 1000 / 60 - 0.5) {
        previous = now;
        draw(Math.min(0.05, elapsed / 1000));
      }
      frame = requestAnimationFrame(tick);
    } catch (reason) { fail(reason); }
  }

  function sync() {
    if (!instance || signal.aborted) return;
    const runtime = instance.runtime;
    try {
      if (!visible || inputs.paused || document.hidden) {
        if (frame) cancelAnimationFrame(frame);
        previous = frame = 0;
        if (runtime.capabilities.mouth) runtime.setMouth({ open: 0, speaking: false });
        runtime.pause();
      } else if (!frame) {
        runtime.resume();
        frame = requestAnimationFrame(tick);
      }
    } catch (reason) { fail(reason); }
  }

  createEffect((): Controls => ({
    state: props.state, expression: expression() || props.expression, view: view(), zoom: zoom(), paused: paused(),
    follow: follow(), speech: props.playback.speaker() === props.slug, meter: props.playback,
  }), next => {
    const resized = inputs.zoom !== next.zoom || inputs.view !== next.view;
    inputs = next;
    sync();
    if (resized) drawOnce?.();
  });

  onSettled(() => {
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (reduce?.matches) setPaused(true);
    reduce?.addEventListener('change', event => setPaused(event.matches), { signal });
    document.addEventListener('visibilitychange', sync, { signal });
    window.addEventListener('pagehide', release, { signal });
    canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); fail(new Error()); }, { signal });
    const observer = window.IntersectionObserver ? new IntersectionObserver(entries => {
      visible = entries.some(entry => entry.isIntersecting);
      sync();
    }) : undefined;
    const size = window.ResizeObserver ? new ResizeObserver(() => {
      if (!instance || signal.aborted) return;
      try { instance.runtime.resize(); drawOnce?.(); } catch (reason) { fail(reason); }
    }) : undefined;
    observer?.observe(canvas);
    size?.observe(canvas);
    void loadRig(canvas, props.character, props.build, props.mode, signal).then(value => {
      if (signal.aborted) { value.runtime.dispose(); return; }
      instance = value;
      const runtime = value.runtime;
      const caps = runtime.capabilities;
      const initial = !props.preview && caps.views.includes('face') ? 'face'
        : caps.views.includes('full') ? 'full' : caps.views[0] ?? '';
      setView(initial);
      setHost(value);
      drawOnce = () => {
        if (!runtime.paused || !visible || document.hidden || signal.aborted) return;
        runtime.resume();
        draw(0);
        runtime.pause();
      };
      // In the conversation the wheel over the model zooms it; the settings page keeps scrolling.
      if (!props.preview && caps.views.length) canvas.addEventListener('wheel', event => {
        if (event.ctrlKey) return;
        event.preventDefault();
        const lines = event.deltaMode === 1 ? 33 : event.deltaMode === 2 ? 100 : 1;
        const step = Math.max(-120, Math.min(120, event.deltaY * lines));
        setZoom(now => Math.max(0.6, Math.min(3, now * Math.exp(-step * 0.0016))));
      }, { signal, passive: false });
      if (caps.gaze) {
        canvas.addEventListener('pointermove', event => {
          if (!inputs.follow || inputs.paused || !visible) return;
          const rect = canvas.getBoundingClientRect();
          if (rect.width && rect.height) {
            runtime.setGaze((event.clientX - rect.left) / rect.width * 2 - 1, 1 - (event.clientY - rect.top) / rect.height * 2);
          }
        }, { signal });
        canvas.addEventListener('pointerleave', () => runtime.setGaze(0, 0), { signal });
      }
      sync();
      props.ready?.(true);
    }).catch(fail);
    return () => {
      observer?.disconnect();
      size?.disconnect();
      release();
    };
  });

  return <div class={css.player}>
    <div class={css.surface}>
      <canvas ref={canvas} aria-label={props.slug + ' のアバター'} class={css.canvas} hidden={!!error()}
        role="button" tabindex={host() && !paused() ? 0 : -1} aria-disabled={!host() || paused() ? 'true' : 'false'}
        onClick={react} onKeyDown={event => {
          if (event.isComposing || event.keyCode === 229 || event.ctrlKey || event.altKey || event.metaKey ||
              (event.key !== 'Enter' && event.key !== ' ')) return;
          event.preventDefault();
          if (!event.repeat) react();
        }}/>
      <Show when={!host() && !error()}><p role="status" class={css.status}>モデルを読み込み中…</p></Show>
      <Show when={error()}>
        <div class={css.status}><p role="alert">{error()}</p>
          <button class="outline" onClick={() => props.retry()}>再試行</button></div>
      </Show>
    </div>
    <Show when={host()}>{current => <>
      <div class={css.controls}>
        <button type="button" title={paused() ? '再生' : '一時停止'} aria-label={paused() ? '再生' : '一時停止'}
          onClick={() => setPaused(!paused())}>
          <svg aria-hidden="true" viewBox="0 0 20 20" width="16" height="16" fill="currentColor">
            <path d={paused() ? 'M5 3l12 7-12 7z' : 'M4 3h4v14H4zM12 3h4v14h-4z'}/>
          </svg>
        </button>
        <Show when={(capabilities()?.views.length ?? 0) > 1}>
          <select aria-label="表示範囲" value={view()} onChange={event => { setZoom(1); setView(event.currentTarget.value); }}>
            <For each={capabilities()?.views ?? []}>{id =>
              <option value={id}>{id === 'full' ? '全身' : id === 'face' ? '顔' : id}</option>}
            </For>
          </select>
        </Show>
        <Show when={capabilities()?.gaze && props.mode === 'conversation-v1'}>
          <button aria-pressed={follow() ? 'true' : 'false'} title="視線をカーソルに合わせる"
            onClick={() => { if (follow()) current().runtime.setGaze(0, 0); setFollow(!follow()); }}>視線</button>
        </Show>
        <Show when={props.preview && capabilities()?.expressions.length}>
          <select aria-label="表情" value={expression()} onChange={event => setExpression(event.currentTarget.value)}>
            <option value="">標準の表情</option>
            <For each={capabilities()?.expressions ?? []}>{name => <option value={name}>{name}</option>}</For>
          </select>
        </Show>
      </div>
      <Show when={props.preview}>
        <Show when={current().snapshot.editable && current().runtime.capabilities.playbackSettings.length > 0}
          fallback={<p class="muted">{current().runtime.capabilities.coreRef !== 'canonical'
            ? '制作時の固定エンジン'
            : props.mode === 'comparison-v1' ? '比較モード' : 'この版に調整可能な項目はありません。'}</p>}>
          <Adjust host={current()} changed={dirty => props.dirty?.(dirty)} retry={props.retry} revoke={fail}/>
        </Show>
      </Show>
    </>}</Show>
  </div>;
}

function Adjust(props: { host: Host; changed: (value: boolean) => void; retry: () => void; revoke: (reason: unknown) => void }) {
  let panel!: HTMLDivElement;
  const [busy, setBusy] = createSignal(false);
  const [dirty, setDirty] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const controller = new AbortController();
  const { signal } = controller;
  let snapshot: Preferences;
  let draft: PlaybackSettings;
  let controls: ReturnType<Host['library']['createPlaybackSettingsPanel']>;
  function changed(value: boolean) {
    setDirty(value);
    props.changed(value);
  }
  function apply(next: PlaybackSettings) {
    const { library, runtime } = props.host;
    const supported = library.filterPlaybackSettings(next, runtime.capabilities);
    runtime.setPlaybackSettings(supported);
    draft = runtime.getPlaybackSettings();
  }
  function resetDraft() {
    const { library } = props.host;
    apply(library.resolvePlaybackSettings(library.validatePlaybackSettings(snapshot.effective)));
    controls.update({ settings: draft });
    changed(false);
    setError('');
  }
  onSettled(() => {
    const { library, runtime } = props.host;
    snapshot = props.host.snapshot;
    draft = runtime.getPlaybackSettings();
    controls = library.createPlaybackSettingsPanel(panel, {
      settings: draft, capabilities: runtime.capabilities, profile: snapshot.mode, label: '会話時の動き',
      groups: library.playbackSettingsFields(runtime.capabilities, snapshot.mode)
        .filter(group => group.supported).map(group => group.id),
      onChange(value) {
        apply(value);
        changed(true);
        setNotice('');
      },
    });
    return () => { controller.abort(); controls.dispose(); };
  });

  async function save(reset: boolean) {
    if (busy() || !snapshot.editable) return;
    if (reset && !window.confirm('この版の会話用の調整を消し、モデルの初期設定に戻しますか？')) return;
    setError('');
    setNotice('');
    setBusy(true);
    controls.update({ disabled: true });
    try {
      const saved = await saveSettings(snapshot, reset ? null : draft, signal);
      if (signal.aborted) return;
      snapshot = saved;
      resetDraft();
      setNotice(reset ? '初期設定に戻しました。' : '会話用の調整を保存しました。');
    } catch (reason) {
      if (!signal.aborted && reason instanceof ApiError && [401, 403].includes(reason.status)) {
        props.revoke(reason);
      } else if (!signal.aborted) setError(failure(reason));
    } finally {
      if (!signal.aborted) {
        setBusy(false);
        controls.update({ disabled: false });
      }
    }
  }
  return <details class={css.adjust}>
    <summary>会話時の動きを調整{dirty() ? '（未保存）' : ''}</summary>
    <div ref={panel}/>
    <div class={css.controls}>
      <button class="primary" disabled={busy() || !dirty()} onClick={() => void save(false)}>調整を保存</button>
      <button class="outline" disabled={busy() || !dirty()} onClick={resetDraft}>変更を取り消す</button>
      <button disabled={busy()} onClick={() => void save(true)}>初期設定に戻す</button>
    </div>
    <Show when={error()}><p role="alert">{error()} <button disabled={busy()} onClick={() => props.retry()}>再試行</button></p></Show>
    <Show when={notice()}><p role="status">{notice()}</p></Show>
  </details>;
}
