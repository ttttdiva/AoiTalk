import type { JSX } from '@solidjs/web';
import { createContext, useContext, createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { useFeedback } from '../../shell/copyFeedback';
import { ApiError, message } from '../../platform';
import { Glyph, Modal } from './Controls';
import { join, list, segment, size, type Location } from './locations';
import { pickedFiles } from './uploadSelection';
import { followRowIndex, followScrollTop, rowInFollowZone } from './uploadFollow';
import { uploadFile, uploadPhoto, type Upload } from './mutations';
import { createSpeedMeter, remainingLabel } from './transferSpeed';
import css from './files.module.css';

type Job = {
  items: File[] | ((signal: AbortSignal) => Promise<Upload[]>);
  folder?: boolean;
  target: Location | string;
};
type Status = 'スキップ' | '待機中' | '送信中' | '完了' | '登録済み' | '失敗' | '中断';
type Row = { item: Upload; status: Status; detail: string; bytes: number };

export function UploadButton(props: {
  upload: (files: File[], folder: boolean) => void; disabled: boolean; photo?: boolean; folder?: boolean; compact?:boolean;
}) {
  let input!: HTMLInputElement;
  onSettled(() => {
    if (props.folder) input.setAttribute('webkitdirectory', '');
  });
  return <>
    <button title={props.folder?'フォルダを送信':'アップロード'} aria-label={props.folder?'フォルダを送信':'アップロード'}
      class={props.compact?'icon':props.folder ? 'outline' : 'primary'} disabled={props.disabled} type="button" onClick={() => input.click()}>
      <Glyph name={props.folder ? 'folderUpload' : 'upload'}/>{!props.compact && (props.folder ? 'フォルダを送信' : 'アップロード')}
    </button>
    <input ref={input} type="file" aria-label={props.folder ? 'フォルダを選択' : 'ファイルを選択'} hidden
      multiple accept={props.photo ? 'image/*,video/mp4' : undefined}
      onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        event.currentTarget.value = '';
        if (files.length || props.folder) props.upload(files, !!props.folder);
      }}/>
  </>;
}

type Listener = (target: Job['target']) => void;
const Transfers = createContext<{
  busy: () => boolean;
  start: (job: Job) => void;
  listeners: Set<Listener>;
}>();

// Keep the transfer and its original destination alive across route changes.
export function UploadProvider(props: { children: JSX.Element }) {
  const [job, setJob] = createSignal<Job>();
  const listeners = new Set<Listener>();
  const transfers = {
    busy: () => !!job(),
    start: (next: Job) => setJob(current => current ?? next),
    listeners,
  };
  return <Transfers value={transfers}>
    {props.children}
    <Show when={job()} keyed>{current =>
      <Uploads job={current} close={() => {
        setJob(undefined);
        for (const refresh of listeners) refresh(current.target);
      }}/>
    }</Show>
  </Transfers>;
}

export function useUploads(refresh: Listener) {
  const transfers = useContext(Transfers)!;
  onSettled(() => {
    transfers.listeners.add(refresh);
    return () => { transfers.listeners.delete(refresh); };
  });
  return transfers;
}

async function findConflicts(target: Location, items: Upload[], signal: AbortSignal) {
  const folders = new Map<string, Map<string, boolean>>();
  const conflicts = new Set<Upload>();
  for (const item of items) {
    const parts = (item.relative || item.file.name).split('/').map(segment);
    let path = target.path;
    for (const [index, name] of parts.entries()) {
      let entries = folders.get(path);
      if (!entries) {
        const folder = await list({ source: target.source, path }, signal, undefined, true);
        entries = new Map(folder.entries.map(entry => [entry.name, entry.directory]));
        folders.set(path, entries);
      }
      if (index === parts.length - 1) {
        if (entries.get(name) === false) conflicts.add(item);
      } else {
        if (!entries.has(name)) break;
        if (!entries.get(name)) {
          throw new ApiError(409, '同名のファイルがあるため、フォルダ「' + name + '」を作成できません。');
        }
        path = join(path, name);
      }
    }
  }
  return conflicts;
}

function complete(row: Row) {
  return row.status === '完了' || row.status === '登録済み' || row.status === 'スキップ';
}

