import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../platform';
import { createSharedApi } from './api';
import Screen from './index';

const character = { id: 'c', name: '葵', slug: 'aoi', character_type: 'roleplay', is_enabled: true, personality_summary: '物静か' };
const policy = { enabled: false, present: true, traits: {}, locked_traits: [], development_enabled: false,
  analyze_automatically: false, interval: 2, budget_chars: 1200 };
const reply = (data: unknown, status = 200) => Response.json(data, { status });
const owner = { id: 'u', username: 'a', display_name: '私', role: 'member', auth_source: 'local' };
const button = (name: string) => screen.getByRole('button', { name });
const click = (name: string) => { fireEvent.click(button(name)); flush(); };
const contract_version = 'shared-characters/v1';
const shared = (record: object, user = 'u') => Response.json({ ...record, contract_version }, {
  headers: { 'X-Shared-Character-Owner-Id': user },
});

function mount(route: Route, responder: (url: string, request: RequestInit) => Response | Promise<Response>) {
  const calls = vi.fn(async (url: string, request: RequestInit) => responder(url, request));
  vi.stubGlobal('fetch', calls);
  const navigate = vi.fn();
  render(() => <Screen route={route} navigate={navigate} registerGuard={() => () => {}}
    user={owner} capabilities={{ profile: 'personal', features: { tts_output: true } }} online />);
  return { calls, navigate };
}

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('別の所有者が管理中の版は会話設定から上書きできず、正本に問い合わせない', async () => {
  const { calls } = mount({ section: 'characters', id: 'c' }, url =>
    url === '/api/characters/manage' ? reply({ characters: [character] }) :
      reply({ character: { ...character, shared_character_id: 'shared', shared_link: { revision: 1, managed_by_other_user: true } } }),
  );
  const text = await screen.findByRole('textbox', { name: '性格' });
  expect(text).toHaveAttribute('readonly');
  click('共有版の適用');
  await screen.findByText(/所有者を確認できない/u);
  expect(screen.queryByText('リンクを解除')).not.toBeInTheDocument();
  expect(calls.mock.calls.map(([url]) => url).sort()).toEqual(['/api/characters/manage', '/api/characters/manage/c']);
});

test('一覧に顔アイコン、詳細に全身画像を表示し、無い・読めない・外部の画像は文字表示に戻す', async () => {
  const icon = '/api/characters/picker-icons/' + 'a'.repeat(64) + '.png';
  const portrait = '/api/characters/portraits/' + 'b'.repeat(64) + '.png';
  mount({ section: 'characters', id: 'c' }, url =>
    url === '/api/characters/manage' ? reply({ characters: [
      { ...character, avatar_url: icon },
      { ...character, id: 'n', name: '茜', slug: 'akane' },
      { ...character, id: 'x', name: '外部', slug: 'outside', avatar_url: 'https://example.com/a.png' },
    ] }) : reply({ character: { ...character, avatar_url: icon, portrait_url: portrait } }),
  );
  const full = await screen.findByRole('img', { name: '葵の全身画像' });
  expect(full).toHaveAttribute('src', portrait);
  const items = screen.getAllByRole('button').filter(el => el.getAttribute('class')?.includes('item'));
  expect(items.map(el => el.querySelector('img')?.getAttribute('src') ?? null)).toEqual([icon, null, null]);
  expect(items[1]).toHaveTextContent('茜');
  expect(items[2]).toHaveTextContent('外部');
  fireEvent.error(full);
  flush();
  expect(screen.queryByRole('img', { name: '葵の全身画像' })).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '性格' })).toBeInTheDocument();
  fireEvent.error(items[0]!.querySelector('img')!);
  flush();
  expect(items[0]!.querySelector('img')).toBeNull();
  expect(items[0]).toHaveTextContent('葵');
});

