import { createSignal } from 'solid-js';
import { api, apiUrl, ApiError, json, message, sessionSignal } from '../../platform';
import { createVoicePlayback } from '../characters/playback';
import { createVoice, speechTimeout } from '../chat/personal/voice';
import { analyzeLips, type LipTrack } from '../../../../../resources/companion-front/lips.js';

interface CharacterOption { name: string; slug: string }
interface Mouth { open: number; form: number; wide?: number; round?: number; speaking: boolean }
export interface SpeakAnswerOptions {
  onSentence?: (index: number, sentence: string, voiced: boolean) => void;
  onLateVoice?: (index: number, sentence: string) => void;
  onMute?: () => void;
  onEnd?: (reason: 'done' | 'failed' | 'aborted') => void;
}
interface Capabilities { output_enabled: boolean; max_speech_chars: number }
interface SpeechReply { audio_base64?: string }
interface PreparedClip {
  value?: { buffer: AudioBuffer; track: LipTrack | undefined };
  promise: Promise<{ buffer: AudioBuffer; track: LipTrack | undefined } | undefined>;
}
const quiet: Mouth = { open: 0, form: 0, speaking: false };
const FIRST_VOICE_FALLBACK_MS = 6000;

function waitMs(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted || ms <= 0) return Promise.resolve();
  return new Promise<void>(resolve => {
    const stop = () => { clearTimeout(timer); resolve(); };
    const timer = setTimeout(() => { signal.removeEventListener('abort', stop); resolve(); }, ms);
    signal.addEventListener('abort', stop, { once: true });
  });
}

function silentDurationMs(text: string): number {
  return Math.max(900, Math.min(6000, 900 + text.length * 85));
}

export function himeSlug(options: CharacterOption[]) {
  const normalized = (name: string) => name.normalize('NFKC').replace(/[\s_-]+/gu, '').toLowerCase();
  // Never use the active assistant or pick an arbitrary duplicate display name.
  const canonical = options.filter(row => normalized(row.slug) === 'meikahime');
  const matches = canonical.length ? canonical : options.filter(row => normalized(row.name) === '鳴花ヒメ');
  if (matches.length !== 1 || !matches[0]?.slug) {
    throw new ApiError(404, '設定で鳴花ヒメのキャラクターと音声を確認してください。');
  }
  return matches[0].slug;
}

/** Seconds are relative to this WAV, not the start of the request. Uses the
 * pre-analyzed vowel/closure LipTrack when ready, and falls back to 24 ms RMS
 * and spectral brightness while decoding or if analysis fails. */
export function mouthAt(time: number, audio?: AudioBuffer, track?: LipTrack): Mouth {
  if (!Number.isFinite(time) || time < 0) return quiet;
  if (track) {
    if (time >= track.duration) return quiet;
    const shape = track.at(time);
    const open = Math.max(0, Math.min(1, shape.open));
    const wide = Math.max(-1, Math.min(1, shape.wide));
    const round = Math.max(0, Math.min(1, shape.round));
    return { open, form: wide, wide, round, speaking: true };
  }
  if (!audio || time >= audio.duration) return quiet;
  const waveform = audio.getChannelData(0);
  const from = Math.floor(time * audio.sampleRate);
  const end = Math.min(waveform.length, from + Math.round(.024 * audio.sampleRate));
  let energy = 0, difference = 0;
  for (let i = from; i < end; i++) {
    const value = waveform[i]!;
    energy += value * value;
    if (i > from) difference += (value - waveform[i - 1]!) ** 2;
  }
  const rms = Math.sqrt(energy / Math.max(1, end - from));
  if (!(rms > .009)) return quiet;
  const open = Math.min(1, (rms - .009) * 8);
  const brightness = Math.sqrt(difference / energy) * audio.sampleRate / (2 * Math.PI);
  return { open, form: Math.max(-1, Math.min(1, (brightness - 1200) / 1000)), speaking: true };
}

/** One explicit voice owner per mounted companion. Caller cancels on exit/mute.
 * Recording uses the existing authenticated ASR flow and only appends a draft. */
