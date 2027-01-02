import { createSignal, flush } from 'solid-js';
import { fireEvent, render, screen } from '@solidjs/testing-library';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { RoomTurn } from '../chat/roomLink';
import { Front, type FrontSaid, type FrontSay } from './Front';
import Companion from './Companion';

vi.mock('./sync', () => ({ connectRoom: () => ({ save: vi.fn(), close: vi.fn() }) }));
vi.mock('./Stage', () => ({ Stage: () => <div data-testid="stage" /> }));
vi.mock('./Media', () => ({ Media: () => null }));
vi.mock('./Mind', () => ({ default: () => null }));

interface FakePlayer {
  firePlaying: () => void;
  end: () => void;
  paused: () => boolean;
}

function setupAudioAndFetch(speechHandler?: (text: string, signal?: AbortSignal) => Promise<Response>) {
  const players: FakePlayer[] = [];
  vi.stubGlobal('Audio', class {
    onended?: () => void;
    onerror?: () => void;
    paused = false;
    ended = false;
    readyState = 4;
    currentTime = 0;
    volume = 1;
    private listeners = new Map<string, (() => void)[]>();
    addEventListener(type: string, fn: () => void) {
      this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]);
    }
    removeEventListener(type: string, fn: () => void) {
      this.listeners.set(type, (this.listeners.get(type) ?? []).filter(f => f !== fn));
    }
    async play() {
      players.push({
        firePlaying: () => { for (const fn of this.listeners.get('playing') ?? []) fn(); },
        end: () => { this.ended = true; this.onended?.(); },
        paused: () => this.paused,
      });
    }
    pause() { this.paused = true; }
  });
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:sync-test');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/characters')) return Response.json({ character_options: [{ name: '鳴花ヒメ', slug: 'meika_hime' }] });
    if (url.endsWith('/capabilities')) return Response.json({ output_enabled: true, max_speech_chars: 200 });
    if (url.includes('/api/mobile-voice/speech')) {
      const text = JSON.parse(String(init?.body ?? '{}')).text as string;
      if (speechHandler) return speechHandler(text, init?.signal ?? undefined);
      return Response.json({ audio_base64: btoa('wav') });
    }
    if (url.includes('/api/companion/lines')) return Response.json({ lines: [] });
    if (url.includes('/api/companion/moment')) return Response.json({ away_seconds: null, topics: [] });
    return Response.json({});
  }));
  return players;
}