test('共有版の応答ヘッダーが別の利用者の場合は本文を採用しない', async () => {
  const call = vi.fn()
    .mockResolvedValueOnce(shared({ owner_user_id: 'u' }))
    .mockResolvedValueOnce(shared({ shared_characters: [character] }, 'other'));
  vi.stubGlobal('fetch', call);
  await expect(createSharedApi('u', new AbortController().signal).list()).rejects.toThrow(/所有者/u);
  expect(call).toHaveBeenCalledTimes(2);
});

test('会話で状態を有効化し、表示中の世代と出典の版を添えて忘却する', async () => {
  const { artifact } = await captureArtifact(async () => {
    const initial = { character: { name: '葵', character_id: 'c', session_id: 's', group: false },
      generation: 0, policy, analysis_status: 'idle', projection: null, sources: [] };
    const active = {
      ...initial, generation: 7, policy: { ...policy, enabled: true },
      projection: { notes: '鍵を預かった', state: {
        traits: {}, emotions: { joy: 45 }, mood: 8, relationships: {},
        memories: [{ category: 'episodic', text: '鍵を預かった', confidence: 90, importance: 80, source: { message_id: 'm' } }],
        beliefs: [], goals: {}, reflections: [], development: [],
      } },
      sources: [{ message_id: 'm', revision: 15, role: 'assistant', generation: 5, visible: true,
        created_at: '2026-12-01T01:00:00Z', versions: 1, changes: [], pinned: false, forgotten: false }],
    };
    const { calls } = mount({ section: 'characters', id: 'c', sub: 's' }, (url, request) => {
      expect(url).toBe('/api/conversations/s/character-engine/c');
      return request.method === 'PUT' ? reply(active) : reply(initial);
    });
    await screen.findByText('葵の会話状態');
    click('記録方法を設定');
    fireEvent.click(screen.getByLabelText(/採用した発言/u));
    flush();
    click('設定を保存');
    await screen.findByText('変更を保存しました。');
    expect(JSON.parse(String(calls.mock.calls[1]![1].body))).toEqual({ generation: 0, policy: { ...policy, enabled: true } });
    click('現在の状態');
    expect(screen.getByText('喜び')).toBeInTheDocument();
    click('出典と訂正');
    fireEvent.click(screen.getByText(/1版/u));
    click('この出典を忘れる');
    await waitFor(() => expect(calls).toHaveBeenCalledTimes(3));
    expect(JSON.parse(String(calls.mock.calls[2]![1].body))).toEqual({
      generation: 7, observation: { message_id: 'm', revision: 15, forgotten: true },
    });
  }, { scenario: 'roleplay-state-controls' });
  expectNoDiagnostics(artifact);
});

test('アバターの編集導線は対象版の既存エディターへ向け、制作・切替は行わない', async () => {
  const { calls } = mount({ section: 'characters', id: 'c', sub: 'rig:build' }, () => reply({ core_ref: 'ref', status: 'ready' }));
  const link = await screen.findByRole('link');
  expect(link).toHaveAttribute('href', '/api/characters/manage/c/rig/builds/build/editor/editor.html?model=models/project&coreRef=ref');
  expect(calls).toHaveBeenCalledOnce();
});

test('リンク適用は明示選択した版IDだけを送信する', async () => {
  const { calls } = mount({ section: 'characters', id: 'c' }, url => {
    if (url === '/api/characters/manage') return reply({ characters: [character] });
    if (url === '/api/shared-characters/context') return shared({ owner_user_id: 'u' });
    if (url.includes('/profiles?')) return shared({ shared_characters: [
      { shared_id: 'p', management_name: '図書館', revision: 3, head_revision_id: 'v3' },
    ] });
    if (url.includes('/revisions/')) return shared({ revision: {
      shared_id: 'p', revision_id: 'v3', revision: 3, profile: { name: '葵', shared_id: 'p', tone: '穏やか' },
    } });
    return reply({ character });
  });
  await screen.findByRole('textbox', { name: '性格' });
  click('共有版の適用');
  await screen.findByRole('option', { name: /図書館/u });
  fireEvent.change(screen.getByLabelText('共有プロフィール'), { target: { value: 'p' } });
  await screen.findByText('穏やか');
  expect(calls.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0);
  click('この版とリンク');
  await waitFor(() => expect(calls.mock.calls.some(([url]) => url.endsWith('/shared-link'))).toBe(true));
  const update = calls.mock.calls.find(([url]) => url.endsWith('/shared-link'))!;
  expect(JSON.parse(String(update[1].body))).toEqual({ revision_id: 'v3' });
});

