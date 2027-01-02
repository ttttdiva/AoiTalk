import { afterEach, expect, test, vi } from 'vitest';
import { flush } from 'solid-js';
import { createCompanionVoice, mouthAt } from './voice';
import { invalidateRequests } from '../../platform';
import { LipTrack } from '../../../../../resources/companion-front/lips.js';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const closed = { open: 0, form: 0, speaking: false };

function makeTrack(rate = 100, frames = 30) {
  const w = Array.from({ length: frames }, (_, i) => (i >= 10 ? [0, 1, 0, 0, 0] : [1, 0, 0, 0, 0]));
  const vol = Array.from({ length: frames }, (_, i) => (i >= 10 ? 0.8 : 0));
  return new LipTrack({ version: 1, rate, vowels: 'aiueo', w, vol }, { smooth: 0.02, lead: 0 });
}

test('口形は音声チャンクの時刻を使い、LipTrack があれば母音形を返し無音や範囲外で閉じる', () => {
  const values = new Float32Array(2400);
  values.fill(.2, 1200);
  const buffer = { getChannelData: () => values, sampleRate: 24000, duration: .1 } as unknown as AudioBuffer;
  expect(mouthAt(0, buffer)).toEqual(closed);
  expect(mouthAt(.05, buffer).open).toBeGreaterThan(0);

  const track = makeTrack();
  expect(mouthAt(.02, buffer, track).open).toBe(0);
  const active = mouthAt(.2, undefined, track);
  expect(active.speaking).toBe(true);
  expect(active.open).toBeGreaterThan(0);
  expect(active.wide).toBeGreaterThan(0.5);
  expect(active.form).toBe(active.wide);
  expect(active.round).toBe(0);
  expect(mouthAt(.3, undefined, track)).toEqual(closed);
});

test('有効なヒメが見つからない場合はアシスタントにフォールバックしない', async () => {
  const request = vi.fn(async () => Response.json({
    current: 'other', character_options: [{ name: '葵', slug: 'other' }],
  }));
  vi.stubGlobal('fetch', request);
  const voice = createCompanionVoice(vi.fn());
  expect(request).not.toHaveBeenCalled();
  await voice.speak('おかえり');
  flush();
  expect(voice.error()).toContain('鳴花ヒメ');
  expect(request).toHaveBeenCalledTimes(1);
  expect(voice.phase()).toBe('idle');
});

test('音声はヒメの設定だけで生成し、アカウント切替時にプレイヤーも口も止める', async () => {
  const request = vi.fn(async (url: string, _init: RequestInit) => {
    if (url.endsWith('/characters')) return Response.json({
      current: 'other', character_options: [{ name: '鳴花 ヒメ', slug: 'local-hime' }],
    });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 100 });
    return Response.json({ audio_base64: 'AA==' });
  });
  vi.stubGlobal('fetch', request);
  const play = vi.fn(async () => {});
  const pause = vi.fn();
  vi.stubGlobal('Audio', class {
    paused = false;
    ended = false;
    readyState = 3;
    currentTime = .2;
    play = play;
    pause = pause;
  });
  const revoke = vi.fn();
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:test';
    static override revokeObjectURL = revoke;
  });
  const decoded = new Float32Array(12000);
  for (let i = 0; i < decoded.length; i++) decoded[i] = 0.25 * Math.sin((2 * Math.PI * 440 * i) / 24000);
  vi.stubGlobal('OfflineAudioContext', class {
    async decodeAudioData() {
      return { getChannelData: () => decoded, sampleRate: 24000, duration: 0.5 } as unknown as AudioBuffer;
    }
  });
  const limit = vi.spyOn(AbortSignal, 'timeout');
  const voice = createCompanionVoice(vi.fn());
  const speech = voice.speak('おかえり');
  await vi.waitFor(() => expect(play).toHaveBeenCalledOnce());
  expect(request.mock.calls.map(([url]) => url)).toEqual([
    '/api/characters', '/api/mobile-voice/capabilities', '/api/mobile-voice/speech',
  ]);
  expect(limit.mock.calls.map(([ms]) => ms)).toEqual([45_000, 45_000, 670_000]);
  expect(JSON.parse(String(request.mock.calls[2]![1].body))).toEqual({ character_name: 'local-hime', text: 'おかえり' });
  await vi.waitFor(() => expect(voice.sample().open).toBeGreaterThan(0));
  expect(voice.sample().wide).toBeTypeOf('number');
  expect(voice.sample().round).toBeTypeOf('number');
  invalidateRequests();
  await speech;
  flush();
  expect(voice.phase()).toBe('idle');
  expect(voice.sample()).toEqual(closed);
  expect(pause).toHaveBeenCalledOnce();
  expect(revoke).toHaveBeenCalledOnce();
});

