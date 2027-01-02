/**
 * Minimal offline headless WebView host for Android (WebViewAssetLoader).
 * Bundles ONLY chibi-runtime/tts + chibi-runtime/yomi (relaxed/simd WASM)
 * and shared catalog/preprocessing/worker code. Zero ASR/LLM/mecari or SolidJS UI.
 */
import {
  CHIBI_MODEL_ASSETS,
  CHIBI_RUNTIME_VERSION,
  clampSpeed,
  detectRelaxedSimd,
  isSafeGgufFilename,
  normalizeVoiceId,
  verifyModelAsset,
} from '../src/features/local-tts/catalog';
import { preprocessForTts, splitSentences } from '../src/features/local-tts/preprocess';
import type { WorkerRequest, WorkerResponse } from '../src/features/local-tts/worker';

interface AndroidChibiBridge {
  onEvent(eventJson: string): void;
}

declare global {
  interface Window {
    AndroidChibiBridge?: AndroidChibiBridge;
    AoiChibiTts?: AoiChibiHostApi;
  }
}

export interface AoiChibiHostApi {
  readonly version: string;
  readonly nativeRelaxed: boolean;
  init(options?: {
    baseUrl?: string;
    forceSimd?: boolean;
    verifySha256?: boolean;
    ttsFilename?: string;
  }): Promise<Record<string, unknown>>;
  speak(requestId: string, text: string, voice?: string, speed?: number): Promise<Record<string, unknown>>;
  cancel(): void;
  stop(): void;
  preprocess(markdown: string): string;
  splitSentences(text: string, maxChars?: number): string[];
}

let worker: Worker | null = null;
let nextId = 1;
let generation = 0;
let inFlight = false;
const pending = new Map<number, { resolve: (msg: WorkerResponse) => void; reject: (err: Error) => void }>();

function emitAndroidEvent(payload: Record<string, unknown>): void {
  try {
    window.AndroidChibiBridge?.onEvent(JSON.stringify(payload));
  } catch {
    /* Running outside Android WebView bridge. */
  }
}

function terminateWorker(): void {
  if (worker) {
    worker.terminate();
    worker = null;
  }
  inFlight = false;
  for (const [, waiter] of pending) {
    waiter.reject(new Error('Worker terminated'));
  }
  pending.clear();
}

function float32ToPcm16Base64(samples: Float32Array): string {
  const bytes = new Uint8Array(samples.length * 2);
  const view = new DataView(bytes.buffer);
  for (let i = 0; i < samples.length; i++) {
    const clamped = Math.max(-1, Math.min(1, samples[i]!));
    const int16 = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
    view.setInt16(i * 2, int16, true);
  }
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
    binary += String.fromCharCode(...slice);
  }
  return btoa(binary);
}

async function fetchLocalModelFile(baseUrl: string, filename: string): Promise<Uint8Array> {
  const normalizedBase = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  const response = await fetch(`${normalizedBase}${filename}`, { cache: 'no-store' });
  if (!response.ok) {
    throw new Error(`モデルファイル ${filename} の読み込みに失敗しました (${response.status})`);
  }
  return new Uint8Array(await response.arrayBuffer());
}

