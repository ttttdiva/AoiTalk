import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Settings from './index';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function makeProps(overrides: Partial<ScreenProps> = {}): ScreenProps {
  return {
    route: { section: 'settings', id: 'voice' },
    online: true,
    navigate: vi.fn(),
    registerGuard: () => () => {},
    user: { id: 'u', role: 'admin', username: 'test', display_name: 'テスト', auth_source: 'local' },
    capabilities: {
      profile: 'personal',
      features: { entertainment: true, tts_output: true, voice_input: true, autonomous_agent_runtime: true },
    },
    ...overrides,
  };
}

test('Drama3 が停止中でも現在値が見えてモデル変更・方式切替ができ、他方式の保存済み値を保持する', async () => {
  let storedCharacter = {
    id: 'c1',
    name: '葵',
    slug: 'aoi',
    character_type: 'roleplay' as const,
    is_enabled: true,
    voice_engine: 'drama3_tts',
    voice_parameters: {
      drama3_model: 'drama3-q4_k',
      drama3_emotion: '[明るく]',
      drama3_reference_assets: [{ id: 'ref1', transcript: '原文' }],
      irodori_model: 'v5-small',
      voice_caption: '澄んだ声。',
      seed: 123,
    },
  };

  const puts: Record<string, unknown>[] = [];
  const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/mobile-voice/capabilities') {
      return Response.json({ recognition_engine: 'tinyasr', recognition_engines: ['tinyasr', 'whisper'] });
    }
    if (url === '/api/characters/manage') {
      return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    }
    if (url === '/api/characters/manage/c1' && init?.method === 'PUT') {
      const payload = JSON.parse(String(init.body)) as Record<string, unknown>;
      puts.push(payload);
      storedCharacter = {
        ...storedCharacter,
        ...(typeof payload.voice_engine === 'string' ? { voice_engine: payload.voice_engine } : {}),
        ...(payload.voice_parameters
          ? { voice_parameters: payload.voice_parameters as typeof storedCharacter.voice_parameters }
          : {}),
      };
      return Response.json({ success: true, character: storedCharacter });
    }
    if (url === '/api/characters/manage/c1') {
      return Response.json({ success: true, character: storedCharacter });
    }
    if (url === '/api/characters/manage/c1/voice-assets/drama3') {
      return Response.json({ success: true, assets: [], total_duration_seconds: 0, max_duration_seconds: 120 });
    }
    if (url === '/api/tts/drama3/health') {
      return Response.json({ status: 'unavailable', healthy: false }, { status: 503 });
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps()} />);
  flush();

  const voice = within(document.getElementById('settings-voice')!);
  const engineSelect = (await voice.findByLabelText('読み上げ方式')) as HTMLSelectElement;
  const modelSelect = (await voice.findByLabelText('使用モデル')) as HTMLSelectElement;

  expect(engineSelect).toHaveValue('drama3_tts');
  expect(modelSelect).toHaveValue('drama3-q4_k');
  await waitFor(() => expect(voice.getByText('停止中')).toBeInTheDocument());
  expect(voice.getByRole('button', { name: 'Drama3 の音声サービスの起動を試す' })).toBeEnabled();

  // 折りたたみの中に折りたたみが入っていないこと
  const section = document.getElementById('settings-voice')!;
  expect(section.querySelectorAll('details details')).toHaveLength(0);

  // 選んだ方式（Drama3）の折りたたみが先頭に来る
  const summaries = Array.from(section.querySelectorAll('details > summary')).map(el => el.textContent ?? '');
  expect(summaries[0]).toContain('Drama3 の詳細');

  // Drama3 停止中でも使用モデルを変更して即保存でき、他方式パラメーターを保持する
  fireEvent.change(modelSelect, { target: { value: 'drama3-q5_k' } });
  flush();
  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]).toEqual({
    voice_engine: 'drama3_tts',
    voice_parameters: {
      drama3_model: 'drama3-q5_k',
      drama3_emotion: '[明るく]',
      irodori_model: 'v5-small',
      voice_caption: '澄んだ声。',
      seed: 123,
    },
  });

  // 方式を声デザイン（Irodori）へ切り替えても、Drama3 の保存済み値を消さない
  fireEvent.change(engineSelect, { target: { value: 'irodori_tts' } });
  flush();
  await waitFor(() => expect(puts).toHaveLength(2));
  expect(puts[1]).toEqual({ voice_engine: 'irodori_tts' });
  expect(storedCharacter.voice_parameters).toMatchObject({
    drama3_model: 'drama3-q5_k',
    drama3_emotion: '[明るく]',
    irodori_model: 'v5-small',
    voice_caption: '澄んだ声。',
    seed: 123,
  });

  // 方式を Irodori に切り替えると「声デザイン」の折りたたみが先頭になり、使用モデルも Irodori 用に切り替わる
  await waitFor(() => {
    const nextSummaries = Array.from(section.querySelectorAll('details > summary')).map(el => el.textContent ?? '');
    expect(nextSummaries[0]).toContain('声デザイン');
  });
  expect(voice.getByLabelText('使用モデル')).toHaveValue('v5-small');
});

