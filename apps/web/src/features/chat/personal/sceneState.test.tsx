import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { ToolContext } from '../tools';
import { createSceneState, DEFAULT_SCENE, SAVE_DELAY } from './SceneState';

const stored = { mood: 'calm', pacing: 'fast', intensity: 0.2, variables: { dialogueStyle: 'formal', initiative: '10', 'ext:tension': '5' } };
const policy = (extra: object = {}) => ({ engine: 'vellium', enabled: true, budget_chars: 900,
  vellium: { chatMode: 'rp', authorNote: 'keep it quiet', responseLanguage: 'ja' }, ...extra });

function mount(options: { scene?: unknown; status?: number; policy?: object; conflicts?: number; people?: { id: string; name: string }[] } = {}) {
  let conflicts = options.conflicts ?? 0;
  let generation = 3;
  let saved = options.policy ?? policy();
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (url.endsWith('/scene-state')) {
      if (init?.method === 'PUT') return Response.json(body);
      return options.scene === undefined
        ? Response.json({ detail: '場面の状態がありません。' }, { status: options.status ?? 404 })
        : Response.json(options.scene);
    }
    if (url.endsWith('/character-engine')) return Response.json({ characters: options.people ?? [{ id: 'c1', name: 'ヒメ' }] });
    if (url.includes('/character-engine/')) {
      if (init?.method === 'PUT') {
        if (conflicts-- > 0) return Response.json({ detail: '競合しました。' }, { status: 409 });
        saved = body.policy as object;
        generation += 1;
      }
      return Response.json({ generation, policy: saved });
    }
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  const navigate = vi.fn();
  const store = createSceneState({ id: () => 's1', navigate } as unknown as ToolContext);
  return { caller, navigate, store };
}

const writes = (caller: ReturnType<typeof mount>['caller'], part: string) => caller.mock.calls
  .filter(([url, init]) => init?.method === 'PUT' && String(url).includes(part))
  .map(([, init]) => JSON.parse(String(init!.body)));
const open = async (store: ReturnType<typeof mount>['store']) => {
  await store.dialog.load(new AbortController().signal);
  render(() => store.dialog.body());
};
const input = (name: string, value: string) => {
  fireEvent.input(screen.getByRole(name === 'ムード' ? 'textbox' : 'slider', { name }), { target: { value } });
  flush();
};

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('保存のない会話は原版の既定値を表示し、遅延して自動保存する', async () => {
  const { caller, store } = mount();
  await open(store);
  expect((screen.getByLabelText('ムード') as HTMLInputElement).value).toBe('teasing');
  expect((screen.getByLabelText('ペーシング') as HTMLSelectElement).value).toBe('slow');
  expect((screen.getByLabelText('会話スタイル') as HTMLSelectElement).value).toBe('teasing');
  expect((screen.getByRole('slider', { name: '強度' }) as HTMLInputElement).value).toBe('0.7');
  expect(screen.getByRole('slider', { name: '感情の深さ' }).getAttribute('aria-valuetext')).toBe('75%、深い');
  expect(writes(caller, '/scene-state')).toEqual([]);
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/scene-state')).toEqual([DEFAULT_SCENE]);
});

test('連続した入力は 1 回にまとめて保存し、未知の変数を保つ', async () => {
  const { caller, store } = mount({ scene: stored });
  await open(store);
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/scene-state')).toEqual([]);
  // 値のない軸は原版と同じ 60%。
  expect((screen.getByRole('slider', { name: '描写量' }) as HTMLInputElement).value).toBe('60');
  input('ムード', 'warm');
  await vi.advanceTimersByTimeAsync(SAVE_DELAY - 100);
  input('ムード', 'warmer');
  input('強度', '0.9');
  input('主体性', '35');
  fireEvent.change(screen.getByLabelText('ペーシング'), { target: { value: 'balanced' } });
  fireEvent.change(screen.getByLabelText('会話スタイル'), { target: { value: 'tender' } });
  flush();
  await vi.advanceTimersByTimeAsync(SAVE_DELAY - 1);
  expect(writes(caller, '/scene-state')).toEqual([]);
  await vi.advanceTimersByTimeAsync(1);
  expect(writes(caller, '/scene-state')).toEqual([{ mood: 'warmer', pacing: 'balanced', intensity: 0.9,
    variables: { dialogueStyle: 'tender', initiative: '35', 'ext:tension': '5' } }]);
  expect(screen.getByText('保存しました', { selector: 'p' })).toBeTruthy();
});

