import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../../platform';
import Screen from '../index';
import { findCharacter, forMode } from './kind';
import { saveMode, storedMode } from '../mode';

const reply = (data: unknown) => Response.json(data);
const actor = 'user-1';
const characters = [
  { slug: 'aoi', name: '葵', character_type: 'assistant' },
  { slug: 'hime', name: 'ヒメ', character_type: 'roleplay' },
];
const sessions = {
  work: { id: 'work', title: '作業の相談', character_name: 'aoi' },
  story: { id: 'story', title: '物語の続き', character_name: 'hime' },
};
const pressed = (name: string) => screen.getByRole('button', { name }).getAttribute('aria-pressed');
const listUrls = (caller: ReturnType<typeof vi.fn>) => caller.mock.calls.map(([url]) => String(url))
  .filter(url => url.startsWith('/api/conversations?'));

function setup(id?: string, defaultSlug = 'aoi') {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    const target = new URL(url, 'https://local.invalid');
    const path = target.pathname;
    if (path.endsWith('/dispatch')) {
      return reply({ success: true, client_message_id: JSON.parse(String(init?.body)).client_message_id });
    }
    if (path === '/api/conversations') {
      const mode = target.searchParams.get('mode');
      const rows = Object.values(sessions).filter(row => !mode || (row.character_name === 'hime') === (mode === 'character'));
      return reply({ conversations: rows });
    }
    if (path === '/api/characters') return reply({ character_options: characters, current: defaultSlug });
    if (path === '/api/model-roles') return reply({ version: 1, billing_classes: {}, roles: {
      image_generation: {},
      summarize: { routes: [{ kind: 'llm', provider: 'local', model: 'qwen-summary', effort: null }] },
    } });
    if (path === '/api/llm/models') return reply({ providers: [] });
    if (path === '/api/pricing/openai-free-models') return reply({ models: [] });
    if (path === '/api/llm/session-settings') return reply({ settings: {main_route:{provider:'ollama',model:'demo'}} });
    const session = sessions[path.split('/')[3] as keyof typeof sessions];
    if (session && path.endsWith('/messages')) return reply({ messages: [], server_time: '2026-12-01T00:00:00Z' });
    if (session && path.endsWith('/generation/status')) return reply({ running: false, status: 'idle', session_id: session.id });
    if (session && path === '/api/conversations/' + session.id) return reply({ session });
    return reply({ detail: 'unknown' });
  });
  vi.stubGlobal('fetch', caller);
  vi.stubGlobal('WebSocket', class { close() {} send() {} });
  const navigate = vi.fn();
  let current: Route = { section: 'chat', ...(id ? { id } : {}) };
  let guard = () => true;
  const view = render(() => <Screen route={current} online
    user={{ id: actor, username: 'test', display_name: '確認', role: 'user', auth_source: 'local' }}
    capabilities={{ profile: 'personal', features: {} }}
    navigate={(section, to, sub) => { if (guard()) { navigate(section, to, sub); current = { section, ...(to ? { id: to } : {}) }; } }}
    registerGuard={fn => { guard = fn; return () => {}; }} />);
  return { caller, navigate, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.removeItem('aoitalk.chat.mode.' + actor);
  localStorage.removeItem('aoitalk.chat.mode.other');
  localStorage.removeItem('aoitalk.chat.new-chat.' + actor + '.agent');
  localStorage.removeItem('aoitalk.chat.new-chat.' + actor + '.character');
  characters.splice(2);
  delete (sessions as Record<string, unknown>).second;
});

test('最後に使ったモードはログインユーザーごとに記憶し、既定はエージェント', () => {
  expect(storedMode(actor)).toBe('agent');
  saveMode(actor, 'character');
  expect(localStorage.getItem('aoitalk.chat.mode.' + actor)).toBe('character');
  expect(storedMode(actor)).toBe('character');
  expect(storedMode('other')).toBe('agent');
  expect(storedMode('')).toBe('agent');
});

test('種別で選択肢を分け、会話のキャラクターは slug を優先して照合する', () => {
  const rows: { slug: string; name: string; character_type?: string }[] =
    [...characters, { slug: 'legacy', name: '旧' }, { slug: 'kotone', name: 'ヒメ', character_type: 'assistant' }];
  expect(forMode(rows, 'agent').map(row => row.slug)).toEqual(['aoi', 'legacy', 'kotone']);
  expect(forMode(rows, 'character').map(row => row.slug)).toEqual(['hime']);
  expect(findCharacter(rows, 'kotone')?.slug).toBe('kotone');
  expect(findCharacter(rows, 'ヒメ')?.slug).toBe('hime');
  expect(findCharacter(rows, '')).toBeUndefined();
});

