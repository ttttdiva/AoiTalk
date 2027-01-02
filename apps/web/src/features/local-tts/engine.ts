/**
 * Client-side local TTS engine: manages the Module Web Worker,
 * sentence pre-synthesis queue, Web Audio API playback, and immediate stop.
 */
import {
  CHIBI_RUNTIME_VERSION,
  clampSpeed,
  detectRelaxedSimd,
  type ChibiBackendMode,
  type ChibiVoice,
} from './catalog';
import {
  createStreamSentenceBuffer,
  preprocessForTts,
  splitSentences,
  type StreamSentenceBuffer,
} from './preprocess';
import { loadInstalledChibiModels, type ModelStorageAdapter } from './storage';
import type { WorkerRequest, WorkerResponse } from './worker';

export interface ChibiRuntimeInfo {
  version: string;
  nativeRelaxed: boolean;
  relaxed: boolean;
  build: 'relaxed' | 'simd';
  voices: string[];
  sampleRate: number;
  warmupMs: number;
}

export interface ChibiSynthesisMetric {
  text: string;
  elapsedMs: number;
  audioSec: number;
  rtfx: number;
  build: 'relaxed' | 'simd';
  relaxed: boolean;
}

interface PendingRequest {
  resolve: (value: WorkerResponse) => void;
  reject: (reason: unknown) => void;
}

interface QueuedAudio {
  samples: Float32Array;
  sampleRate: number;
  generation: number;
}

export interface LocalTtsEngineCallbacks {
  onStateChange?: (state: { speaking: boolean; messageId: string }) => void;
  onRuntimeInfo?: (info: ChibiRuntimeInfo) => void;
  onMetric?: (metric: ChibiSynthesisMetric) => void;
  onError?: (message: string) => void;
}

export class LocalTtsEngine {
  private worker: Worker | null = null;
  private workerBackendMode: ChibiBackendMode | null = null;
  private readyPromise: Promise<ChibiRuntimeInfo> | null = null;
  private runtimeInfo: ChibiRuntimeInfo | null = null;
  private nextRequestId = 1;
  private pending = new Map<number, PendingRequest>();

  private audioCtx: AudioContext | null = null;
  private activeSource: AudioBufferSourceNode | null = null;

  private generation = 0;
  private speaking = false;
  private speakingMessageId = '';
  private sentenceQueue: Array<{ text: string; voice: ChibiVoice; speed: number; generation: number }> = [];
  private audioQueue: QueuedAudio[] = [];
  private synthesizing = false;
  private playing = false;
  private inFlightRequestId: number | null = null;

  private activeStreamRun = '';
  /** Last run that was stopped or finished; its later updates must not start reading from the top again. */
  private closedStreamRun = '';
  private streamBuffer: StreamSentenceBuffer = createStreamSentenceBuffer();

  private readonly callbacks: LocalTtsEngineCallbacks;
  private readonly storage: ModelStorageAdapter | undefined;

  constructor(callbacks: LocalTtsEngineCallbacks = {}, storage?: ModelStorageAdapter) {
    this.callbacks = callbacks;
    this.storage = storage;
  }

  getRuntimeInfo(): ChibiRuntimeInfo | null {
    return this.runtimeInfo;
  }

  isSpeaking(): boolean {
    return this.speaking;
  }

  private emitState(): void {
    this.callbacks.onStateChange?.({
      speaking: this.speaking,
      messageId: this.speakingMessageId,
    });
  }

  private ensureAudioContext(): AudioContext {
    if (!this.audioCtx || this.audioCtx.state === 'closed') {
      const AudioContextCtor =
        window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.audioCtx = new AudioContextCtor();
    }
    if (this.audioCtx.state === 'suspended') {
      void this.audioCtx.resume().catch(() => {});
    }
    return this.audioCtx;
  }

  private terminateWorker(): void {
    if (this.worker) {
      this.worker.terminate();
      this.worker = null;
    }
    this.workerBackendMode = null;
    this.readyPromise = null;
    this.inFlightRequestId = null;
    for (const [, waiter] of this.pending) {
      waiter.reject(new DOMException('Worker terminated', 'AbortError'));
    }
    this.pending.clear();
  }