test('方式を変えた直後に閉じても、読み直しを待たずに1件だけ keepalive で送る', async () => {
  const character = {
    id: 'c1', name: '葵', slug: 'aoi', character_type: 'roleplay' as const, is_enabled: true,
    voice_engine: 'drama3_tts', voice_parameters: { drama3_model: 'drama3-q4_k' },
  };
  let hold = false;
  const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
    const url = String(path);
    if (url === '/api/capabilities') return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    if (url === '/api/mobile-voice/capabilities') return Response.json({ recognition_engine: 'tinyasr', recognition_engines: ['tinyasr'] });
    if (url === '/api/characters/manage') return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    if (url === '/api/characters/manage/c1') {
      if (init?.method === 'PUT') return Response.json({ success: true, character: { ...character, ...JSON.parse(String(init.body)) } });
      if (hold) return new Promise<Response>(() => {});
      return Response.json({ success: true, character });
    }
    return Response.json({ detail: '停止中' }, { status: 503 });
  });
  vi.stubGlobal('fetch', fetchMock);
  render(() => <Settings {...makeProps()} />);
  const engine = await screen.findByLabelText('読み上げ方式');
  await waitFor(() => expect(engine).toBeEnabled());
  hold = true;
  fireEvent.change(engine, { target: { value: 'irodori_tts' } });
  flush();
  window.dispatchEvent(new Event('pagehide'));
  const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT');
  await waitFor(() => expect(puts()).toHaveLength(1));
  expect(puts()[0]?.[1]?.keepalive).toBe(true);
  expect(JSON.parse(String(puts()[0]?.[1]?.body))).toEqual({ voice_engine: 'irodori_tts' });
  window.dispatchEvent(new Event('pageshow'));
});

test('方式とモデルを変えた後も、選択欄は選んだ値のまま表示し、選択肢を作り直さない', async () => {
  let character = {
    id: 'c1', name: '葵', slug: 'aoi', character_type: 'roleplay' as const, is_enabled: true,
    voice_engine: 'irodori_tts', voice_parameters: { drama3_model: 'drama3-q4_k', irodori_model: 'v5-small' },
  };
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (path, init) => {
    const url = String(path);
    if (url === '/api/capabilities') return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    if (url === '/api/characters/manage') return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    if (url === '/api/characters/manage/c1') {
      if (init?.method === 'PUT') character = { ...character, ...JSON.parse(String(init.body)) };
      return Response.json({ success: true, character });
    }
    return Response.json({ detail: '停止中' }, { status: 503 });
  }));
  render(() => <Settings {...makeProps()} />);
  const engine = await screen.findByLabelText<HTMLSelectElement>('読み上げ方式');
  await waitFor(() => expect(engine).toBeEnabled());
  const options = [...engine.options];
  fireEvent.change(engine, { target: { value: 'voicevox' } }); flush();
  expect([...engine.options]).toEqual(options);
  expect(engine.options[0]).toBe(options[0]);
  expect(engine).toHaveValue('voicevox');
  await waitFor(() => expect(character.voice_engine).toBe('voicevox'));
  expect(engine).toHaveValue('voicevox');
  fireEvent.change(engine, { target: { value: 'drama3_tts' } }); flush();
  const model = await screen.findByLabelText<HTMLSelectElement>('使用モデル');
  fireEvent.change(model, { target: { value: 'drama3-q5_k' } }); flush();
  expect(engine).toHaveValue('drama3_tts');
  expect(model).toHaveValue('drama3-q5_k');
});

test('共有プロフィールで変更できないキャラクターは現在値を見せつつ理由を説明する', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/mobile-voice/capabilities') {
      return Response.json({ recognition_engine: 'tinyasr', recognition_engines: ['tinyasr'] });
    }
    if (url === '/api/characters/manage') {
      return Response.json({ success: true, characters: [{ id: 'c2', name: '共有キャラ', slug: 'shared_char' }] });
    }
    if (url === '/api/characters/manage/c2') {
      return Response.json({
        success: true,
        character: {
          id: 'c2',
          name: '共有キャラ',
          slug: 'shared_char',
          voice_engine: 'drama3_tts',
          voice_parameters: { drama3_model: 'drama3-small' },
          shared_character_id: 'shared-1',
          shared_link: { managed_by_other_user: true },
        },
      });
    }
    if (url === '/api/tts/drama3/health') {
      return Response.json({ status: 'ok', healthy: true });
    }
    if (url === '/api/tts/drama3/models') {
      return Response.json({ data: [{ id: 'drama3-small' }] });
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps()} />);
  flush();

  const voice = within(document.getElementById('settings-voice')!);
  const engineSelect = (await voice.findByLabelText('読み上げ方式')) as HTMLSelectElement;
  const modelSelect = (await voice.findByLabelText('使用モデル')) as HTMLSelectElement;

  expect(engineSelect).toHaveValue('drama3_tts');
  expect(engineSelect).toBeDisabled();
  expect(modelSelect).toHaveValue('drama3-small');
  expect(modelSelect).toBeDisabled();
  expect(voice.getAllByText(/共有プロフィールの所有者を確認できないため/)).toHaveLength(1);
  expect(engineSelect).toHaveAttribute('aria-describedby', 'voice-readonly-reason');
  expect(modelSelect).toHaveAttribute('aria-describedby', 'voice-readonly-reason');
  expect(document.getElementById('voice-readonly-reason')?.textContent).toContain('共有プロフィールの所有者を確認できないため');
  expect(fetchMock.mock.calls.some(([p]) => String(p).includes('/voice-assets/drama3'))).toBe(false);
});

