import { createSignal } from 'solid-js';
import type { VoicePlayback } from '../../characters/playback';
export type { VoicePlayback } from '../../characters/playback';
import { api, ApiError, json, message } from '../../../platform';
import { captureTinyAsr } from '../../tinyasr/capture';

/** The first line waits until the server has read the voice model (60 s queue + 600 s). */
export const speechTimeout = 670_000;

interface Capabilities {
  input_enabled: boolean;
  output_enabled: boolean;
  recognition_engine: string;
  max_recording_seconds: number;
  max_speech_chars: number;
}
interface VoiceScope {
  character_name?: string;
  project_id?: string;
  conversation_session_id?: string;
}

export function base64(blob: Blob) {
  return new Promise<string>((resolve, reject) => {
    const file = new FileReader();
    file.onload = () => resolve(String(file.result).split(',')[1] ?? '');
    file.onerror = () => reject(new ApiError(400, '録音を読み取れませんでした。'));
    file.readAsDataURL(blob);
  });
}

export function chunks(text: string, length: number) {
  const chars = Array.from(text);
  const parts: string[] = [];
  for (let from = 0; from < chars.length;) {
    let end = Math.min(from + length, chars.length);
    if (end !== chars.length) {
      for (let i = end; i > from + length / 2; --i) {
        if (/[。！？\n.!?]/u.test(chars[i - 1]!)) {
          end = i;
          break;
        }
      }
    }
    const part = chars.slice(from, end).join('').trim();
    if (part) parts.push(part);
    from = end;
  }
  return parts;
}

