import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { LorebookScreen, splitKeys } from './Lorebooks';

const entry = { id: 'e1', name: '灯台', keys: ['灯'], secondaryKeys: [], content: '北を指す', enabled: true, constant: false,
  selective: false, selectiveLogic: 'and' as const, position: 'after_char', insertionOrder: 100 };
const stored = { id: 'b1', name: '町', description: '', entries: [entry], source_character_id: 'c1',
  created_at: '2026-12-22T00:00:00Z', updated_at: '2026-12-22T00:00:00Z' };

function mount() {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/characters/manage')) return Response.json({ characters: [{ id: 'c1', name: '葵', slug: 'ao' }] });
    if (url.endsWith('/api/character-lorebooks')) return Response.json([stored]);
    if (url.endsWith('/api/character-lorebooks/b1') && init?.method === 'PUT') {
      return Response.json({ ...stored, ...JSON.parse(String(init.body)) });
    }
    if (url.endsWith('/api/character-lorebooks/b1')) return Response.json(stored);
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  const navigate = vi.fn();
  render(() => <LorebookScreen page={{ route: { section: 'characters', id: 'lorebooks', sub: 'b1' }, online: true,
    navigate, registerGuard: () => () => {} } as never} />);
  return { caller, navigate };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('キーワードはカンマで区切る', () => {
  expect(splitKeys(' 鍵, ,図書館 ,')).toEqual(['鍵', '図書館']);
});

test('一覧・既定のキャラクター・エントリを編集して原版の項目で保存する', async () => {
  const { caller } = mount();
  await screen.findByText((_, node) => node?.tagName === 'SMALL' && node.textContent === '1 件　葵の既定');
  const keys = await screen.findByLabelText(/^キーワード/);
  fireEvent.input(keys, { target: { value: '灯, 塔,' } });
  flush();
  expect((keys as HTMLInputElement).value).toBe('灯, 塔,');
  fireEvent.click(screen.getByRole('checkbox', { name: /常時/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /副キーワードで絞り込む/ }));
  flush();
  fireEvent.input(screen.getByLabelText(/^副キーワード（/), { target: { value: '夜' } });
  fireEvent.change(screen.getByLabelText('副キーワードの条件'), { target: { value: 'or' } });
  fireEvent.change(screen.getByLabelText('挿入位置'), { target: { value: 'before_history' } });
  fireEvent.click(screen.getByRole('button', { name: /エントリを追加/ }));
  flush();
  expect(screen.getByText('保存対象外の空エントリ 1件')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '保存' }));
  await waitFor(() => expect(caller.mock.calls.some(([, init]) => init?.method === 'PUT')).toBe(true));
  const put = caller.mock.calls.find(([, init]) => init?.method === 'PUT')!;
  const body = JSON.parse(String(put[1]!.body));
  expect(body.source_character_id).toBe('c1');
  expect(body.entries[0]).toEqual({ ...entry, keys: ['灯', '塔'], constant: true, selective: true,
    secondaryKeys: ['夜'], selectiveLogic: 'or', position: 'before_history' });
  expect(body.entries).toHaveLength(2);
  // The editor is rebuilt by the reload after saving; the confirmation must survive it.
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe('保存しました。'));
});
