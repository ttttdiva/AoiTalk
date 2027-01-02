/// <reference lib="webworker" />
/**
 * Dedicated Module Web Worker for chibi-tts + chibi-yomi (chibi-runtime@0.6.0).
 * Imports ONLY `chibi-runtime`, `chibi-runtime/yomi`, and `chibi-runtime/tts`.
 * Never imports `./asr` or `./llm`.
 */
import { CHIBI_RUNTIME_VERSION, detectRelaxedSimd } from './catalog';

export type WorkerRequest =
  | {
      type: 'init';
      requestId: number;
      ttsBytes: ArrayBuffer;
      yomiBytes: ArrayBuffer;
      wordsBytes: ArrayBuffer;
      forceSimd?: boolean;
    }
  | {
      type: 'synthesize';
      requestId: number;
      generation: number;
      text: string;
      voice: string;
      speed: number;
    }
  | {
      type: 'cancel';
      generation: number;
    };

export type WorkerResponse =
  | {
      type: 'ready';
      requestId: number;
      version: string;
      nativeRelaxed: boolean;
      relaxed: boolean;
      build: 'relaxed' | 'simd';
      voices: string[];
      sampleRate: number;
      warmupMs: number;
    }
  | {
      type: 'audio';
      requestId: number;
      generation: number;
      audio: ArrayBuffer;
      sampleRate: number;
      elapsedMs: number;
      audioSec: number;
      rtfx: number;
    }
  | {
      type: 'cancelled';
      requestId: number;
      generation: number;
    }
  | {
      type: 'error';
      requestId: number;
      generation?: number;
      message: string;
    };

interface SpeakerLike {
  voices: string[];
  sampleRate: number;
  speak(text: string, options?: { voice?: string | number; speed?: number }): {
    audio: Float32Array;
    sampleRate: number;
  };
}

const ctx = self as unknown as DedicatedWorkerGlobalScope;

let speaker: SpeakerLike | null = null;
let cancelledGeneration = -1;

const post = (msg: WorkerResponse, transfer?: Transferable[]) => {
  if (transfer?.length) ctx.postMessage(msg, transfer);
  else ctx.postMessage(msg);
};

async function handleInit(msg: Extract<WorkerRequest, { type: 'init' }>): Promise<void> {
  const nativeRelaxed = detectRelaxedSimd();
  const originalValidate = WebAssembly.validate;

  try {
    // Allow explicit SIMD fallback testing by forcing chibi-runtime's load.mjs
    // relaxed-SIMD probe to return false before its first dynamic evaluation.
    if (msg.forceSimd) {
      WebAssembly.validate = () => false;
    }

    const [core, yomiMod, ttsMod] = await Promise.all([
      import('chibi-runtime'),
      import('chibi-runtime/yomi'),
      import('chibi-runtime/tts'),
    ]);

    if (msg.forceSimd) {
      WebAssembly.validate = originalValidate;
    }

    const wordsText = new TextDecoder('utf-8').decode(new Uint8Array(msg.wordsBytes));
    const reader = await yomiMod.load(new Uint8Array(msg.yomiBytes), { words: wordsText });
    const loadedSpeaker = (await ttsMod.load(new Uint8Array(msg.ttsBytes), {
      reader,
    })) as SpeakerLike;

    const loadedVoices = Array.from(loadedSpeaker.voices);
    const warmupVoice = loadedVoices.includes('yamato') ? 'yamato' : (loadedVoices[0] ?? 'yamato');
    const warmupStart = performance.now();
    loadedSpeaker.speak('こんにちは。', { voice: warmupVoice, speed: 1 });
    const warmupMs = Math.round((performance.now() - warmupStart) * 10) / 10;

    speaker = loadedSpeaker;
    const effectiveBuild = core.build === 'relaxed' ? 'relaxed' : 'simd';

    post({
      type: 'ready',
      requestId: msg.requestId,
      version: CHIBI_RUNTIME_VERSION,
      nativeRelaxed,
      relaxed: Boolean(core.relaxed),
      build: effectiveBuild,
      voices: loadedVoices,
      sampleRate: loadedSpeaker.sampleRate,
      warmupMs,
    });
  } catch (error) {
    WebAssembly.validate = originalValidate;
    post({
      type: 'error',
      requestId: msg.requestId,
      message: error instanceof Error ? error.message : String(error),
    });
  }
}

function handleSynthesize(msg: Extract<WorkerRequest, { type: 'synthesize' }>): void {
  // Hosts bump their generation before sending `cancel`, so the generation in it is the live one:
  // only older requests are cancelled. Using `<=` would silence everything spoken after the first stop.
  if (msg.generation < cancelledGeneration) {
    post({ type: 'cancelled', requestId: msg.requestId, generation: msg.generation });
    return;
  }
  if (!speaker) {
    post({
      type: 'error',
      requestId: msg.requestId,
      generation: msg.generation,
      message: 'ローカル読み上げランタイムが初期化されていません。',
    });
    return;
  }

  try {
    const start = performance.now();
    const { audio, sampleRate } = speaker.speak(msg.text, {
      voice: msg.voice,
      speed: msg.speed,
    });
    const elapsedMs = Math.max(0.1, performance.now() - start);
    const audioSec = audio.length / sampleRate;
    const rtfx = audioSec / (elapsedMs / 1000);

    // Ensure tightly packed Float32Array buffer before transferring.
    const out =
      audio.byteOffset === 0 && audio.byteLength === audio.buffer.byteLength
        ? audio
        : audio.slice();

    post(
      {
        type: 'audio',
        requestId: msg.requestId,
        generation: msg.generation,
        audio: out.buffer as ArrayBuffer,
        sampleRate,
        elapsedMs: Math.round(elapsedMs * 10) / 10,
        audioSec: Math.round(audioSec * 1000) / 1000,
        rtfx: Math.round(rtfx * 10) / 10,
      },
      [out.buffer as ArrayBuffer],
    );
  } catch (error) {
    post({
      type: 'error',
      requestId: msg.requestId,
      generation: msg.generation,
      message: error instanceof Error ? error.message : String(error),
    });
  }
}

ctx.onmessage = (event: MessageEvent<WorkerRequest>) => {
  const msg = event.data;
  if (!msg) return;
  if (msg.type === 'cancel') {
    if (msg.generation > cancelledGeneration) cancelledGeneration = msg.generation;
    return;
  }
  if (msg.type === 'init') {
    void handleInit(msg);
    return;
  }
  if (msg.type === 'synthesize') {
    handleSynthesize(msg);
  }
};
