import { ApiError } from '../../platform';
import { loadAssets } from './assets';
import type { Reply, Request } from './worker';

const RATE = 16_000;
/** Memory the loaded model may hold after the last use. */
const KEEP_MS = 3 * 60_000;
let warm: Promise<Worker> | undefined;
let idle: number | undefined;

const send = (worker: Worker, message: Request, transfer: Transferable[] = []) => worker.postMessage(message, transfer);

async function boot(): Promise<Worker> {
  const assets = await loadAssets();
  const worker = new Worker(new URL('./worker.ts', import.meta.url), { type: 'module' });
  try {
    await new Promise<void>((resolve, reject) => {
      worker.onerror = worker.onmessageerror = () => reject(new Error('worker'));
      worker.onmessage = ({ data }: MessageEvent<Reply>) => {
        if (data.type === 'ready') resolve();
        else reject(new Error('model'));
      };
      send(worker, { type: 'init', ...assets }, Object.values(assets));
    });
    return worker;
  } catch (reason) {
    worker.terminate();
    throw reason;
  }
}

function drop() {
  clearTimeout(idle);
  void warm?.then(worker => worker.terminate(), () => {});
  warm = undefined;
}

function open(): Promise<Worker> {
  clearTimeout(idle);
  if (!warm) {
    warm = boot();
    warm.catch(() => { warm = undefined; });
  }
  return warm;
}

/** Recognize one utterance in this browser. It ends at a pause, at finish(), or after `seconds`.
 *  Rejects before `recording` is called when this browser cannot do it. */
export async function captureTinyAsr(seconds: number, signal: AbortSignal, on: {
  recording: (finish: () => void) => void;
  partial: (text: string) => void;
  recognizing: () => void;
}): Promise<string> {
  const worker = await open();
  const result = Promise.withResolvers<string>();
  const fail = () => result.reject(new ApiError(400, '音声を認識できませんでした。'));
  const abort = () => result.reject(signal.reason);
  let device: MediaStream | undefined;
  let context: AudioContext | undefined;
  let timer: number | undefined;
  let broken = false;

  function release() {
    clearTimeout(timer);
    device?.getTracks().forEach(track => { track.onended = null; track.stop(); });
    device = undefined;
    void context?.close().catch(() => {});
    context = undefined;
  }

  function finish() {
    if (!device) return;
    release();
    on.recognizing();
    send(worker, { type: 'finish' });
    timer = window.setTimeout(() => { broken = true; fail(); }, 20_000);
  }

  signal.addEventListener('abort', abort, { once: true });
  // Nothing awaits the result until the microphone is open.
  result.promise.catch(() => {});
  try {
    signal.throwIfAborted();
    const input = device = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
    signal.throwIfAborted();
    context = new AudioContext({ sampleRate: RATE });
    await context.resume();
    const source = context.createMediaStreamSource(input);
    const processor = context.createScriptProcessor(2048, 1, 1);
    signal.throwIfAborted();
    worker.onerror = worker.onmessageerror = () => { broken = true; fail(); };
    worker.onmessage = ({ data }: MessageEvent<Reply>) => {
      if (data.type === 'final') result.resolve(data.text);
      else if (data.type === 'partial') on.partial(data.text);
      else if (data.type === 'error') { broken = true; fail(); }
    };
    send(worker, { type: 'start' });
    processor.onaudioprocess = event => {
      if (!device) return;
      const samples = event.inputBuffer.getChannelData(0).slice();
      send(worker, { type: 'pcm', samples }, [samples.buffer]);
    };
    // The output stays silent; connecting it keeps the graph running.
    source.connect(processor);
    processor.connect(context.destination);
    for (const track of input.getTracks()) track.onended = finish;
    timer = window.setTimeout(finish, seconds * 1000);
    on.recording(finish);
    return await result.promise;
  } finally {
    signal.removeEventListener('abort', abort);
    release();
    worker.onmessage = null;
    if (broken) drop();
    else {
      send(worker, { type: 'cancel' });
      idle = window.setTimeout(drop, KEEP_MS);
    }
  }
}