if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') {
  test('新しい会話は最後に送信した会話のキャラクターを引き継ぎ、モードごとに分ける', async () => {
    characters.push({ slug: 'mei', name: 'メイ', character_type: 'roleplay' });
    Object.assign(sessions, { second: { id: 'second', title: '別の物語', character_name: 'mei' } });
    saveMode(actor, 'character');
    const first = setup('second');
    await waitFor(() => expect(screen.getByRole('button', { name: 'キャラクターと応答モデルを選択' })).toHaveTextContent('メイ'));
    fireEvent.input(screen.getByRole('textbox', { name: 'メッセージ' }), { target: { value: 'こんにちは' } }); flush();
    await waitFor(() => expect(screen.getByRole('button', { name: '送信' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '送信' })); flush();
    await waitFor(() => expect(localStorage.getItem('aoitalk.chat.new-chat.' + actor + '.character')).toContain('mei'));
    first.view.unmount();

    const second = setup();
    await waitFor(() => expect(screen.getByRole('button', { name: 'キャラクターと応答モデルを選択' })).toHaveTextContent('メイ'));
    second.view.unmount();

    saveMode(actor, 'agent');
    setup();
    expect(await screen.findByRole('button', { name: '応答モデルを選択' })).not.toHaveTextContent('メイ');
    expect(screen.queryByRole('button', { name: 'キャラクターと応答モデルを選択' })).toBeNull();
  });

  test('モデル付きのキャラクターとその既定行だけにバッジを表示する', async () => {
    const modeled = { slug: 'mei', name: 'メイ', character_type: 'roleplay', has_model: true };
    characters.push(modeled);
    saveMode(actor, 'character');
    setup(undefined, 'mei');
    fireEvent.click(await screen.findByRole('button', { name: 'キャラクターと応答モデルを選択' }));
    flush();
    const list = await screen.findByRole('listbox', { name: 'キャラクター' });
    for (const label of ['既定のキャラクター（メイ）', 'メイ']) {
      const row = within(list).getByRole('option', { name: label + '、モデルあり' });
      expect(within(row).getByTitle('モデルあり')).toHaveTextContent('モデル');
    }
    expect(within(list).getByTitle('ヒメ')).not.toHaveTextContent('モデル');
    expect(screen.getAllByTitle('モデルあり')).toHaveLength(2);
  });

  test.each(['character', 'agent'] as const)('新規会話の送信時に既定のキャラクターを指定するのはキャラクターモードだけ（%s）', async mode => {
    saveMode(actor, mode);
    localStorage.setItem('aoitalk.chat.new-chat.' + actor + '.agent', JSON.stringify({
      main_route: {provider: 'ollama', model: 'demo'}, character_name: 'aoi',
    }));
    const { caller } = setup(undefined, 'hime');
    if (mode === 'character') {
      await waitFor(() => expect(screen.getByRole('button', { name: 'キャラクターと応答モデルを選択' })).toHaveTextContent('ヒメ'));
    } else {
      await screen.findByRole('button', { name: '応答モデルを選択' });
    }
    fireEvent.input(screen.getByRole('textbox', { name: 'メッセージ' }), { target: { value: 'こんにちは' } }); flush();
    await waitFor(() => expect(screen.getByRole('button', { name: '送信' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '送信' })); flush();
    await waitFor(() => {
      const created = caller.mock.calls.find(([url, init]) => init?.method === 'PUT' && url.startsWith('/api/conversations/client/'));
      expect(created).toBeDefined();
      const body = JSON.parse(String(created?.[1]?.body));
      expect(body.main_route).toEqual({provider:'ollama', model:'demo'});
      if (mode === 'character') expect(body).toMatchObject({ character_name: 'hime' });
      else expect(body).not.toHaveProperty('character_name');
    });
  });

  test('既定のエージェントモードは応答モデルだけを選べて、一覧をモードで分ける', async () => {
    const { caller } = setup();
    await screen.findByText('作業の相談');
    expect(screen.queryByText('物語の続き')).not.toBeInTheDocument();
    expect(listUrls(caller).every(url => new URL(url, 'https://x').searchParams.get('mode') === 'agent')).toBe(true);
    expect(pressed('エージェント')).toBe('true');
    expect(pressed('キャラクター')).toBe('false');
    expect(screen.getByRole('button', { name: 'ツール' })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: '応答モデルを選択' }));
    flush();
    expect(await screen.findByRole('listbox', { name: '応答モデル' })).toBeEnabled();
    expect(screen.queryByRole('listbox', { name: 'キャラクター' })).toBeNull();
  });

  test('キャラクターモードでは作業系の操作を出さず、ロールプレイ用だけを既定・選択肢にする', async () => {
    const { caller, view } = setup();
    await screen.findByText('作業の相談');
    fireEvent.click(screen.getByRole('button', { name: 'キャラクター' }));
    flush();
    await screen.findByText('物語の続き');
    expect(screen.queryByText('作業の相談')).not.toBeInTheDocument();
    expect(localStorage.getItem('aoitalk.chat.mode.' + actor)).toBe('character');
    expect(listUrls(caller).at(-1)).toContain('mode=character');
    expect(pressed('キャラクター')).toBe('true');
    for (const name of ['ツール', '動作モード', 'AoiDots']) expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    expect(screen.queryByText('担当エージェント')).not.toBeInTheDocument();
    expect(screen.queryByText('プロジェクトを選択')).not.toBeInTheDocument();
    // 状態分析は設定の要約モデルを表示する。会話が無い間は記憶と状態の入口を出さない。
    expect(await screen.findByText('qwen-summary')).toBeInTheDocument();
    expect(screen.getByText('要約')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '記憶・感情・関係を見る' })).toBeNull();
    // 右欄は状態とコンテキストだけにし、名前が重なるボタンを並べない。
    expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['状態', 'コンテキスト']);
    expect(screen.getAllByRole('button', { name: 'キャラクター' })).toHaveLength(1);
    // サーバーの既定（葵）はアシスタントなので、新しい会話はロールプレイ用のヒメを明示する。
    const routeButton = await screen.findByRole('button', { name: 'キャラクターと応答モデルを選択' });
    await waitFor(() => expect(routeButton).toHaveTextContent('ヒメ'));
    fireEvent.click(routeButton);
    flush();
    const list = await screen.findByRole('listbox', { name: 'キャラクター' });
    expect(within(list).getAllByRole('option').map(row => row.getAttribute('title'))).toEqual(['ヒメ']);
    fireEvent.click(screen.getByRole('button', { name: 'キャンセル' }));
    flush();
    // コマンドは解釈せず、Web検索などの切替キーも効かない。
    fireEvent.keyDown(window, { key: 'f', ctrlKey: true, shiftKey: true });
    flush();
    expect(screen.queryByText('Web検索 ×')).not.toBeInTheDocument();
    view.unmount();
    setup();
    await screen.findByText('物語の続き');
    expect(pressed('キャラクター')).toBe('true');
  });

  test('未送信の下書きがあるモード切替は確認し、取り消すと下書きとモードを保つ', async () => {
    setup();
    await screen.findByText('作業の相談');
    const field = screen.getByRole('textbox', { name: 'メッセージ' });
    fireEvent.input(field, { target: { value: '送っていない文' } });
    flush();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    fireEvent.click(screen.getByRole('button', { name: 'キャラクター' }));
    flush();
    expect(confirm).toHaveBeenCalledOnce();
    expect(pressed('エージェント')).toBe('true');
    expect(screen.getByRole('textbox', { name: 'メッセージ' })).toHaveValue('送っていない文');
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'キャラクター' }));
    flush();
    await waitFor(() => expect(pressed('キャラクター')).toBe('true'));
    expect(screen.getByRole('textbox', { name: 'メッセージ' })).toHaveValue('');
  });

  test('部屋ボタンは無く、キャラクター切替そのものが部屋への入口になる', async () => {
    const { navigate } = setup();
    await screen.findByText('作業の相談');
    expect(screen.queryByRole('button', { name: /部屋/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'キャラクター' }));
    flush();
    expect(navigate).toHaveBeenCalledWith('chat', undefined, 'companion');
    expect(screen.queryByRole('button', { name: /部屋/ })).toBeNull();
  });

  test('別のモードの会話を直接開くと、その会話のモードに切り替える', async () => {
    setup('story');
    await waitFor(() => expect(pressed('キャラクター')).toBe('true'));
    expect(localStorage.getItem('aoitalk.chat.mode.' + actor)).toBe('character');
    await screen.findByText('物語の続き', { selector: '[id^="history-title-"]' });
    expect(screen.queryByRole('button', { name: 'ツール' })).not.toBeInTheDocument();
  });
}