test('壊れた・極端に短い波形では解析失敗時に音量方式へ戻る', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/characters')) return Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 100 });
    return Response.json({ audio_base64: 'AA==' });
  }));
  const play = vi.fn(async () => {});
  vi.stubGlobal('Audio', class {
    paused = false;
    ended = false;
    readyState = 3;
    currentTime = 0.002;
    play = play;
    pause = vi.fn();
  });
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = () => 'blob:short';
    static override revokeObjectURL = vi.fn();
  });
  // 20ms 未満の極端に短い波形: analyzeLips は例外を投げるが、RMS 方式へフォールバックする
  const shortWave = new Float32Array(200).fill(0.25);
  vi.stubGlobal('OfflineAudioContext', class {
    async decodeAudioData() {
      return { getChannelData: () => shortWave, sampleRate: 24000, duration: shortWave.length / 24000 } as unknown as AudioBuffer;
    }
  });
  const voice = createCompanionVoice(vi.fn());
  const speech = voice.speak('あ');
  await vi.waitFor(() => expect(play).toHaveBeenCalledOnce());
  await vi.waitFor(() => expect(voice.sample().open).toBeGreaterThan(0));
  expect(voice.sample().wide).toBeUndefined();
  expect(voice.sample().round).toBeUndefined();
  voice.cancel();
  await speech;
});

test('取消済みのキャラクター取得が戻っても合成を始めない', async () => {
  const delayed = Promise.withResolvers<Response>();
  const request = vi.fn(() => delayed.promise);
  vi.stubGlobal('fetch', request);
  const voice = createCompanionVoice(vi.fn());
  const speech = voice.speak('おかえり');
  voice.cancel();
  delayed.resolve(Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] }));
  await speech;
  expect(request).toHaveBeenCalledTimes(1);
  expect(voice.sample()).toEqual(closed);
});

test('マイクを利用できないエラーは閉じると消える', async () => {
  vi.stubGlobal('MediaRecorder', undefined);
  const voice = createCompanionVoice(vi.fn());
  await voice.record();
  flush();
  expect(voice.error()).toContain('録音');
  voice.cancel();
  flush();
  expect(voice.error()).toBe('');
});

function speaker() {
  const asked: string[] = [], played: { url: string; end: () => void }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/characters')) return Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 100 });
    if (url.endsWith('/voice')) return new Response(new Blob(['line']));
    asked.push(JSON.parse(String(init?.body)).text);
    return Response.json({ audio_base64: btoa('wav') });
  }));
  vi.stubGlobal('Audio', class {
    onended?: () => void; paused = false; ended = false; readyState = 4; currentTime = 0; volume = 1;
    constructor(readonly url: string) {}
    async play() { played.push({ url: this.url, end: () => this.onended?.() }); }
    pause() { this.paused = true; }
  });
  let made = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `clip-${++made}`);
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  return { asked, played };
}