export function createCompanionVoice(append: (text: string) => void, loudness = 1) {
  const account = sessionSignal();
  const [pending, setPending] = createSignal(false);
  const [failure, setFailure] = createSignal('');
  const [volume, setVolumeState] = createSignal(loudness);
  let owner: AbortController | undefined;
  let muteActive: (() => void) | undefined;
  /** A stocked line that is being said; an answer lets it finish. */
  let line: { control: AbortController; heard: boolean; done: Promise<void> } | undefined;
  let speaker: Promise<{ slug: string; maxChars: number }> | undefined;
  let activeMedia: HTMLMediaElement | undefined;
  let sample = () => quiet;
  let spokenText: string | undefined;
  const prepared = new WeakMap<Blob, PreparedClip>();

  function setVolume(value: number) {
    const next = Number.isFinite(value) ? Math.max(0, Math.min(1, value)) : 1;
    setVolumeState(next);
    if (activeMedia) activeMedia.volume = next;
  }

  function prepareAudio(audio: Blob, text?: string, signal?: AbortSignal): PreparedClip | undefined {
    const existing = prepared.get(audio);
    if (existing) return existing;
    if (!globalThis.OfflineAudioContext || audio.size > 20 * 1024 ** 2) return undefined;
    const entry: PreparedClip = {
      promise: audio.arrayBuffer().then(async bytes => {
        if (signal?.aborted) return undefined;
        const buffer = await new OfflineAudioContext(1, 1, 24000).decodeAudioData(bytes);
        if (signal?.aborted) return undefined;
        let track: LipTrack | undefined;
        try {
          track = analyzeLips(buffer.getChannelData(0), buffer.sampleRate, text);
        } catch {
          track = undefined;
        }
        entry.value = { buffer, track };
        return entry.value;
      }).catch(() => undefined),
    };
    prepared.set(audio, entry);
    return entry;
  }

  function observeMedia(media: HTMLMediaElement, audio: Blob, signal: AbortSignal, text?: string) {
    activeMedia = media;
    try { media.volume = volume(); } catch { /* Optional on minimal audio stubs. */ }
    const entry = prepareAudio(audio, text, signal);
    let buffer: AudioBuffer | undefined = entry?.value?.buffer;
    let track: LipTrack | undefined = entry?.value?.track;
    sample = () => signal.aborted || media.paused || media.ended || media.readyState < 2
      ? quiet : mouthAt(media.currentTime, buffer, track);
    if (!entry || entry.value) return;
    void entry.promise.then(result => {
      if (signal.aborted || !result) return;
      buffer = result.buffer;
      track = result.track;
    });
  }

  const voice = createVoice(() => ({}), append, {
    ...createVoicePlayback(),
    observe(_character, media, audio, signal) {
      observeMedia(media, audio, signal, spokenText);
    },
  });

  function release() {
    muteActive = undefined;
    line?.control.abort();
    line = undefined;
    owner?.abort();
    owner = undefined;
    activeMedia = undefined;
    account.removeEventListener('abort', cancel);
    sample = () => quiet;
    spokenText = undefined;
  }
  function dispose() {
    release();
    voice.dispose();
  }
  function cancel() {
    release();
    voice.clearError();
    setPending(false);
    setFailure('');
    voice.cancel();
  }
  /** Stops audio without aborting an active answer's remaining silent captions. */
  function mute() {
    if (muteActive) {
      muteActive();
      return;
    }
    cancel();
  }

  async function warm(explicitSlug?: string) {
    if (account.aborted) return;
    try {
      let slug = explicitSlug;
      if (!slug) {
        const catalog = await api<{ character_options?: CharacterOption[] }>('/api/characters', { signal: account });
        if (account.aborted) return;
        slug = himeSlug(catalog.character_options ?? []);
      }
      void whoSpeaks().catch(() => {});
      await api('/api/companion/voice/warm', { ...json('POST', { character: slug }), signal: account });
    } catch {
      /* Warm-up is best-effort and must never disturb the room. */
    }
  }

  async function speak(text: string) {
    if (!text.trim() || account.aborted || !['idle', 'playing'].includes(voice.phase())) return;
    cancel();
    const control = owner = new AbortController();
    account.addEventListener('abort', cancel, { once: true });
    setPending(true);
    try {
      const catalog = await api<{ character_options?: CharacterOption[] }>('/api/characters', { signal: control.signal });
      if (control.signal.aborted) return;
      const slug = himeSlug(catalog.character_options ?? []);
      spokenText = text;
      await voice.speak(slug, text, slug);
    } catch (reason) {
      if (!control.signal.aborted) setFailure(message(reason));
    } finally {
      if (owner === control) {
        account.removeEventListener('abort', cancel);
        owner = undefined;
        activeMedia = undefined;
        setPending(false);
        sample = () => quiet;
        spokenText = undefined;
      }
    }
  }

  /** A stocked line: its voice is usually made already, so it starts at once. */
  async function speakLine(text: string, id: string, started?: () => void) {
    if (!text.trim() || account.aborted || !['idle', 'playing'].includes(voice.phase())) return;
    cancel();
    const control = owner = new AbortController();
    let finish!: () => void;
    const mine: NonNullable<typeof line> = line = { control, heard: false, done: new Promise<void>(resolve => { finish = resolve; }) };
    account.addEventListener('abort', cancel, { once: true });
    setPending(true);
    try {
      const reply = await fetch(apiUrl(`/api/companion/lines/${encodeURIComponent(id)}/voice`), {
        credentials: 'same-origin', signal: control.signal,
      });
      if (!reply.ok) throw new ApiError(reply.status, '音声を生成できませんでした。');
      const clip = await reply.blob();
      if (control.signal.aborted) return;
      mine.heard = true;
      started?.();
      await playBlob(clip, control.signal);
    } catch {
      /* The words are on the screen. A touch never ends in an error. */
    } finally {
      finish();
      if (line === mine) line = undefined;
      if (owner === control) {
        account.removeEventListener('abort', cancel);
        owner = undefined;
        setPending(false);
      }
    }
  }

  async function fetchSentenceBlob(slug: string, text: string, signal: AbortSignal): Promise<Blob> {
    const reply = await api<SpeechReply>('/api/mobile-voice/speech', {
      ...json('POST', { character_name: slug, text }),
      signal,
      timeoutMs: speechTimeout,
    });
    if (!reply.audio_base64) throw new ApiError(502, '音声を生成できませんでした。');
    const data = Uint8Array.from(atob(reply.audio_base64), ch => ch.charCodeAt(0));
    const blob = new Blob([data], { type: 'audio/wav' });
    prepareAudio(blob, text, signal);
    return blob;
  }

  async function playBlob(audio: Blob, signal: AbortSignal, onPlaying?: () => void) {
    signal.throwIfAborted();
    const url = URL.createObjectURL(audio);
    try {
      const player = new Audio(url);
      observeMedia(player, audio, signal);
      await new Promise<void>((resolve, reject) => {
        let started = false;
        const firePlaying = () => {
          if (started || signal.aborted) return;
          started = true;
          onPlaying?.();
        };
        const hasEvents = typeof player.addEventListener === 'function';
        const stop = () => { done(); player.pause(); resolve(); };
        const done = () => {
          signal.removeEventListener('abort', stop);
          if (hasEvents) player.removeEventListener('playing', firePlaying);
        };
        signal.addEventListener('abort', stop, { once: true });
        if (hasEvents) player.addEventListener('playing', firePlaying);
        player.onended = () => { done(); resolve(); };
        player.onerror = () => { done(); reject(new Error('audio')); };
        player.play().then(() => {
          if (!hasEvents) firePlaying();
        }).catch(reason => { done(); reject(reason); });
      });
    } finally {
      URL.revokeObjectURL(url);
      activeMedia = undefined;
      sample = () => quiet;
    }
  }

  /** Who speaks and how long one request may be. Asked once: every answer starts sooner. */
  function whoSpeaks() {
    speaker ??= Promise.all([
      api<{ character_options?: CharacterOption[] }>('/api/characters', { signal: account }),
      api<Capabilities>('/api/mobile-voice/capabilities', { signal: account }),
    ]).then(([catalog, caps]) => {
      if (!caps.output_enabled) throw new ApiError(400, '音声出力が無効です。');
      return { slug: himeSlug(catalog.character_options ?? []), maxChars: caps.max_speech_chars > 0 ? caps.max_speech_chars : 200 };
    }).catch(reason => { speaker = undefined; throw reason; });
    return speaker;
  }

  /** An answer whose sentences may still be arriving. Each voice is made while the one before plays. */
  function speakAnswer(options: SpeakAnswerOptions = {}) {
    if (account.aborted || !['idle', 'playing'].includes(voice.phase())) return undefined;
    // What she is saying to fill the wait may finish; one that has no sound yet is dropped.
    const before = line?.heard ? line : undefined;
    if (before) {
      line = undefined;
      owner = undefined;
    }
    cancelAnswer();
    const control = owner = new AbortController(), { signal } = control;
    const audioControl = new AbortController();
    let muted = false;
    signal.addEventListener('abort', () => audioControl.abort(), { once: true });
    if (before) signal.addEventListener('abort', () => before.control.abort(), { once: true });
    muteActive = () => {
      if (muted || signal.aborted) return;
      muted = true;
      audioControl.abort();
      before?.control.abort();
      setPending(false);
      sample = () => quiet;
      options.onMute?.();
    };
    account.addEventListener('abort', cancel, { once: true });
    setPending(true);
    const list: string[] = [], clips: (Promise<Blob> | undefined)[] = [];
    let ended = false, at = 0, wake = () => {};
    let hadFailure = false;
    const ask = (index: number) => {
      const text = list[index];
      if (text === undefined || clips[index] || signal.aborted || muted || audioControl.signal.aborted) return;
      const clip = clips[index] = whoSpeaks().then(({ slug, maxChars }) => fetchSentenceBlob(slug, text.slice(0, maxChars), audioControl.signal));
      clip.catch(() => { /* Handled when its turn arrives. */ });
    };
    const run = async () => {
      try {
        for (; !signal.aborted; at++) {
          while (at >= list.length && !ended && !signal.aborted) await new Promise<void>(resolve => { wake = resolve; });
          if (at >= list.length || signal.aborted) return;
          const text = list[at]!;
          let shown = false;
          let shownAt = 0;
          const show = (voiced: boolean) => {
            if (shown || signal.aborted) return;
            shown = true;
            shownAt = Date.now();
            options.onSentence?.(at, text, voiced);
          };
          if (muted) {
            show(false);
            await waitMs(silentDurationMs(text), signal);
            continue;
          }
          let slowTimer: ReturnType<typeof setTimeout> | undefined;
          if (at === 0) {
            slowTimer = setTimeout(() => show(false), FIRST_VOICE_FALLBACK_MS);
          }
          ask(at);
          try {
            const clip = await clips[at]!;
            if (at === 0) await before?.done;
            clearTimeout(slowTimer);
            if (signal.aborted) return;
            if (muted) {
              if (!shown) {
                show(false);
                await waitMs(silentDurationMs(text), signal);
              } else {
                await waitMs(Math.max(0, silentDurationMs(text) - (Date.now() - shownAt)), signal);
              }
              continue;
            }
            ask(at + 1);
            await playBlob(clip, audioControl.signal, () => {
              if (shown) options.onLateVoice?.(at, text);
              else show(true);
            });
            if (muted && !signal.aborted) {
              if (!shown) {
                show(false);
                await waitMs(silentDurationMs(text), signal);
              } else {
                await waitMs(Math.max(0, silentDurationMs(text) - (Date.now() - shownAt)), signal);
              }
            }
          } catch (reason) {
            clearTimeout(slowTimer);
            if (signal.aborted) return;
            if (muted) {
              if (!shown) {
                show(false);
                await waitMs(silentDurationMs(text), signal);
              } else {
                await waitMs(Math.max(0, silentDurationMs(text) - (Date.now() - shownAt)), signal);
              }
              continue;
            }
            hadFailure = true;
            setFailure(message(reason));
            ask(at + 1);
            if (!shown) {
              show(false);
              await waitMs(silentDurationMs(text), signal);
            }
          }
        }
      } finally {
        if (owner === control) {
          account.removeEventListener('abort', cancel);
          muteActive = undefined;
          owner = undefined;
          activeMedia = undefined;
          setPending(false);
          sample = () => quiet;
          spokenText = undefined;
        }
        options.onEnd?.(signal.aborted ? 'aborted' : hadFailure ? 'failed' : 'done');
      }
    };
    signal.addEventListener('abort', () => wake(), { once: true });
    const done = run();
    return {
      done,
      get active() { return !signal.aborted; },
      add(sentences: readonly string[]) {
        for (const text of sentences) if (text.trim()) list.push(text.trim());
        ask(at); ask(at + 1);
        wake();
      },
      end() { ended = true; wake(); },
    };
  }

  function cancelAnswer() {
    muteActive = undefined;
    owner?.abort();
    owner = undefined;
    line?.control.abort();
    line = undefined;
    account.removeEventListener('abort', cancel);
    voice.clearError();
    setFailure('');
    voice.cancel();
  }

  /** Speaks sentences sequentially while prefetching 1 sentence ahead. */
  async function speakSentences(
    sentences: readonly string[],
    options: SpeakAnswerOptions = {},
  ) {
    if (!sentences.some(s => s.trim())) return;
    const answer = speakAnswer(options);
    answer?.add(sentences);
    answer?.end();
    await answer?.done;
  }

  async function record() {
    if (account.aborted) return;
    if (voice.phase() === 'recording') return voice.record();
    if (voice.phase() === 'starting' || voice.phase() === 'recognizing') return;
    cancel();
    const control = owner = new AbortController();
    account.addEventListener('abort', cancel, { once: true });
    try {
      await voice.record();
    } finally {
      if (control === owner) {
        owner = undefined;
        account.removeEventListener('abort', cancel);
      }
    }
  }

  return {
    speak, speakLine, speakSentences, speakAnswer, warm, volume, setVolume, record, cancel, mute, dispose, sample: () => sample(),
    phase: () => pending() ? 'playing' as const : voice.phase(),
    error: () => failure() || voice.error(),
  };
}
