import { createSignal, onSettled, Show } from 'solid-js';
import css from './chat.module.css';

// The shared renderer also supports Native GL. Keep the browser boundary
// limited to its public methods, and load the engine only on a capable host.
interface ChatWaveRenderer {
  resize(width: number, height: number, drawingWidth: number, drawingHeight: number): void;
  render(elapsed: number): void;
  addRipple(x: number, y: number, seconds: number): boolean;
  setDark(value: boolean): void;
  dispose(): void;
}
interface Engine {
  createChatWaveRenderer(gl: WebGLRenderingContext | WebGL2RenderingContext,
    options: { width: number; height: number; dark: boolean }): ChatWaveRenderer;
}
const engine = Object.values(import.meta.glob<Engine>('../../../../../resources/chat-background/index.ts'))[0];
const key = 'aoitalk-chat-background-animation';
const change = 'aoitalk:chat-background-animation-change';
function preference() {
  try { return !['false', '0', 'off'].includes(localStorage.getItem(key) ?? ''); }
  catch { return true; }
}

export function createBackground() {
  const [active, setActive] = createSignal<boolean>();
  const [reduced, setReduced] = createSignal(false);
  onSettled(() => {
    // Avoid stylesheet queries, storage and listeners when this host cannot
    // render the optional layer. A disabled preference also needs no media query.
    if (!engine || (!globalThis.WebGLRenderingContext && !globalThis.WebGL2RenderingContext)) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    let media: MediaQueryList | undefined;
    function apply(enabled: boolean) {
      if (enabled && !media) {
        media = window.matchMedia?.('(prefers-reduced-motion: reduce)');
        setReduced(!!media?.matches);
        media?.addEventListener('change', event => setReduced(event.matches), options);
      }
      setActive(enabled);
    }
    apply(preference());
    window.addEventListener('storage', event => {
      if (event.key === key || event.key === null) apply(preference());
    }, options);
    window.addEventListener(change, event => {
      const enabled = (event as CustomEvent<{enabled?:boolean}>).detail?.enabled;
      apply(typeof enabled === 'boolean' ? enabled : preference());
    }, options);
    return () => controller.abort();
  });
  function toggle() {
    const enabled = !active();
    try {
      localStorage.setItem(key, String(enabled));
    } catch { /* Storage may be disabled. This tab still honors the preference. */ }
    window.dispatchEvent(new CustomEvent(change, { detail: { enabled } }));
  }
  return {
    menu: () => <Show when={active() !== undefined}>
      <button aria-pressed={active() ? 'true' : 'false'} onClick={toggle}>
        会話背景のアニメーション　{active() ? 'オン' : 'オフ'}{active() && reduced() ? '（端末設定で停止中）' : ''}
      </button>
    </Show>,
    layer: () => <Show when={active() && !reduced()}><Wave/></Show>,
  };
}

function Wave() {
  let canvas!: HTMLCanvasElement;
  onSettled(() => {
    if (!engine) return;
    const controller = new AbortController();
    const { signal } = controller;
    let renderer: ChatWaveRenderer | undefined;
    let previous = 0, elapsed = 0, frame = 0;
    let visible = true;
    const scheme = window.matchMedia?.('(prefers-color-scheme: dark)');
    function dark() {
      const theme = document.documentElement.dataset.theme;
      return theme === 'dark' || (theme !== 'light' && !!scheme?.matches);
    }
    const theme = new MutationObserver(() => renderer?.setDark(dark()));
    const resize = () => {
      if (!renderer) return;
      const { width, height } = canvas.getBoundingClientRect();
      if (!width || !height) return;
      const ratio = Math.min(window.devicePixelRatio || 1, 1.5, Math.sqrt(2_000_000 / (width * height)));
      canvas.width = Math.ceil(width * ratio);
      canvas.height = Math.ceil(height * ratio);
      renderer.resize(width, height, canvas.width, canvas.height);
    };
    function stop() {
      if (frame) cancelAnimationFrame(frame);
      previous = frame = 0;
    }
    function tick(now: number) {
      frame = 0;
      if (!renderer || !visible || document.hidden || signal.aborted) return;
      if (!previous || now - previous >= 32) {
        if (previous) elapsed += Math.min(.1, (now - previous) / 1000);
        previous = now;
        try { renderer.render(elapsed); } catch { dispose(); return; }
      }
      frame = requestAnimationFrame(tick);
    }
    const update = () => {
      if (!visible || document.hidden || signal.aborted) stop();
      else if (!frame) frame = requestAnimationFrame(tick);
    };
    const resizer = window.ResizeObserver ? new ResizeObserver(resize) : undefined;
    const observer = window.IntersectionObserver ? new IntersectionObserver(changes => {
      visible = changes.some(entry => entry.isIntersecting);
      update();
    }) : undefined;
    function dispose() {
      stop();
      controller.abort();
      theme.disconnect();
      observer?.disconnect();
      resizer?.disconnect();
      renderer?.dispose();
      renderer = undefined;
      canvas.hidden = true;
    }
    void engine().then(({ createChatWaveRenderer }) => {
      if (signal.aborted) return;
      const options: WebGLContextAttributes = { alpha: true, antialias: false, depth: false, premultipliedAlpha: true };
      const gl = canvas.getContext('webgl2', options) ?? canvas.getContext('webgl', options);
      if (!gl) return;
      renderer = createChatWaveRenderer(gl, { width: Math.max(1, canvas.clientWidth),
        height: Math.max(1, canvas.clientHeight), dark: dark() });
      resize();
      resizer?.observe(canvas);
      observer?.observe(canvas);
      theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
      scheme?.addEventListener('change', () => renderer?.setDark(dark()), { signal });
      document.addEventListener('visibilitychange', update, { signal });
      canvas.addEventListener('webglcontextlost', dispose, { signal });
      canvas.parentElement?.addEventListener('click', event => {
        if (!renderer || !visible || document.hidden || !(event.target instanceof Element) ||
            event.target.closest('a,button,label,input,select,textarea,canvas,video,[contenteditable]')) return;
        const rect = canvas.getBoundingClientRect();
        renderer.addRipple(event.clientX - rect.left, event.clientY - rect.top, elapsed);
      }, { signal });
      update();
    }).catch(dispose);
    return dispose;
  });
  return <canvas ref={canvas} class={css.background} aria-hidden="true"/>;
}