test('返事は書いている途中の文から声にして、続きの文を足せる', async () => {
  const { asked, played } = speaker();
  const voice = createCompanionVoice(vi.fn());
  const heard: string[] = [];
  const answer = voice.speakAnswer({ onSentence: (_i, s) => heard.push(s) })!;
  answer.add(['やっほー！']);
  await vi.waitFor(() => expect(played).toHaveLength(1));
  expect(heard).toEqual(['やっほー！']);
  answer.add(['今日はなにする？']);
  await vi.waitFor(() => expect(asked).toEqual(['やっほー！', '今日はなにする？']));
  played[0]!.end();
  await vi.waitFor(() => expect(heard).toEqual(['やっほー！', '今日はなにする？']));
  answer.end();
  played[1]!.end();
  await answer.done;
  flush();
  expect(voice.phase()).toBe('idle');
});

test('待つ間のひとことは最後まで言い、返事の声はその間に作る', async () => {
  const { asked, played } = speaker();
  const voice = createCompanionVoice(vi.fn());
  void voice.speakLine('うーん', 'l1');
  await vi.waitFor(() => expect(played).toHaveLength(1));
  const heard: string[] = [];
  const answer = voice.speakAnswer({ onSentence: (_i, s) => heard.push(s) })!;
  answer.add(['苺がいい！']);
  answer.end();
  await vi.waitFor(() => expect(asked).toEqual(['苺がいい！']));
  expect(heard).toEqual([]);
  played[0]!.end();
  await vi.waitFor(() => expect(heard).toEqual(['苺がいい！']));
  voice.cancel();
  await answer.done;
  flush();
  expect(voice.phase()).toBe('idle');
});

test('声の合成が途中で失敗しても失敗した文と残りの文の字幕を文字数間隔で出し、エラー表示も残す', async () => {
  vi.useFakeTimers();
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/characters')) return Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 100 });
    const text = JSON.parse(String(init?.body)).text;
    if (text === '失敗する文。') return Response.json({ detail: 'tts fail' }, { status: 500 });
    return Response.json({ audio_base64: btoa('wav') });
  }));
  const played: { end: () => void }[] = [];
  vi.stubGlobal('Audio', class {
    onended?: () => void; paused = false; ended = false; readyState = 4; currentTime = 0; volume = 1;
    async play() { played.push({ end: () => this.onended?.() }); }
    pause() { this.paused = true; }
  });
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('clip-fail');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  const voice = createCompanionVoice(vi.fn());
  const heard: { index: number; text: string; voiced: boolean }[] = [];
  const ended = vi.fn();
  const answer = voice.speakAnswer({
    onSentence: (index: number, text: string, voiced: boolean) => heard.push({ index, text, voiced }),
    onEnd: ended,
  } as Parameters<typeof voice.speakAnswer>[0])!;
  answer.add(['失敗する文。', '次の文だよ。']);
  answer.end();
  await vi.advanceTimersByTimeAsync(100);
  expect(heard).toEqual([{ index: 0, text: '失敗する文。', voiced: false }]);
  flush();
  expect(voice.error()).not.toBe('');
  await vi.advanceTimersByTimeAsync(3000);
  expect(heard).toEqual([
    { index: 0, text: '失敗する文。', voiced: false },
    { index: 1, text: '次の文だよ。', voiced: true },
  ]);
  played[0]!.end();
  await answer.done;
  expect(ended).toHaveBeenCalledWith('failed');
  vi.useRealTimers();
});