  async ensureReady(backendMode: ChibiBackendMode = 'auto'): Promise<ChibiRuntimeInfo> {
    if (this.worker && this.readyPromise && this.workerBackendMode === backendMode) {
      return this.readyPromise;
    }
    this.terminateWorker();

    const bundle = await loadInstalledChibiModels(this.storage);
    if (!bundle) {
      throw new Error('ローカル読み上げモデルがインストールされていません。設定画面からインストールしてください。');
    }

    const worker = new Worker(new URL('./worker.ts', import.meta.url), { type: 'module' });
    this.worker = worker;
    this.workerBackendMode = backendMode;

    worker.onmessage = (event: MessageEvent<WorkerResponse>) => {
      const msg = event.data;
      if (!msg) return;
      const waiter = this.pending.get(msg.requestId);
      if (!waiter) return;
      this.pending.delete(msg.requestId);
      if (this.inFlightRequestId === msg.requestId) this.inFlightRequestId = null;
      if (msg.type === 'error') waiter.reject(new Error(msg.message));
      else waiter.resolve(msg);
    };

    worker.onerror = (event: ErrorEvent) => {
      const err = new Error(event.message || 'ローカル読み上げ Worker でエラーが発生しました。');
      for (const [, waiter] of this.pending) waiter.reject(err);
      this.pending.clear();
      this.terminateWorker();
    };

    const requestId = this.nextRequestId++;
    const ttsBuf = bundle.tts.slice().buffer;
    const yomiBuf = bundle.yomi.slice().buffer;
    const wordsBuf = bundle.words.slice().buffer;

    const promise = new Promise<ChibiRuntimeInfo>((resolve, reject) => {
      this.pending.set(requestId, {
        resolve: msg => {
          if (msg.type !== 'ready') {
            reject(new Error('予期しない Worker 応答を受信しました。'));
            return;
          }
          const info: ChibiRuntimeInfo = {
            version: msg.version || CHIBI_RUNTIME_VERSION,
            nativeRelaxed: msg.nativeRelaxed,
            relaxed: msg.relaxed,
            build: msg.build,
            voices: msg.voices,
            sampleRate: msg.sampleRate,
            warmupMs: msg.warmupMs,
          };
          this.runtimeInfo = info;
          this.callbacks.onRuntimeInfo?.(info);
          resolve(info);
        },
        reject,
      });
    });

    this.readyPromise = promise;
    const initRequest: WorkerRequest = {
      type: 'init',
      requestId,
      ttsBytes: ttsBuf,
      yomiBytes: yomiBuf,
      wordsBytes: wordsBuf,
      forceSimd: backendMode === 'simd',
    };
    worker.postMessage(initRequest, [ttsBuf, yomiBuf, wordsBuf]);

    try {
      return await promise;
    } catch (error) {
      this.terminateWorker();
      throw error;
    }
  }

