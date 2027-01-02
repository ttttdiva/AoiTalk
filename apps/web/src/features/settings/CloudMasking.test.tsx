import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../platform';
import CloudMasking from './CloudMasking';

const status = (enabled: boolean, configured = false, model = '') => ({
  cloud_masking: { enabled, default: true, judge: { configured, model } },
});
const reply = (value: unknown, code = 200) =>
  new Response(JSON.stringify(value), { status: code, headers: { 'Content-Type': 'application/json' } });

afterEach(() => { vi.unstubAllGlobals(); });

test('切り替えはすぐ保存し、失敗した時は元に戻し、判断モデル停止時は1行で案内する', async () => {
  let fail = false;
  const caller = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== 'PATCH') return reply(status(true));
    return fail
      ? reply({ detail: '保存できません' }, 503)
      : reply(status(JSON.parse(String(init.body)).cloud_masking.enabled));
  });
  vi.stubGlobal('fetch', caller);
  render(() => <CloudMasking screen={{ online: true } as ScreenProps} />);
  const toggle = await screen.findByRole('switch', { name: 'クラウドへ送る前に機密情報を伏せる' });
  expect(toggle).toHaveAttribute('aria-checked', 'true');
  expect(screen.getByRole('alert')).toHaveTextContent('判断に使うローカルモデルが未設定で停止中のため、クラウドへは送信されません。');
  expect(screen.getByRole('button', { name: '判断モデルを再確認' })).toBeEnabled();

  fireEvent.click(toggle);
  flush();
  await waitFor(() => expect(caller.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(1));
  expect(JSON.parse(String(caller.mock.calls.at(-1)![1]!.body))).toEqual({ cloud_masking: { enabled: false } });
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  expect(toggle).toHaveAttribute('aria-checked', 'false');
  expect(screen.getByText('未設定（保護オフ）')).toBeInTheDocument();

  fail = true;
  fireEvent.click(toggle);
  flush();
  await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'));
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('保存できません'));
});

test('作業依頼の有効化は管理者だけに出て、選ぶとすぐ保存し、モデル名は250ms待ちで保存する', async () => {
  const caller = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'PATCH') return reply({ success: true });
    return String(input).includes('/api/settings')
      ? reply({ settings: { cloud_advisor: { mode: 'disabled', provider: 'openai', model: '' } } })
      : reply(status(true, true, 'local-judge'));
  });
  vi.stubGlobal('fetch', caller);
  const member = render(() => <CloudMasking screen={{ online: true, user: { role: 'user' } } as ScreenProps} />);
  await screen.findByRole('switch');
  expect(screen.getByText('利用可能')).toBeInTheDocument();
  expect(screen.getByText('伏せ字の判断モデル（local-judge）')).toBeVisible();
  expect(screen.queryByText(/この環境の初期値/)).toBeNull();
  expect(screen.queryByRole('combobox', { name: '作業依頼' })).toBeNull();
  expect(caller.mock.calls.some(([input]) => String(input).includes('/api/settings?'))).toBe(false);
  member.unmount();

  render(() => <CloudMasking screen={{ online: true, user: { role: 'admin' } } as ScreenProps} />);
  const mode = await screen.findByRole('combobox', { name: '作業依頼' }) as HTMLSelectElement;
  expect(mode.value).toBe('disabled');
  expect(screen.getByText('OpenAI API')).toBeInTheDocument();
  expect(screen.queryByRole('combobox', { name: '送り先' })).toBeNull();
  fireEvent.change(mode, { target: { value: 'manual' } });
  flush();
  await waitFor(() => expect(caller.mock.calls.some(([, init]) => init?.method === 'PATCH')).toBe(true));
  expect(mode.value).toBe('manual');
  expect(JSON.parse(String(caller.mock.calls.at(-1)![1]!.body))).toEqual(
    { key: 'cloud_advisor.mode', value: 'manual', persist: true },
  );

  const modelInput = screen.getByLabelText('モデル名') as HTMLInputElement;
  fireEvent.input(modelInput, { target: { value: '  gpt-5-mini  ' } });
  flush();
  fireEvent.blur(modelInput);
  await waitFor(() => expect(caller.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(2));
  expect(JSON.parse(String(caller.mock.calls.at(-1)![1]!.body))).toEqual(
    { key: 'cloud_advisor.model', value: 'gpt-5-mini', persist: true },
  );
});
