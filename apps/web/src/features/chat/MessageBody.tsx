import { MermaidDiagram } from './MermaidDiagram';
import { createEffect, createMemo, createSignal, For, Match, Show, Switch } from 'solid-js';
import { apiUrl } from '../../platform';
import style from './chat.module.css';

const shapes = {
  pin: 'M8 3h8v2l-1 1 1 5 3 2v2H5v-2l3-2 1-5-1-1zM12 15v6',
  clip: 'M21 11 12 20a6 6 0 1 1-8.5-8.5L13 2a4 4 0 0 1 5.6 5.7L9 17a2 2 0 0 1-2.8-2.8L15 5.5',
  send: 'M12 20V4m-7 7 7-7 7 7',
  down: 'M12 4v16m-7-7 7 7 7-7',
  stop: 'M5 5h14v14H5z',
  fork: 'M6 3v12m0-3h6a6 6 0 0 0 6-6m3-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0zM9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0z',
  copy: 'M9 9h12v12H9zM15 6V3H3v12h3',
  previous: 'M15 5l-7 7 7 7',
  next: 'M9 5l7 7-7 7',
  check: 'M4 12l5 5 11-11',
  more: 'M5 12v.1M12 12v.1M19 12v.1',
  target: 'M12 2v3M12 19v3M2 12h3M19 12h3M12 5a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM12 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4z',
  folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3a4 9 0 0 1 0 18M12 3a4 9 0 0 0 0 18',
  research: 'M6 3h8l4 4v4M6 3v18h5M15 13a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM17.5 19l2.5 2.5',
  tag: 'M4 4h7l9 9-7 7-9-9V4zM8.5 8.5h.01',
  grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  chat: 'M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-5 4V6z',
  assist: 'M12 3l7 3v5c0 4.5-3 8.2-7 10-4-1.8-7-5.5-7-10V6l7-3zM9 12l2 2 4-4',
  auto: 'M5 10a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7zM12 8V4M10 4h4M9.5 13.5v.01M14.5 13.5v.01M3 13h2M19 13h2',
  review: 'M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
};

export type GlyphName = keyof typeof shapes;

export function Glyph(props: { icon: GlyphName }) {
  return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d={shapes[props.icon]} stroke-width={props.icon === 'more' ? 4 : 1.8} />
  </svg>;
}

export function Copy(props: { text: string; label: string }) {
  const [status, setStatus] = createSignal('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(props.text);
      setStatus('コピーしました');
    } catch {
      setStatus('コピーできませんでした');
    }
  }
  return <button type="button" class="icon" onClick={() => void copy()} onBlur={() => setStatus('')}
    aria-label={props.label} title={status() || props.label}>
    <Glyph icon={status() === 'コピーしました' ? 'check' : 'copy'} />
    <span role="status" class={style.feedback}>{status()}</span>
  </button>;
}