test('自動画像生成のON/OFF・発火条件・タグ・comfyui_configを直接編集して自動保存できる', async () => {
  let state: Record<string, unknown> = {
    ...character,
    auto_image_gen: false,
    image_gen_trigger: 'scene_change',
    image_gen_interval: 5,
    image_gen_engine: '',
    appearance_tags: '',
    negative_tags: '',
    comfyui_config: {},
  };
  const { calls } = mount({ section: 'characters', id: 'c' }, (url, request) => {
    if (url === '/api/characters/manage') return reply({ characters: [state] });
    if (url === '/api/characters/manage/c' && request.method === 'PUT') {
      state = { ...state, ...JSON.parse(String(request.body)) };
      return reply({ character: state });
    }
    return reply({ character: state });
  });

  const toggle = await screen.findByRole('switch', { name: '自動画像生成のON/OFF' });
  expect(toggle).toHaveAttribute('aria-checked', 'false');
  fireEvent.click(toggle);
  flush();

  await waitFor(() => {
    const put = calls.mock.calls.find(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(put).toBeDefined();
    expect(JSON.parse(String(put![1].body))).toEqual({ auto_image_gen: true });
  });
  expect(toggle).toHaveAttribute('aria-checked', 'true');
  expect(screen.getByRole('button', { name: '会話を開始' })).toBeEnabled();

  fireEvent.click(screen.getByRole('radio', { name: 'N往復ごと' }));
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts).toHaveLength(2);
    expect(JSON.parse(String(puts[1]![1].body))).toEqual({ image_gen_trigger: 'every_n' });
  });

  const interval = screen.getByLabelText(/生成間隔/u);
  fireEvent.input(interval, { target: { value: '2' } });
  fireEvent.blur(interval);
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts).toHaveLength(3);
    expect(JSON.parse(String(puts[2]![1].body))).toEqual({ image_gen_interval: 2 });
  });

  const appearance = screen.getByLabelText(/外見タグ/u);
  fireEvent.input(appearance, { target: { value: '1girl, blue hair, school uniform' } });
  fireEvent.blur(appearance);
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts).toHaveLength(4);
    expect(JSON.parse(String(puts[3]![1].body))).toEqual({ appearance_tags: '1girl, blue hair, school uniform' });
  });

  const negative = screen.getByLabelText(/ネガティブタグ/u);
  fireEvent.input(negative, { target: { value: 'lowres, blurry' } });
  fireEvent.blur(negative);
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts).toHaveLength(5);
    expect(JSON.parse(String(puts[4]![1].body))).toEqual({ negative_tags: 'lowres, blurry' });
  });

  const checkpoint = screen.getByLabelText('チェックポイント');
  fireEvent.input(checkpoint, { target: { value: 'animagine-xl.safetensors' } });
  const width = screen.getByLabelText('幅 (px)');
  fireEvent.input(width, { target: { value: '832' } });
  fireEvent.blur(width);
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts).toHaveLength(6);
    expect(JSON.parse(String(puts[5]![1].body))).toEqual({
      comfyui_config: { checkpoint: 'animagine-xl.safetensors', width: 832 },
    });
  });
});