function attachFrame(title = '正面ホーム') {
  const frame = screen.getByTitle(title) as HTMLIFrameElement;
  const posted: Record<string, unknown>[] = [];
  vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation((data: unknown) => {
    if (data && typeof data === 'object') posted.push(data as Record<string, unknown>);
  });
  Object.assign(frame.contentWindow!, { himeModel: {} });
  frame.dispatchEvent(new Event('load'));
  return { frame, posted };
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

test('2: 話している途中で次の発言を送っても、遅れて届く古いonEnd(aborted)が新しい考え中と字幕を消さない', async () => {
  const players = setupAudioAndFetch();
  const [turn, setTurn] = createSignal<RoomTurn>({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ' });
  render(() => <Companion standalone={false} owner="one" session="s1" back={() => {}} turn={turn} />);
  flush();
  await Promise.resolve();
  const { posted } = attachFrame();
  posted.length = 0;

  // 1つ目の返事が話し始める
  setTurn({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ',
    reply: { id: 'r1', text: '最初の返事だよ。', input: 'やあ', failed: false } });
  flush();
  await vi.waitFor(() => expect(players.length).toBeGreaterThanOrEqual(1));
  players.at(-1)!.firePlaying();
  flush();
  posted.length = 0;

  // 話している途中で次の発言を送信（busy: true）
  setTurn({ session: 's1', busy: true, composing: false, resident: true, name: '鳴花ヒメ' });
  flush();
  // 古い speakAnswer の finally -> onEnd('aborted') のマイクロタスクが全部走るのを待つ
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  flush();

  const states = posted.filter(m => m.type === 'companion-state');
  expect(states.at(-1)?.thinking).toBe(true);
  // 待つ間のひとことが出た後に古い clear:true が来て消えていないこと
  const sayAndClear = posted.filter(m => m.type === 'companion-say' || (m.type === 'companion-said' && m.clear));
  expect(sayAndClear.at(-1)?.type).toBe('companion-say');
});

test('3: interrupt()とthinkAloud()が同じまとまりで動いてもFrontはclearを先、新しい台詞を後に送る', async () => {
  setupAudioAndFetch();
  const [turn, setTurn] = createSignal<RoomTurn>({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ' });
  render(() => <Companion standalone={false} owner="one" session="s1" back={() => {}} turn={turn} />);
  flush();
  await Promise.resolve();
  const { posted } = attachFrame();
  posted.length = 0;

  setTurn({ session: 's1', busy: true, composing: false, resident: true, name: '鳴花ヒメ' });
  flush();

  const sayAndSaid = posted.filter(m => m.type === 'companion-say' || m.type === 'companion-said');
  expect(sayAndSaid.length).toBeGreaterThanOrEqual(2);
  const clearIndex = sayAndSaid.findIndex(m => m.type === 'companion-said' && m.clear === true);
  const sayIndex = sayAndSaid.findIndex(m => m.type === 'companion-say');
  expect(clearIndex).toBeGreaterThanOrEqual(0);
  expect(sayIndex).toBeGreaterThan(clearIndex);
});

test('4: 前のclearが残っていても、後から開いた3Dの読み込み待ちの新しい台詞は消えない', async () => {
  const say: FrontSay = {
    seq: 2, text: '最初の3D台詞だよ', mood: 'happy', strength: 0.7, gesture: 'nod', voiced: false,
  };
  const said: FrontSaid = { seq: 1, clear: true };
  render(() => <Front page="front3d" session="offline" say={say} said={said} />);
  flush();
  await Promise.resolve();

  const { posted } = attachFrame('3Dモデル');
  const says = posted.filter(m => m.type === 'companion-say');
  expect(says).toHaveLength(1);
  expect(says[0]?.text).toBe('最初の3D台詞だよ');
});

test('5a: 返事を待っている途中で声をオフにしても待っている返事は取り消されず、考え中を続けて文字で出す', async () => {
  setupAudioAndFetch();
  let aborted = false;
  const replyPromise = Promise.withResolvers<{ text: string; mood: 'happy' }>();
  const binding = vi.fn(async (_input: unknown, signal: AbortSignal) => {
    signal.addEventListener('abort', () => { aborted = true; });
    return replyPromise.promise;
  });

  render(() => <Companion standalone={false} owner="one" back={() => {}} binding={binding} />);
  flush();
  await Promise.resolve();
  const { posted } = attachFrame();
  posted.length = 0;

  const input = screen.getByRole('textbox');
  fireEvent.input(input, { target: { value: '元気？' } });
  flush();
  fireEvent.click(screen.getByRole('button', { name: '送信' }));
  flush();
  expect(binding).toHaveBeenCalledOnce();
  expect(posted.filter(m => m.type === 'companion-state').at(-1)?.thinking).toBe(true);

  // 返事待ち中に声をオフにする
  fireEvent.click(screen.getByRole('button', { name: '読み上げ' }));
  flush();
  expect(aborted).toBe(false);
  expect(posted.filter(m => m.type === 'companion-state').at(-1)?.thinking).toBe(true);

  // 返事が届いたら文字（voiced: false）で出る
  replyPromise.resolve({ text: '元気だよ！', mood: 'happy' });
  await vi.waitFor(() => {
    flush();
    expect(posted.filter(m => m.type === 'companion-say').at(-1)?.text).toBe('元気だよ！');
  });

  const lastSay = posted.filter(m => m.type === 'companion-say').at(-1);
  expect(lastSay?.text).toBe('元気だよ！');
  expect(lastSay?.voiced).toBe(false);
  expect(posted.filter(m => m.type === 'companion-state').at(-1)?.thinking).toBe(false);
});

test('5b: 話している途中で声をオフにすると今の文の字幕は文字数時間で消し、残りの文も字幕で読める', async () => {
  vi.useFakeTimers();
  const players = setupAudioAndFetch();
  const [turn, setTurn] = createSignal<RoomTurn>({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ' });
  render(() => <Companion standalone={false} owner="one" session="s1" back={() => {}} turn={turn} />);
  flush();
  await vi.advanceTimersByTimeAsync(0);
  const { posted } = attachFrame();
  posted.length = 0;
  players.length = 0;

  setTurn({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ',
    reply: { id: 'r1', text: '一文目だよ。二文目も読んでね。', input: '話して', failed: false } });
  flush();
  await vi.advanceTimersByTimeAsync(50);
  expect(players).toHaveLength(1);
  players[0]!.firePlaying();
  flush();
  expect(posted.filter(m => m.type === 'companion-say').at(-1)?.text).toBe('一文目だよ。');
  posted.length = 0;

  // 1文目の再生途中で声オフ
  fireEvent.click(screen.getByRole('button', { name: '読み上げ' }));
  flush();
  await vi.advanceTimersByTimeAsync(0);
  expect(players[0]!.paused()).toBe(true);
  // 即消し（clear:true）ではなく通常終了通知（文字数時間で消す）
  const saidAfterMute = posted.filter(m => m.type === 'companion-said');
  expect(saidAfterMute.some(m => m.clear === true)).toBe(false);
  expect(saidAfterMute.length).toBeGreaterThanOrEqual(1);

  // 文字数時間の経過後、2文目が声なし字幕で出る
  await vi.advanceTimersByTimeAsync(3500);
  flush();
  const secondSay = posted.filter(m => m.type === 'companion-say').find(m => m.text === '二文目も読んでね。');
  expect(secondSay).toBeDefined();
  expect(secondSay?.voiced).toBe(false);
});

test('6: 新しい会話でsessionが無しから新IDに変わっても考え中と途中の声を維持し、別会話切替では消す', async () => {
  const players = setupAudioAndFetch();
  const [session, setSession] = createSignal<string | undefined>(undefined);
  const [turn, setTurn] = createSignal<RoomTurn>({ session: '', busy: false, composing: false, resident: true, name: '鳴花ヒメ' });
  render(() => <Companion standalone={false} owner="one" session={session()} back={() => {}} turn={turn} />);
  flush();
  await Promise.resolve();
  attachFrame();

  // 新しい会話で最初の発言を送信し、1文目を書き終える
  setTurn({ session: '', busy: true, composing: false, resident: true, name: '鳴花ヒメ', writing: 'はじめまして！' });
  flush();
  await vi.waitFor(() => expect(players.length).toBeGreaterThanOrEqual(1));

  // サーバーが新しい会話IDを払い出す（props.session が undefined -> 'new-1' に変化）
  setSession('new-1');
  setTurn({ session: 'new-1', busy: true, composing: false, resident: true, name: '鳴花ヒメ', writing: 'はじめまして！' });
  flush();
  await Promise.resolve();

  // 作り直された Front が thinking: true を受け取り、進行中の声も止められていない
  const { posted: newPosted } = attachFrame();
  expect(newPosted.filter(m => m.type === 'companion-state').at(-1)?.thinking).toBe(true);
  expect(players.at(-1)!.paused()).toBe(false);

  // 別の会話（'other-2'）へ切り替えたら全部消す
  setSession('other-2');
  flush();
  await Promise.resolve();
  const { posted: otherPosted } = attachFrame();
  expect(otherPosted.filter(m => m.type === 'companion-state').at(-1)?.thinking).toBe(false);
  expect(players.at(-1)!.paused()).toBe(true);
});

test('7: 6秒で先出しした1文目に遅れて声が来たら、しぐさを二度出さずに声の終わりまで字幕を出す', async () => {
  vi.useFakeTimers();
  const slow = Promise.withResolvers<Response>();
  const players = setupAudioAndFetch(() => slow.promise);
  const [turn, setTurn] = createSignal<RoomTurn>({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ' });
  render(() => <Companion standalone={false} owner="one" session="s1" back={() => {}} turn={turn} />);
  flush();
  await vi.advanceTimersByTimeAsync(0);
  const { posted } = attachFrame();
  posted.length = 0;
  players.length = 0;

  setTurn({ session: 's1', busy: false, composing: false, resident: true, name: '鳴花ヒメ',
    reply: { id: 'r1', text: 'お待たせ！', input: '待ってる', failed: false } });
  flush();

  // 6秒経過で先出し字幕（voiced: false）
  await vi.advanceTimersByTimeAsync(6100);
  flush();
  const earlySay = posted.filter(m => m.type === 'companion-say' && m.text === 'お待たせ！');
  expect(earlySay).toHaveLength(1);
  expect(earlySay[0]?.voiced).toBe(false);

  // さらに時間が経ってから声が到着し再生開始
  await vi.advanceTimersByTimeAsync(4000);
  slow.resolve(Response.json({ audio_base64: btoa('wav') }));
  await vi.advanceTimersByTimeAsync(50);
  expect(players).toHaveLength(1);
  players[0]!.firePlaying();
  flush();

  const lateSays = posted.filter(m => m.type === 'companion-say' && m.text === 'お待たせ！');
  expect(lateSays).toHaveLength(2);
  expect(lateSays[1]?.voiced).toBe(true);
  expect(lateSays[1]?.captionOnly).toBe(true);
  expect(lateSays[1]?.gesture).toBe('none');
  players[0]!.end();
  await vi.advanceTimersByTimeAsync(0);
});
