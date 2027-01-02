import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { invalidateRequests } from '../../platform';
import { advanceLife, chooseActivity, createLife, durations, finishWork } from './life';
import { connectRoom, type Room } from './sync';

const now = 2_000_000;
const initial = (): Room => ({
  life: createLife(now), scene: 'home', gift: 'none', light: 'auto', weather: 'auto', decor: {},
});
function reply(revision: number, state: Room, owner = 'me') {
  return Response.json({
    companion_owner: owner,
    settings: { unrelated: 'untouched', companion_rooms: revision ? { 'hime.home': { revision, state } } : {} },
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(now);
  localStorage.clear();
});
afterEach(() => {
  invalidateRequests();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  localStorage.clear();
});

test('初期取得中の操作と既存状態を統合し、保存に所有者と版を付ける', async () => {
  const previous = { ...initial(), light: 'night' as const };
  const fetch = vi.fn(async (_url: string, options: RequestInit) => {
    if (options.method === 'PATCH') return reply(6, previous);
    return reply(5, previous);
  });
  vi.stubGlobal('fetch', fetch);
  const receive = vi.fn();
  const room = connectRoom('me', receive, vi.fn());
  room.save({ ...initial(), gift: 'tea' });
  await vi.advanceTimersByTimeAsync(1000);
  expect(receive).toHaveBeenLastCalledWith(expect.objectContaining({ gift: 'tea', light: 'night' }));
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(fetch.mock.calls[1]?.[1].body))).toEqual({
    expected_companion_owner: 'me', expected_companion_revision: 5,
    companion_rooms: { 'hime.home': { state: { ...previous, gift: 'tea' } } },
  });
  room.close();
});

