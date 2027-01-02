import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Screen from '../index';
import { captureTinyAsr } from '../../tinyasr/capture';

vi.mock('../../tinyasr/capture', () => ({ captureTinyAsr: vi.fn() }));

const reply = (data: unknown) => Response.json(data);
const input = () => screen.getByRole('textbox', { name: 'メッセージ' });
const type = (value: string) => { fireEvent.input(input(), { target: { value } }); flush(); };
const click = (name: string) => { fireEvent.click(screen.getByRole('button', { name })); flush(); };

function setup(id: string, mock: (url: string, init: RequestInit) => Response | undefined) {
  const session = { id, title: '旅行', character_name: '葵' };
  const caller = vi.fn(async (url: string, init: RequestInit) => {
    const response = mock(url, init);
    if (response) return response;
    if (url.endsWith('/messages')) return reply({ messages: [
      { id: 'm1', role: 'user', content: '桜を見たい', session_id: id },
      { id: 'm2', role: 'assistant', content: '春の京都', session_id: id },
    ] });
    if (url.endsWith('/generation/status')) return reply({ running: false, status: 'idle', session_id: id });
    if (url.includes('/llm/session-settings')) return reply({ settings: {} });
    if (url.includes('/conversations?')) return reply({ conversations: [session] });
    if (url.endsWith('/' + id)) return reply({ session });
    return reply({ detail: 'unknown' });
  });
  vi.stubGlobal('fetch', caller);
  vi.stubGlobal('WebSocket', class { close() {} });
  const navigate = vi.fn();
  render(() => <Screen route={{ section: 'chat', id }} online
    capabilities={{ profile: 'personal', features: { voice_input: true, tts_output: true } }}
    navigate={navigate} registerGuard={() => () => {}} />);
  return { caller, navigate };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

if (import.meta.env.VITE_AOITALK_PROFILE === 'enterprise') {
  test('配布設定が Enterprise のときは個人用の capability が届いても専用操作を読み込まない', async () => {
    setup('a', () => undefined);
    await screen.findByText('桜を見たい');
    for (const label of ['音声入力', '読み上げ', 'キャラクターと応答モデルを選択', 'キャラクターの記憶と状態', '会話の表現']) {
      expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  });
} else {
  const tinyasr = (url: string) => {
    if (url.endsWith('/capabilities')) {
      return reply({ input_enabled: true, max_recording_seconds: 30, recognition_engine: 'tinyasr' });
    }
    if (url.endsWith('/transcriptions')) return reply({ text: '春の京都' });
    return undefined;
  };

  test('TinyASRは聞き取り中の言葉を見せ、話し終えると下書きだけに追記し、録音を送信しない', async () => {
    vi.stubGlobal('navigator', { ...navigator, mediaDevices: { getUserMedia: vi.fn() } });
    const spoken = Promise.withResolvers<string>();
    vi.mocked(captureTinyAsr).mockImplementationOnce((seconds, _signal, on) => {
      expect(seconds).toBe(30);
      on.recording(vi.fn());
      on.partial('明日は');
      return spoken.promise;
    });
    const { caller } = setup('a', tinyasr);
    await screen.findByText('桜を見たい');
    type('予定');
    click('音声入力');
    await screen.findByText('明日は');
    spoken.resolve('明日は晴れ。');
    await waitFor(() => expect(input()).toHaveValue('予定\n明日は晴れ。'));
    expect(caller.mock.calls.some(([url]) => /\/(transcriptions|dispatch)$/u.test(url))).toBe(false);
  });

  test('TinyASRが動かないブラウザーでは録音してAoiTalkのPCで認識する', async () => {
    const getUserMedia = vi.fn(async () => ({ getTracks: () => [{ stop: vi.fn() }] }));
    vi.stubGlobal('navigator', { ...navigator, mediaDevices: { getUserMedia } });
    vi.stubGlobal('MediaRecorder', class {
      static isTypeSupported() { return true; }
      state = 'inactive';
      ondataavailable?: (value: { data: Blob }) => void;
      onstop?: () => void;
      start() { this.state = 'recording'; }
      stop() { this.state = 'inactive'; this.ondataavailable?.({ data: new Blob(['test']) }); this.onstop?.(); }
    });
    vi.mocked(captureTinyAsr).mockRejectedValueOnce(new Error('worker'));
    setup('a', tinyasr);
    await screen.findByText('桜を見たい');
    click('音声入力');
    click(await screen.findByRole('button', { name: '録音を終了' }).then(() => '録音を終了'));
    await waitFor(() => expect(input()).toHaveValue('春の京都'));
  });

  test('録音は明示的に開始し認識結果を下書きだけに追加、終了時にマイクを解放', async () => {
    const stop = vi.fn();
    const getUserMedia = vi.fn(async () => ({ getTracks: () => [{ stop }] }));
    vi.stubGlobal('navigator', { ...navigator, mediaDevices: { getUserMedia } });
    class Recorder {
      static isTypeSupported(mime: string) { return mime === 'audio/webm'; }
      state = 'inactive';
      ondataavailable?: (value: { data: Blob }) => void;
      onstop?: () => void;
      start() { this.state = 'recording'; }
      stop() {
        this.state = 'inactive';
        this.ondataavailable?.({ data: new Blob(['test']) });
        this.onstop?.();
      }
    }
    vi.stubGlobal('MediaRecorder', Recorder);
    const { caller } = setup('a', url => {
      if (url.endsWith('/capabilities')) return reply({ input_enabled: true, max_recording_seconds: 30 });
      if (url.endsWith('/transcriptions')) return reply({ text: '春の京都' });
    });
    await screen.findByText('桜を見たい');
    expect(getUserMedia).not.toHaveBeenCalled();
    type('予定');
    click('音声入力');
    await screen.findByRole('button', { name: '録音を終了' });
    click('録音を終了');
    await waitFor(() => expect(input()).toHaveValue('予定\n春の京都'));
    expect(stop).toHaveBeenCalledOnce();
    const call = caller.mock.calls.find(([url]) => url.endsWith('/transcriptions'));
    expect(JSON.parse(String(call![1].body))).toEqual({ conversation_session_id: 'a', audio_base64: 'dGVzdA==', mime_type: 'audio/webm' });
    expect(caller.mock.calls.some(([url]) => url.endsWith('/dispatch'))).toBe(false);
  });

  test('個人版は元のプロフィールを保ったまま会話状態へ移れる', async () => {
    const { navigate } = setup('a', url => url.endsWith('/character-engine')
      ? reply({ characters: [{ id: 'p1', name: '葵' }] }) : undefined);
    await screen.findByText('桜を見たい');
    expect(screen.getByLabelText('読み上げ')).toBeInTheDocument();
    fireEvent.click(screen.getByText('キャラクターの記憶と状態'));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('characters', 'p1', 'a'));
  });

  const characterMocks = (url: string, init: RequestInit) => {
    if (url === '/api/characters') return reply({ character_options: [
      { name: '葵', slug: 'ao', avatar_url: '/api/characters/picker-icons/' + 'a'.repeat(64) + '.png' },
      { name: '緑', slug: 'midori' },
    ], current: 'ao' });
    if (url === '/api/llm/models') return reply({ providers: [{ id: 'ollama', label: 'Ollama', chat_models: [{ id: 'm1' }] }] });
    if (url === '/api/pricing/openai-free-models') return reply({ models: [] });
    if (url === '/api/conversations/a') return reply({
      session: { id: 'a', title: '旅行', character_name: init.method === 'PUT' ? 'midori' : 'ao' },
    });
    return undefined;
  };

  // The label span is the row's only text that is not hidden from assistive technology.
  const labelOf = (row: HTMLElement) => row.querySelector('span:not([aria-hidden])')?.textContent;

  test('ボタンは選択中のキャラクターの顔画像と名前、モデルの経路を1つにまとめる', async () => {
    setup('a', characterMocks);
    await screen.findByText('桜を見たい');
    const route = screen.getByRole('button', { name: 'キャラクターと応答モデルを選択' });
    expect(screen.queryByRole('button', { name: 'キャラクターを選択' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '応答モデルを選択' })).not.toBeInTheDocument();
    // The session holds the slug ao and the catalogue maps it to a name and a face.
    await waitFor(() => expect(route.querySelector('img')).toHaveAttribute('src',
      expect.stringContaining('/api/characters/picker-icons/' + 'a'.repeat(64) + '.png')));
    expect(route).toHaveTextContent('葵');
    expect(route).toHaveTextContent('モデルを選択');
  });

  test('統合メニューではキャラクターの全員に顔画像が付き、既存会話の変更は会話にだけ反映する', async () => {
    const { caller } = setup('a', characterMocks);
    await screen.findByText('桜を見たい');
    click('キャラクターと応答モデルを選択');
    const list = await screen.findByRole('listbox', { name: 'キャラクター' });
    expect(within(list).getAllByRole('option').map(labelOf)).toEqual(['葵', '緑']);
    // Every row leads with the character's image slot: the face, or only until one is registered, the initial.
    expect(within(list).getByRole('option', { name: '葵' }).firstElementChild?.tagName).toBe('IMG');
    expect(within(list).getByRole('option', { name: '緑' }).firstElementChild).toHaveTextContent('緑');
    expect(within(list).getByRole('option', { name: '葵' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(within(list).getByRole('option', { name: '緑' }));
    flush();
    expect(within(list).getByRole('option', { name: '緑' })).toHaveAttribute('aria-selected', 'true');
    click('適用');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const writes = caller.mock.calls.filter(([, request]) => request.method);
    expect(writes).toHaveLength(1);
    expect(writes[0]![0]).toBe('/api/conversations/a');
    expect(JSON.parse(String(writes[0]![1].body))).toEqual({ character_name: 'midori' });
    expect(screen.getByLabelText('キャラクターと応答モデルを選択')).toHaveTextContent('緑');
  });

  test('キャラクターの列は矢印キーで選択を移し、モデルの選択は変えない', async () => {
    const { caller } = setup('a', characterMocks);
    await screen.findByText('桜を見たい');
    click('キャラクターと応答モデルを選択');
    const list = await screen.findByRole('listbox', { name: 'キャラクター' });
    list.focus();
    const chosen = () => within(list).getAllByRole('option').filter(row => row.getAttribute('aria-selected') === 'true')
      .map(labelOf);
    expect(chosen()).toEqual(['葵']);
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    flush();
    expect(chosen()).toEqual(['緑']);
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    flush();
    expect(chosen()).toEqual(['緑']);
    fireEvent.keyDown(list, { key: 'Home' });
    flush();
    expect(chosen()).toEqual(['葵']);
    expect(list).toHaveFocus();
    // Moving through the characters changes neither the model nor anything stored before 適用.
    expect(caller.mock.calls.some(([, request]) => request.method)).toBe(false);
  });

  test('表現の設定は既存の値を維持して変更した項目を保存する', async () => {
    const { caller } = setup('a', (url, init) => {
      if (url.endsWith('/rp-settings')) return reply({
        rp_settings: init.method === 'PUT' ? JSON.parse(String(init.body)) : { detail: 0.25, tempo: 0.3 },
      });
    });
    await screen.findByText('桜を見たい');
    fireEvent.click(screen.getByText('会話の表現'));
    const tempo = await screen.findByRole('slider', { name: /展開の速さ/u });
    fireEvent.input(tempo, { target: { value: '0.65' } });
    flush();
    click('適用');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const write = caller.mock.calls.find(([, request]) => request.method === 'PUT');
    expect(JSON.parse(String(write![1].body))).toEqual({ detail: 0.25, tempo: 0.65 });
  });
}
