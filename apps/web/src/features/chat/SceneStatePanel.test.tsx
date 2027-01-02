import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { ContextRail } from './ContextRail';
import { SceneStatePanel, type SceneState } from './SceneStatePanel';

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  sessionStorage.removeItem('aoitalk:chat-rail-tab');
});

test('loads scene state and immediately autosaves outfit stage and quick condition tag changes', async () => {
  const initial: SceneState = {
    outfit_stage: 'clothed',
    outfit_description: '青い制服',
    condition_tags: ['sweat'],
    location: '校庭',
    pose: '立っている',
    expression: '笑顔',
  };
  const calls: { url: string; method: string; body?: Record<string, unknown> | undefined }[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
    calls.push({ url, method, body });
    if (method === 'GET') {
      return jsonResponse({ success: true, scene_state: initial, is_default: false });
    }
    if (method === 'PUT') {
      return jsonResponse({
        success: true,
        scene_state: { ...initial, ...body },
        is_default: false,
      });
    }
    return jsonResponse({ success: false }, 404);
  });

  render(() => <SceneStatePanel id="sess-1" online={true} />);

  const tagsInput = await screen.findByLabelText<HTMLInputElement>('タグ一覧（カンマ区切り）');
  await waitFor(() => expect(tagsInput.value).toBe('sweat'));
  expect(screen.getByRole('button', { name: '着衣' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: '汗' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByLabelText<HTMLInputElement>('場所').value).toBe('校庭');
  expect(screen.getByLabelText<HTMLTextAreaElement>(/着替え・衣装指定/).value).toBe('青い制服');

  fireEvent.click(screen.getByRole('button', { name: 'はだけ' }));
  flush();
  await waitFor(() => {
    const put = calls.find(c => c.method === 'PUT');
    expect(put?.url).toBe('/api/conversations/sess-1/outfit-state');
    expect(put?.body?.outfit_stage).toBe('disheveled');
  });
  expect(screen.getByRole('button', { name: 'はだけ' })).toHaveAttribute('aria-pressed', 'true');
  await screen.findByText('保存済み');

  fireEvent.click(screen.getByRole('button', { name: '濡れ' }));
  flush();
  await waitFor(() => {
    const puts = calls.filter(c => c.method === 'PUT');
    expect(puts).toHaveLength(2);
    expect(puts[1]?.body?.condition_tags).toEqual(['sweat', 'wet']);
  });
  expect(tagsInput.value).toBe('sweat, wet');
  expect(screen.getByRole('button', { name: '濡れ' })).toHaveAttribute('aria-pressed', 'true');
});

test('debounces text edits, syncs comma-separated tags with quick toggles, and resets via DELETE', async () => {
  vi.useFakeTimers();
  const initial: SceneState = {
    outfit_stage: 'clothed',
    outfit_description: '',
    condition_tags: [],
    location: '',
    pose: '',
    expression: '',
  };
  const calls: { url: string; method: string; body?: Record<string, unknown> | undefined }[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
    calls.push({ url, method, body });
    if (method === 'GET') {
      return jsonResponse({ success: true, scene_state: initial, is_default: true });
    }
    if (method === 'PUT') {
      return jsonResponse({
        success: true,
        scene_state: { ...initial, ...body },
        is_default: false,
      });
    }
    if (method === 'DELETE') {
      return jsonResponse({
        success: true,
        scene_state: initial,
        is_default: true,
      });
    }
    return jsonResponse({ success: false }, 404);
  });

  render(() => <SceneStatePanel id="sess-2" online={true} />);
  await vi.runAllTimersAsync();
  flush();

  const tagsInput = screen.getByLabelText<HTMLInputElement>('タグ一覧（カンマ区切り）');
  fireEvent.input(tagsInput, { target: { value: 'torn clothes, mud' } });
  flush();
  expect(screen.getByRole('button', { name: '破れ' })).toHaveAttribute('aria-pressed', 'true');

  const locationInput = screen.getByLabelText<HTMLInputElement>('場所');
  fireEvent.input(locationInput, { target: { value: '雨の路地裏' } });
  flush();

  expect(calls.filter(c => c.method === 'PUT')).toHaveLength(0);
  expect(screen.getByRole('status')).toHaveTextContent('保存中…');

  await vi.advanceTimersByTimeAsync(500);
  flush();
  const puts = calls.filter(c => c.method === 'PUT');
  expect(puts).toHaveLength(1);
  expect(puts[0]?.body).toMatchObject({
    condition_tags: ['torn clothes', 'mud'],
    location: '雨の路地裏',
  });
  expect(screen.getByRole('status')).toHaveTextContent('保存済み');

  fireEvent.click(screen.getByRole('button', { name: '状態をリセット' }));
  await vi.runAllTimersAsync();
  flush();
  const deletes = calls.filter(c => c.method === 'DELETE');
  expect(deletes).toHaveLength(1);
  expect(deletes[0]?.url).toBe('/api/conversations/sess-2/outfit-state');
  expect(locationInput.value).toBe('');
  expect(tagsInput.value).toBe('');
  expect(screen.getByRole('button', { name: '破れ' })).toHaveAttribute('aria-pressed', 'false');
});

