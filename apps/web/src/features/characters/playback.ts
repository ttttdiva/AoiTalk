import { createSignal } from 'solid-js';

import type { MouthInput } from '../../../../../resources/seethrough-rig/runtime/index.js';

type Meter = { sample: () => MouthInput; dispose: () => void };
const silence: MouthInput = { open: 0, speaking: false };

function amplitude(values: Float32Array, from = 0) {
  const end = Math.min(values.length, from + 512);
  let total = 0;
  for (let i = from; i < end; i++) total += values[i]! ** 2;
  return Math.min(1, Math.max(0, (Math.sqrt(total / Math.max(1, end - from)) - .012) * 7));
}

function decoded(buffer: AudioBuffer, time: () => number, active: () => boolean): Meter {
  const channel = buffer.getChannelData(0);
  return {
    sample() {
      const now = time();
      if (!active() || now < 0 || now >= buffer.duration) return silence;
      return { open: amplitude(channel, Math.floor(now * buffer.sampleRate)), speaking: true };
    },
    dispose() {},
  };
}

/** A meter belongs to one preview or live thread. It never starts another player. */
export function createVoicePlayback() {
  let meter: Meter | undefined;
  let release: (() => void) | undefined;
  const [speaker, setSpeaker] = createSignal('');
  const [hearing, listening] = createSignal(false);

  function watch(character: string, signal: AbortSignal, element?: HTMLMediaElement) {
    release?.();
    if (signal.aborted || !character) return () => false;
    const stop = () => {
      signal.removeEventListener('abort', stop);
      element?.removeEventListener('ended', stop);
      element?.removeEventListener('error', stop);
      if (release !== stop) return;
      release = undefined;
      meter?.dispose();
      meter = undefined;
      setSpeaker('');
    };
    release = stop;
    signal.addEventListener('abort', stop, { once: true });
    element?.addEventListener('ended', stop, { once: true });
    element?.addEventListener('error', stop, { once: true });
    setSpeaker(character);
    return () => release === stop;
  }

  function observe(character: string, media: HTMLMediaElement, audio: Blob, signal: AbortSignal) {
    const current = watch(character, signal, media);
    if (!current() || audio.size > 8 * 1024 ** 2 || !globalThis.OfflineAudioContext) return;
    // Never hold up the user's voice playback for an optional waveform decode.
    void (async () => {
      const data = await audio.arrayBuffer();
      if (!current()) return;
      const buffer = await new OfflineAudioContext(1, 1, 24000).decodeAudioData(data);
      if (current()) meter = decoded(buffer, () => media.currentTime,
        () => !media.paused && !media.ended && media.readyState >= 2);
    })().catch(() => { /* A failed meter leaves the mouth at rest. */ });
  }

  function buffer(character: string, context: AudioContext, audio: AudioBuffer, start: number, signal: AbortSignal) {
    if (watch(character, signal)()) meter = decoded(audio, () => context.currentTime - start,
      () => context.state === 'running');
  }

  function stream(character: string, media: HTMLMediaElement, input: MediaStream, signal: AbortSignal) {
    if (!watch(character, signal, media)() || !globalThis.AudioContext) return;
    let context: AudioContext | undefined;
    try {
      const audio = context = new AudioContext();
      const source = audio.createMediaStreamSource(input);
      const analyser = audio.createAnalyser();
      analyser.fftSize = 512;
      const samples = new Float32Array(analyser.fftSize);
      source.connect(analyser); // intentionally no connection to destination
      meter = {
        sample() {
          if (audio.state !== 'running' || !input.active || media.paused || media.ended) return silence;
          analyser.getFloatTimeDomainData(samples);
          const open = amplitude(samples);
          return { open, speaking: open > 0 };
        },
        dispose() {
          source.disconnect();
          analyser.disconnect();
          void audio.close().catch(() => {});
        },
      };
      if (audio.state === 'suspended') void audio.resume().catch(() => {});
    } catch {
      void context?.close().catch(() => {});
    }
  }

  return {
    observe, stream, buffer, speaker, hearing, listening,
    sample: () => meter?.sample() ?? silence,
    clear() { release?.(); listening(false); },
  };
}

export type VoicePlayback = ReturnType<typeof createVoicePlayback>;