type Block = {
  kind: 'text' | 'heading' | 'code' | 'quote' | 'list' | 'table' | 'diagram' | 'image';
  text: string;
  language?: string;
  cells?: string[][];
};

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const GENERATED_IMAGE_LINE_RE = /^\[GENERATED_IMAGE:([^\]]+)\]$/u;
const MEDIA_DIRECTIVE_CLOSED_RE = /\[(?:SCENE_DESCRIPTION|IMAGE_TRIGGER):(?:(?!\[GENERATED_IMAGE:)[\s\S])*?\]/gu;
const MEDIA_DIRECTIVE_BEFORE_IMAGE_RE = /\[(?:SCENE_DESCRIPTION|IMAGE_TRIGGER):(?:(?!\[GENERATED_IMAGE:)[\s\S])*(?=\[GENERATED_IMAGE:)/gu;
const MEDIA_DIRECTIVE_UNCLOSED_RE = /\[(?:SCENE_DESCRIPTION|IMAGE_TRIGGER):[^\]]*$/u;
const SCENE_MARKER_OPEN_RE = /\[SCENE_DESCRIPTION:/gu;
const SCENE_STATE_PREFIX = '[SCENE_STATE:';
const GENERATED_IMAGE_PREFIX = '[GENERATED_IMAGE:';

function splitCells(line: string) {
  return line.replace(/^\s*\||\|\s*$/gu, '').split('|').map(s => s.trim());
}

/** Render a small, non-HTML subset of Markdown. Never fetch generated URLs or
 * construct HTML from a response. An unfinished fence is still readable. */
export function closesFence(line: string, opener: string) {
  const marker = line.trim();
  return marker.startsWith(opener) && marker === opener[0]!.repeat(marker.length);
}

function splitCodeFences(text: string): { fenced: boolean; text: string }[] {
  const lines = text.replaceAll('\r\n', '\n').split('\n');
  const segments: { fenced: boolean; text: string }[] = [];
  let plain: string[] = [];
  const flushPlain = () => {
    if (plain.length) segments.push({ fenced: false, text: plain.join('\n') });
    plain = [];
  };
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]!;
    const fence = line.match(/^\s*(`{3,}|~{3,})(.*)$/u);
    if (fence) {
      flushPlain();
      const fencedLines = [line];
      while (++i < lines.length) {
        fencedLines.push(lines[i]!);
        if (closesFence(lines[i]!, fence[1]!)) break;
      }
      segments.push({ fenced: true, text: fencedLines.join('\n') });
    } else {
      plain.push(line);
    }
  }
  flushPlain();
  return segments;
}

function stripSceneStateDirectives(text: string): string {
  let result = '';
  let cursor = 0;
  while (cursor < text.length) {
    const start = text.indexOf(SCENE_STATE_PREFIX, cursor);
    if (start === -1) {
      result += text.slice(cursor);
      break;
    }
    result += text.slice(cursor, start);
    let i = start + SCENE_STATE_PREFIX.length;
    let depth = 1;
    let inString = false;
    let escaped = false;
    while (i < text.length && depth > 0) {
      const ch = text[i]!;
      if (ch === '\n') {
        inString = false;
        escaped = false;
      }
      if (inString) {
        if (escaped) escaped = false;
        else if (ch === '\\') escaped = true;
        else if (ch === '"') inString = false;
      } else {
        if (text.startsWith(GENERATED_IMAGE_PREFIX, i)) break;
        if (ch === '"') inString = true;
        else if (ch === '[') depth += 1;
        else if (ch === ']') depth -= 1;
      }
      i += 1;
    }
    cursor = i;
  }
  return result;
}

function stripMediaDirectives(text: string, stripUnclosed = false): string {
  return splitCodeFences(text).map(segment => {
    if (segment.fenced) return segment.text;
    let cleaned = stripSceneStateDirectives(segment.text)
      .replace(MEDIA_DIRECTIVE_CLOSED_RE, '')
      .replace(MEDIA_DIRECTIVE_BEFORE_IMAGE_RE, '');
    if (stripUnclosed) cleaned = cleaned.replace(MEDIA_DIRECTIVE_UNCLOSED_RE, '');
    return cleaned;
  }).join('\n');
}

export function hasPendingSceneImage(text: string): boolean {
  let sceneCount = 0;
  let imageCount = 0;
  for (const segment of splitCodeFences(text)) {
    if (segment.fenced) continue;
    sceneCount += segment.text.match(SCENE_MARKER_OPEN_RE)?.length ?? 0;
    for (const line of segment.text.split('\n')) {
      const match = line.trim().match(GENERATED_IMAGE_LINE_RE);
      if (match && UUID_RE.test(match[1]!.trim())) imageCount += 1;
    }
  }
  return sceneCount > imageCount;
}

export function parseBlocks(text: string, options?: { stripUnclosed?: boolean }) {
  const lines = stripMediaDirectives(text, options?.stripUnclosed).split('\n');
  const result: Block[] = [];
  let buffer: string[] = [];
  function commit() {
    if (buffer.length) result.push({ kind: 'text', text: buffer.join('\n') });
    buffer = [];
  }
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]!;
    const fence = line.match(/^\s*(`{3,}|~{3,})(.*)$/u);
    if (fence) {
      commit();
      const code: string[] = [];
      while (++i < lines.length && !closesFence(lines[i]!, fence[1]!)) code.push(lines[i]!);
      const language = fence[2]!.trim();
      const diagram = i < lines.length && /^mermaid$/i.test(language);
      result.push({ kind: diagram ? 'diagram' : 'code', text: code.join('\n'), language });
    } else if (GENERATED_IMAGE_LINE_RE.test(line.trim())) {
      commit();
      const match = line.trim().match(GENERATED_IMAGE_LINE_RE);
      const mediaId = match?.[1]?.trim() ?? '';
      if (UUID_RE.test(mediaId)) {
        result.push({ kind: 'image', text: mediaId });
      }
    } else if (line.includes('|') && lines[i + 1]?.includes('|') &&
        splitCells(lines[i + 1]!).every(cell => /^:?-{3,}:?$/u.test(cell))) {
      commit();
      i += 1;
      const cells = [splitCells(line)];
      while (lines[i + 1]?.includes('|')) cells.push(splitCells(lines[++i]!));
      result.push({ kind: 'table', text: line, cells });
    } else if (/^\x23{1,6}\s/u.test(line)) {
      commit();
      result.push({ kind: 'heading', text: line.replace(/^\x23{1,6}\s+/u, '') });
    } else if (/^>\s?/u.test(line)) {
      commit();
      result.push({ kind: 'quote', text: line.replace(/^>\s?/u, '') });
    } else if (/^[-*]\s/u.test(line)) {
      commit();
      const items = [line.slice(2)];
      while (/^[-*]\s/u.test(lines[i + 1] ?? '')) items.push(lines[++i]!.slice(2));
      result.push({ kind: 'list', text: items.join('\n') });
    } else if (line.trim()) buffer.push(line);
    else commit();
  }
  commit();
  return result;
}

function Inline(props: { text: string }) {
  const parts = createMemo(() => props.text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]{1,256}\]\((?:https?:\/\/[^\s)]{1,2048}|\/api\/generated-media\/[0-9a-f-]{36})\))/giu));
  return <For each={parts()}>{(part, index) =>
    <Show when={index() % 2} fallback={part}>
      <Switch>
        <Match when={part.startsWith('`')}><code>{part.slice(1, -1)}</code></Match>
        <Match when={part.startsWith('**')}><strong>{part.slice(2, -2)}</strong></Match>
        <Match when={part.startsWith('[')}>
          <a href={linkTarget(part.slice(part.indexOf('](') + 2, -1))} target="_blank" rel="noopener noreferrer nofollow">
            {part.slice(1, part.indexOf(']('))}
          </a>
        </Match>
      </Switch>
    </Show>
  }</For>;
}