test('shows save error status when PUT fails', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
    const method = init?.method ?? 'GET';
    if (method === 'GET') {
      return jsonResponse({
        success: true,
        scene_state: {
          outfit_stage: 'clothed',
          outfit_description: '',
          condition_tags: [],
          location: '',
          pose: '',
          expression: '',
        },
        is_default: true,
      });
    }
    return jsonResponse({ detail: '保存に失敗しました' }, 500);
  });

  render(() => <SceneStatePanel id="sess-err" online={true} />);
  await screen.findByText('初期状態');

  fireEvent.click(screen.getByRole('button', { name: '脱衣' }));
  flush();
  await screen.findByText('保存失敗');
  expect(screen.getByRole('alert')).toBeInTheDocument();
});

test('ContextRail exposes 状態 tab without messageId, restores from sessionStorage, and supports End/Home keys', async () => {
  sessionStorage.setItem('aoitalk:chat-rail-tab', 'state');
  vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    const url = String(input);
    if (url.endsWith('/outfit-state')) {
      return jsonResponse({
        success: true,
        scene_state: {
          outfit_stage: 'underwear',
          outfit_description: '',
          condition_tags: ['blush'],
          location: '部屋',
          pose: '',
          expression: '',
        },
        is_default: false,
      });
    }
    return jsonResponse({ success: true, status: 'empty' });
  });

  render(() => (
    <ContextRail
      id="sess-rail"
      run=""
      messageId=""
      live={false}
      online={true}
      character={true}
      openTask={() => undefined}
    />
  ));

  const stateTab = screen.getByRole('tab', { name: '状態' });
  expect(stateTab).toHaveAttribute('aria-selected', 'true');
  await waitFor(() => expect(screen.getByRole('button', { name: '下着' })).toHaveAttribute('aria-pressed', 'true'));

  fireEvent.keyDown(stateTab, { key: 'End' });
  flush();
  expect(screen.getByRole('tab', { name: 'コンテキスト' })).toHaveAttribute('aria-selected', 'true');

  fireEvent.keyDown(screen.getByRole('tab', { name: 'コンテキスト' }), { key: 'Home' });
  flush();
  expect(screen.getByRole('tab', { name: '状態' })).toHaveAttribute('aria-selected', 'true');
});

test('an agent conversation has no outfit/state tab, even when it was the stored choice', async () => {
  sessionStorage.setItem('aoitalk:chat-rail-tab', 'state');
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => jsonResponse({ success: true, status: 'empty' }));

  render(() => <ContextRail id="" run="" messageId="" live={false} online={true} openTask={() => undefined} />);

  expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['コンテキスト', '実行', '関連タスク']);
  expect(screen.getByRole('tab', { name: 'コンテキスト' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.queryByText('会話未開始')).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
});

test('applies server-normalized condition_tags on PUT and never locks UI when props change during reset', async () => {
  const initial: SceneState = {
    outfit_stage: 'disheveled',
    outfit_description: '',
    condition_tags: ['torn clothes', 'wet clothes'],
    location: 'rainy alley',
    pose: '',
    expression: '',
  };
  let resolveDelete: ((resp: Response) => void) | undefined;
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
    const method = init?.method ?? 'GET';
    if (method === 'GET') {
      return jsonResponse({ success: true, scene_state: initial, is_default: false });
    }
    if (method === 'PUT') {
      return jsonResponse({
        success: true,
        scene_state: {
          ...initial,
          outfit_stage: 'undressed',
          condition_tags: ['wet'],
        },
        is_default: false,
      });
    }
    if (method === 'DELETE') {
      return new Promise<Response>(resolve => {
        resolveDelete = resolve;
      });
    }
    return jsonResponse({ success: false }, 404);
  });

  const { createSignal } = await import('solid-js');
  const [msgId, setMsgId] = createSignal('m1');
  render(() => <SceneStatePanel id="sess-norm" online={true} messageId={msgId()} />);

  const tagsInput = await screen.findByLabelText<HTMLInputElement>('タグ一覧（カンマ区切り）');
  await waitFor(() => expect(tagsInput.value).toBe('torn clothes, wet clothes'));

  // 脱衣へ変更するとサーバー正規化後の ['wet'] がUIへ反映される
  fireEvent.click(screen.getByRole('button', { name: '脱衣' }));
  flush();
  await waitFor(() => expect(tagsInput.value).toBe('wet'));
  expect(screen.getByRole('button', { name: '破れ' })).toHaveAttribute('aria-pressed', 'false');
  expect(screen.getByRole('button', { name: '濡れ' })).toHaveAttribute('aria-pressed', 'true');

  // リセット通信中に messageId が変化してもボタンが永久ロックされない
  fireEvent.click(screen.getByRole('button', { name: '状態をリセット' }));
  flush();
  expect(screen.getByRole('button', { name: 'リセット中…' })).toBeDisabled();

  setMsgId('m2');
  flush();
  await waitFor(() => expect(screen.getByRole('button', { name: '状態をリセット' })).not.toBeDisabled());
  resolveDelete?.(jsonResponse({ success: true, scene_state: initial, is_default: true }));
});
