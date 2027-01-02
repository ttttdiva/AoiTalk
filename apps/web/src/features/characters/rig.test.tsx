import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import { RigPanel } from './Rig';
import { ChatRig } from './ChatRig';
import { createVoicePlayback } from './playback';
import * as engine from './rig-runtime';

const build = (id: string, revision: number) => ({ id, revision, display_name: '白樺', status: 'ready',
  model_format: 'seethrough-rig', package_available: true });
const list = (active_revision: string | null) => ({
  active_revision, character_id: 'character', production_enabled: false, builds: [build('b', 2), build('a', 1),
    { ...build('lost', 0), package_available: false }],
});
const respond = (body: unknown, status = 200) => Response.json(body, { status });
const button = (name: string) => screen.getByRole('button', { name });
const click = (name: string) => { fireEvent.click(button(name)); flush(); };
const base = '/api/characters/manage/character/rig';

function runtime() {
  const dispose = vi.fn();
  const pause = vi.fn();
  const model = {
    dispose, pause, resume: vi.fn(), step: vi.fn(), resize: vi.fn(),
    setConversation: vi.fn(), setExpression: vi.fn(), setView: vi.fn(), setMouth: vi.fn(),
    capabilities: { expressions: ['neutral', 'happy'], views: ['face', 'full'], mouth: true,
      playbackSettings: [], coreRef: 'canonical' },
  };
  return { model, dispose, pause, value: { runtime: model, snapshot: { editable: false } } as unknown as engine.Host };
}

