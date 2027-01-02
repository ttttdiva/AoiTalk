import { createEffect, createSignal, For, onCleanup, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { Glyph } from './Glyph';
import { WORK_LIMIT, workBlob, type Work } from './life';
import { photoIds, readPhoto, removePhoto, savePhoto } from './mediaStore';
import style from './Media.module.css';
import room from './room.module.css';

const titles = { share: '一緒に見る・聴く', works: 'ヒメの作品', album: '部屋のアルバム' };
type Props = {
  owner: string;
  mode: keyof typeof titles;
  works: readonly Work[];
  removeWork: (id: string) => void;
  capture: () => Promise<Blob>;
  point: (clientX: number, clientY: number) => void;
  close: () => void;
  /** What is open right now, or an empty string. */
  viewing?: (kind: Clip['kind'] | '') => void;
};
type Clip = {
  id: string;
  title: string;
  kind: 'image' | 'video' | 'audio' | 'screen';
  url: string;
  stream?: MediaStream;
  download?: string;
};

function stop(stream?: MediaStream) {
  stream?.getTracks().forEach(track => track.stop());
}

function photoTitle(id: string) {
  return new Date(Number(id.split('-')[0])).toLocaleString('ja-JP');
}

/** Runs once, when the element first comes on screen: a full shelf is not drawn all at once. */
function whenSeen(element: Element, run: () => void) {
  if (typeof IntersectionObserver !== 'function') return () => {};
  const observer = new IntersectionObserver(entries => {
    if (!entries.some(entry => entry.isIntersecting)) return;
    observer.disconnect();
    run();
  });
  observer.observe(element);
  return () => observer.disconnect();
}

function DrawnArt(props: { work: Work }) {
  const work = untrack(() => props.work);
  let frame!: HTMLSpanElement;
  const [url, setUrl] = createSignal('');
  onSettled(() => {
    let made = '';
    const leave = whenSeen(frame, () => setUrl(made = URL.createObjectURL(workBlob(work))));
    return () => { leave(); if (made) URL.revokeObjectURL(made); };
  });
  return <span class={style.sleeve} ref={frame} aria-hidden="true">
    <Show when={url()}><img alt="" draggable="false" src={url()}/></Show>
  </span>;
}

/** A small picture of a work: the drawing itself, or a record sleeve in the colours of the piece. */
function WorkArt(props: { work: Work }) {
  const hue = () => props.work.seed % 360;
  // Only a drawing is made here: composing a song just to show its sleeve would be slow.
  return <Show when={props.work.kind === 'music'} fallback={<DrawnArt work={props.work}/>}>
    <span class={style.sleeve} aria-hidden="true"
      style={{ background: `linear-gradient(135deg,hsl(${hue()} 52% 42%),hsl(${(hue() + 60) % 360} 58% 66%))` }}><Glyph name="music"/></span>
  </Show>;
}

/** Photos are full size on disk. One is read only while its place in the album is on screen, and kept small. */
function PhotoArt(props: { owner: string; id: string }) {
  let canvas!: HTMLCanvasElement;
  onSettled(() => {
    if (typeof createImageBitmap !== 'function') return;
    let gone = false;
    const leave = whenSeen(canvas, () => {
      void readPhoto(props.owner, props.id).then(blob => createImageBitmap(blob, { resizeWidth: 300, resizeQuality: 'medium' })).then(image => {
        if (!gone) {
          canvas.width = image.width;
          canvas.height = image.height;
          canvas.getContext('2d')?.drawImage(image, 0, 0);
        }
        image.close();
      }).catch(() => { /* Opening it reports what is wrong. */ });
    });
    return () => { gone = true; leave(); };
  });
  return <canvas class={style.art} ref={canvas} width="3" height="2" aria-hidden="true"/>;
}

export function Media(props: Props) {
  return <Show keyed when={props.owner && JSON.stringify([props.owner, props.mode])}>
    {_key => <Panel {...props}/>}
  </Show>;
}

function Panel(props: Props) {
  const [clip, setClip] = createSignal<Clip>();
  const [photos, setPhotos] = createSignal<string[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  // Snapshot the owner for all asynchronous writes. Media remounts this panel on account change.
  const owner = untrack(() => props.owner);
  let body!: HTMLDivElement;
  let input!: HTMLInputElement;
  let close!: HTMLButtonElement;
  let disposed = false;
  let sequence = 0;
  let active: Clip | undefined;

  function replace(next?: Clip) {
    if (active?.url) URL.revokeObjectURL(active.url);
    stop(active?.stream);
    active = next;
    setClip(next);
    if (props.mode === 'share') props.viewing?.(next?.kind ?? '');
    setError('');
    if (next) body.scrollTop = 0;
  }

  function clear() {
    sequence++;
    replace();
    setBusy(false);
  }

  async function shareScreen() {
    clear();
    const ticket = sequence;
    setBusy(true);
    try {
      const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      if (disposed || ticket !== sequence) return stop(stream);
      const track = stream.getVideoTracks()[0];
      if (!track || track.readyState === 'ended') {
        stop(stream);
        setError('共有できる画面がありません。');
        return;
      }
      track.addEventListener('ended', () => {
        if (active?.stream === stream) clear();
      }, { once: true });
      replace({ id: 'screen', title: '画面を共有中', url: '', kind: 'screen', stream });
    } catch {
      if (!disposed && ticket === sequence) setError('画面共有を開始できませんでした。共有する画面とブラウザの許可を確認してください。');
    } finally {
      if (!disposed && ticket === sequence) setBusy(false);
    }
  }

  function openFile(file: File) {
    clear();
    const kind = /^image\/(png|jpe?g|webp|gif|avif|bmp)$/.test(file.type) ? 'image'
      : /^video\/(mp4|webm|ogg|quicktime)$/.test(file.type) ? 'video'
      : /^audio\/(mpeg|mp4|wav|x-wav|webm|ogg|flac|aac|x-m4a)$/.test(file.type) ? 'audio' : undefined;
    if (!kind) return setError('この形式には対応していません。別の写真、動画、音楽を選んでください。');
    replace({ id: 'file', title: file.name, kind, url: URL.createObjectURL(file) });
  }

  async function updateAlbum(action: 'list' | 'capture' | 'read' | 'remove', id = '') {
    if (busy()) return;
    setBusy(true);
    setError('');
    try {
      if (action === 'list') {
        const ids = await photoIds(owner);
        if (!disposed) setPhotos(ids);
      } else if (action === 'remove') {
        await removePhoto(owner, id);
        if (disposed) return;
        if (active?.id === id) replace();
        setPhotos(ids => ids.filter(key => key !== id));
      } else {
        const blob = action === 'capture' ? await props.capture() : await readPhoto(owner, id);
        if (disposed) return;
        if (action === 'capture') {
          id = await savePhoto(owner, blob);
          if (disposed) return;
          setPhotos(ids => [id, ...ids]);
        }
        replace({ kind: 'image', id, title: photoTitle(id), url: URL.createObjectURL(blob),
          download: 'hime-' + id.split('-')[0] + '.' + blob.type.split('/')[1] });
      }
    } catch {
      if (!disposed) setError(action === 'capture' ? '写真を保存できませんでした。ブラウザの保存設定と空き容量を確認してください。'
        : '写真にアクセスできません。アルバムを開き直してください。');
    } finally {
      if (!disposed) setBusy(false);
    }
  }

  function viewWork(work: Work) {
    const music = work.kind === 'music';
    replace({ id: work.id, title: work.title, kind: music ? 'audio' : 'image',
      url: URL.createObjectURL(workBlob(work)), download: work.title + (music ? '.wav' : '.svg') });
  }

  function discard(item: Clip) {
    if (!window.confirm('「' + item.title + '」を削除しますか？ 元に戻せません。')) return;
    if (props.mode === 'album') void updateAlbum('remove', item.id);
    else props.removeWork(item.id);
  }

  createEffect(() => props.works, works => {
    if (props.mode === 'works' && active && !works.some(w => w.id === active?.id)) replace();
  });

  onSettled(() => {
    const trigger = document.activeElement;
    close.focus({ preventScroll: true });
    if (props.mode === 'album') void updateAlbum('list');
    window.addEventListener('pagehide', clear);
    return () => {
      window.removeEventListener('pagehide', clear);
      if ((document.activeElement === close || document.activeElement === document.body) &&
          trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  });
  onCleanup(() => {
    disposed = true;
    stop(active?.stream);
    if (active?.url) URL.revokeObjectURL(active.url);
    active = undefined;
  });

  return <aside class={[room.side, style.panel]} aria-label={titles[props.mode]} onKeyDown={e => {
    if (e.key === 'Escape' && !e.isComposing && !document.fullscreenElement) {
      e.stopPropagation();
      props.close();
    }
  }}>
    <header>
      <Glyph name={props.mode === 'share' ? 'screen' : props.mode === 'works' ? 'palette' : 'camera'}/>
      <strong>{titles[props.mode]}</strong>
      <button ref={close} class="icon" aria-label="メディアを閉じる" onClick={() => props.close()}><Icon name="close"/></button>
    </header>
    <div class={style.body} ref={body}>
      <Show when={props.mode === 'share'}>
        <div class={style.actions}>
          <input hidden ref={input} type="file" accept="image/*,video/*,audio/*" aria-label="一緒に楽しむファイル"
            onChange={e => {
              const file = e.currentTarget.files?.[0];
              e.currentTarget.value = '';
              if (file) openFile(file);
            }}/>
          <button class="primary" onClick={() => input.click()}><Glyph name="music"/>写真・動画・音楽</button>
          <Show when={typeof navigator.mediaDevices?.getDisplayMedia === 'function'}
            fallback={<small>画面共有はこの環境では利用できません。</small>}>
            <Show when={clip()?.stream || busy()} fallback={
              <button class="outline" onClick={() => void shareScreen()}><Glyph name="screen"/>画面を共有</button>
            }>
              <button class="outline" onClick={clear}>共有を停止</button>
            </Show>
          </Show>
        </div>
      </Show>
      <Show when={props.mode === 'album'}>
        <button class="primary" disabled={busy()} onClick={() => void updateAlbum('capture')}><Glyph name="camera"/>部屋を撮影</button>
      </Show>
      <Show when={props.mode === 'works' && props.works.length >= WORK_LIMIT}>
        <p role="status">保存上限の{WORK_LIMIT}件に達しました。</p>
      </Show>
      <Show when={error()}>{message => <p role="alert">{message()}</p>}</Show>
      <Show keyed when={clip()} fallback={<div class={style.empty}>
        <Glyph name={props.mode === 'share' ? 'screen' : props.mode === 'works' ? 'palette' : 'camera'}/>
      </div>}>{item => <div class={style.shown}>
        <Viewer item={item} point={props.point} failed={() => {
          if (active !== item) return;
          replace();
          setError('再生できません。このブラウザで利用できる形式を確認してください。');
        }}/>
        <div class={style.actions}>
          <Show when={item.download} fallback={
            <Show when={!item.stream}><button class="outline" onClick={clear}>再生を終了</button></Show>
          }>
            <a class={style.save} href={item.url} download={item.download}>ダウンロード</a>
            <button class={style.delete} disabled={busy()} onClick={() => discard(item)}><Icon name="remove"/>削除</button>
          </Show>
        </div>
      </div>}</Show>
      <Show when={props.mode === 'album'}>
        <div class={style.list}>
          <For each={photos()} fallback={<p>{busy() ? '読み込み中…' : '写真はまだありません。'}</p>}>
            {id => <button disabled={busy()} aria-pressed={clip()?.id === id ? 'true' : 'false'} onClick={() => void updateAlbum('read', id)}>
              <PhotoArt owner={owner} id={id}/><span>{photoTitle(id)}</span>
            </button>}
          </For>
        </div>
      </Show>
      <Show when={props.mode === 'works'}>
        <div class={style.list}>
          <For each={props.works} keyed={row => row.id} fallback={<p>作品なし</p>}>
            {work => <button aria-pressed={clip()?.id === work().id ? 'true' : 'false'} onClick={() => viewWork(work())}>
              <WorkArt work={work()}/><span>{work().title}</span>
              <time aria-hidden="true" title={new Date(work().createdAt).toLocaleString('ja-JP')}>
                {new Date(work().createdAt).toLocaleDateString('ja-JP', { month: 'numeric', day: 'numeric' })}
              </time>
            </button>}
          </For>
        </div>
      </Show>
    </div>
  </aside>;
}

function Viewer(props: { item: Clip; point: Props['point']; failed: () => void }) {
  const [mark, setMark] = createSignal<{ x: number; y: number }>();
  let frame!: HTMLDivElement;
  let player: HTMLMediaElement | undefined;
  const clip = untrack(() => props.item);
  onSettled(() => {
    if (!player) return;
    const media = player;
    if (clip.stream) {
      media.muted = true;
      media.srcObject = clip.stream;
      void media.play().catch(() => props.failed());
    }
    return () => {
      media.pause();
      media.srcObject = null;
      media.removeAttribute('src');
      media.load();
    };
  });

  function aim(x: number, y: number) {
    const bounds = frame.getBoundingClientRect();
    const target = { x: Math.min(1, Math.max(0, x)), y: Math.min(1, Math.max(0, y)) };
    setMark(target);
    props.point(bounds.left + target.x * bounds.width, bounds.top + target.y * bounds.height);
  }

  return <>
    <strong class={style.title}>{clip.title}</strong>
    <Show when={clip.kind !== 'audio'} fallback={
      <audio aria-label={clip.title} ref={node => { player = node; }} controls src={clip.url}
        onError={() => props.failed()}/>
    }>
      <div class={style.frame} ref={frame}>
        <Show when={clip.kind === 'image'} fallback={
          <video aria-label={clip.title} ref={node => { player = node; }} controls={!clip.stream} playsinline
            src={clip.url || undefined} onError={() => props.failed()}/>
        }>
          <img alt={clip.title} draggable="false" src={clip.url} onError={() => props.failed()}/>
        </Show>
        <button class={style.aim} data-video={clip.kind === 'video' ? 'true' : undefined}
          aria-label="ヒメと見る位置を指す" onClick={e => {
            const bounds = frame.getBoundingClientRect();
            if (!e.detail || !bounds.width || !bounds.height) return aim(mark()?.x ?? 0.5, mark()?.y ?? 0.5);
            aim((e.clientX - bounds.left) / bounds.width, (e.clientY - bounds.top) / bounds.height);
          }} onKeyDown={e => {
            const { x, y } = mark() ?? { x: 0.5, y: 0.5 };
            switch (e.key) {
              case 'ArrowUp': aim(x, y - .05); break;
              case 'ArrowDown': aim(x, y + .05); break;
              case 'ArrowLeft': aim(x - .05, y); break;
              case 'ArrowRight': aim(x + .05, y); break;
              default: return;
            }
            e.preventDefault();
            e.stopPropagation();
          }}/>
        <Show when={mark()}>{p => <span aria-hidden="true" class={style.mark}
          style={{ left: p().x * 100 + '%', top: p().y * 100 + '%' }}/> }
        </Show>
      </div>
    </Show>
  </>;
}
