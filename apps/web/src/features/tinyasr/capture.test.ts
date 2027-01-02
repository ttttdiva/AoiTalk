import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { captureTinyAsr as Capture } from './capture';

vi.mock('./assets', () => ({
  loadAssets: vi.fn(async () => ({ wasm: new ArrayBuffer(1), vad: new ArrayBuffer(1), model: new ArrayBuffer(1) })),
}));

let capture: typeof Capture;
beforeEach(async () => {
  vi.resetModules();
  capture = (await import('./capture')).captureTinyAsr;
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function setup(boots = true) {
  const track = { stop: vi.fn(), onended: null };
  const getUserMedia = vi.fn(async () => ({ getTracks: () => [track] }));
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
  const terminate = vi.fn();
  const posted: { type: string; samples?: Float32Array }[] = [];
  let hear: ((data: unknown) => void) | undefined;
  const made = vi.fn();
  vi.stubGlobal('Worker', class {
    onmessage?: ((event: { data: unknown }) => void) | null;
    terminate = terminate;
    constructor() { hear = data => this.onmessage?.({ data }); made(); }
    postMessage(message: { type: string }) {
      posted.push(message);
      if (message.type === 'init') queueMicrotask(() => this.onmessage?.({ data: { type: boots ? 'ready' : 'error' } }));
    }
  });
  const processor: { connect: () => void; onaudioprocess?: (event: unknown) => void } = { connect: vi.fn() };
  vi.stubGlobal('AudioContext', class {
    async close() {}
    async resume() {}
    createMediaStreamSource() { return { connect: vi.fn() }; }
    createScriptProcessor() { return processor; }
  });
  const say = (type: string, text = '') => hear?.({ type, text });
  const start = (signal = new AbortController().signal, seconds = 5) => {
    const ready = Promise.withResolvers<() => void>();
    const on = { recording: ready.resolve, partial: vi.fn(), recognizing: vi.fn() };
    return { result: capture(seconds, signal, on), ready: ready.promise, on };
  };
  return { track, getUserMedia, terminate, posted, made, processor, say, start };
}

test('話し終えると手動停止を待たずに確定し、次の発話では読み込み済みのモデルを使う', async () => {
  const mic = setup();
  const first = mic.start();
  await first.ready;
  const samples = new Float32Array([0, .25]);
  mic.processor.onaudioprocess!({ inputBuffer: { getChannelData: () => samples } });
  expect(mic.posted.at(-1)).toEqual({ type: 'pcm', samples });
  mic.say('partial', '春');
  expect(first.on.partial).toHaveBeenCalledWith('春');
  mic.say('final', '春です。');
  await expect(first.result).resolves.toBe('春です。');
  expect(mic.track.stop).toHaveBeenCalledOnce();
  const second = mic.start();
  await second.ready;
  mic.say('final', '夏です。');
  await expect(second.result).resolves.toBe('夏です。');
  expect(mic.made).toHaveBeenCalledOnce();
  expect(mic.terminate).not.toHaveBeenCalled();
});

test.each(['手動', '上限'])('%s停止は確定を待つ前にマイクを解放する', async mode => {
  const mic = setup();
  const run = mic.start(undefined, mode === '上限' ? .01 : 5);
  const finish = await run.ready;
  if (mode === '手動') finish();
  await vi.waitFor(() => expect(run.on.recognizing).toHaveBeenCalledOnce());
  expect(mic.track.stop).toHaveBeenCalledOnce();
  expect(mic.posted.at(-1)).toEqual({ type: 'finish' });
  mic.say('final', '確定');
  await expect(run.result).resolves.toBe('確定');
});

test('取り消すとマイクを解放し、結果を返さない', async () => {
  const mic = setup();
  const control = new AbortController();
  const run = mic.start(control.signal);
  await run.ready;
  control.abort();
  await expect(run.result).rejects.toMatchObject({ name: 'AbortError' });
  expect(mic.track.stop).toHaveBeenCalledOnce();
  expect(mic.posted.at(-1)).toEqual({ type: 'cancel' });
});

test('読み込めないときはマイクを開かず、次に試すと作り直す', async () => {
  const mic = setup(false);
  await expect(mic.start().result).rejects.toThrow('model');
  await expect(mic.start().result).rejects.toThrow('model');
  expect(mic.getUserMedia).not.toHaveBeenCalled();
  expect(mic.made).toHaveBeenCalledTimes(2);
  expect(mic.terminate).toHaveBeenCalledTimes(2);
});