export async function playWave(audioBase64: string, character: string, signal: AbortSignal, playback?: VoicePlayback) {
  signal.throwIfAborted();
  const data = Uint8Array.from(atob(audioBase64), ch => ch.charCodeAt(0));
  const audio = new Blob([data], { type: 'audio/wav' });
  const url = URL.createObjectURL(audio);
  try {
    const player = new Audio(url);
    playback?.observe(character, player, audio, signal);
    await new Promise<void>((resolve, reject) => {
      const stop = () => { player.pause(); resolve(); };
      const done = () => signal.removeEventListener('abort', stop);
      signal.addEventListener('abort', stop, { once: true });
      player.onended = () => { done(); resolve(); };
      player.onerror = () => { done(); reject(new Error('audio')); };
      player.play().catch(reason => { done(); reject(reason); });
    });
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** TinyASR already detects pauses. For encoded microphone uploads keep the onset
 * in the recording, ignore short clicks and stop after 800 ms of quiet. */
function detectPause(device: MediaStream, finish: () => void) {
  const context = new AudioContext();
  try {
    const analyser = context.createAnalyser();
    context.createMediaStreamSource(device).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let speech = false, active = 0, quiet = 0;
    const interval = window.setInterval(() => {
      analyser.getFloatTimeDomainData(samples);
      let energy = 0;
      for (const value of samples) energy += value * value;
      if (Math.sqrt(energy / samples.length) >= .012) {
        quiet = 0;
        if (++active >= 3) speech = true;
      } else {
        active = 0;
        if (speech && ++quiet === 20) finish();
      }
    }, 40);
    return {
      heard: () => speech,
      dispose() { clearInterval(interval); void context.close(); },
    };
  } catch (reason) {
    void context.close();
    throw reason;
  }
}

/** A per-thread audio owner. Nothing is recorded or played without an explicit click. */
export function createVoice(scope: () => VoiceScope, append: (text: string) => void, playback?: VoicePlayback) {
  const [phase, setPhase] = createSignal<'idle' | 'starting' | 'recording' | 'recognizing' | 'playing'>('idle');
  const [error, setError] = createSignal('');
  const [playingId, setPlayingId] = createSignal('');
  const [heard, setHeard] = createSignal('');
  let owner: AbortController | undefined;
  let recorder: MediaRecorder | undefined;
  let finishLocal: (() => void) | undefined;
  let stream: MediaStream | undefined;
  let timer: number | undefined;
  let detector: ReturnType<typeof detectPause> | undefined;

  function stopMic() {
    clearTimeout(timer);
    detector?.dispose();
    detector = undefined;
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
    recorder = undefined;
    finishLocal = undefined;
  }

  function dispose() {
    owner?.abort();
    owner = undefined;
    if (recorder?.state === 'recording') recorder.stop();
    stopMic();
  }

  function cancel() {
    dispose();
    setPlayingId('');
    setHeard('');
    setPhase('idle');
  }

  async function record(mode: 'single' | 'conversation' = 'single') {
    const automatic = mode === 'conversation';
    if (finishLocal) {
      finishLocal();
      return;
    }
    if (recorder?.state === 'recording') {
      recorder.stop();
      return;
    }
    if (owner) return;
    const control = owner = new AbortController();
    const signal = control.signal;
    setError('');
    setPhase('starting');
    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new ApiError(400, 'このブラウザーでは録音できません。HTTPSの接続を確認してください。');
      }
      const caps = await api<Capabilities>('/api/mobile-voice/capabilities', { signal });
      if (!caps.input_enabled || !(caps.max_recording_seconds > 0)) throw new ApiError(400, '音声入力が無効です。');
      signal.throwIfAborted();
      if (caps.recognition_engine === 'tinyasr') {
        let started = false;
        try {
          const text = await captureTinyAsr(caps.max_recording_seconds, signal, {
            recording: finish => { started = true; finishLocal = finish; setPhase('recording'); },
            partial: setHeard,
            recognizing: () => { finishLocal = undefined; setPhase('recognizing'); },
          });
          signal.throwIfAborted();
          if (automatic && !text.trim()) return;
          if (!text.trim()) throw new ApiError(400, '音声を認識できませんでした。');
          append(text);
          return;
        } catch (reason) {
          // A browser that cannot run it records instead; the AoiTalk PC then uses the same model.
          if (started || signal.aborted) throw reason;
        }
      }
      if (typeof MediaRecorder === 'undefined') throw new ApiError(400, 'このブラウザーでは録音できません。');
      const mime = ['audio/webm', 'audio/mp4'].find(t => MediaRecorder.isTypeSupported(t));
      if (!mime) throw new ApiError(400, '録音できる音声形式がありません。');
      const device = await navigator.mediaDevices.getUserMedia({
        audio: automatic ? { echoCancellation: true, noiseSuppression: true, channelCount: 1 } : true,
      });
      if (signal.aborted) {
        device.getTracks().forEach(track => track.stop());
        return;
      }
      stream = device;
      const capture = recorder = new MediaRecorder(device, { mimeType: mime, audioBitsPerSecond: 64_000 });
      const data: Blob[] = [];
      const finished = new Promise<void>((resolve, reject) => {
        capture.ondataavailable = e => data.push(e.data);
        capture.onstop = () => resolve();
        capture.onerror = () => reject(new ApiError(400, '録音中に問題が起きました。'));
      });
      if (automatic) {
        detector = detectPause(device, () => {
          if (capture.state === 'recording') capture.stop();
        });
      }
      capture.start();
      setPhase('recording');
      timer = window.setTimeout(() => {
        if (capture.state === 'recording') capture.stop();
      }, caps.max_recording_seconds * 1000);
      await finished;
      signal.throwIfAborted();
      if (automatic && !detector?.heard()) return;
      stopMic();
      setPhase('recognizing');
      const blob = new Blob(data, { type: mime });
      if (!blob.size || blob.size > 2 * 1024 * 1024) throw new ApiError(400, '録音を短くしてやり直してください。');
      const { conversation_session_id, project_id } = scope();
      const audio_base64 = await base64(blob);
      signal.throwIfAborted();
      const result = await api<{ text: string }>('/api/mobile-voice/transcriptions', {
        ...json('POST', { conversation_session_id, project_id, audio_base64, mime_type: mime }), signal,
      });
      if (automatic && !result.text?.trim()) return;
      if (!result.text?.trim()) throw new ApiError(400, '音声を認識できませんでした。');
      if (!signal.aborted) append(result.text);
    } catch (reason) {
      if (!signal.aborted) setError(reason instanceof ApiError ? message(reason) : 'マイクの接続と使用許可を確認してください。');
    } finally {
      if (owner === control) cancel();
    }
  }

  async function speak(id: string, text: string, character: string) {
    const toggle = playingId() === id;
    cancel();
    setError('');
    if (toggle) return;
    const control = owner = new AbortController();
    const signal = control.signal;
    setPlayingId(id);
    setPhase('playing');
    try {
      const caps = await api<Capabilities>('/api/mobile-voice/capabilities', { signal });
      if (!caps.output_enabled || !Number.isSafeInteger(caps.max_speech_chars) || caps.max_speech_chars <= 0) {
        throw new ApiError(400, '読み上げが無効です。');
      }
      const currentScope = scope();
      for (const part of chunks(text, caps.max_speech_chars)) {
        signal.throwIfAborted();
        const reply = await api<{ audio_base64: string }>('/api/mobile-voice/speech', {
          ...json('POST', { ...currentScope, character_name: character, text: part }), signal, timeoutMs: speechTimeout,
        });
        signal.throwIfAborted();
        await playWave(reply.audio_base64, character, signal, playback);
      }
    } catch (reason) {
      if (!signal.aborted) setError(reason instanceof ApiError ? message(reason) : '音声を再生できませんでした。');
    } finally {
      if (owner === control) cancel();
    }
  }

  return { phase, error, heard, playingId, speak, record, cancel, dispose, clearError: () => setError('') };
}