  private async requestSynthesize(
    text: string,
    voice: ChibiVoice,
    speed: number,
    generation: number,
    backendMode: ChibiBackendMode,
  ): Promise<Extract<WorkerResponse, { type: 'audio' }> | null> {
    await this.ensureReady(backendMode);
    if (generation !== this.generation || !this.worker) return null;

    const requestId = this.nextRequestId++;
    this.inFlightRequestId = requestId;
    const req: WorkerRequest = {
      type: 'synthesize',
      requestId,
      generation,
      text,
      voice,
      speed: clampSpeed(speed),
    };

    const response = await new Promise<WorkerResponse>((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject });
      this.worker!.postMessage(req);
    });

    if (generation !== this.generation || response.type !== 'audio') return null;
    return response;
  }

  private pumpSynthesis(backendMode: ChibiBackendMode): void {
    if (this.synthesizing) return;
    const next = this.sentenceQueue.shift();
    if (!next) {
      this.maybeFinishSpeaking();
      return;
    }
    if (next.generation !== this.generation) {
      this.pumpSynthesis(backendMode);
      return;
    }

    this.synthesizing = true;
    void this.requestSynthesize(next.text, next.voice, next.speed, next.generation, backendMode)
      .then(result => {
        if (!result || next.generation !== this.generation) return;
        const samples = new Float32Array(result.audio);
        if (this.runtimeInfo) {
          this.callbacks.onMetric?.({
            text: next.text,
            elapsedMs: result.elapsedMs,
            audioSec: result.audioSec,
            rtfx: result.rtfx,
            build: this.runtimeInfo.build,
            relaxed: this.runtimeInfo.relaxed,
          });
        }
        this.audioQueue.push({
          samples,
          sampleRate: result.sampleRate,
          generation: next.generation,
        });
        this.pumpPlayback();
      })
      .catch(error => {
        if (next.generation !== this.generation) return;
        if (error instanceof DOMException && error.name === 'AbortError') return;
        const msg = error instanceof Error ? error.message : String(error);
        // Non-Japanese / empty-phoneme chunks are skipped quietly during multi-sentence playback.
        if (!msg.includes('Japanese sentences only')) {
          this.callbacks.onError?.(msg);
        }
      })
      .finally(() => {
        this.synthesizing = false;
        if (this.sentenceQueue.length > 0) {
          this.pumpSynthesis(backendMode);
        } else {
          this.maybeFinishSpeaking();
        }
      });
  }

  private pumpPlayback(): void {
    if (this.playing) return;
    const item = this.audioQueue.shift();
    if (!item) {
      this.maybeFinishSpeaking();
      return;
    }
    if (item.generation !== this.generation) {
      this.pumpPlayback();
      return;
    }

    this.playing = true;
    try {
      const ctx = this.ensureAudioContext();
      const buffer = ctx.createBuffer(1, item.samples.length, item.sampleRate);
      buffer.getChannelData(0).set(item.samples);
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(ctx.destination);
      this.activeSource = source;
      source.onended = () => {
        if (this.activeSource === source) this.activeSource = null;
        this.playing = false;
        this.pumpPlayback();
      };
      source.start();
    } catch (error) {
      this.activeSource = null;
      this.playing = false;
      this.callbacks.onError?.(error instanceof Error ? error.message : String(error));
      this.maybeFinishSpeaking();
    }
  }

  private maybeFinishSpeaking(): void {
    if (this.speaking && !this.synthesizing && !this.playing && this.sentenceQueue.length === 0 && this.audioQueue.length === 0) {
      this.speaking = false;
      this.speakingMessageId = '';
      this.emitState();
    }
  }

  /**
   * Immediately stop playback and cancel queued synthesis.
   * If a synthesis call is currently running inside WASM, terminate the worker as a fallback
   * so stop is instantaneous even on long sentences.
   */
  stop(hardTerminate = false): void {
    this.generation += 1;
    this.sentenceQueue = [];
    this.audioQueue = [];
    if (this.activeStreamRun) this.closedStreamRun = this.activeStreamRun;
    this.activeStreamRun = '';
    this.streamBuffer.reset();

    if (this.activeSource) {
      try {
        this.activeSource.onended = null;
        this.activeSource.stop();
        this.activeSource.disconnect();
      } catch {
        /* Already stopped. */
      }
      this.activeSource = null;
    }
    this.playing = false;

    if (this.worker) {
      if (hardTerminate || this.inFlightRequestId !== null) {
        this.terminateWorker();
      } else {
        this.worker.postMessage({ type: 'cancel', generation: this.generation } satisfies WorkerRequest);
      }
    }
    this.synthesizing = false;

    if (this.speaking || this.speakingMessageId) {
      this.speaking = false;
      this.speakingMessageId = '';
      this.emitState();
    }
  }

  /** Speak a complete message (preprocessed and split into sentences). */
  speakText(
    markdown: string,
    options: { messageId?: string; voice: ChibiVoice; speed: number; backendMode: ChibiBackendMode },
  ): void {
    this.stop(false);
    const cleaned = preprocessForTts(markdown);
    const parts = splitSentences(cleaned);
    if (!parts.length) return;

    this.ensureAudioContext();
    const gen = this.generation;
    this.speaking = true;
    this.speakingMessageId = options.messageId ?? '';
    this.emitState();

    for (const part of parts) {
      this.sentenceQueue.push({
        text: part,
        voice: options.voice,
        speed: options.speed,
        generation: gen,
      });
    }
    this.pumpSynthesis(options.backendMode);
  }

  /** Feed cumulative streaming tokens for incremental sentence-by-sentence synthesis. */
  feedStream(
    runId: string,
    cumulativeMarkdown: string,
    options: { voice: ChibiVoice; speed: number; backendMode: ChibiBackendMode },
  ): void {
    if (!runId || runId === this.closedStreamRun) return;
    if (this.activeStreamRun !== runId) {
      this.stop(false);
      this.activeStreamRun = runId;
      this.streamBuffer.reset();
    }
    const ready = this.streamBuffer.push(cumulativeMarkdown);
    if (!ready.length) return;

    this.ensureAudioContext();
    const gen = this.generation;
    if (!this.speaking) {
      this.speaking = true;
      this.speakingMessageId = `stream:${runId}`;
      this.emitState();
    }
    for (const sentence of ready) {
      this.sentenceQueue.push({
        text: sentence,
        voice: options.voice,
        speed: options.speed,
        generation: gen,
      });
    }
    this.pumpSynthesis(options.backendMode);
  }

  /** Flush any trailing sentence when streaming completes. */
  finishStream(
    runId: string,
    cumulativeMarkdown: string,
    options: { voice: ChibiVoice; speed: number; backendMode: ChibiBackendMode },
  ): void {
    if (!runId || runId === this.closedStreamRun) return;
    if (this.activeStreamRun !== runId) {
      this.activeStreamRun = runId;
      this.streamBuffer.reset();
    }
    const rest = this.streamBuffer.flush(cumulativeMarkdown);
    this.activeStreamRun = '';
    this.closedStreamRun = runId;
    if (!rest.length) {
      this.maybeFinishSpeaking();
      return;
    }

    this.ensureAudioContext();
    const gen = this.generation;
    if (!this.speaking) {
      this.speaking = true;
      this.speakingMessageId = `stream:${runId}`;
      this.emitState();
    }
    for (const sentence of rest) {
      this.sentenceQueue.push({
        text: sentence,
        voice: options.voice,
        speed: options.speed,
        generation: gen,
      });
    }
    this.pumpSynthesis(options.backendMode);
  }

  /** Run a single-sentence benchmark without audio playback. */
  async benchmark(
    sampleText = 'こんにちは。今日はいい天気ですね。',
    options: { voice?: ChibiVoice; speed?: number; backendMode?: ChibiBackendMode } = {},
  ): Promise<ChibiSynthesisMetric & { info: ChibiRuntimeInfo }> {
    const mode = options.backendMode ?? 'auto';
    const info = await this.ensureReady(mode);
    const res = await this.requestSynthesize(
      sampleText,
      options.voice ?? 'mio',
      options.speed ?? 1.0,
      this.generation,
      mode,
    );
    if (!res) throw new Error('ベンチマークがキャンセルされました。');
    return {
      text: sampleText,
      elapsedMs: res.elapsedMs,
      audioSec: res.audioSec,
      rtfx: res.rtfx,
      build: info.build,
      relaxed: info.relaxed,
      info,
    };
  }

  dispose(): void {
    this.stop(true);
    if (this.audioCtx) {
      void this.audioCtx.close().catch(() => {});
      this.audioCtx = null;
    }
  }
}

export function getNativeRuntimeCapabilities(): { version: string; nativeRelaxed: boolean } {
  return {
    version: CHIBI_RUNTIME_VERSION,
    nativeRelaxed: detectRelaxedSimd(),
  };
}