const api: AoiChibiHostApi = {
  version: CHIBI_RUNTIME_VERSION,
  nativeRelaxed: detectRelaxedSimd(),

  async init(options = {}) {
    terminateWorker();
    const baseUrl = options.baseUrl ?? 'https://appassets.androidplatform.net/models/';
    const forceSimd = Boolean(options.forceSimd);
    const verify = options.verifySha256 !== false;
    const defaultTtsFilename = CHIBI_MODEL_ASSETS[0]!.filename;
    const ttsFilename = isSafeGgufFilename(options.ttsFilename) ? options.ttsFilename : defaultTtsFilename;

    const buffers: Record<'tts' | 'yomi' | 'words', Uint8Array> = {
      tts: await fetchLocalModelFile(baseUrl, ttsFilename),
      yomi: await fetchLocalModelFile(baseUrl, CHIBI_MODEL_ASSETS[1]!.filename),
      words: await fetchLocalModelFile(baseUrl, CHIBI_MODEL_ASSETS[2]!.filename),
    };

    if (verify) {
      for (const asset of CHIBI_MODEL_ASSETS) {
        if (asset.id === 'tts' && ttsFilename !== defaultTtsFilename) continue;
        const res = await verifyModelAsset(asset, buffers[asset.id]);
        if (!res.ok) throw new Error(res.reason);
      }
    }

    const w = new Worker(new URL('../src/features/local-tts/worker.ts', import.meta.url), { type: 'module' });
    worker = w;
    w.onmessage = (event: MessageEvent<WorkerResponse>) => {
      const msg = event.data;
      if (!msg) return;
      const waiter = pending.get(msg.requestId);
      if (!waiter) return;
      pending.delete(msg.requestId);
      inFlight = false;
      if (msg.type === 'error') waiter.reject(new Error(msg.message));
      else waiter.resolve(msg);
    };
    w.onerror = (event: ErrorEvent) => {
      const err = new Error(event.message || 'Worker error');
      for (const [, waiter] of pending) waiter.reject(err);
      pending.clear();
      terminateWorker();
      emitAndroidEvent({ type: 'error', message: err.message });
    };

    const requestId = nextId++;
    const ttsBuf = buffers.tts.slice().buffer;
    const yomiBuf = buffers.yomi.slice().buffer;
    const wordsBuf = buffers.words.slice().buffer;

    const result = await new Promise<WorkerResponse>((resolve, reject) => {
      pending.set(requestId, { resolve, reject });
      const req: WorkerRequest = {
        type: 'init',
        requestId,
        ttsBytes: ttsBuf,
        yomiBytes: yomiBuf,
        wordsBytes: wordsBuf,
        forceSimd,
      };
      w.postMessage(req, [ttsBuf, yomiBuf, wordsBuf]);
    });

    if (result.type !== 'ready') {
      throw new Error('chibi-tts Worker の初期化に失敗しました。');
    }

    const readyPayload = {
      type: 'ready',
      version: result.version,
      nativeRelaxed: result.nativeRelaxed,
      relaxed: result.relaxed,
      build: result.build,
      voices: result.voices,
      sampleRate: result.sampleRate,
      warmupMs: result.warmupMs,
    };
    emitAndroidEvent(readyPayload);
    return readyPayload;
  },

  async speak(requestId: string, text: string, voice = 'mio', speed = 1.0) {
    if (!worker) throw new Error('chibi-tts Worker が初期化されていません。');
    const currentGen = generation;
    const id = nextId++;
    inFlight = true;
    const req: WorkerRequest = {
      type: 'synthesize',
      requestId: id,
      generation: currentGen,
      text,
      voice: normalizeVoiceId(voice),
      speed: clampSpeed(speed),
    };

    const res = await new Promise<WorkerResponse>((resolve, reject) => {
      pending.set(id, { resolve, reject });
      worker!.postMessage(req);
    });

    if (res.type === 'cancelled') {
      const cancelledPayload = { type: 'cancelled', requestId };
      emitAndroidEvent(cancelledPayload);
      return cancelledPayload;
    }
    if (res.type !== 'audio') {
      throw new Error('音声合成に失敗しました。');
    }

    const samples = new Float32Array(res.audio);
    const payload = {
      type: 'audio',
      requestId,
      pcm16Base64: float32ToPcm16Base64(samples),
      sampleRate: res.sampleRate,
      numSamples: samples.length,
      elapsedMs: res.elapsedMs,
      audioSec: res.audioSec,
      rtfx: res.rtfx,
    };
    emitAndroidEvent(payload);
    return payload;
  },

  cancel() {
    generation += 1;
    worker?.postMessage({ type: 'cancel', generation } satisfies WorkerRequest);
  },

  stop() {
    generation += 1;
    if (inFlight) terminateWorker();
    else worker?.postMessage({ type: 'cancel', generation } satisfies WorkerRequest);
    emitAndroidEvent({ type: 'stopped' });
  },

  preprocess(markdown: string) {
    return preprocessForTts(markdown);
  },

  splitSentences(text: string, maxChars = 80) {
    return splitSentences(text, maxChars);
  },
};

window.AoiChibiTts = api;
emitAndroidEvent({
  type: 'host_loaded',
  version: CHIBI_RUNTIME_VERSION,
  nativeRelaxed: api.nativeRelaxed,
});
