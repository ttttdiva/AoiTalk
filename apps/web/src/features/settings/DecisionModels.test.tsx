import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import DecisionModels, { type DecisionRouterSettings } from './DecisionModels';
import type { ScreenProps } from '../../platform';

const profile = (role = 'admin', online = true): ScreenProps => ({
  route: { section: 'settings', id: 'decision' },
  user: { id: 'one', role, username: 'one', display_name: 'テスト', auth_source: 'local' },
  navigate: vi.fn(),
  registerGuard: () => () => {},
  online,
});

const baseState = (): DecisionRouterSettings => ({
  providers: [
    {
      id: 'gemini-decision-2',
      label: 'Gemini Decision 2',
      kind: 'cloud',
      enabled: true,
      default_enabled: true,
      cost_label: '無料枠',
      status_label: 'APIキー設定済み',
      ready: true,
    },
    {
      id: 'jev',
      label: 'Jev',
      kind: 'cloud',
      enabled: true,
      default_enabled: true,
      cost_label: '月次クレジット',
      status_label: 'APIキー設定済み',
      ready: true,
    },
    {
      id: 'torchcast-decision-4b-v1.3',
      label: 'Torchcast Decision 4B v1.3.1',
      kind: 'local',
      enabled: false,
      default_enabled: false,
      cost_label: 'ローカル実行',
      status_label: '停止中',
      ready: false,
    },
  ],
  effective_order: ['gemini-decision-2', 'jev'],
  privacy_mode: 'direct',
  applied_targets: ['AoiDots 難易度判定（card_difficulty）', '一般の閉集合判定（既定ルート）'],
  excluded_targets: [
    { purpose: 'search_rank', label: '検索順位（search_rank）', route: ['Gemini Decision 2'] },
    { purpose: 'browser_scope', label: 'ブラウザ範囲（browser_scope）', route: ['Jev'] },
    { purpose: 'external_app', label: '外部アプリ明示順', route: [] },
  ],
  fallback_label: '普通 / 単独（card_difficulty）',
  can_edit: true,
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test('別行表示・有効切替・並び替えがAPIへ保存され反映される', async () => {
  let state = baseState();
  const calls: { method: string; body?: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, body });
    if (method === 'PUT' && body?.providers) {
      const byId = new Map(state.providers.map(p => [p.id, p]));
      const next: DecisionRouterSettings['providers'] = body.providers.map((entry: { id: string; enabled: boolean }) => ({
        ...byId.get(entry.id)!,
        enabled: entry.enabled,
      }));
      state = {
        ...state,
        providers: next,
        effective_order: next.filter(p => p.enabled).map(p => p.id),
      };
    }
    return Response.json(state);
  }) as typeof fetch);

  render(() => <DecisionModels screen={profile()} />);
  await waitFor(() => expect(screen.getByTestId('decision-effective-chain')).toHaveTextContent(
    'Gemini Decision 2 → Jev → 普通 / 単独（card_difficulty）',
  ), { timeout: 500 });

  const list = screen.getByRole('list', { name: '判定モデルの試行順' });
  expect(list.querySelectorAll('[data-provider-id]')).toHaveLength(3);

  // Jev を有効→無効に切替
  const jevSwitch = screen.getByRole('switch', { name: 'Jevを有効にする' });
  fireEvent.click(jevSwitch);
  flush();
  await waitFor(() => expect(screen.getByTestId('decision-effective-chain')).toHaveTextContent(
    'Gemini Decision 2 → 普通 / 単独（card_difficulty）',
  ), { timeout: 500 });
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('保存しました'), { timeout: 500 });

  // Alt+ArrowUp で Torchcast を 1つ上へ移動（ドラッグ操作と同じ move 経路）
  const liveList = screen.getByRole('list', { name: '判定モデルの試行順' });
  const torchcastRow = liveList.querySelector<HTMLElement>('[data-provider-id="torchcast-decision-4b-v1.3"]')!;
  fireEvent.keyDown(torchcastRow, { key: 'ArrowUp', altKey: true });
  flush();
  await waitFor(() => {
    const currentList = screen.getByRole('list', { name: '判定モデルの試行順' });
    const ids = Array.from(currentList.querySelectorAll<HTMLElement>('[data-provider-id]'))
      .map(el => el.dataset.providerId);
    expect(ids).toEqual(['gemini-decision-2', 'torchcast-decision-4b-v1.3', 'jev']);
  }, { timeout: 500 });
  expect(calls.some(c => c.method === 'PUT')).toBe(true);
});

test('全候補無効時はフォールバック表示になる', async () => {
  const state = baseState();
  state.providers = state.providers.map(p => ({ ...p, enabled: false }));
  state.effective_order = [];
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(state)) as typeof fetch);

  render(() => <DecisionModels screen={profile()} />);
  await waitFor(() => expect(screen.getByTestId('decision-effective-chain')).toHaveTextContent(
    'すべて無効 → 普通 / 単独（card_difficulty）',
  ));
});