test('409時に未反映の作品と他端末の変更を残し、削除済みの作品を復活させない', async () => {
  const before = finishWork(createLife(now), 'music', now);
  const next = finishWork(before, 'draw', now + 1);
  const remote = { ...initial(), gift: 'plush' as const };
  const fetch = vi.fn<(_url: string, options: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(reply(1, { ...initial(), life: before }))
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(reply(2, remote))
    .mockResolvedValueOnce(reply(3, remote));
  vi.stubGlobal('fetch', fetch);
  const receive = vi.fn();
  const room = connectRoom('me', receive, vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  room.save({ ...initial(), life: next, scene: 'sea' });
  await vi.advanceTimersByTimeAsync(1500);
  expect(fetch).toHaveBeenCalledTimes(4);
  const update = JSON.parse(String(fetch.mock.calls[3]?.[1].body));
  expect(update.expected_companion_revision).toBe(2);
  expect(update.companion_rooms['hime.home'].state).toMatchObject({ gift: 'plush', scene: 'sea', life: { works: [next.works[0]] } });
  room.close();
});

test('未対応サーバーへの書き込みや別ユーザーの状態読み込みを防ぎ、端末保存を分離する', async () => {
  const fetch = vi.fn(async (_url: string, _options: RequestInit) => reply(1, { ...initial(), scene: 'night' }, 'other'));
  vi.stubGlobal('fetch', fetch);
  const room = connectRoom('me', vi.fn(), vi.fn());
  room.save({ ...initial(), gift: 'tea' });
  await vi.advanceTimersByTimeAsync(800);
  room.close();
  const mine = vi.fn(), theirs = vi.fn();
  connectRoom('me', mine, vi.fn());
  connectRoom('them', theirs, vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  expect(mine).toHaveBeenLastCalledWith(expect.objectContaining({ gift: 'tea', scene: 'home' }));
  expect(theirs).toHaveBeenLastCalledWith(expect.objectContaining({ gift: 'none', scene: 'home' }));
  expect(fetch.mock.calls.every(([, init]) => !init.method)).toBe(true);
});

test('高頻度の操作はまとめ、閉じる直前の操作はすぐに送る', async () => {
  const fetch = vi.fn(async (_url: string, init: RequestInit) => reply(init.method ? 1 : 0, initial()));
  vi.stubGlobal('fetch', fetch);
  const room = connectRoom('me', vi.fn(), vi.fn());
  await vi.advanceTimersByTimeAsync(1);
  for (let x = 0; x < 20; x++) room.save({ ...initial(), decor: { sofa: { x, z: 5 } } });
  expect(fetch).toHaveBeenCalledTimes(1);
  room.close();
  await vi.advanceTimersByTimeAsync(1000);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(JSON.parse(String(fetch.mock.calls[1]?.[1].body)).companion_rooms['hime.home'].state.decor.sofa.x).toBe(19);
});

test('アカウントを切り替えたら保留中の保存を取り消す', async () => {
  const fetch = vi.fn(async () => reply(0, initial()));
  vi.stubGlobal('fetch', fetch);
  const room = connectRoom('me', vi.fn(), vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  room.save({ ...initial(), weather: 'snow' });
  invalidateRequests();
  await vi.advanceTimersByTimeAsync(1000);
  expect(fetch).toHaveBeenCalledTimes(1);
});

test('他タブの保存内容を受け取り、同時に動かした別の家具も維持する', async () => {
  const fetch = vi.fn(async (_url: string, init: RequestInit) => reply(init.method ? 3 : 1, initial()));
  vi.stubGlobal('fetch', fetch);
  const receive = vi.fn();
  const room = connectRoom('me', receive, vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  room.save({ ...initial(), decor: { sofa: { x: 45, z: 60 } } });
  const key = localStorage.key(0)!;
  const state = { ...initial(), decor: { desk: { x: -50, z: 40 } } };
  localStorage.setItem(key, JSON.stringify({ revision: 2, dirty: false, base: state, state }));
  window.dispatchEvent(new StorageEvent('storage', { key }));
  expect(receive).toHaveBeenLastCalledWith(expect.objectContaining({
    decor: { desk: { x: -50, z: 40 }, sofa: { x: 45, z: 60 } },
  }));
  await vi.advanceTimersByTimeAsync(1200);
  expect(JSON.parse(String(fetch.mock.calls[1]?.[1].body)).expected_companion_revision).toBe(2);
  room.close();
});

test('再取得しても版が進まない競合では自動再試行を繰り返さない', async () => {
  const fetch = vi.fn(async (_url: string, init: RequestInit) =>
    init.method === 'PATCH' ? Response.json({}, { status: 409 }) : reply(1, initial()));
  vi.stubGlobal('fetch', fetch);
  const room = connectRoom('me', vi.fn(), vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  room.save({ ...initial(), gift: 'flower' });
  await vi.advanceTimersByTimeAsync(10_000);
  expect(fetch).toHaveBeenCalledTimes(3);
});

function unfinishedScore(): Room {
  const room = initial();
  room.life.activity = 'music';
  room.life.elapsed.music = durations.music - 100;
  return room;
}

test('オフラインで読書を選んだ端末の再起動時に別端末で完成した曲が消えない', async () => {
  const original = unfinishedScore();
  const completed = advanceLife(original.life, now + 1000, false);
  expect(completed.works).toHaveLength(1);
  const fetch = vi.fn<(_url: string, options: RequestInit) => Promise<Response>>()
    .mockResolvedValueOnce(reply(1, original))
    .mockResolvedValueOnce(reply(2, { ...original, life: completed }))
    .mockImplementation(async (_url, options) =>
      reply(3, JSON.parse(String(options.body)).companion_rooms['hime.home'].state));
  vi.stubGlobal('fetch', fetch);
  const room = connectRoom('me', vi.fn(), vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  room.save({ ...original, life: chooseActivity(original.life, 'read', now + 10), gift: 'flower' });
  // Leave with a pending local edit. Only the other device continues composing.
  invalidateRequests();
  vi.setSystemTime(now + 1000);
  const received = vi.fn();
  const reopened = connectRoom('me', received, vi.fn());
  await vi.advanceTimersByTimeAsync(20);
  expect(fetch).toHaveBeenCalledTimes(3);
  const patch = JSON.parse(String(fetch.mock.calls[2]?.[1].body));
  expect(patch.expected_companion_revision).toBe(2);
  expect(patch.companion_rooms['hime.home'].state.life.works).toEqual(completed.works);
  expect(received).toHaveBeenLastCalledWith(expect.objectContaining({
    gift: 'flower', life: expect.objectContaining({ works: completed.works }),
  }));
  reopened.close();
});

test('サーバー復元時の未観測時間を表示だけに適用し、保存済みの比較元は進めない', async () => {
  const original = unfinishedScore();
  vi.setSystemTime(now + 1000);
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) =>
    init.method ? Response.json({}, { status: 503 }) : reply(1, original)));
  const received = vi.fn();
  const room = connectRoom('me', received, vi.fn());
  await vi.advanceTimersByTimeAsync(10);
  const cached = JSON.parse(localStorage.getItem(localStorage.key(0)!)!);
  expect(cached.base.life.updatedAt).toBe(now);
  expect(cached.base.life.works).toEqual([]);
  expect(received.mock.lastCall?.[0].life.works).toHaveLength(1);
  room.close();
});
