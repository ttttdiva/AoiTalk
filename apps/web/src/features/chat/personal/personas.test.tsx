import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ToolContext } from '../tools';
import { createPersonaDialog } from './Personas';

const mira = { id: 'p1', name: 'Mira', description: 'A curious explorer', personality: '', scenario: '', isDefault: true };

function mount(selected: string | null = null) {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
    if (url.endsWith('/api/character-personas') && init?.method === 'POST') return Response.json({ ...body, id: 'p2' });
    if (url.endsWith('/api/character-personas/p1') && init?.method === 'PUT') return Response.json({ ...body, id: 'p1' });
    if (url.endsWith('/api/character-personas')) return Response.json([mira]);
    if (url.endsWith('/persona') && init?.method === 'PUT') return Response.json({ personaId: body.personaId, active: null });
    if (url.endsWith('/persona')) return Response.json({ personaId: selected, active: null });
    return Response.json({ detail: 'unknown' }, { status: 404 });
  });
  vi.stubGlobal('fetch', caller);
  const dialog = createPersonaDialog({ id: () => 's1' } as unknown as ToolContext);
  return { caller, dialog };
}

const writes = (caller: ReturnType<typeof mount>['caller']) => caller.mock.calls
  .filter(([, init]) => init?.method && init.method !== 'GET')
  .map(([url, init]) => [String(url).replace(/^.*\/api/, '/api'), init!.method, JSON.parse(String(init!.body))]);

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('会話のペルソナを選んで保存し、未選択は既定に従う', async () => {
  const { caller, dialog } = mount();
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  const follow = screen.getByRole('radio', { name: '既定のペルソナに従う' }) as HTMLInputElement;
  expect(follow.checked).toBe(true);
  expect(screen.getByText('（既定）')).toBeTruthy();
  fireEvent.click(screen.getByRole('radio', { name: /Mira/ }));
  flush();
  await dialog.save!(new AbortController().signal);
  expect(writes(caller)).toEqual([['/api/conversations/s1/persona', 'PUT', { personaId: 'p1' }]]);
});

test('新しいペルソナを作るとその会話で使い、編集は同じペルソナを更新する', async () => {
  const { caller, dialog } = mount('p1');
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  fireEvent.input(screen.getByLabelText('名前'), { target: { value: 'Ren' } });
  fireEvent.input(screen.getByLabelText('説明'), { target: { value: 'A quiet guide' } });
  flush();
  await dialog.save!(new AbortController().signal);
  expect(writes(caller)).toEqual([
    ['/api/character-personas', 'POST', { name: 'Ren', description: 'A quiet guide', personality: '', scenario: '', isDefault: false }],
    ['/api/conversations/s1/persona', 'PUT', { personaId: 'p2' }],
  ]);
  caller.mockClear();
  fireEvent.click(screen.getByRole('button', { name: 'Miraを編集' }));
  flush();
  expect((screen.getByLabelText('名前') as HTMLInputElement).value).toBe('Mira');
  fireEvent.input(screen.getByLabelText('性格'), { target: { value: 'Bold' } });
  flush();
  await dialog.save!(new AbortController().signal);
  expect(writes(caller)[0]).toEqual(['/api/character-personas/p1', 'PUT',
    { name: 'Mira', description: 'A curious explorer', personality: 'Bold', scenario: '', isDefault: true }]);
});

test('名前のないペルソナは保存しない', async () => {
  const { caller, dialog } = mount();
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  fireEvent.input(screen.getByLabelText('説明'), { target: { value: 'No name' } });
  flush();
  await expect(dialog.save!(new AbortController().signal)).rejects.toThrow('ペルソナの名前');
  expect(writes(caller)).toEqual([]);
});
