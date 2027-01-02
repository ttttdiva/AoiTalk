import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { expect, test, vi } from 'vitest';

import { addMask, editsOf, leaves, maskAgain, restore, type Redaction, type State } from './maskingDraft';
import { createSessionRequests, SessionRequests } from './SessionRequests';
import type { Data } from './protocol';

const original = JSON.stringify({ messages: [
  { content: '架空の依頼です。', role: 'system' },
  { content: '白銀精機の山田太郎さんへ、桜計画の見積り 1.0 を返信する。', role: 'user' },
], model: 'cloud-model', temperature: 1.0 });
const candidate = '{"max": 12345678901234567890, "messages": [{"content": "架空の依頼です。", "role": "system"}, ' +
  '{"content": "[AOI_ORGANIZATION_1]の[AOI_PERSON_1]太郎さんへ、桜計画の見積り 1.0 を返信する。", "role": "user"}], "model": "cloud-model", "temperature": 1.0}';
const rows: Redaction[] = [
  { placeholder: '[AOI_ORGANIZATION_1]', original: '白銀精機', category: 'ORGANIZATION', restorable: true },
  { placeholder: '[AOI_PERSON_1]', original: '山田', category: 'PERSON', restorable: true },
];

const start: State = { draft: candidate, added: [], restored: [] };

function ok(value: State | string): State {
  if (typeof value === 'string') throw new Error(value);
  return value;
}

test('触っていない部分はそのまま残し、戻す・伏せ直すを往復できる', () => {
  expect(leaves(candidate).map(leaf => leaf.path)).toEqual([
    'messages.0.content', 'messages.0.role', 'messages.1.content', 'messages.1.role', 'model',
  ]);
  const shown = restore(start, rows[0]!);
  expect(shown.draft).toBe(candidate.replace('[AOI_ORGANIZATION_1]', '白銀精機'));
  expect(editsOf(shown)).toEqual({ added: [], restored: ['[AOI_ORGANIZATION_1]'] });
  const again = maskAgain(shown, rows[0]!);
  expect(again.draft).toBe(candidate);
  expect(editsOf(again)).toBeUndefined();
  expect(restore(start, { ...rows[0]!, restorable: false })).toBe(start);
});

test('追加の伏せ字は一部が伏せ済みの語も丸ごと伏せ、原文にない語は受け付けない', () => {
  const name = ok(addMask(start, '山田太郎', original, rows, 3));
  expect(leaves(name.draft)[2]!.value).toBe('[AOI_ORGANIZATION_1]の[AOI_MANUAL_3]さんへ、桜計画の見積り 1.0 を返信する。');
  const project = ok(addMask(name, '桜計画', original, rows, 3));
  expect(editsOf(project)).toEqual({ restored: [], added: [
    { placeholder: '[AOI_MANUAL_3]', value: '山田太郎' }, { placeholder: '[AOI_MANUAL_4]', value: '桜計画' },
  ] });
  const undone = restore(project, { placeholder: '[AOI_MANUAL_4]', original: '桜計画', category: 'MANUAL', restorable: true });
  expect(undone.draft).toBe(name.draft);
  expect(editsOf(undone)!.added).toHaveLength(1);
  expect(addMask(start, '存在しない語', original, rows, 1)).toBe('原文にない語は伏せられません。');
  expect(addMask(start, '白銀精機', original, rows, 1)).toContain('すでに伏せられています');
  expect(addMask(start, '[AOI_PERSON_1]', original, rows, 1)).toBe('伏せ字そのものは指定できません。');
});

test('比較画面で追加して伏せ、操作の記録を付けて送る', () => {
  const send = vi.fn<(payload: Data) => boolean>(() => true);
  let requests!: ReturnType<typeof createSessionRequests>;
  render(() => {
    requests = createSessionRequests(() => 's', send);
    return <SessionRequests state={requests} />;
  });
  requests.receive({ type: 'external_model_prompt_request', data: {
    session_id: 's', request_id: 'r', contract_version: 2, review_nonce: 'n', binding_digest: 'd', action: 'ask',
    transport: 'https', destination: 'cloud.example', candidate_payload: candidate, original_payload: original,
    masking_status: 'MASKING_APPLIED', redaction_findings: [], redaction_map: rows, manual_alias_start: 7,
  } });
  flush();
  expect(screen.getByRole('dialog', { name: '外部送信の確認' })).toBeTruthy();
  expect(screen.getByRole('heading', { name: '伏せた語（2件）' })).toBeTruthy();
  fireEvent.input(screen.getByLabelText('追加で伏せる語'), { target: { value: '桜計画' } });
  flush();
  fireEvent.click(screen.getByRole('button', { name: '伏せる' }));
  flush();
  fireEvent.click(screen.getByRole('button', { name: '白銀精機の伏せ字を戻す' }));
  flush();
  const field = screen.getByLabelText('実際に送信する内容 依頼（2件目）') as HTMLTextAreaElement;
  expect(field.value).toBe('白銀精機の[AOI_PERSON_1]太郎さんへ、[AOI_MANUAL_7]の見積り 1.0 を返信する。');
  fireEvent.click(screen.getByRole('button', { name: 'この内容を送信' }));
  const sent = send.mock.calls[0]![0].data as Data;
  expect(sent.review_edits).toEqual({
    added: [{ placeholder: '[AOI_MANUAL_7]', value: '桜計画' }], restored: ['[AOI_ORGANIZATION_1]'],
  });
  expect(sent.final_payload).toContain('12345678901234567890');
  expect(sent.final_payload).toContain('[AOI_MANUAL_7]');
});

test('閉じても拒否にはならず、開き直して拒否できる', () => {
  const send = vi.fn<(payload: Data) => boolean>(() => true);
  let requests!: ReturnType<typeof createSessionRequests>;
  render(() => {
    requests = createSessionRequests(() => 's', send);
    return <SessionRequests state={requests} />;
  });
  requests.receive({ type: 'external_model_prompt_request', data: {
    session_id: 's', request_id: 'r', contract_version: 2, review_nonce: 'n', binding_digest: 'd', action: 'ask',
    transport: 'https', destination: 'cloud.example', candidate_payload: candidate, original_payload: original,
    masking_status: 'MASKING_APPLIED', redaction_findings: [], redaction_map: rows,
  } });
  flush();
  fireEvent.click(screen.getByRole('button', { name: 'あとで確認' }));
  flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '原文と比べて確認' }));
  flush();
  fireEvent.click(screen.getByRole('button', { name: '送信を拒否' }));
  expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    data: expect.objectContaining({ approved: false, final_payload: '' }),
  }));
});