function transferredBytes(rows: Row[]) {
  return rows.reduce((sum, row) => sum + (complete(row)
    ? row.item.file.size
    : Math.min(row.bytes, row.item.file.size)), 0);
}

function StatusIcon(props: { status: Status }) {
  return <span class={css.uploadIcon} data-status={props.status} aria-hidden="true">
    {props.status === '完了' || props.status === '登録済み'
      ? <svg class={css.uploadCheck} viewBox="0 0 24 24" fill="none">
          <circle cx="12" cy="12" r="10"/>
          <path d="M8 12.6l2.7 2.7L16.2 9.6"/>
        </svg>
      : props.status === '送信中'
        ? <span class={css.uploadSpinner}/>
        : props.status === '失敗' || props.status === '中断'
          ? <span class={css.uploadMark}>!</span>
          : props.status === 'スキップ'
            ? <span class={css.uploadMark}>–</span>
            : <span class={css.uploadWaitDot}/>}
  </span>;
}

function Uploads(props: {
  job: Job; close: () => void;
}) {
  const [rows, setRows] = createSignal<Row[]>([]);
  const [hidden, setHidden] = createSignal(false);
  const [running, setRunning] = createSignal(true);
  const [error, setError] = createSignal('');
  const done = createMemo(() => rows().filter(complete).length);
  const totalBytes = createMemo(() => rows().reduce((sum, row) => sum + row.item.file.size, 0));
  const transferred = createMemo(() => transferredBytes(rows()));
  const percent = createMemo(() => {
    if (!rows().length) return 0;
    if (!totalBytes()) return Math.round(done() / rows().length * 100);
    return Math.min(100, Math.floor(transferred() / totalBytes() * 100));
  });
  const [finished, setFinished] = createSignal(false);
  const meter = createSpeedMeter(transferred, running);
  const [decision, setDecision] = createSignal<{ items: Upload[]; conflicts: Set<Upload> }>();
  const [discard, setDiscard] = createSignal(false);
  let active: AbortController | undefined;
  let disposed = false;

  function update(item: Upload, patch: Partial<Row>) {
    if (!disposed) setRows(previous => previous.map(row => row.item === item ? { ...row, ...patch } : row));
  }

  // Keep the row being sent in view so the spinner, row bar and completion
  // check are seen instead of happening below the fold. Scrolling away by
  // hand pauses the follow; scrolling back to the sending row resumes it.
  let listEl!: HTMLDivElement;
  let following = true;
  let programmatic = false;
  let settleTimer: number | undefined;
  const followIndex = createMemo(() => followRowIndex(rows().map(row => row.status)));

  function followedRow() {
    const index = followIndex();
    if (!listEl?.isConnected || index < 0) return undefined;
    return listEl.children[index] as HTMLElement | undefined;
  }

  function scrollToFollowed() {
    const row = followedRow();
    if (disposed || !row) return;
    const top = followScrollTop(row.offsetTop, listEl.clientHeight, listEl.scrollHeight);
    if (Math.abs(top - listEl.scrollTop) < 4) return;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const far = Math.abs(top - listEl.scrollTop) > listEl.clientHeight * 1.5;
    programmatic = !(reduced || far);
    listEl.scrollTo({ top, behavior: reduced || far ? 'auto' : 'smooth' });
  }

  function onListScroll() {
    if (!listEl?.isConnected) return;
    if (programmatic) {
      // Our own smooth scroll: wait for it to settle before judging
      // whether the user is still following.
      window.clearTimeout(settleTimer);
      settleTimer = window.setTimeout(() => { programmatic = false; }, 140);
      return;
    }
    const row = followedRow();
    if (row) {
      following = rowInFollowZone(row.offsetTop, row.offsetHeight,
        listEl.scrollTop, listEl.clientHeight);
    }
  }

  function onManualScroll() {
    programmatic = false;
    window.clearTimeout(settleTimer);
  }

  createEffect(
    () => ({ index: followIndex(), hidden: hidden() }),
    state => {
      if (following && !state.hidden) requestAnimationFrame(scrollToFollowed);
    },
  );

  async function send(items: Upload[], approved?: Set<Upload>) {
    if (active) return;
    const controller = new AbortController();
    active = controller;
    setRunning(true);
    setFinished(false);
    const target = props.job.target;
    setError('');
    setDecision(undefined);
    setDiscard(false);
    if (!approved && typeof target !== 'string' && target.source.kind !== 'storage') {
      try {
        const conflicts = await findConflicts(target, items, controller.signal);
        controller.signal.throwIfAborted();
        if (conflicts.size) {
          active = undefined;
          setDecision({ items, conflicts });
          setRunning(false);
          return;
        }
      } catch (reason) {
        active = undefined;
        if (!disposed) {
          setError(controller.signal.aborted ? '転送を中断しました。' : message(reason));
          setRunning(false);
        }
        return;
      }
    }
    let succeeded = true;
    meter.reset();
    for (const item of items) {
      if (disposed || controller.signal.aborted) break;
      update(item, { status: '送信中', detail: '' });
      try {
        if (typeof target === 'string') {
          const result = await uploadPhoto(target, item.file, controller.signal,
            bytes => update(item, { bytes }));
          update(item, { status: result.duplicate ? '登録済み' : '完了' });
        } else {
          await uploadFile(target, item, controller.signal, approved?.has(item) ?? false,
            bytes => update(item, { bytes }));
          update(item, { status: '完了' });
        }
      } catch (reason) {
        succeeded = false;
        update(item, controller.signal.aborted
          ? { status: '中断', detail: '転送結果不明' }
          : { status: '失敗', detail: message(reason) });
      }
    }
    active = undefined;
    if (disposed) return;
    if (succeeded && !controller.signal.aborted) {
      // Hold briefly so the final check and 100% are actually seen;
      // 一覧に戻る still closes immediately during the hold.
      meter.tick();
      setFinished(true);
      setRunning(false);
      window.setTimeout(() => { if (!disposed) props.close(); }, 600);
    } else setRunning(false);
  }

  function close() {
    if (active) return;
    const pending = rows().filter(row => !complete(row));
    if (pending.length && !decision() && !discard()) {
      setDiscard(true);
      return;
    }
    setDiscard(false);
    props.close();
  }

  async function prepare() {
    const controller = new AbortController();
    active = controller;
    try {
      const { items: selection, folder, target } = props.job;
      const items = typeof selection === 'function'
        ? await selection(controller.signal)
        : pickedFiles(selection, !!folder);
      controller.signal.throwIfAborted();
      if (typeof target !== 'string' && target.source.kind === 'storage' && items.some(item => item.relative?.includes('/'))) {
        throw new ApiError(400, 'このストレージにはフォルダを送信できません。');
      }
      setRows(items.map(item => ({ item, status: '待機中', detail: '', bytes: 0 })));
      active = undefined;
      void send(items);
    } catch (reason) {
      active = undefined;
      if (!disposed) {
        setError(controller.signal.aborted ? '転送を中断しました。' : message(reason));
        setRunning(false);
      }
    }
  }

  onSettled(() => {
    const warn = (event: BeforeUnloadEvent) => { if (active) event.preventDefault(); };
    window.addEventListener('beforeunload', warn);
    const timer = window.setInterval(meter.tick, 250);
    void prepare();
    return () => {
      disposed = true;
      window.clearInterval(timer);
      window.clearTimeout(settleTimer);
      active?.abort();
      window.removeEventListener('beforeunload', warn);
    };
  });
  useFeedback(() => hidden() && {
    text: (decision() ? '上書きの確認待ち' : finished() ? 'アップロード完了' : running() ? 'アップロード中' : '未完了のアップロード') +
      ` ${done()} / ${rows().length} 件` + (rows().length ? `（${percent()}%）` : ''),
    persist: true, busy: running(), actions: [{ label: '開く', run: () => setHidden(false) }],
  });
  return <Show when={!hidden()}>
    <Modal title="アップロード" close={() => { if (active) setHidden(true); else if (discard()) setDiscard(false); else if (!running()) void close(); }}>
    <Show when={decision()} keyed fallback={<>
    <div class={css.uploadSummary} role="status">
      <Show when={rows().length} fallback={running() &&
        <span class={css.uploadPreparing}><span class={css.uploadSpinner} aria-hidden="true"/>ファイルを確認中…</span>}>
        <div class={css.uploadSummaryTop}>
          <strong class={css.uploadPercent}>{percent()}<small>%</small></strong>
          <div class={css.uploadSummaryMeta}>
            <span>{done()} / {rows().length} 件</span>
            <span>{size(transferred())} / {size(totalBytes())}</span>
          </div>
          <svg class={css.uploadSpark} viewBox="0 0 96 28" preserveAspectRatio="none" aria-hidden="true">
            <polygon points={`0,28 ${meter.sparkPoints()} 96,28`}/>
            <polyline points={meter.sparkPoints()}/>
          </svg>
          <div class={css.uploadSpeed}>
            <small>転送速度</small>
            <strong>{finished() ? 'アップロード完了'
              : running() ? (meter.speed() >= 1 ? `${size(meter.speed())}/s` : '計測中…')
              : '—'}</strong>
            <small>{running() && meter.speed() >= 8192 && transferred() < totalBytes()
              ? remainingLabel((totalBytes() - transferred()) / meter.speed()) : ''}</small>
          </div>
        </div>
        <div class={css.uploadTrack} role="progressbar" aria-label="アップロード進捗"
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent()}>
          <div class={css.uploadFill} data-running={running() && !finished() ? 'true' : 'false'}
            style={{ width: `${percent()}%` }}/>
        </div>
      </Show>
    </div>
    <div class={css.uploads} ref={listEl} tabindex={0} aria-label="アップロード一覧"
      onScroll={onListScroll} onWheel={onManualScroll} onTouchMove={onManualScroll}>
      <For each={rows()} keyed={row => row.item}>{row =>
        <div class={css.uploadRow} data-status={row().status}>
          <StatusIcon status={row().status}/>
          <span class={css.uploadName}>
            <span>{row().item.relative || row().item.file.name}</span>
            <span class={css.uploadRowTrack} aria-hidden="true">
              <span class={css.uploadRowFill}
                data-indeterminate={row().status === '送信中' && !row().bytes ? 'true' : 'false'}
                style={{ width: `${complete(row()) ? 100
                  : row().item.file.size ? Math.min(100, row().bytes / row().item.file.size * 100) : 0}%` }}/>
            </span>
          </span>
          <small class={css.uploadSize}>{row().bytes > 0 && row().status === '送信中' ? `${size(row().bytes)} / ` : ''}{size(row().item.file.size)}</small>
          <span class={css.uploadStatus} data-status={row().status}>{row().status}</span>
          <Show when={row().detail}><p role="alert">{row().detail}</p></Show>
        </div>}
      </For>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={discard()} fallback={
    <div class={css.buttons}>
      <Show when={running()} fallback={<>
        <Show when={done() < rows().length}>
          <button class="outline" onClick={() => void send(rows().filter(row =>
            !complete(row)).map(row => row.item))}>未完了を再試行</button>
        </Show>
        <button class="primary" onClick={() => void close()}>一覧に戻る</button>
      </>}>
        <button class="outline" onClick={() => active?.abort()}>転送を中断</button>
      </Show>
    </div>
    }>
      <p>未完了の転送を取り消しますか？ 完了したファイルは残ります。</p>
      <div class={css.buttons}>
        <button onClick={() => setDiscard(false)}>戻る</button>
        <button class="outline" onClick={() => void close()}>取り消して閉じる</button>
      </div>
    </Show>
    </>}>{plan => <>
      <p>同名のファイルが{plan.conflicts.size}件あります。上書きすると元に戻せません。</p>
      <ul class={css.uploads}>
        <For each={[...plan.conflicts]}>{item => <li>{item.relative || item.file.name}</li>}</For>
      </ul>
      <div class={css.buttons}>
        <button onClick={() => void close()}>キャンセル</button>
        <button class="outline" onClick={() => {
          setRows(previous => previous.map(row => plan.conflicts.has(row.item) ? { ...row, status: 'スキップ', detail: '' } : row));
          void send(plan.items.filter(item => !plan.conflicts.has(item)), new Set());
        }}>同名をスキップ</button>
        <button class="primary" onClick={() => void send(plan.items, plan.conflicts)}>すべて上書き</button>
      </div>
    </>}</Show>
    </Modal>
  </Show>;
}
