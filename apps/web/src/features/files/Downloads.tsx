import type { JSX } from '@solidjs/web';
import { createContext, useContext, createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { useFeedback } from '../../shell/copyFeedback';
import { message } from '../../platform';
import { Modal } from './Controls';
import { download, size, type Entry, type Source } from './locations';
import { downloadBatch } from './mutations';
import { createSpeedMeter, remainingLabel } from './transferSpeed';
import css from './files.module.css';

export type DownloadJob = { source: Source; items: Entry[] };
type Status = '待機中' | '準備中' | '受信中' | '完了' | '失敗' | '中断';

const Downloads = createContext<{
  busy: () => boolean;
  start: (job: DownloadJob) => void;
}>();

// Like uploads, a download keeps running across route changes and never
// locks the Files list: closing the modal leaves a background pill.
export function DownloadProvider(props: { children: JSX.Element }) {
  const [job, setJob] = createSignal<DownloadJob>();
  const [reveal, setReveal] = createSignal(0);
  const transfers = {
    busy: () => !!job(),
    // Starting another download while one runs brings its modal back
    // instead of silently dropping the request.
    start: (next: DownloadJob) => {
      if (job()) setReveal(value => value + 1);
      else setJob(next);
    },
  };
  return <Downloads value={transfers}>
    {props.children}
    <Show when={job()} keyed>{current =>
      <DownloadModal job={current} reveal={reveal} close={() => setJob(undefined)}/>
    }</Show>
  </Downloads>;
}

export function useDownloads() {
  return useContext(Downloads)!;
}

function StatusIcon(props: { status: Status }) {
  return <span class={css.uploadIcon} data-status={props.status} aria-hidden="true">
    {props.status === '完了'
      ? <svg class={css.uploadCheck} viewBox="0 0 24 24" fill="none">
          <circle cx="12" cy="12" r="10"/>
          <path d="M8 12.6l2.7 2.7L16.2 9.6"/>
        </svg>
      : props.status === '準備中' || props.status === '受信中'
        ? <span class={css.uploadSpinner}/>
        : props.status === '失敗' || props.status === '中断'
          ? <span class={css.uploadMark}>!</span>
          : <span class={css.uploadWaitDot}/>}
  </span>;
}

function DownloadModal(props: {
  job: DownloadJob; reveal: () => number; close: () => void;
}) {
  // The job is fixed for the life of this modal; a new job remounts it.
  const items = untrack(() => props.job.items);
  const single = items.length === 1 && !items[0]!.directory;
  const [hidden, setHidden] = createSignal(false);
  const [running, setRunning] = createSignal(true);
  const [finished, setFinished] = createSignal(false);
  const [status, setStatus] = createSignal<Status>('待機中');
  const [detail, setDetail] = createSignal('');
  const [received, setReceived] = createSignal(0);
  // A ZIP's size is only known once the server has built it and starts
  // sending; until then the bar stays indeterminate instead of guessing.
  const [total, setTotal] = createSignal(single ? items[0]!.size ?? 0 : 0);
  const done = createMemo(() => finished() ? items.length : 0);
  const percent = createMemo(() => finished() ? 100
    : total() > 0 ? Math.min(99, Math.floor(received() / total() * 100)) : undefined);
  const meter = createSpeedMeter(received, running);
  let active: AbortController | undefined;
  let disposed = false;

  createEffect(() => props.reveal(), () => { setHidden(false); }, { defer: true });

  async function run() {
    if (active) return;
    const controller = new AbortController();
    active = controller;
    setRunning(true);
    setFinished(false);
    setDetail('');
    setReceived(0);
    setTotal(single ? items[0]!.size ?? 0 : 0);
    setStatus('準備中');
    meter.reset();
    const progress = (bytes: number, totalBytes: number) => {
      if (disposed) return;
      setReceived(bytes);
      if (totalBytes > 0) setTotal(totalBytes);
      if (bytes > 0) setStatus('受信中');
    };
    try {
      if (single) await download(props.job.source, items[0]!, controller.signal, progress);
      else await downloadBatch(props.job.source, items, controller.signal, progress);
      if (disposed) return;
      if (!total()) setTotal(received());
      setReceived(total());
      setStatus('完了');
      meter.tick();
      setFinished(true);
      setRunning(false);
      // Hold briefly so the final check and 100% are actually seen.
      window.setTimeout(() => { if (!disposed) props.close(); }, 600);
    } catch (reason) {
      if (disposed) return;
      const aborted = controller.signal.aborted;
      setStatus(aborted ? '中断' : '失敗');
      setDetail(aborted ? 'ダウンロードを中断しました。' : message(reason));
      setRunning(false);
    } finally {
      active = undefined;
    }
  }

  onSettled(() => {
    const warn = (event: BeforeUnloadEvent) => { if (active) event.preventDefault(); };
    window.addEventListener('beforeunload', warn);
    const timer = window.setInterval(meter.tick, 250);
    void run();
    return () => {
      disposed = true;
      window.clearInterval(timer);
      active?.abort();
      window.removeEventListener('beforeunload', warn);
    };
  });
  useFeedback(() => hidden() && {
    text: (finished() ? 'ダウンロード完了' : running() ? 'ダウンロード中' : '未完了のダウンロード') +
      ` ${done()} / ${items.length} 件` + (percent() !== undefined ? `（${percent()}%）` : ''),
    persist: true, busy: running(), actions: [{ label: '開く', run: () => setHidden(false) }],
  });
  return <Show when={!hidden()}>
    <Modal title="ダウンロード" close={() => { if (active) setHidden(true); else props.close(); }}>
      <div class={css.uploadSummary} role="status">
        <div class={css.uploadSummaryTop}>
          <strong class={css.uploadPercent}>
            {percent() !== undefined ? <>{percent()}<small>%</small></> : '…'}
          </strong>
          <div class={css.uploadSummaryMeta}>
            <span>{done()} / {items.length} 件</span>
            <span>{total() > 0 ? `${size(received())} / ${size(total())}` : size(received())}</span>
          </div>
          <svg class={css.uploadSpark} viewBox="0 0 96 28" preserveAspectRatio="none" aria-hidden="true">
            <polygon points={`0,28 ${meter.sparkPoints()} 96,28`}/>
            <polyline points={meter.sparkPoints()}/>
          </svg>
          <div class={css.uploadSpeed}>
            <small>転送速度</small>
            <strong>{finished() ? 'ダウンロード先に保存しました'
              : status() === '準備中' ? (single ? '接続中…' : 'ZIPを作成中…')
              : running() ? (meter.speed() >= 1 ? `${size(meter.speed())}/s` : '計測中…')
              : '—'}</strong>
            <small>{running() && meter.speed() >= 8192 && total() > received()
              ? remainingLabel((total() - received()) / meter.speed()) : ''}</small>
          </div>
        </div>
        <div class={css.uploadTrack} role="progressbar" aria-label="ダウンロード進捗"
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent()}>
          <div class={css.uploadFill} data-running={running() && !finished() ? 'true' : 'false'}
            data-indeterminate={percent() === undefined && running() ? 'true' : 'false'}
            style={{ width: `${percent() ?? 38}%` }}/>
        </div>
      </div>
      <div class={css.uploads} tabindex={0} aria-label="ダウンロード一覧">
        <For each={items}>{item =>
          <div class={css.uploadRow} data-status={status()}>
            <StatusIcon status={status()}/>
            <span class={css.uploadName}>
              <span>{item.name}</span>
              <span class={css.uploadRowTrack} aria-hidden="true">
                <span class={css.uploadRowFill}
                  data-indeterminate={running() && !(single && total() > 0) ? 'true' : 'false'}
                  style={{ width: `${finished() ? 100
                    : single && total() > 0 ? Math.min(100, received() / total() * 100) : 0}%` }}/>
              </span>
            </span>
            <small class={css.uploadSize}>{item.directory
              ? item.count !== undefined ? `${item.count} 件` : 'フォルダ'
              : size(item.size)}</small>
            <span class={css.uploadStatus} data-status={status()}>{status()}</span>
          </div>}
        </For>
      </div>
      <Show when={detail()}><p role="alert">{detail()}</p></Show>
      <div class={css.buttons}>
        <Show when={running()} fallback={<>
          <Show when={!finished()}>
            <button class="outline" onClick={() => void run()}>再試行</button>
          </Show>
          <button class="primary" onClick={() => props.close()}>一覧に戻る</button>
        </>}>
          <button class="outline" onClick={() => active?.abort()}>転送を中断</button>
          <button class="primary" onClick={() => setHidden(true)}>閉じてバックグラウンドで続ける</button>
        </Show>
      </div>
    </Modal>
  </Show>;
}
