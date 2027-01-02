import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createSignal, flush } from 'solid-js';
import type { ScreenProps } from '../platform';
import { NotificationsMenu } from './NotificationsMenu';
import { utilityPages } from './routes';

const chatId = '11111111-1111-4111-8111-111111111111';
const notifChatId = '44444444-4444-4444-8444-444444444444';
const notifCaptureId = '55555555-5555-4555-8555-555555555555';
const notifTaskId = '66666666-6666-4666-8666-666666666666';

function baseScreen(overrides: Partial<ScreenProps> = {}): ScreenProps {
  return {
    user: {
      id: '33333333-3333-4333-8333-333333333333',
      role: 'user',
      username: 'test',
      auth_source: 'local',
      display_name: 'test',
    },
    capabilities: { profile: 'personal', features: { autonomous_agent_runtime: true } },
    route: { section: 'chat', id: 'session-1' },
    registerGuard: () => () => {},
    navigate: vi.fn(),
    online: true,
    ...overrides,
  };
}

function mountMenu(overrides: Partial<ScreenProps> = {}) {
  const navigate = vi.fn();
  const props = baseScreen({ navigate, ...overrides });
  const [open, setOpen] = createSignal(false);
  const view = render(() => (
    <NotificationsMenu {...props} open={open()} onOpenChange={setOpen} />
  ));
  return { ...view, navigate, open, setOpen };
}

afterEach(() => {
  document.querySelectorAll('[data-leaving]').forEach(node => node.remove());
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('NotificationsMenu popup', () => {
  it('utilityPages から notifications が外れて settings のみになっている', () => {
    expect(utilityPages).toEqual(['settings']);
  });

  it('閉じている間は通知を取得せず、クリックで非モーダルポップアップを開いて取得する', async () => {
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      urls.push(String(input));
      return Response.json([]);
    }));
    const { navigate } = mountMenu();

    expect(urls).toEqual([]);
    const trigger = screen.getByRole('button', { name: 'Alerts' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(trigger);
    flush();

    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const dialog = screen.getByRole('dialog', { name: '通知' });
    expect(dialog).toHaveAttribute('aria-modal', 'false');
    expect(dialog).toHaveAttribute('data-layer', 'menu');
    expect((await screen.findByText('通知はありません')).closest('[data-motion=reveal]')).toBeInTheDocument();
    await waitFor(() => expect(urls).toContain('/api/notifications?unread_only=false'));
    expect(navigate).not.toHaveBeenCalled();
  });

  it('仕事の通知からは、そのチャットを開く', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json([{
      id: notifChatId, title: '作業が終わりました', message: '保存しました', notification_type: 'chat', read_at: null,
      created_at: '2026-12-26T10:00:00Z', status: 'delivered', payload: { chat_id: chatId },
    }])));
    const { navigate } = mountMenu();
    fireEvent.click(screen.getByRole('button', { name: 'Alerts' }));
    fireEvent.click(await screen.findByRole('button', { name: 'チャットを開く' }));
    expect(navigate).toHaveBeenCalledWith('work', chatId, undefined);
  });

  it('ナレッジ候補を確認しても /notifications へ遷移せず、その場で確認モーダルを開閉できる', async () => {
    const captureItem = {
      id: notifCaptureId,
      title: 'ナレッジ候補があります',
      message: '確認してください',
      notification_type: 'knowledge_capture_draft',
      project_id: 'proj-1',
      read_at: null,
      created_at: '2026-12-26T10:00:00Z',
      status: 'delivered',
      payload: {
        candidate_id: 'cand-1',
      },
    };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/notifications')) return Response.json([captureItem]);
      return Response.json({});
    }));

    const { navigate, open } = mountMenu();
    fireEvent.click(screen.getByRole('button', { name: 'Alerts' }));
    flush();

    await waitFor(() => expect(screen.getByRole('button', { name: 'ナレッジ候補を確認' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'ナレッジ候補を確認' }));
    flush();

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'ナレッジ候補の確認' })).toBeInTheDocument());
    expect(navigate).not.toHaveBeenCalled();

    // 確認モーダルを閉じる
    const reviewDialog = screen.getByRole('dialog', { name: 'ナレッジ候補の確認' });
    const closeBtn = reviewDialog.querySelector<HTMLButtonElement>('button[aria-label="閉じる"]');
    expect(closeBtn).not.toBeNull();
    fireEvent.click(closeBtn!);
    flush();

    expect(navigate).not.toHaveBeenCalled();
    expect(open()).toBe(true);
  });

  it('他画面リンク（タスクを開く・通知設定）を押すと遷移してポップアップを閉じる', async () => {
    const taskItem = {
      id: notifTaskId,
      title: 'タスク期限',
      message: 'まもなく期限です',
      notification_type: 'reminder',
      task_id: 'task-42',
      read_at: null,
      created_at: '2026-12-26T10:00:00Z',
      status: 'delivered',
      payload: {},
    };
    vi.stubGlobal('fetch', vi.fn(async () => Response.json([taskItem])));

    const { navigate, open } = mountMenu();
    fireEvent.click(screen.getByRole('button', { name: 'Alerts' }));
    flush();

    await waitFor(() => expect(screen.getByRole('button', { name: 'タスクを開く' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'タスクを開く' }));
    flush();

    expect(navigate).toHaveBeenCalledWith('tasks', 'task-42', undefined);
    expect(open()).toBe(false);

    // もう一度開いて通知設定を押す
    fireEvent.click(screen.getByRole('button', { name: 'Alerts' }));
    flush();
    await waitFor(() => expect(screen.getByRole('button', { name: '通知設定' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: '通知設定' }));
    flush();

    expect(navigate).toHaveBeenCalledWith('settings', 'notifications', undefined);
    expect(open()).toBe(false);
  });
});