test('送信前の flush は待たずに書き込み、何も無ければ何もしない', async () => {
  const { caller, store } = mount({ scene: stored });
  await open(store);
  expect(store.flush()).toBeUndefined();
  input('ムード', 'tense');
  await store.flush();
  expect(writes(caller, '/scene-state')).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/scene-state')).toHaveLength(1);
});

test('読み込みの失敗は既定値で上書きしない', async () => {
  const { caller, store } = mount({ status: 500 });
  await expect(store.load()).rejects.toThrow();
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/scene-state')).toEqual([]);
});

test('作者ノートは最新の世代と設定に重ねて保存し、競合は読み直して 1 回だけ再送する', async () => {
  const { caller, store } = mount({ scene: stored, conflicts: 1 });
  await open(store);
  const note = screen.getByRole('textbox', { name: '作者ノート' }) as HTMLTextAreaElement;
  expect(note.value).toBe('keep it quiet');
  fireEvent.input(note, { target: { value: 'slow' } });
  fireEvent.input(note, { target: { value: 'slow burn' } });
  flush();
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  const sent = writes(caller, '/character-engine/c1');
  expect(sent).toHaveLength(2);
  expect(sent[1]).toEqual({ generation: 3, policy: policy({
    vellium: { chatMode: 'rp', authorNote: 'slow burn', responseLanguage: 'ja' } }) });
});

test('Vellium が無効なら作者ノートは編集できず、設定画面へ移れる', async () => {
  const { navigate, store } = mount({ scene: stored, policy: policy({ enabled: false }) });
  await open(store);
  expect((screen.getByRole('textbox', { name: '作者ノート' }) as HTMLTextAreaElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: '記憶と状態を開く' }));
  expect(navigate).toHaveBeenCalledWith('characters', 'c1', 's1');
});

test('Pure chat の間は場面状態を編集できない', async () => {
  const { store } = mount({ scene: stored, policy: policy({ vellium: { chatMode: 'pure_chat' } }) });
  await open(store);
  expect(screen.getByRole('group', { name: '場面の状態' })).toBeDisabled();
  expect((screen.getByRole('textbox', { name: '作者ノート' }) as HTMLTextAreaElement).disabled).toBe(true);
});

test('作者ノートの読み込みに失敗しても場面は編集でき、空のノートを保存しない', async () => {
  const { caller, store } = mount({ scene: stored });
  const reply = caller.getMockImplementation()!;
  caller.mockImplementation(async (url, init) => url.includes('/character-engine/')
    ? Response.json({ detail: '混雑しています。' }, { status: 503 }) : reply(url, init));
  await open(store);
  expect(screen.getByRole('alert').textContent).toContain('作者ノートを読み込めませんでした。');
  expect(screen.queryByRole('button', { name: '保存し直す' })).not.toBeInTheDocument();
  expect((screen.getByRole('textbox', { name: '作者ノート' }) as HTMLTextAreaElement).disabled).toBe(true);
  input('ムード', 'warm');
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/scene-state')).toHaveLength(1);
  caller.mockImplementation(reply);
  fireEvent.click(screen.getByRole('button', { name: '再試行' }));
  await vi.advanceTimersByTimeAsync(0);
  flush();
  expect((screen.getByRole('textbox', { name: '作者ノート' }) as HTMLTextAreaElement).value).toBe('keep it quiet');
  expect(writes(caller, '/character-engine/')).toEqual([]);
});

test('グループでは作者ノートの対象を選べる', async () => {
  const { caller, store } = mount({ scene: stored, people: [{ id: 'c1', name: 'ヒメ' }, { id: 'c2', name: 'ミコト' }] });
  await open(store);
  fireEvent.change(screen.getByLabelText('作者ノートの対象'), { target: { value: 'c2' } });
  await vi.advanceTimersByTimeAsync(0);
  flush();
  fireEvent.input(screen.getByRole('textbox', { name: '作者ノート' }), { target: { value: 'for mikoto' } });
  flush();
  await vi.advanceTimersByTimeAsync(SAVE_DELAY);
  expect(writes(caller, '/character-engine/c2')).toHaveLength(1);
  expect(writes(caller, '/character-engine/c1')).toHaveLength(0);
});