test('自動画像生成のIME変換中は保存を抑止し、不正JSONは送信せず、保存エラー時に再試行できる', async () => {
  let state: Record<string, unknown> = {
    ...character,
    auto_image_gen: true,
    image_gen_trigger: 'scene_change',
    image_gen_interval: 5,
    image_gen_engine: 'comfyui',
    appearance_tags: '',
    negative_tags: '',
    comfyui_config: {},
  };
  let failNextPut = true;
  const { calls } = mount({ section: 'characters', id: 'c' }, (url, request) => {
    if (url === '/api/characters/manage') return reply({ characters: [state] });
    if (url === '/api/characters/manage/c' && request.method === 'PUT') {
      if (failNextPut) {
        failNextPut = false;
        return reply({ detail: '一時的なエラー' }, 500);
      }
      state = { ...state, ...JSON.parse(String(request.body)) };
      return reply({ character: state });
    }
    return reply({ character: state });
  });

  const appearance = await screen.findByLabelText(/外見タグ/u);
  fireEvent.compositionStart(appearance);
  fireEvent.input(appearance, { target: { value: '青い髪' } });
  fireEvent.blur(appearance);
  flush();
  expect(calls.mock.calls.filter(([, init]) => init.method === 'PUT')).toHaveLength(0);

  fireEvent.compositionEnd(appearance);
  fireEvent.blur(appearance);
  flush();

  await screen.findByText(/一時的なエラー/u);
  expect((appearance as HTMLTextAreaElement).value).toBe('青い髪');
  click('再試行');
  await screen.findByText('自動保存済み');
  const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
  expect(puts).toHaveLength(2);
  expect(JSON.parse(String(puts[1]![1].body))).toEqual({ appearance_tags: '青い髪' });

  const jsonEditor = screen.getByLabelText('ComfyUI 設定 JSON');
  fireEvent.input(jsonEditor, { target: { value: '{invalid' } });
  fireEvent.blur(jsonEditor);
  flush();
  expect(screen.getByText(/JSON 構文を確認してください/u)).toBeInTheDocument();
  expect(calls.mock.calls.filter(([, init]) => init.method === 'PUT')).toHaveLength(2);

  fireEvent.input(jsonEditor, { target: { value: '{"steps": 24, "custom_key": true}' } });
  fireEvent.blur(jsonEditor);
  flush();
  await waitFor(() => {
    const afterPuts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(afterPuts).toHaveLength(3);
    expect(JSON.parse(String(afterPuts[2]![1].body))).toEqual({
      comfyui_config: { steps: 24, custom_key: true },
    });
  });
});

test('自動画像生成の自動保存で他フィールドの未保存編集が消えず、任意数値でも基本設定を保存できる', async () => {
  let state: Record<string, unknown> = {
    ...character,
    description: '元の説明',
    auto_image_gen: false,
    image_gen_trigger: 'scene_change',
    image_gen_interval: 5,
    image_gen_engine: 'comfyui',
    appearance_tags: '',
    negative_tags: '',
    comfyui_config: { width: 800, cfg: 7.2 },
  };
  const { calls } = mount({ section: 'characters', id: 'c' }, (url, request) => {
    if (url === '/api/characters/manage') return reply({ characters: [state] });
    if (url === '/api/characters/manage/c' && request.method === 'PUT') {
      state = { ...state, ...JSON.parse(String(request.body)) };
      return reply({ character: state });
    }
    return reply({ character: state });
  });

  const desc = await screen.findByRole('textbox', { name: '説明' }) as HTMLTextAreaElement;
  fireEvent.input(desc, { target: { value: '編集中の説明' } });
  flush();
  expect(desc.value).toBe('編集中の説明');

  const toggle = screen.getByRole('switch', { name: '自動画像生成のON/OFF' });
  fireEvent.click(toggle);
  flush();
  await screen.findByText('自動保存済み');

  // 他フィールドの未保存編集が自動保存で消失しないこと
  expect(desc.value).toBe('編集中の説明');
  const saveBtn = screen.getByRole('button', { name: '保存' });
  expect(saveBtn).toBeEnabled();

  // width: 800 / cfg: 7.2 のように step の倍数でない値が入っていても親フォーム送信を阻害しないこと
  const form = desc.closest('form')!;
  expect(form.checkValidity()).toBe(true);
  fireEvent.submit(form);
  flush();
  await waitFor(() => {
    const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
    expect(puts.length).toBeGreaterThanOrEqual(2);
    expect(JSON.parse(String(puts[puts.length - 1]![1].body))).toEqual({ description: '編集中の説明' });
    expect(state.auto_image_gen).toBe(true);
  });
});

