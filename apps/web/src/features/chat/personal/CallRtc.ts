import { api, ApiError, json } from '../../../platform';
import { segment } from '../conversation';
import { characterAudio } from './CallAudio';
import { exchange, interrupt, liveRoot, type CallUpdate, type Channel, type Transport } from './CallProtocol';
import type { VoicePlayback } from './voice';

const reports = new Set(['session.created', 'response.created', 'response.done', 'error', 'interrupt']);
const disconnected = () => new ApiError(0, '音声の接続が切れました。', 'voice_disconnected');

function events(value: Channel, update: CallUpdate, signal: AbortSignal) {
  const seen = new Set<string>();
  let source = '';
  const text = { user: '', assistant: '' };
  const append = (speaker: 'user' | 'assistant', fragment: unknown, final: boolean) => {
    if (typeof fragment !== 'string' || !fragment) return;
    text[speaker] = ((final ? '' : text[speaker]) + fragment).slice(-4096);
    update.line(speaker, text[speaker]);
  };
  const report = (type: string, id?: string) => {
    if (!reports.has(type)) return;
    // Transcripts, tool arguments, credentials and the raw provider event
    // never cross this boundary. Only the server sideband persists turns.
    const event = { type, source: 'browser', ...(id ? {event_id: id} : {}) };
    return api(liveRoot + '/' + segment(value.id) + '/events', {
      ...json('POST', event), signal,
    }).catch(reason => {
      if (!signal.aborted && reason instanceof ApiError && [401,403,404,410].includes(reason.status)) {
        update.fail(reason);
      }
    });
  };
  function receive(data: unknown) {
    if (signal.aborted || typeof data !== 'string' || new TextEncoder().encode(data).length > 128 * 1024) return;
    let event: Record<string, unknown>;
    try { event = JSON.parse(data); } catch { return; }
    if (!event || typeof event.type !== 'string') return;
    const type = event.type;
    const raw = event.event_id ?? event.id;
    const id = typeof raw === 'string' && /^[a-zA-Z0-9._:-]{1,256}$/u.test(raw) ? raw : '';
    if (id) {
      if (seen.has(id)) return;
      if (seen.size >= 256) seen.delete(seen.values().next().value!);
      seen.add(id);
    }
    void report(type, id);
    switch (type) {
      case 'session.created':
        update.ready();
        break;
      case 'input_audio_buffer.speech_started':
        text.user = '';
        update.state('聞き取り中', true);
        break;
      case 'response.created':
        source = '';
        text.assistant = '';
        update.state('応答を生成中', false);
        break;
      case 'response.output_item.added':
        update.state('応答中', false);
        break;
      case 'response.done':
        update.state('聞き取り中', true);
        update.history();
        break;
      case 'conversation.item.input_audio_transcription.completed':
      case 'conversation.item.input_audio_transcription.done':
      case 'conversation.item.input_audio_transcription.delta':
        append('user', type.endsWith('.delta') ? event.delta : event.transcript, !type.endsWith('.delta'));
        break;
      case 'response.audio_transcript.delta':
      case 'response.audio_transcript.done':
      case 'response.output_audio_transcript.delta':
      case 'response.output_audio_transcript.done':
      case 'response.output_text.delta':
      case 'response.output_text.done': {
        const kind = type.includes('output_text') ? 'text' : 'audio';
        if (source && source !== kind) return;
        const part = type.endsWith('.delta') ? event.delta : event.text ?? event.transcript;
        if (typeof part === 'string' && part) source = kind;
        append('assistant', part, type.endsWith('.done'));
        break;
      }
      case 'error':
        update.fail(new ApiError(502, '音声サービスでエラーが発生しました。', 'voice_provider'));
        break;
    }
  }
  return { receive, report };
}

export async function connectRtc(
  value: Channel, microphone: MediaStream, character: string, playback: VoicePlayback,
  update: CallUpdate, signal: AbortSignal, context?: AudioContext,
): Promise<Transport> {
  if (context) {
    const audio = characterAudio(value.url, character, playback, update, signal, context);
    await audio.opened;
    signal.throwIfAborted();
    return connectPeer(value, microphone, character, playback, update, signal, audio.flush);
  }
  return connectPeer(value, microphone, character, playback, update, signal);
}

async function connectPeer(
  value: Channel, microphone: MediaStream, character: string, playback: VoicePlayback,
  update: CallUpdate, signal: AbortSignal, flush?: () => void,
): Promise<Transport> {
  const peer = new RTCPeerConnection();
  const wire = events(value, update, signal);
  let data: RTCDataChannel | undefined;
  let audio: HTMLAudioElement | undefined;
  const close = () => { if (!signal.aborted) update.fail(disconnected()); };
  signal.addEventListener('abort', () => {
    data?.close();
    peer.close();
    if (audio) {
      audio.pause();
      audio.srcObject = null;
    }
  }, { once: true });
  peer.onconnectionstatechange = () => {
    if (signal.aborted) return;
    if (peer.connectionState === 'connected') update.ready();
    else if (['disconnected','failed','closed'].includes(peer.connectionState)) close();
  };
  peer.oniceconnectionstatechange = () => {
    if (['disconnected','failed','closed'].includes(peer.iceConnectionState)) close();
  };
  peer.ontrack = event => {
    if (signal.aborted || event.track.kind !== 'audio' || flush) return;
    const stream = event.streams[0] ?? new MediaStream([event.track]);
    audio?.pause();
    const player = audio = new Audio();
    player.srcObject = stream;
    playback.stream(character, player, stream, signal);
    player.onerror = close;
    void player.play().catch(() => {
      if (!signal.aborted && audio === player) {
        update.fail(new ApiError(400, '音声の再生を許可してから再接続してください。', 'voice_player'));
      }
    });
  };
  for (const track of microphone.getAudioTracks()) peer.addTrack(track, microphone);
  const channel = data = peer.createDataChannel('oai-events');
  channel.onopen = () => { if (!signal.aborted) update.ready(); };
  channel.onmessage = event => wire.receive(event.data);
  channel.onclose = close;
  channel.onerror = close;
  const offer = await peer.createOffer();
  signal.throwIfAborted();
  await peer.setLocalDescription(offer);
  signal.throwIfAborted();
  const answer = await exchange(value, peer.localDescription?.sdp || offer.sdp || '', signal);
  signal.throwIfAborted();
  await peer.setRemoteDescription({ type: 'answer', sdp: answer });
  return {
    async interrupt() {
      signal.throwIfAborted();
      if (flush) {
        // The character transport owns interruption and generation rollover.
        // Do not cancel a second time through the native data channel.
        flush();
        await interrupt(value,signal);
      } else {
        if (channel.readyState !== 'open') throw disconnected();
        channel.send(JSON.stringify({ type: 'response.cancel' }));
      }
      await wire.report('interrupt');
      if (!signal.aborted) update.state('聞き取り中', true);
    },
  };
}
