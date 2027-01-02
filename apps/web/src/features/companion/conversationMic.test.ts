import { render } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { invalidateRequests } from '../../platform';
import { captureTinyAsr } from '../tinyasr/capture';
import { createConversationMic } from './conversationMic';

vi.mock('../tinyasr/capture', () => ({ captureTinyAsr: vi.fn() }));
vi.mock('../local-tts/store', () => ({ localTtsStore: { speaking: () => false } }));

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function setup(engine = 'tinyasr') {
  vi.useFakeTimers();
  const sendVoice = vi.fn();
  const send = vi.fn();
  const [blocked, setBlocked] = createSignal(false);
  const [busy, setBusy] = createSignal(false);
  const track = { stop: vi.fn() };
  const getUserMedia = vi.fn(async () => ({ getTracks: () => [track] }));
  vi.stubGlobal('navigator', { ...navigator, mediaDevices: { getUserMedia } });
  const fetch = vi.fn(async (url: string, _init: RequestInit) => Response.json(url.endsWith('/capabilities')
    ? { input_enabled: true, max_recording_seconds: 3, recognition_engine: engine }
    : { text: '次の質問' }));
  vi.stubGlobal('fetch', fetch);
  let mic!: ReturnType<typeof createConversationMic>;
  const mounted = render(() => {
    mic = createConversationMic({
      session: () => 'room', blocked, embedded: true, send,
      turn: () => ({ session: 'room', resident: true, composing: false, sendVoice, busy: busy(), voiceProject: 'p' }),
    });
    return null;
  });
  const advance = async (ms = 350) => {
    flush();
    await vi.advanceTimersByTimeAsync(ms);
    flush();
  };
  return { mic, sendVoice, send, setBlocked, setBusy, advance, track, fetch, mounted };
}

test('発話を会話へ送り、応答と再生の終了後に再開する。停止後の認識は送らない', async () => {
  const turns: { result: ReturnType<typeof Promise.withResolvers<string>>; signal: AbortSignal }[] = [];
  vi.mocked(captureTinyAsr).mockImplementation(async (_, signal, on) => {
    on.recording(vi.fn());
    const result = Promise.withResolvers<string>();
    turns.push({ result, signal });
    return result.promise;
  });
  const { mic, sendVoice, send, setBlocked, setBusy, advance } = setup();
  mic.toggle();
  await advance();
  expect(mic.phase()).toBe('recording');
  turns[0]!.result.resolve(' 一言目 ');
  await advance(1);
  expect(sendVoice).toHaveBeenCalledWith('一言目');
  expect(send).not.toHaveBeenCalled();
  setBusy(true);
  await advance(500);
  setBlocked(true);
  setBusy(false);
  await advance(500);
  expect(mic.enabled()).toBe(true);
  expect(turns).toHaveLength(1);
  setBlocked(false);
  await advance();
  turns[1]!.result.resolve('二言目');
  await advance();
  expect(sendVoice).toHaveBeenLastCalledWith('二言目');
  setBlocked(true);
  await advance();
  expect(turns[2]!.signal.aborted).toBe(true);
  turns[2]!.result.resolve('読み上げ音声');
  setBlocked(false);
  await advance();
  mic.toggle();
  expect(turns[3]!.signal.aborted).toBe(true);
  turns[3]!.result.resolve('取り消し');
  await advance(1000);
  expect(sendVoice).toHaveBeenCalledTimes(2);
  expect(turns).toHaveLength(4);
  expect(mic.enabled()).toBe(false);
});

test('無音はアップロードせず、話し終わると既存の文字起こしへ送り、アカウント切替で終了する', async () => {
  let level = 0;
  vi.stubGlobal('FileReader', class {
    onload?: () => void;
    result = 'data:audio/webm;base64,c3BlZWNo';
    readAsDataURL() { this.onload?.(); }
  });
  vi.stubGlobal('AudioContext', class {
    createAnalyser() { return { fftSize: 128, getFloatTimeDomainData: (data: Float32Array) => data.fill(level) }; }
    createMediaStreamSource() { return { connect() {} }; }
    async close() {}
  });
  vi.stubGlobal('MediaRecorder', class {
    static isTypeSupported() { return true; }
    state = 'inactive';
    ondataavailable?: (e: {data: Blob}) => void;
    onstop?: () => void;
    start() { this.state = 'recording'; }
    stop() { this.state = 'inactive'; this.ondataavailable?.({ data: new Blob(['speech']) }); this.onstop?.(); }
  });
  const { mic, fetch, sendVoice, track, advance } = setup('whisper');
  mic.toggle();
  await advance(3700);
  expect(track.stop).toHaveBeenCalledOnce();
  expect(fetch.mock.calls.every(([url]) => url.endsWith('/capabilities'))).toBe(true);
  level = .05;
  await advance(240);
  level = 0;
  await advance(500);
  expect(sendVoice).not.toHaveBeenCalled();
  await advance(800);
  const stt = fetch.mock.calls.find(([url]) => url.endsWith('/transcriptions'));
  expect(JSON.parse(String(stt?.[1].body))).toMatchObject({ project_id: 'p', conversation_session_id: 'room' });
  expect(sendVoice).toHaveBeenCalledWith('次の質問');
  invalidateRequests();
  await advance(1000);
  expect(track.stop).toHaveBeenCalledTimes(3);
  expect(mic.enabled()).toBe(false);
});
test('マイク利用不可なら再試行を繰り返さない', async () => {
  const { mic, fetch, advance } = setup('whisper');
  vi.stubGlobal('MediaRecorder', undefined);
  mic.toggle();
  await advance(1000);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(mic.enabled()).toBe(false);
  expect(mic.error()).toContain('録音');
});

test('許可待ちに画面を閉じた場合はマイクが開いた直後に解放する', async () => {
  const { mic, mounted, advance, track, sendVoice } = setup('whisper');
  const permission = Promise.withResolvers<{ getTracks: () => (typeof track)[] }>();
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: () => permission.promise } });
  vi.stubGlobal('MediaRecorder', class { static isTypeSupported() { return true; } });
  mic.toggle();
  await advance();
  mounted.unmount();
  permission.resolve({ getTracks: () => [track] });
  await advance();
  expect(track.stop).toHaveBeenCalledOnce();
  expect(sendVoice).not.toHaveBeenCalled();
});