function linkTarget(target: string) {
  return target.startsWith('/') ? apiUrl(target) : target;
}

function GeneratedImage(props: { id: string; onLoad?: () => void }) {
  const [state, setState] = createSignal<'loading' | 'loaded' | 'error'>('loading');
  const src = createMemo(() => apiUrl(`/api/generated-media/${props.id}`));
  let image: HTMLImageElement | undefined;
  // A cached image can finish before this effect runs, so read the element
  // instead of assuming every new source is still loading.
  createEffect(src, () => {
    setState(!image?.isConnected || !image.complete ? 'loading' : image.naturalWidth > 0 ? 'loaded' : 'error');
  });
  return <figure class={style.generatedImage} aria-busy={state() === 'loading' ? 'true' : undefined}>
    <Show when={state() !== 'error'}>
      <a href={src()} target="_blank" rel="noopener noreferrer" class={style.generatedImageLink} aria-label="生成画像を原寸で開く" title="生成画像を原寸で開く">
        <img
          ref={image}
          src={src()}
          alt="生成画像"
          loading="lazy"
          decoding="async"
          data-state={state()}
          onLoad={() => { setState('loaded'); props.onLoad?.(); }}
          onError={() => setState('error')}
        />
      </a>
    </Show>
    <Show when={state() === 'loading'}>
      <span class={style.generatedImageState} role="status">画像を読み込み中…</span>
    </Show>
    <Show when={state() === 'error'}>
      <span class={style.generatedImageState} role="status">画像を表示できません</span>
    </Show>
  </figure>;
}

export function MessageBody(props: {
  onDiagramLoad?: () => void;
  imagePending?: boolean;
  imageError?: string | undefined;
  text: string;
}) {
  const blocks = createMemo(() => parseBlocks(props.text, { stripUnclosed: Boolean(props.imagePending) }));
  return <div class={style.body}>
    <For each={blocks()} keyed={false}>{block =>
      <Switch fallback={<p><Inline text={block().text} /></p>}>
        <Match when={block().kind === 'heading'}><h3><Inline text={block().text} /></h3></Match>
        <Match when={block().kind === 'quote'}><blockquote><Inline text={block().text} /></blockquote></Match>
        <Match when={block().kind === 'list'}>
          <ul><For each={block().text.split('\n')}>{item => <li><Inline text={item} /></li>}</For></ul>
        </Match>
        <Match when={block().kind === 'image'}>
          <GeneratedImage id={block().text} onLoad={() => props.onDiagramLoad?.()} />
        </Match>
        <Match when={block().kind === 'diagram'}>
          <MermaidDiagram text={block().text} onLoad={() => props.onDiagramLoad?.()}>
            <Copy text={block().text} label="コードをコピー" />
          </MermaidDiagram>
        </Match>
        <Match when={block().kind === 'code'}>
          <div class={style.code}>
            <div><span>{block().language}</span><Copy text={block().text} label="コードをコピー" /></div>
            <pre tabindex="0"><code>{block().text}</code></pre>
          </div>
        </Match>
        <Match when={block().cells}>{rows =>
          <div class={style.table} tabindex="0"><table>
            <thead><tr><For each={rows()[0]}>{cell => <th scope="col"><Inline text={cell} /></th>}</For></tr></thead>
            <tbody><For each={rows().slice(1)}>{row =>
              <tr><For each={row}>{cell => <td><Inline text={cell} /></td>}</For></tr>
            }</For></tbody>
          </table></div>
        }</Match>
      </Switch>
    }</For>
    <Show when={props.imagePending}>
      <figure class={style.generatedImage} aria-busy="true">
        <span class={style.generatedImageState} role="status">画像を生成中…</span>
      </figure>
    </Show>
    <Show when={!props.imagePending && props.imageError}>
      <p class={style.generatedImageError} role="status" title={props.imageError}>
        {props.imageError}
      </p>
    </Show>
  </div>;
}
