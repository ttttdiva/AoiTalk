import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { Route } from '../../../platform';
import Screen from '../index';
import { saveMode, storedMode } from '../mode';
import { leaveRoom } from '../roomLink';

// The room's own content is covered by the companion tests; here only what stands around it.
vi.mock('../../companion/Companion.tsx', () => ({ default: (props: { session?: string }) =>
  <div data-testid="room">{props.session ?? '新しい会話'}</div> }));

const reply = (data: unknown) => Response.json(data);
const actor = 'user-room';
const characters = [
  { slug: 'sample', name: '音声サンプル', character_type: 'roleplay' },
  { slug: 'hime', name: '鳴花ヒメ', character_type: 'roleplay' },
];
const sessions = {
  story: { id: 'story', title: '物語の続き', character_name: 'hime' },
  other: { id: 'other', title: '別の物語', character_name: 'sample' },
};

function setup(start: Partial<Route> = {}) {
  const caller = vi.fn(async (url: string) => {
    const target = new URL(url, 'https://local.invalid');
    const path = target.pathname;
    if (path === '/api/conversations') return reply({ conversations: Object.values(sessions) });
    if (path === '/api/characters') return reply({ character_options: characters, current: 'sample' });
    if (path === '/api/model-roles') return reply({ version: 1, billing_classes: {}, roles: {
      image_generation: {}, summarize: { routes: [] } } });
    if (path === '/api/llm/models') return reply({ providers: [] });
    if (path === '/api/pricing/openai-free-models') return reply({ models: [] });
    if (path === '/api/llm/session-settings') return reply({ settings: {main_route:{provider:'ollama',model:'demo'}} });
    const session = sessions[path.split('/')[3] as keyof typeof sessions];
    if (session && path.endsWith('/messages')) return reply({ messages: [], server_time: '2026-12-01T00:00:00Z' });
    if (session && path.endsWith('/generation/status')) return reply({ running: false, status: 'idle', session_id: session.id });
    if (session && path.endsWith('/outfit-state')) return reply({ success: true, is_default: true,
      scene_state: { outfit_stage: 'normal', outfit_description: '', condition_tags: [], location: '', pose: '', expression: '' } });
    if (session && path === '/api/conversations/' + session.id) return reply({ session });
    return reply({ detail: 'unknown' });
  });
  vi.stubGlobal('fetch', caller);
  vi.stubGlobal('WebSocket', class { close() {} send() {} });
  const [route, setRoute] = createSignal<Route>({ section: 'chat', sub: 'companion', ...start });
  const navigate = vi.fn((section: string, id?: string, sub?: string) => {
    setRoute({ section, ...(id ? { id } : {}), ...(sub ? { sub } : {}) } as Route);
  });
  const view = render(() => <Screen route={route()} online
    user={{ id: actor, username: 'test', display_name: '確認', role: 'user', auth_source: 'local' }}
    capabilities={{ profile: 'personal', features: {} }}
    navigate={navigate} registerGuard={() => () => {}} />);
  return { caller, navigate, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.removeItem('aoitalk.chat.mode.' + actor);
  localStorage.removeItem('aoitalk.chat.new-chat.' + actor + '.character');
  sessionStorage.removeItem('aoitalk:chat-rail-tab');
});

if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') {
  test('部屋でも会話履歴・モード切替・キャラクターとモデルの選択・状態がそろい、新しい会話は鳴花ヒメになる', async () => {
    saveMode(actor, 'agent');
    setup();
    expect(await screen.findByTestId('room')).toHaveTextContent('新しい会話');
    // Entering by the link is entering character mode.
    expect(storedMode(actor)).toBe('character');
    expect(screen.getByRole('region', { name: '会話履歴' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新しい会話' })).toBeInTheDocument();
    expect(screen.getByRole('searchbox', { name: '会話を検索' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'キャラクター' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '記憶可視化' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'メッセージ' })).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['状態', 'コンテキスト']);
    await waitFor(() => expect(screen.getByRole('button', { name: 'キャラクターと応答モデルを選択' })).toHaveTextContent('鳴花ヒメ'));
  });

  test('部屋のまま履歴の会話を選ぶと、その会話で部屋に入り、状態を編集できる', async () => {
    const { navigate } = setup();
    await screen.findByTestId('room');
    fireEvent.click((await screen.findByText('別の物語', { selector: '[id^="history-title-"]' })).closest('button')!);
    flush();
    expect(navigate).toHaveBeenLastCalledWith('chat', 'other', 'companion');
    await waitFor(() => expect(screen.getByTestId('room')).toHaveTextContent('other'));
    fireEvent.click(screen.getByRole('tab', { name: '状態' }));
    flush();
    // The outfit editor is the conversation's own.
    await waitFor(() => expect(screen.getByRole('button', { name: '下着' })).toBeInTheDocument());
  });

  test('部屋から開いた記憶と状態の画面から会話に戻ると、部屋に戻る', async () => {
    saveMode(actor, 'character');
    leaveRoom('story');
    const { navigate } = setup({ id: 'story', sub: '' });
    await waitFor(() => expect(navigate).toHaveBeenLastCalledWith('chat', 'story', 'companion'));
    await waitFor(() => expect(screen.getByTestId('room')).toHaveTextContent('story'));
  });

  test('部屋からエージェントへ切り替えると部屋を閉じ、状態タブは出ない', async () => {
    const { navigate } = setup();
    await screen.findByTestId('room');
    fireEvent.click(screen.getByRole('button', { name: 'エージェント' }));
    flush();
    expect(navigate).toHaveBeenLastCalledWith('chat', undefined, undefined);
    await waitFor(() => expect(screen.queryByTestId('room')).not.toBeInTheDocument());
    expect(storedMode(actor)).toBe('agent');
    expect(screen.queryByRole('tab', { name: '状態' })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: '会話履歴' })).toBeInTheDocument();
  });
}