function mount() {
  const [actor, setActor] = createSignal('u1');
  const [online, setOnline] = createSignal(true);
  const page = render(() => <RigPanel actor={actor()} online={online()} id="character" slug="summer"
    voice={false} edit={() => {}} protect={() => {}} registerGuard={() => () => {}}/>);
  return { ...page, setActor, setOnline };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('制作無効でも候補を確認でき、確定後だけ選択を変えて以前の版へ戻せる', async () => {
  const loaded = vi.spyOn(engine, 'loadRig').mockImplementation(async () => runtime().value);
  let active = 'a';
  const writes: string[] = [];
  const caller = vi.fn(async (url: string, init: RequestInit) => {
    if (url === base + '/active') {
      expect(init.method).toBe('PUT');
      active = JSON.parse(String(init.body)).revision;
      writes.push(active);
      return respond({ success: true });
    }
    if (url === base + '/import') return respond(build('b', 2));
    return respond(list(active));
  });
  vi.stubGlobal('fetch', caller);
  const { artifact } = await captureArtifact(async () => {
    mount();
    await screen.findByRole('button', { name: '一時停止' });
    expect(screen.queryByRole('button', { name: '白樺 · v0 をプレビュー' })).toBeNull();
    fireEvent.change(screen.getByLabelText('モデルパッケージを取り込む'), {
      target: { files: [new File(['fixture'], 'sample.zip')] },
    });
    await waitFor(() => expect(button('確認して使用')).toBeEnabled());
    expect(writes).toEqual([]);
    click('確認して使用');
    await screen.findByRole('button', { name: '前のモデルに戻す' });
    expect(writes).toEqual(['b']);
    click('前のモデルに戻す');
    await waitFor(() => expect(writes).toEqual(['b', 'a']));
    expect(loaded.mock.calls.every(call => call[2] !== 'lost')).toBe(true);
  }, { scenario: 'avatar-activation' });
  expectNoDiagnostics(artifact);
});

test('所有者を変えた後の応答は表示せず、読み込み中のモデルを破棄する', async () => {
  const pending = Promise.withResolvers<engine.Host>();
  const old = runtime();
  const loader = vi.spyOn(engine, 'loadRig').mockReturnValue(pending.promise);
  const caller = vi.fn().mockResolvedValueOnce(respond(list('a'))).mockResolvedValueOnce(respond({}, 403));
  vi.stubGlobal('fetch', caller);
  const view = mount();
  await waitFor(() => expect(loader).toHaveBeenCalledOnce());
  view.setActor('u2'); flush();
  await screen.findByRole('button', { name: '再試行' });
  expect(loader.mock.calls[0]?.[4].aborted).toBe(true);
  pending.resolve(old.value);
  await waitFor(() => expect(old.dispose).toHaveBeenCalledOnce());
  expect(screen.queryByLabelText('summer のアバター')).toBeNull();
  expect(screen.queryByText(/白樺/)).toBeNull();
});

test('会話の接続を失ったらアバターを消し、再認可されるまで旧版を使わない', async () => {
  const loaded = runtime();
  vi.spyOn(engine, 'loadRig').mockResolvedValue(loaded.value);
  const calls = vi.fn().mockResolvedValueOnce(respond(list('a'))).mockResolvedValueOnce(respond({}, 403));
  vi.stubGlobal('fetch', calls);
  const [available, setAvailable] = createSignal(true);
  const host = {
    actor: () => 'u', id: () => 't', session: () => ({ id: 't', character_name: 'summer' }),
    available, live: () => false, assistant: () => undefined, last: () => undefined,
    settings: () => ({}), navigate: vi.fn(),
  };
  const { artifact } = await captureArtifact(async () => {
    render(() => <ChatRig host={host} playback={createVoicePlayback()} recording={false} hide={() => {}}/>);
    await screen.findByRole('button', { name: '一時停止' });
    setAvailable(false); flush();
    await waitFor(() => expect(loaded.dispose).toHaveBeenCalledOnce());
    expect(screen.queryByLabelText('会話アバター')).toBeNull();
    setAvailable(true); flush();
    await waitFor(() => expect(calls).toHaveBeenCalledTimes(2));
    expect(screen.queryByLabelText('会話アバター')).toBeNull();
  }, { scenario: 'avatar-revocation' });
  expectNoDiagnostics(artifact);
});

test('別キャラクターの設定なら描画・画像取得を行わず、資産読取は常に認証付きno-store', async () => {
  const calls = vi.fn(async (url: string) => respond(url.endsWith('manifest.json') ? {} :
    { character_id: 'other', build_id: 'a', mode: 'conversation-v1' }));
  vi.stubGlobal('fetch', calls);
  await expect(engine.loadRig(document.createElement('canvas'), 'character', 'a', 'conversation-v1',
    new AbortController().signal)).rejects.toMatchObject({ status: 409 });
  expect(calls).toHaveBeenCalledTimes(2);
  for (const call of calls.mock.calls) {
    expect((call as unknown[])[1]).toMatchObject({
      cache: 'no-store', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
    });
  }
});

test('設定は版とマニフェスト照合を要求し、比較モードでは変更を送らない', async () => {
  const initial = { character_id: 'c', build_id: 'a', mode: 'conversation-v1', revision: 3, editable: true,
    schema_version: 1, manifest_sha256: 'b'.repeat(64) } as engine.Preferences;
  const caller = vi.fn().mockResolvedValueOnce(respond({ ...initial, revision: 4 }));
  vi.stubGlobal('fetch', caller);
  const signal = new AbortController().signal;
  await engine.saveSettings(initial, null, signal);
  expect(caller.mock.calls[0]?.[1]).toMatchObject({ method: 'DELETE',
    body: JSON.stringify({ expected_revision: 3, manifest_sha256: initial.manifest_sha256 }) });
  await expect(engine.saveSettings({ ...initial, mode: 'comparison-v1' }, null, signal)).rejects.toMatchObject({ status: 409 });
  expect(caller).toHaveBeenCalledTimes(1);
});

test('口の動きは再生位置だけから取得する。旧音声の終了で新しい再生を停止しない', () => {
  const playback = createVoicePlayback();
  const old = new AbortController(), next = new AbortController();
  const context = { state: 'running', currentTime: 2.5 } as AudioContext;
  const buffer = { sampleRate: 2000, duration: 1, getChannelData: () => new Float32Array(2000).fill(.2, 1000) } as unknown as AudioBuffer;
  playback.buffer('a', context, buffer, 2.5, old.signal);
  expect(playback.sample().open).toBe(0);
  playback.buffer('b', context, buffer, 2, next.signal);
  old.abort(); flush();
  expect(playback.speaker()).toBe('b');
  expect(playback.sample()).toEqual({ open: 1, speaking: true });
  next.abort(); flush();
  expect(playback.sample()).toEqual({ open: 0, speaking: false });
});

test('タブに戻っても読み込み済みアバターを再取得・再描画しない', async () => {
  const loaded = runtime();
  const loader = vi.spyOn(engine, 'loadRig').mockResolvedValue(loaded.value);
  const calls = vi.fn().mockResolvedValue(respond(list('a')));
  vi.stubGlobal('fetch', calls);
  const host = {
    actor: () => 'u', session: () => ({ id: 't', character_name: 'summer' }),
    available: () => true, live: () => false, assistant: () => undefined, last: () => undefined,
    settings: () => ({}), navigate: vi.fn(),
  };
  render(() => <ChatRig host={host} playback={createVoicePlayback()} recording={false} hide={() => {}}/>);
  await screen.findByRole('button', { name: '一時停止' });
  fireEvent.focus(window);
  document.dispatchEvent(new Event('visibilitychange'));
  flush();
  await Promise.resolve();
  expect(calls).toHaveBeenCalledOnce();
  expect(loader).toHaveBeenCalledOnce();
  expect(loaded.dispose).not.toHaveBeenCalled();
  expect(screen.getByLabelText('会話アバター')).toBeVisible();
});

test('検証済み資産はキャッシュから返し、呼び出し側の変更で汚れない', async () => {
  const { webcrypto } = await import('node:crypto');
  vi.stubGlobal('crypto', webcrypto);
  const bytes = new TextEncoder().encode('model-bytes');
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const read = vi.fn(async () => bytes.buffer.slice(0) as ArrayBuffer);
  const signal = new AbortController().signal;
  const first = await engine.verifiedAsset('cache-test/build/model.json/' + digest,
    bytes.byteLength, digest, signal, read);
  new Uint8Array(first)[0] = 0;
  const second = await engine.verifiedAsset('cache-test/build/model.json/' + digest,
    bytes.byteLength, digest, signal, read);
  expect(read).toHaveBeenCalledOnce();
  expect(new TextDecoder().decode(second)).toBe('model-bytes');
});
