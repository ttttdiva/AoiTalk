import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ToolContext } from '../tools';
import { createLorebookDialog } from './Lorebooks';

const book = (id: string, name: string) => ({ id, name, description: '', entries: [], source_character_id: null,
  created_at: '2026-12-22T00:00:00Z', updated_at: '2026-12-22T00:00:00Z' });

function mount(saved: string[] = ['b2']) {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/api/character-lorebooks')) return Response.json([book('b1', '町'), book('b2', '城')]);
    if (url.endsWith('/lorebooks') && init?.method === 'PUT') {
      return Response.json({ lorebook_ids: (JSON.parse(String(init.body)) as { lorebook_ids: string[] }).lorebook_ids });
    }
    if (url.endsWith('/lorebooks')) return Response.json({ lorebook_ids: saved });
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  const navigate = vi.fn();
  const dialog = createLorebookDialog({ id: () => 's1', navigate } as unknown as ToolContext);
  return { caller, navigate, dialog };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('会話の LoreBook は選んだ順で保存し、編集画面へ移れる', async () => {
  const { caller, navigate, dialog } = mount();
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  const town = screen.getByRole('checkbox', { name: /町/ }) as HTMLInputElement;
  const castle = screen.getByRole('checkbox', { name: /城/ }) as HTMLInputElement;
  expect([town.checked, castle.checked]).toEqual([false, true]);
  fireEvent.click(town);
  flush();
  expect(screen.getByText('（2番目）')).toBeTruthy();
  await dialog.save!(new AbortController().signal);
  const put = caller.mock.calls.find(([, init]) => init?.method === 'PUT');
  expect(put![0]).toContain('/api/conversations/s1/lorebooks');
  expect(JSON.parse(String(put![1]!.body))).toEqual({ lorebook_ids: ['b2', 'b1'] });
  fireEvent.click(screen.getByRole('button', { name: 'LoreBook を編集' }));
  expect(navigate).toHaveBeenCalledWith('characters', 'lorebooks');
});

test('保存結果が選択と違えば成功にしない', async () => {
  const { dialog } = mount([]);
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  fireEvent.click(screen.getByRole('checkbox', { name: /城/ }));
  flush();
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ lorebook_ids: [] })));
  await expect(dialog.save!(new AbortController().signal)).rejects.toThrow('LoreBook の保存結果');
});
