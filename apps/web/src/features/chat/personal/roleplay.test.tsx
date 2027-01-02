import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ToolContext, ToolDialog } from '../tools';
import type { ChatMessage } from '../conversation';
import { createAutoTalk } from './AutoTalk';
import { createContextManager } from './ContextManager';
import { createSuggestions } from './Suggestions';

type Handler = (url: string, method: string, body: Record<string, unknown>) => unknown;
function stub(handler: Handler) {
  const caller = vi.fn(async (url: string, init?: RequestInit) => {
    const result = handler(String(url).replace(/^.*\/api/, '/api'), init?.method ?? 'GET', init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {});
    return result instanceof Response ? result : Response.json(result);
  });
  vi.stubGlobal('fetch', caller);
  return () => caller.mock.calls.filter(([, init]) => init?.method && init.method !== 'GET')
    .map(([url, init]) => [String(url).replace(/^.*\/api/, '/api'), init!.method, JSON.parse(String(init!.body))]);
}
const reply = (id: string): ChatMessage => ({ id, role: 'assistant', content: id }) as ChatMessage;
function hostOf(extra: Record<string, unknown> = {}) {
  const [last, setLast] = createSignal<ChatMessage | undefined>(reply('m1'));
  const host = {
    id: () => 's1', online: () => true, disabled: () => false, last, assistant: last, draft: () => '次の発言',
    session: () => ({ id: 's1', is_group_chat: true }), settings: () => ({}), append: vi.fn(), setSettings: vi.fn(),
    reloadMessages: vi.fn(async () => { flush(); }), open: vi.fn(),
    manage: vi.fn(async (_: string, command: (id: string, signal: AbortSignal) => Promise<unknown>) => command('s1', new AbortController().signal)),
    ...extra,
  } as unknown as ToolContext;
  return { host, setLast };
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); localStorage.clear(); });

test('自動会話は次の話者を順に話させ、回数で終わる', async () => {
  const names = [{ slug: 'ao', name: '葵' }, { slug: 'midori', name: '緑' }];
  let turn = 0;
  const writes = stub((_, method) => {
    if (method === 'POST') { turn++; return { message: {} }; }
    return { characters: turn % 2 ? [names[1], names[0]] : names };
  });
  const { host } = hostOf();
  localStorage.setItem('aoitalk-auto-conversation', JSON.stringify({ turns: 3, delay: 0 }));
  render(() => createAutoTalk(host, () => true).panel());
  fireEvent.click(await screen.findByRole('button', { name: '自動会話' }));
  await waitFor(() => expect(writes()).toEqual(['ao', 'midori', 'ao'].map(character =>
    ['/api/conversations/s1/next-turn', 'POST', { character, auto: true }])));
  await screen.findByRole('button', { name: '自動会話' });
  // 名前を押すと、その話者が 1 回だけ話す。
  fireEvent.click(screen.getByRole('button', { name: '緑' }));
  await waitFor(() => expect(writes().at(-1)).toEqual(['/api/conversations/s1/next-turn', 'POST', { character: 'midori', auto: false }]));
});

test('返信の候補は返答ごとに 1 回だけ作り、押すと入力欄に入る', async () => {
  const writes = stub((url, method) => method === 'POST' ? { messageId: 'm1', suggestions: ['うん、行こう', 'まだ早いかな'] }
    : url.endsWith('/preferences') ? { replySuggestionsEnabled: true, homeCharacterSuggestionsEnabled: false } : {});
  const { host } = hostOf();
  render(() => createSuggestions(host, () => true, () => []).panel());
  fireEvent.click(await screen.findByRole('button', { name: 'うん、行こう' }));
  expect(host.append).toHaveBeenCalledWith('うん、行こう');
  expect(writes()).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: '候補を作り直す' }));
  await waitFor(() => expect(writes()).toHaveLength(2));
  await screen.findByRole('button', { name: 'うん、行こう' });
  fireEvent.click(screen.getByRole('button', { name: '候補を閉じる' }));
  await waitFor(() => expect(screen.queryByRole('group')).toBeNull());
});

test('文脈の管理は発言を外して適用し、圧縮できる', async () => {
  const preview = {
    characterName: '葵', config: { excludedMessageIds: [] }, inputTokens: 900, reservedOutputTokens: 512, availableTokens: 2684,
    overBudget: false, countSource: 'estimate', hasImages: false,
    effective: { contextWindowSize: 4096, maxMessages: 0, includeReasoning: true, summary: '' },
    sections: [{ source: 'history', tokens: 40, text: 'こんにちは' }], messages: [{ role: 'system', content: '指示の全文' }],
    history: ['a', 'b'].map(id => ({ id, role: 'user', content: '発言' + id, tokens: 5, included: true })),
  };
  const writes = stub(url => url.endsWith('/budget') ? { contextWindowSize: 4096, reservedOutputTokens: 512 }
    : url.endsWith('/preview') ? preview : url.endsWith('/compress') ? { summary: '要約' } : { config: {} });
  const { host } = hostOf();
  const dialog: ToolDialog = createContextManager(host, () => true).dialog;
  await dialog.load(new AbortController().signal);
  render(() => dialog.body());
  expect(screen.getByText(/約900 \/ 4,096/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '会話を圧縮' }));
  await waitFor(() => expect(writes().some(([url]) => url === '/api/conversations/s1/compress')).toBe(true));
  fireEvent.click(screen.getByRole('tab', { name: '会話' }));
  await waitFor(() => expect((screen.getByRole('checkbox', { name: /発言a/ }) as HTMLInputElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole('checkbox', { name: /発言a/ }));
  flush();
  fireEvent.click(screen.getByRole('button', { name: '適用' }));
  await waitFor(() => expect(writes().find(([, method]) => method === 'PATCH')).toEqual(['/api/conversations/s1/context', 'PATCH', { config: {
    excludedMessageIds: ['a'], contextWindowSize: 4096, maxOutputTokens: 512, maxMessages: 0, includeReasoning: true, summary: '',
  } }]));
});
