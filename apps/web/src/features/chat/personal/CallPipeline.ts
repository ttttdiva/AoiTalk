import { api, ApiError, json } from '../../../platform';
import { path, stableId, submit, type Conversation } from '../conversation';
import type { ToolContext } from '../tools';
import { interrupt, type CallUpdate, type Channel, type Transport } from './CallProtocol';
import { base64, chunks, playWave, speechTimeout, type VoicePlayback } from './voice';

/** One explicit recording per turn. Assistant audio comes from the confirmed
 * conversation feed, not an uncommitted stream snapshot or dispatch response. */
export function connectPipeline(
  value: Channel, microphone: MediaStream, session: Conversation, host: ToolContext,
  include: boolean, playback: VoicePlayback, update: CallUpdate, signal: AbortSignal,
): Transport {
  const mime = ['audio/webm', 'audio/mp4'].find(type => MediaRecorder.isTypeSupported(type));
  if (!mime) throw new ApiError(400, '録音に対応する音声形式がありません。', 'voice_recorder');
  let turn = new AbortController();
  let capture: MediaRecorder | undefined;
  let send: (() => void) | undefined;
  let reply: Transport['observe'];
  let timer: number | undefined;
  let waiting = false;
  function clear() {
    clearTimeout(timer);
    turn.abort();
    reply = undefined;
    send = undefined;
    if (capture?.state === 'recording') capture.stop();
    capture = undefined;
    update.canSend(false);
  }
  signal.addEventListener('abort', clear, { once: true });
  function record() {
    clear();
    if (signal.aborted) return;
    const token = (turn = new AbortController()).signal;
    const data: Blob[] = [];
    const recorder = capture = new MediaRecorder(microphone, { mimeType: mime!, audioBitsPerSecond: 64_000 });
    recorder.ondataavailable = event => { if (!token.aborted) data.push(event.data); };
    recorder.onerror = () => {
      if (!token.aborted) update.fail(new ApiError(400, '録音に失敗しました。', 'voice_recorder'));
    };
    let submitted = false;
    recorder.onstop = () => {
      if (token.aborted) return;
      const blob = new Blob(data, {type: mime!});
      if (!submitted) {
        update.state('録音を停止しました。', false);
        send = () => deliver(blob, token);
        return;
      }
      deliver(blob, token);
    };
    send = () => {
      submitted = true;
      send = undefined;
      clearTimeout(timer);
      if (recorder.state === 'recording') recorder.stop();
    };
    recorder.start(250);
    update.canSend(true);
    update.state('録音中 · 30秒まで', true);
    timer = window.setTimeout(() => {
      if (!token.aborted && recorder.state === 'recording') recorder.stop();
    }, 30_000);
  }

  function deliver(blob: Blob, token: AbortSignal) {
    update.canSend(false);
    send = undefined;
    void submitAudio(blob, token).catch(reason => { if (!token.aborted) update.fail(reason); });
  }

  async function submitAudio(blob: Blob, token: AbortSignal) {
    if (!blob.size || blob.size > 2 * 1024 ** 2) {
      throw new ApiError(400, '録音を短くしてやり直してください。', 'voice_recording');
    }
    update.state('文字起こし中', false);
    const audio_base64 = await base64(blob);
    token.throwIfAborted();
    const result = await api<{text:string}>(value.url + '/pipeline/transcriptions', {
      ...json('POST', { audio_base64, mime_type: mime }), signal: token,
    });
    const text = result.text?.trim();
    if (!text) {
      record();
      update.state('聞き取れませんでした。', true);
      return;
    }
    token.throwIfAborted();
    if (host.live()) throw new ApiError(409, '別の応答が進行中のため、送信しませんでした。', 'voice_conflict');
    update.line('user', text);
    update.state('応答を生成中', false);
    const baseline = host.assistant()?.id;
    waiting = true;
    const { receipt } = await submit({
      session, settings: host.settings(), clientId: stableId(), createId: stableId(),
      files: [], saved: [], text, projectContext: include,
    }, token);
    token.throwIfAborted();
    reply = (live, row) => {
      if (token.aborted || live) return;
      if (!row?.content || row.id === baseline || row.session_id !== session.id ||
        (receipt.agent_run_id && row.metadata?.agent_run_id && row.metadata.agent_run_id !== receipt.agent_run_id)) return;
      waiting = false;
      reply = undefined;
      if (row.metadata?.is_error || ['cancelled','failed','error'].includes(row.metadata?.generation_status || '')) {
        update.fail(new ApiError(502, '応答を読み上げられません。会話履歴を確認してください。', 'voice_reply'));
        return;
      }
      update.line('assistant', row.content);
      update.state('読み上げ中', false);
      void speak(row.content, token).catch(reason => { if (!token.aborted) update.fail(reason); });
    };
    update.history();
    reply(host.live(), host.assistant());
  }
  async function speak(text: string, token: AbortSignal) {
    for (const part of chunks(text, 500)) {
      token.throwIfAborted();
      const wave = await api<{audio_base64:string}>(value.url + '/pipeline/speech', {
        ...json('POST', {text: part}), signal: token, timeoutMs: speechTimeout,
      });
      await playWave(wave.audio_base64, session.character_name, token, playback);
    }
    if (!token.aborted) record();
  }

  update.ready();
  record();
  return {
    send: () => send?.(),
    observe: (live, row) => reply?.(live, row),
    async interrupt() {
      const stop = waiting && host.live();
      waiting = false;
      clear();
      if (stop) {
        const result = await api<{success:boolean}>(path(session.id) + '/generation/stop', {method:'POST', signal});
        if (!result.success) throw new ApiError(409, '応答の停止を確認できませんでした。', 'voice_interrupt');
        update.history();
      }
      await interrupt(value, signal);
      if (!signal.aborted) record();
    },
  };
}
