import { lazy, Loading, untrack, createEffect, createMemo, createSignal, For, onSettled, Show, Switch, Match } from 'solid-js';
import type { JSX } from '@solidjs/web';
import type { ScreenProps } from '../../platform';
import { Feedback, Glyph, createDraftGuard, Modal, operations } from './Controls';
import { checkedApi, createMediaUrl, endpoint, group, mediaRequest, size, when, type Entry, type Source } from './locations';
import { useDownloads } from './Downloads';
import { canEditText, readText, saveText, type TextFile } from './mutations';
const FileEditor = lazy(()=>import('./FileEditor'));
import css from './files.module.css';

type Asset = { title: string; url: string; original: string | (() => void); kind: 'image' | 'video' | 'audio' };
export function Viewer(props: {
  asset: Asset; index: number; count: number; more?: boolean; neighboring: string[];
  jump: (index: number) => void; close: () => void; children?: JSX.Element; actions?: JSX.Element;
  thumbnails?: JSX.Element;
  warning?: string;
  retryMedia?: () => void;
}) {
  let stage!: HTMLDivElement;
  let canvas!: HTMLDivElement;
  const [zoom, setZoom] = createSignal(1);
  const [details, setDetails] = createSignal(false);
  const [failed, setFailed] = createSignal<string[]>([]);
  const broken = createMemo(() => failed().includes(props.asset.url));
  const fail = (url: string) => setFailed(previous => [...previous.filter(value => value !== url).slice(-4), url]);
  const [full, setFull] = createSignal(false);
  const [feedback, setFeedback] = createSignal('');
  const [retry, setRetry] = createSignal(0);
  const position = createMemo(() => props.index + 1);
  const canAdvance = createMemo(() => props.index + 1 < props.count || !!props.more);
  const previews = createMemo(() => [...new Set([...(props.asset.kind === 'image' && props.asset.url ? [props.asset.url] : []), ...props.neighboring])]);
  const points = new Map<number, { x: number; y: number }>();
  let start: { x: number; y: number; horizontal: number; vertical: number } | undefined;
  let pinch: { distance: number; zoom: number } | undefined;
  const factor = (value: number) => setZoom(Math.max(1, Math.min(4, Math.round(value * 10) / 10)));
  const move = (delta: number) => {
    if (delta > 0 ? canAdvance() : props.index > 0) props.jump(props.index + delta);
  };
  const distance = () => {
    const [one, two] = [...points.values()];
    return one && two ? Math.max(1, Math.hypot(one.x - two.x, one.y - two.y)) : 1;
  };
  function keys(event: KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.altKey ||
        (event.target instanceof HTMLElement && event.target.closest('input,textarea,select,[contenteditable=true]'))) return;
    const media = canvas.querySelector<HTMLMediaElement>('video,audio');
    const key = event.key.toLowerCase();
    if (key === 'f' && document.fullscreenEnabled) {
      event.preventDefault();
      if (!event.repeat) void fullscreen();
      return;
    }
    if (media && [' ', 'k','m','j','l'].includes(key)) {
      if (key === ' ' && event.target instanceof HTMLElement && event.target.closest('button,a,video,audio')) return;
      event.preventDefault();
      if (key === 'j' || key === 'l') {
        if (Number.isFinite(media.duration))
          media.currentTime = Math.max(0,Math.min(media.duration,media.currentTime + (key === 'j' ? -10 : 10)));
      } else if (!event.repeat) {
        if (key === 'm') media.muted = !media.muted;
        else if (!media.paused) media.pause();
        else void media.play().catch(() => setFeedback('再生できませんでした。'));
      }
      return;
    }
    if (event.target instanceof HTMLMediaElement) return;
    switch (event.key) {
      case 'ArrowLeft': move(-1); break;
      case 'ArrowRight': move(1); break;
      case 'Home': props.jump(0); break;
      case 'End': props.jump(props.count - 1); break;
      case 'i': setDetails(current => !current); break;
      case '+': case '=': factor(zoom() + 0.5); break;
      case '-': factor(zoom() - 0.5); break;
      case '0': factor(1); break;
      default: return;
    }
    event.preventDefault();
  }
  async function fullscreen() {
    try {
      if (document.fullscreenElement === stage) await document.exitFullscreen();
      else await stage.requestFullscreen({ navigationUI: 'hide' });
    } catch {
      setFeedback('全画面に切り替えられませんでした。');
    }
  }
  onSettled(() => {
    const sync = () => setFull(document.fullscreenElement === stage);
    const wheel = (event: WheelEvent) => {
      if (props.asset.kind !== 'image' || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      factor(zoom() - Math.sign(event.deltaY) * 0.2);
    };
    canvas.addEventListener('wheel', wheel, { passive: false });
    document.addEventListener('fullscreenchange', sync);
    return () => {
      document.removeEventListener('fullscreenchange', sync);
      canvas.removeEventListener('wheel', wheel);
      if (document.fullscreenElement === stage) void document.exitFullscreen().catch(() => {});
    };
  });
  createEffect(() => props.asset.url, () => {
    setZoom(1);
    setFeedback('');
    canvas.scrollLeft = canvas.scrollTop = 0;
    points.clear();
    start = pinch = undefined;
  }, { defer: true });

  return <Modal large title={props.asset.title} close={props.close} keys={keys}>
    <div class={css.stage} ref={stage}>
      <div class={css.playbar}>
        <span class={css.position} aria-live="polite">{position()} / {props.count}{props.more ? '+' : ''}</span>
        <Show when={props.asset.kind === 'image'}>
          <button title="縮小" aria-label="縮小" disabled={zoom() <= 1} onClick={() => factor(zoom() - 0.5)}>−</button>
          <button title="表示倍率を戻す" onClick={() => factor(1)}>{Math.round(zoom() * 100)}%</button>
          <button title="拡大" aria-label="拡大" disabled={zoom() >= 4} onClick={() => factor(zoom() + 0.5)}>＋</button>
        </Show>
        <span class={css.spacer}/>
        {props.actions}
        <Show when={typeof props.asset.original === 'string' && props.asset.original} fallback={
          <button title="原本をダウンロード" aria-label="原本をダウンロード"
            onClick={() => { if (typeof props.asset.original === 'function') props.asset.original(); }}><Glyph name="download"/></button>
        }>{url => <a class={css.link} href={url()} download={props.asset.title} title="原本をダウンロード"
          aria-label="原本をダウンロード"><Glyph name="download"/></a>}</Show>
        <button title="詳細（I）" aria-label="詳細" aria-pressed={details() ? 'true' : 'false'} onClick={() => setDetails(value => !value)}>
          <Glyph name="info"/>
        </button>
        <Show when={document.fullscreenEnabled}>
          <button title="全画面" aria-label="全画面" aria-pressed={full() ? 'true' : 'false'} onClick={() => void fullscreen()}><Glyph name="full"/></button>
        </Show>
        <Show when={full()}><button title="閉じる" aria-label="ビューアを閉じる" onClick={() => props.close()}><Glyph name="close"/></button></Show>
      </div>
      <div class={css.display} data-details={details() ? 'true' : undefined}>
        <div ref={canvas} data-initial-field tabindex="-1" class={css.canvas} data-zoom={zoom() > 1 ? 'true' : undefined} data-image={props.asset.kind === 'image' ? 'true' : undefined}
          onPointerDown={event => {
            if (props.asset.kind !== 'image' || event.button !== 0) return;
            points.set(event.pointerId, { x: event.clientX, y: event.clientY });
            event.currentTarget.setPointerCapture(event.pointerId);
            if (points.size === 1) start = { x: event.clientX, y: event.clientY,
              horizontal: canvas.scrollLeft, vertical: canvas.scrollTop };
            else {
              start = undefined;
              pinch = { distance: distance(), zoom: zoom() };
            }
          }}
          onPointerMove={event => {
            if (!points.has(event.pointerId)) return;
            points.set(event.pointerId, { x: event.clientX, y: event.clientY });
            if (pinch && points.size === 2) factor(pinch.zoom * distance() / pinch.distance);
            else if (start && zoom() > 1) {
              canvas.scrollLeft = start.horizontal - event.clientX + start.x;
              canvas.scrollTop = start.vertical - event.clientY + start.y;
            }
          }}
          onPointerUp={event => {
            points.delete(event.pointerId);
            if (start && zoom() === 1) {
              const dx = event.clientX - start.x;
              if (Math.abs(dx) > 54 && Math.abs(dx) > Math.abs(event.clientY - start.y) * 1.5) move(dx < 0 ? 1 : -1);
            }
            start = pinch = undefined;
          }}
          onPointerCancel={() => { points.clear(); start = pinch = undefined; }}>
          <div class={css.frame} style={{ width: zoom() * 100 + '%', height: zoom() * 100 + '%' }}>
            <Show when={retry() + 1} keyed>
              {_version => <For each={previews()}>{url =>
                <img alt={url === props.asset.url ? props.asset.title : ''} src={url} hidden={url !== props.asset.url}
                  width="1280" height="960" decoding="async" draggable="false"
                  fetchpriority={url === props.asset.url ? 'high' : 'low'}
                  onError={() => fail(url)}
                  onLoad={() => setFailed(previous => previous.includes(url) ? previous.filter(value => value !== url) : previous)}/> }
              </For>}
            </Show>
            <Switch>
              <Match when={props.asset.kind === 'video' && props.asset.url}>
                <video src={props.asset.url} controls playsinline preload="metadata"
                  aria-label={props.asset.title} onError={() => fail(props.asset.url)}/>
              </Match>
              <Match when={props.asset.kind === 'audio' && props.asset.url}>
                <audio src={props.asset.url} controls preload="metadata"
                  aria-label={props.asset.title} onError={() => fail(props.asset.url)}/>
              </Match>
            </Switch>
          </div>
        </div>
        <button class={css.previous} title="前へ（←）" aria-label="前へ" disabled={props.index === 0} onClick={() => move(-1)}>
          <Glyph name="prev" size={24}/>
        </button>
        <button class={css.next} title="次へ（→）" aria-label="次へ" disabled={!canAdvance()} onClick={() => move(1)}>
          <Glyph name="next" size={24}/>
        </button>
        <Show when={broken() || props.warning || feedback()}>
          <div class={css.viewerError} role="alert">
            {props.warning || feedback() || 'プレビューを読み込めませんでした。'}
            <Show when={(broken() && props.asset.kind === 'image') || (props.retryMedia && (!props.asset.url || broken()))}>
              <button onClick={() => { setFailed([]); setRetry(value => value + 1); props.retryMedia?.(); }}>再試行</button>
            </Show>
          </div>
        </Show>
        <div class={css.inspector} hidden={!details()}>
          <div class={css.dialogTitle}><h2>詳細</h2>
            <button class="icon" title="詳細を隠す" aria-label="詳細を隠す" onClick={() => setDetails(false)}><Glyph name="close"/></button>
          </div>
          {props.children}
        </div>
      </div>
      {props.thumbnails}
    </div>
  </Modal>;
}

