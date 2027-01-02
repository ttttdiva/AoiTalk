import { ApiError, wsUrl } from '../../../platform';
import type { VoicePlayback } from './voice';
import type { CallUpdate } from './CallProtocol';

type Header = { generation_id: string; sequence: number };

const failed = () => new ApiError(0, 'キャラクター音声の接続が切れました。', 'voice_audio');

/** The server owns the generation and sends a segment header followed by its
 * binary frame. Acknowledge actual playback, never queueing or interruption. */
export function characterAudio(
  url: string, character: string, playback: VoicePlayback,
  update: CallUpdate, signal: AbortSignal, context: AudioContext,
) {
  const socket = new WebSocket(wsUrl(url + '/audio'));
  socket.binaryType = 'arraybuffer';
  let generation = '';
  let sequence = -1;
  let pending: Header | undefined;
  let active: AudioBufferSourceNode | undefined;
  let epoch = new AbortController();
  let queued = 0;
  let queue = Promise.resolve();
  function flush() {
    epoch.abort();
    epoch = new AbortController();
    pending = undefined;
    generation = '';
    sequence = -1;
    queued = 0;
    queue = Promise.resolve();
    active?.stop();
    active?.disconnect();
    active = undefined;
  }

  const opened = new Promise<void>((resolve, reject) => {
    socket.onopen = () => resolve();
    const disconnected = () => {
      if (signal.aborted) return;
      reject(failed());
      update.fail(failed());
    };
    socket.onclose = disconnected;
    socket.onerror = disconnected;
    signal.addEventListener('abort', () => {
      flush();
      socket.close();
      reject(signal.reason);
    }, { once: true });
  });

  async function play(header: Header, data: ArrayBuffer, token: AbortSignal) {
    if (token.aborted) return;
    const buffer = await context.decodeAudioData(data);
    if (token.aborted) return;
    const source = active = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    const segment = new AbortController();
    const stop = () => segment.abort();
    token.addEventListener('abort', stop, { once: true });
    try {
      const start = context.currentTime;
      playback.buffer(character, context, buffer, start, segment.signal);
      await new Promise<void>((resolve) => {
        source.onended = () => resolve();
        segment.signal.addEventListener('abort', () => resolve(), { once: true });
        source.start(start);
      });
      if (token.aborted || socket.readyState !== WebSocket.OPEN) return;
      socket.send(JSON.stringify({ type: 'audio.ack', ...header }));
    } finally {
      token.removeEventListener('abort', stop);
      stop();
      source.disconnect();
      if (active === source) active = undefined;
    }
  }

  socket.onmessage = event => {
    if (signal.aborted) return;
    const data: unknown = event.data;
    if (typeof data === 'string') {
      let message: Header & { type: string };
      try { message = JSON.parse(data); } catch { return; }
      if (!message || typeof message.generation_id !== 'string' || !message.generation_id) return;
      if (message.type === 'audio.generation') {
        if (generation !== message.generation_id) flush();
        generation = message.generation_id;
      } else if (message.type === 'audio.clear' && message.generation_id === generation) {
        flush();
      } else if (message.type === 'audio.segment') {
        pending = undefined;
        if (message.generation_id !== generation || !Number.isSafeInteger(message.sequence) || message.sequence <= sequence) return;
        sequence = message.sequence;
        pending = { generation_id: generation, sequence };
      }
      return;
    }
    const header = pending;
    pending = undefined;
    if (!header) return;
    if (!(data instanceof ArrayBuffer) || !data.byteLength || data.byteLength > 8 * 1024 ** 2 || queued >= 3) {
      update.fail(failed());
      return;
    }
    const token = epoch.signal;
    queued++;
    queue = queue.then(() => play(header, data, token)).catch(() => {
      if (!token.aborted) update.fail(failed());
    }).finally(() => { if (!token.aborted) queued--; });
  };
  return { opened, flush };
}