test('Drama3 の状態確認だけが接続失敗してもページ全体を未接続にせず、自分のキャラは保存できる', async () => {
  let storedCharacter = {
    id: 'c1',
    name: '葵',
    slug: 'aoi',
    character_type: 'roleplay' as const,
    is_enabled: true,
    voice_engine: 'drama3_tts',
    voice_parameters: { drama3_model: 'drama3-q4_k' },
  };
  const puts: Record<string, unknown>[] = [];
  const fetchMock = vi.fn<typeof fetch>(async (path, init) => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/mobile-voice/capabilities') {
      return Response.json({ recognition_engine: 'tinyasr', recognition_engines: ['tinyasr'] });
    }
    if (url === '/api/characters/manage') {
      return Response.json({ success: true, characters: [{ id: 'c1', name: '葵', slug: 'aoi' }] });
    }
    if (url === '/api/characters/manage/c1' && init?.method === 'PUT') {
      const payload = JSON.parse(String(init.body)) as Record<string, unknown>;
      puts.push(payload);
      storedCharacter = {
        ...storedCharacter,
        ...(typeof payload.voice_engine === 'string' ? { voice_engine: payload.voice_engine } : {}),
        ...(payload.voice_parameters
          ? { voice_parameters: payload.voice_parameters as typeof storedCharacter.voice_parameters }
          : {}),
      };
      return Response.json({ success: true, character: storedCharacter });
    }
    if (url === '/api/characters/manage/c1') {
      return Response.json({ success: true, character: storedCharacter });
    }
    if (url === '/api/tts/drama3/health') {
      throw new TypeError('Failed to fetch');
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps()} />);
  flush();

  const voice = within(document.getElementById('settings-voice')!);
  const modelSelect = (await voice.findByLabelText('使用モデル')) as HTMLSelectElement;
  await waitFor(() => expect(voice.getByText('停止中')).toBeInTheDocument());
  expect(screen.queryByText(/AoiTalk サーバーに接続できません/)).not.toBeInTheDocument();

  fireEvent.change(modelSelect, { target: { value: 'drama3-q5_k' } });
  flush();
  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]).toMatchObject({ voice_engine: 'drama3_tts', voice_parameters: { drama3_model: 'drama3-q5_k' } });
});

test('中断された通信（AbortError）はサーバー未接続として扱わない', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities' || url === '/api/characters/manage' || url === '/api/tts/drama3/health') {
      throw new DOMException('Aborted', 'AbortError');
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps()} />);
  flush();

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByText(/AoiTalk サーバーに接続できません/)).not.toBeInTheDocument();
});

test('AoiTalk サーバー未接続は Drama3 の停止と区別して表示し、旧URLから該当折りたたみを開く', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities') {
      throw new TypeError('Failed to fetch');
    }
    if (url === '/api/characters/manage') {
      throw new TypeError('Failed to fetch');
    }
    if (url === '/api/tts/drama3/health') {
      throw new TypeError('Failed to fetch');
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps({ route: { section: 'settings', id: 'voicedesign' } })} />);
  flush();

  await waitFor(() => expect(screen.getByText(/AoiTalk サーバーに接続できません/)).toBeInTheDocument());
  const disclosure = document.querySelector('#settings-voice details[data-sub="voicedesign"]') as HTMLDetailsElement;
  expect(disclosure).not.toBeNull();
  expect(disclosure.open).toBe(true);
});

test('一覧取得が接続失敗しても他の通信が成功したらサーバー未接続バナーを消す', async () => {
  const fetchMock = vi.fn<typeof fetch>(async path => {
    const url = String(path);
    if (url === '/api/capabilities') {
      return Response.json({ profile: 'personal', user: { id: 'u' }, features: { tts_output: true } });
    }
    if (url === '/api/mobile-voice/capabilities') {
      return Response.json({ recognition_engine: 'tinyasr', recognition_engines: ['tinyasr'] });
    }
    if (url === '/api/characters/manage') {
      throw new TypeError('Failed to fetch');
    }
    if (url === '/api/tts/drama3/health') {
      return Response.json({ status: 'unavailable', healthy: false }, { status: 503 });
    }
    return Response.json({ detail: 'unexpected' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);

  render(() => <Settings {...makeProps()} />);
  flush();

  await waitFor(() => expect(screen.getByText(/一覧を再取得/)).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: 'AoiTalk サーバーへ再接続' })).not.toBeInTheDocument();
});