test('新規作成時は自動画像生成を編集してもPUTされず、作成POSTに値が載る', async () => {
  const { calls } = mount({ section: 'characters', id: 'new' }, (url, request) => {
    if (url === '/api/characters/manage' && request.method === 'POST') {
      return reply({ character: { id: 'created-1', ...JSON.parse(String(request.body)) } });
    }
    return reply({ characters: [character] });
  });

  const nameInput = await screen.findByLabelText('名前');
  const slugInput = screen.getByLabelText('識別名');
  fireEvent.input(nameInput, { target: { value: 'テストキャラ' } });
  fireEvent.input(slugInput, { target: { value: 'test_char' } });

  fireEvent.click(screen.getByRole('switch', { name: '自動画像生成のON/OFF' }));
  fireEvent.click(screen.getByRole('radio', { name: '感情変化' }));
  const appearance = screen.getByLabelText(/外見タグ/u);
  fireEvent.input(appearance, { target: { value: '1girl, silver hair' } });
  fireEvent.blur(appearance);
  flush();

  expect(calls.mock.calls.filter(([, init]) => init.method === 'PUT')).toHaveLength(0);

  fireEvent.submit(nameInput.closest('form')!);
  flush();
  await waitFor(() => {
    const post = calls.mock.calls.find(([u, init]) => u === '/api/characters/manage' && init.method === 'POST');
    expect(post).toBeDefined();
    expect(JSON.parse(String(post![1].body))).toMatchObject({
      name: 'テストキャラ',
      slug: 'test_char',
      auto_image_gen: true,
      image_gen_trigger: 'emotion_change',
      appearance_tags: '1girl, silver hair',
    });
  });
});

test('自動保存の送信中に入った追従編集は直列化されて順番に送信される', async () => {
  let state: Record<string, unknown> = {
    ...character,
    auto_image_gen: false,
    image_gen_trigger: 'scene_change',
    image_gen_interval: 5,
    image_gen_engine: 'comfyui',
    appearance_tags: '',
    negative_tags: '',
    comfyui_config: {},
  };
  let resolveFirstPut!: (res: Response) => void;
  let putCount = 0;
  const { calls } = mount({ section: 'characters', id: 'c' }, (url, request) => {
    if (url === '/api/characters/manage') return reply({ characters: [state] });
    if (url === '/api/characters/manage/c' && request.method === 'PUT') {
      putCount += 1;
      const body = JSON.parse(String(request.body));
      if (putCount === 1) {
        return new Promise<Response>(resolve => {
          resolveFirstPut = (res: Response) => {
            state = { ...state, ...body };
            resolve(res);
          };
        });
      }
      state = { ...state, ...body };
      return reply({ character: state });
    }
    return reply({ character: state });
  });

  const toggle = await screen.findByRole('switch', { name: '自動画像生成のON/OFF' });
  fireEvent.click(toggle);
  flush();
  await waitFor(() => expect(putCount).toBe(1));

  // 1回目のPUTが完了する前に発火条件を変更（直列化待ちに入る）
  fireEvent.click(screen.getByRole('radio', { name: '感情変化' }));
  flush();
  expect(putCount).toBe(1);

  // 1回目のPUTを完了させると、自動的に2回目のPUTが送信される
  resolveFirstPut(reply({ character: { ...state, auto_image_gen: true } }));
  await waitFor(() => expect(putCount).toBe(2));
  await screen.findByText('自動保存済み');

  const puts = calls.mock.calls.filter(([u, init]) => u === '/api/characters/manage/c' && init.method === 'PUT');
  expect(JSON.parse(String(puts[0]![1].body))).toEqual({ auto_image_gen: true });
  expect(JSON.parse(String(puts[1]![1].body))).toEqual({ image_gen_trigger: 'emotion_change' });
});