test('最初の声まで6秒かかったら字幕を先に出し、遅れて声が来たらしぐさを二度出さず字幕だけ声に合わせる', async () => {
  vi.useFakeTimers();
  const slow = Promise.withResolvers<Response>();
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url.endsWith('/characters')) return Promise.resolve(Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] }));
    if (url.endsWith('/capabilities')) return Promise.resolve(Response.json({ output_enabled: true, max_speech_chars: 100 }));
    return slow.promise;
  }));
  const played: { firePlaying: () => void; end: () => void }[] = [];
  vi.stubGlobal('Audio', class {
    onended?: () => void; paused = false; ended = false; readyState = 4; currentTime = 0; volume = 1;
    private listeners = new Map<string, (() => void)[]>();
    addEventListener(type: string, fn: () => void) { this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]); }
    removeEventListener(type: string, fn: () => void) { this.listeners.set(type, (this.listeners.get(type) ?? []).filter(f => f !== fn)); }
    async play() {
      played.push({
        firePlaying: () => { for (const fn of this.listeners.get('playing') ?? []) fn(); },
        end: () => this.onended?.(),
      });
    }
    pause() { this.paused = true; }
  });
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('clip-slow');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  const voice = createCompanionVoice(vi.fn());
  const heard: string[] = [];
  const late: string[] = [];
  const answer = voice.speakAnswer({
    onSentence: (_i, s) => heard.push(s),
    onLateVoice: (_i, s) => late.push(s),
  } as Parameters<typeof voice.speakAnswer>[0])!;
  answer.add(['お待たせ！']);
  answer.end();
  await vi.advanceTimersByTimeAsync(5900);
  expect(heard).toEqual([]);
  await vi.advanceTimersByTimeAsync(200);
  expect(heard).toEqual(['お待たせ！']);
  expect(late).toEqual([]);
  slow.resolve(Response.json({ audio_base64: btoa('wav') }));
  await vi.advanceTimersByTimeAsync(50);
  expect(played).toHaveLength(1);
  played[0]!.firePlaying();
  expect(heard).toEqual(['お待たせ！']);
  expect(late).toEqual(['お待たせ！']);
  played[0]!.end();
  await answer.done;
  vi.useRealTimers();
});

test('onSentenceはAudioのplaying発火時に1回だけ呼び、playing前に失敗したら文字数間隔で出す', async () => {
  vi.useFakeTimers();
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/characters')) return Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'hime' }] });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 100 });
    return Response.json({ audio_base64: btoa('wav') });
  }));
  const players: { firePlaying: () => void; end: () => void; fail: () => void }[] = [];
  vi.stubGlobal('Audio', class {
    onended?: () => void; onerror?: () => void; paused = false; ended = false; readyState = 4; currentTime = 0; volume = 1;
    private listeners = new Map<string, (() => void)[]>();
    addEventListener(type: string, fn: () => void) { this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]); }
    removeEventListener(type: string, fn: () => void) { this.listeners.set(type, (this.listeners.get(type) ?? []).filter(f => f !== fn)); }
    async play() {
      players.push({
        firePlaying: () => { for (const fn of this.listeners.get('playing') ?? []) fn(); },
        end: () => this.onended?.(),
        fail: () => this.onerror?.(),
      });
    }
    pause() { this.paused = true; }
  });
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('clip-playing');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  const voice = createCompanionVoice(vi.fn());
  const heard: { text: string; voiced: boolean }[] = [];
  const answer = voice.speakAnswer({
    onSentence: (_i: number, text: string, voiced: boolean) => heard.push({ text, voiced }),
  } as Parameters<typeof voice.speakAnswer>[0])!;
  answer.add(['一文目。', '二文目。']);
  answer.end();
  await vi.advanceTimersByTimeAsync(50);
  expect(players).toHaveLength(1);
  // playing 前はまだ呼ばれない
  expect(heard).toEqual([]);
  players[0]!.firePlaying();
  players[0]!.firePlaying();
  expect(heard).toEqual([{ text: '一文目。', voiced: true }]);
  players[0]!.end();
  await vi.advanceTimersByTimeAsync(50);
  expect(players).toHaveLength(2);
  // 二文目は playing が来ずに失敗 → 字幕は出す
  players[1]!.fail();
  await vi.advanceTimersByTimeAsync(50);
  expect(heard).toEqual([{ text: '一文目。', voiced: true }, { text: '二文目。', voiced: false }]);
  await vi.advanceTimersByTimeAsync(3000);
  await answer.done;
  vi.useRealTimers();
});
