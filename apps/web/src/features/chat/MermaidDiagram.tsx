import { createEffect, createMemo, createSignal, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import library from 'mermaid/dist/mermaid.min.js?url';
import bootstrap from './mermaid-frame.js?url';
import style from './chat.module.css';
import { showModal } from '../../shell/layers';

// Only the two local scripts can load. In particular, prevent requests during
// layout, before the generated SVG can be displayed in an inert image context.
function render(text: string, dark: boolean, done: (url: string) => void) {
  const frame = document.createElement('iframe');
  frame.sandbox.add('allow-scripts');
  frame.setAttribute('aria-hidden', 'true');
  frame.tabIndex = -1;
  frame.style.cssText = 'position:fixed;left:-10000px;visibility:hidden;width:1200px;height:800px';
  const scripts = [library, bootstrap].map(path => new URL(path, document.baseURI).href);
  frame.srcdoc = `<!doctype html><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src ${scripts.join(' ')}; base-uri 'none'; form-action 'none'">
    ${scripts.map(src => `<script src="${src}"></script>`).join('')}`;
  const channel = new MessageChannel();
  const timer = setTimeout(() => finish(''), 20000);
  function dispose() {
    clearTimeout(timer);
    channel.port1.close();
    frame.remove();
  }
  function finish(url: string) {
    dispose();
    done(url);
  }
  channel.port1.onmessage = ({ data }) => {
    finish(typeof data === 'string' ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(data) : '');
  };
  frame.onload = () => frame.contentWindow?.postMessage({ text, dark }, '*', [channel.port2]);
  document.body.append(frame);
  return dispose;
}

export function MermaidDiagram(props: { text: string; onLoad: () => void; children: JSX.Element }) {
  const [image, setImage] = createSignal('');
  const [source, setSource] = createSignal(false);
  const [zoom, setZoom] = createSignal(1);
  let dialog!: HTMLDialogElement;
  // A streaming update can replace the parent block without changing this fence.
  const content = createMemo(() => props.text);
  createEffect(content, text => {
    setImage('');
    setSource(false);
    // Do not allow diagram-supplied configuration or interactive resources.
    if (!text.trim() || text.length > 32000 || /^\s*---|%%\s*\{|<\s*\/?[a-z!]|\b(?:click|href|img)\s*[:\s]|(?:url|@import)\s*\(/i.test(text)) return;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    let cancel: (() => void) | undefined;
    function draw() {
      cancel?.();
      const theme = document.documentElement.dataset.theme;
      cancel = render(text, theme === 'dark' || (theme !== 'light' && media.matches), setImage);
    }
    const observer = new MutationObserver(draw);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    media.addEventListener('change', draw);
    draw();
    return () => {
      observer.disconnect();
      media.removeEventListener('change', draw);
      cancel?.();
    };
  });
  return <div class={style.code}>
    <div class={style.diagramTools}>
      <span>mermaid</span>
      <Show when={image()}>
        <button type="button" onClick={() => setSource(value => !value)}>{source() ? '図' : 'ソース'}</button>
        <button type="button" onClick={() => { setZoom(1); showModal(dialog); }}>拡大</button>
      </Show>
      {props.children}
    </div>
    <Show when={image() && !source()} fallback={<pre tabindex="0"><code>{props.text}</code></pre>}>
      <img class={style.diagram} src={image()} alt="Mermaid 図" onLoad={() => props.onLoad()} onError={() => setImage('')} />
    </Show>
    <Show when={image()}>
      <dialog ref={el => { dialog = el; }} class={style.diagramViewer} aria-label="Mermaid 図の拡大表示">
        <header>
          <button type="button" disabled={zoom() <= 1} onClick={() => setZoom(zoom() / 2)}>縮小</button>
          <button type="button" disabled={zoom() >= 16} onClick={() => setZoom(zoom() * 2)}>拡大</button>
          <button type="button" onClick={() => dialog.close()}>閉じる</button>
        </header>
        <section tabindex="0"><img src={image()} alt="Mermaid 図の詳細" style={{width: zoom() * 100 + '%'}} /></section>
      </dialog>
    </Show>
  </div>;
}