function FilmstripImage(props: {source: Source; entry: Entry}) {
  const {url} = createMediaUrl(() => mediaRequest(props.source,props.entry,true) ?? mediaRequest(props.source,props.entry));
  return <img alt="" width="48" height="36" loading="lazy" src={url()}/>;
}

function TextPane(props: Parameters<typeof Modal>[0]) {
  let pane!: HTMLElement;
  onSettled(() => {
    if (!pane.contains(document.activeElement)) pane.focus({preventScroll:true});
  });
  return <section ref={pane} class={css.textPane} data-file-text-pane="" aria-label={props.title} tabindex="-1"
    onKeyDown={event => props.keys?.(event)}>
    <div class={css.dialogTitle}>
      <h2 title={props.title}>{props.title}</h2>
      {props.actions}
      <button type="button" class="icon" aria-label="閉じる" title="閉じる"
        onClick={() => props.close()}><Glyph name="close"/></button>
    </div>
    {props.children}
  </section>;
}

export function FileViewer(props: {
  bindClose?: (close:(()=>boolean)|undefined)=>void;
  item: Entry; files: Entry[]; source: Source; write: boolean; close: () => void; select: (item: Entry) => void;
  registerGuard: ScreenProps['registerGuard']; refresh: () => void; online:boolean;
}) {
  const media = createMemo(() => props.files.filter(item => ['image', 'video', 'audio'].includes(group(item))));
  const index = createMemo(() => media().indexOf(props.item));
  const task = operations();
  const downloads = useDownloads();
  const saveOriginal = () => downloads.start({ source: props.source, items: [props.item] });
  const previewUrl = createMediaUrl(() => ['image','audio','video'].includes(group(props.item))
    ? mediaRequest(props.source, props.item) : undefined);
  const asset = createMemo((): Asset | undefined => {
    const kind = group(props.item);
    if (kind !== 'image' && kind !== 'video' && kind !== 'audio') return;
    return { kind, title: props.item.name, original: saveOriginal, url: previewUrl.url() ?? '' };
  });
  const [original, setOriginal] = createSignal<TextFile>();
  const [draft, setDraft] = createSignal('');
  const [editing, setEditing] = createSignal(false);
  const [uploading,setUploading] = createSignal(false);
  const [askDirty,setAskDirty] = createSignal(false);
  const [escape,setEscape] = createSignal(false);
  const changed = createMemo(() => editing() && draft() !== original()?.content);
  let closing = false;
  const dirty = () => !closing && (changed() || askDirty() || uploading());
  const allow = createDraftGuard(fn => props.registerGuard(fn), dirty);
  let saved = false;
  const close = () => {
    if (task.busy() || uploading() || !allow()) return false;
    closing = true;
    props.close();
    if (saved) props.refresh();
    return true;
  };
  onSettled(()=>{
    props.bindClose?.(close);
    return ()=>props.bindClose?.(undefined);
  });
  // Two Escape presses close the editor, however far apart they are. The
  // first press only arms; any other key or a pointer
  // press disarms, so a later single Escape never closes by surprise.
  // armOnly is for an Escape that already did a job inside the editor
  // (closing completion or the search panel): it counts as the first press.
  function escapeKey(armOnly = false) {
    if (escape() && !armOnly) { setEscape(false); close(); }
    else setEscape(true);
  }
  onSettled(() => {
    // Focus can sit outside the pane (sidebar, header) while editing; the
    // pane and editor handlers never see those keys, so count them here.
    // Anything that owns Escape itself (a dialog, a text field, the memo
    // pad) is left alone, as is an Escape another handler already used.
    const key = (event: KeyboardEvent) => {
      if (!editing() || event.isComposing || event.keyCode === 229) return;
      if (event.key !== 'Escape') {
        if (!['Shift','Control','Alt','Meta'].includes(event.key)) setEscape(false);
        return;
      }
      if (event.defaultPrevented || event.repeat) return;
      const target = event.target;
      if (target instanceof Element && target.closest(
        '[data-file-text-pane],dialog[open],input,textarea,select,[contenteditable],[data-memo-pad]')) return;
      event.preventDefault();
      escapeKey();
    };
    const pointer = () => setEscape(false);
    window.addEventListener('keydown', key);
    window.addEventListener('pointerdown', pointer);
    return () => {
      window.removeEventListener('keydown', key);
      window.removeEventListener('pointerdown', pointer);
    };
  });
  const [preview,setPreview] = createSignal<{content?:string;type:string;truncated?:boolean;reason?:string}>();
  const editable = createMemo(() => props.write && canEditText(props.source, original()));
  // Permission can arrive after the content (grant recheck, tab switch).
  // An untouched draft then enters editing instead of staying a reader
  // with no way in until the file is reopened.
  createEffect(() => editable() && !!original() && !editing() && draft() === original()!.content,
    ready => { if (ready) setEditing(true); });
  const load = () => task.createOperation(async signal => {
    const text = await readText(props.source, props.item, signal);
    setOriginal(text);
    setDraft(text.content);
    setEditing(props.write && canEditText(props.source,text));
  });
  const save = () => task.createOperation(async signal => {
    const base = original();
    if (!base || !changed() || !editable() || uploading()) return;
    const content = draft();
    const result = await saveText(props.source, props.item, base, content, signal);
    saved = true;
    if (result.etag) setOriginal({...base,content,etag:result.etag});
    else {
      const latest = await readText(props.source,props.item,signal);
      if (latest.content !== content) throw new Error('保存後に別の変更がありました。');
      setOriginal(latest);
    }
    return '保存しました。';
  });
  onSettled(() => {
    if (asset()) return;
    const kind = group(props.item);
    if (kind === 'text') void load();
    else if (props.source.kind === 'user' || props.source.kind === 'host' || props.source.kind === 'root')
      void task.createOperation(async signal => {
        setPreview(await checkedApi(endpoint(props.source,'preview',props.item.path),{signal}));
      });
    else if (kind !== 'archive') void load();
  });
  const Frame = untrack(() => group(props.item)) === 'text' ? TextPane : Modal;
  return <Show when={asset()} fallback={
    <Frame large title={props.item.name} close={close} keys={event => {
      if (!editing()) {
        if (event.key === 'Escape' && !event.defaultPrevented && !event.isComposing && event.keyCode !== 229 && !event.repeat) {
          event.preventDefault();
          close();
        }
        return;
      }
      if (event.key === 'Escape' && event.defaultPrevented && !event.isComposing &&
          event.keyCode !== 229 && !event.repeat) {
        // Completion or the search panel consumed this Escape; it still
        // counts as the first of the two presses.
        escapeKey(true);
      } else if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229 || event.repeat) {
        if (event.key !== 'Escape' && !['Shift','Control','Alt','Meta'].includes(event.key)) setEscape(false);
        if (event.key === 'Escape' && !event.isComposing && event.keyCode !== 229) event.preventDefault();
      } else {
        event.preventDefault();
        escapeKey();
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's' && !event.isComposing &&
          event.keyCode !== 229 && !event.defaultPrevented) {
        event.preventDefault();
        if (!event.repeat) void save();
      }
    }} actions={
      <div class={css.fileActions}>
        <small>{size(props.item.size)}　{when(props.item.modified)}</small>
        <Show when={changed()}><small role="status">未保存</small></Show>
        <span class={css.spacer}/>
        <button onClick={saveOriginal} class={css.link}>
          <Glyph name="download"/>ダウンロード
        </button>
        <Show when={original() && editable()}>
          <Show when={editing()} fallback={<button class="outline" onClick={() => setEditing(true)}><Glyph name="edit"/>編集</button>}>
            <button class="primary" disabled={!changed() || task.busy() || uploading()} onClick={() => void save()}>変更を保存</button>
          </Show>
        </Show>
      </div>}>
      <Feedback state={task}/>
      <Show when={!original() && preview()?.content != null}>
        <pre class={css.reader}>{preview()?.content}</pre>
        <Show when={preview()?.truncated}><p class={css.feedback}>先頭の一部を表示中です。</p></Show>
      </Show>
      <Show when={!original() && !task.busy() && preview()?.content == null}>
        <div class={css.empty}>
          <Glyph name={group(props.item)} size={38}/>
          <button class="outline" onClick={() => void load()}>本文を読み込む</button>
        </div>
      </Show>
      <Show when={original()}>
        <Show when={editing()} fallback={<pre class={css.reader}>{original()?.content || '空のファイルです。'}</pre>}>
          <Loading fallback={<p role="status">エディタを読み込み中…</p>}>
            <FileEditor initial={draft()} name={props.item.name} path={props.item.path} source={props.source} escape={escapeKey}
              online={props.online} busy={task.busy() || !editable()} change={setDraft} upload={setUploading} askDirty={setAskDirty}/>
          </Loading>
        </Show>
      </Show>
    </Frame>
  }>{current =>
    <Viewer asset={current()} index={index()} count={media().length} close={props.close} neighboring={[]}
      warning={previewUrl.failed() ? 'プレビューを読み込めませんでした。' : task.error()} retryMedia={previewUrl.retry}
      jump={next => { const item = media()[next]; if (item) props.select(item); }}
      thumbnails={<Show when={media().length > 1 && current().kind === 'image'}>
        <div class={css.filmstrip} aria-label="画像一覧">
          <For each={media().slice(Math.max(0,index()-6),index()+7)}>{entry =>
            <Show when={group(entry) === 'image'}><button title={entry.name} aria-label={entry.name + ' を表示'}
              aria-pressed={entry === props.item ? 'true' : 'false'} onClick={() => props.select(entry)}>
              <FilmstripImage source={props.source} entry={entry}/>
            </button></Show>}
          </For>
        </div>
      </Show>}>
      <p>{props.item.name}</p><small>{size(props.item.size)}　{when(props.item.modified)}</small>
    </Viewer>}
  </Show>;
}
