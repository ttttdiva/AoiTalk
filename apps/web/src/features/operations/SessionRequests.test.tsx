import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { expect, test, vi } from 'vitest';

import { createSessionRequests, SessionRequests } from './SessionRequests';
import { type Data, interaction, responseFor } from './protocol';

function setup(send = vi.fn<(payload: Data) => boolean>(() => true)) {
  let requests!: ReturnType<typeof createSessionRequests>;
  render(() => {
    requests = createSessionRequests(() => 's', send);
    return <SessionRequests state={requests} />;
  });
  const receive = (type: string, data: Data) => {
    const accepted = requests.receive({ type, data: { session_id: 's', request_id: 'r', ...data } });
    flush();
    return accepted;
  };
  return { requests, receive, send };
}

const review = {
  contract_version: 2, review_nonce: 'n', binding_digest: 'digest', action: 'rewrite',
  transport: 'https', destination: 'example.test', candidate_payload: '  公開用\r\n', original_payload: '原文',
  masking_status: 'MASKING_APPLIED', redaction_findings: [{ category: 'person', placeholder: 'A' }],
};

test('外部送信の下書きを改変せず、nonceと内容の署名を一度だけ返す', async () => {
  const { artifact } = await captureArtifact(() => {
    const { send, receive, requests } = setup();
    receive('external_model_prompt_request', review);
    const approve = screen.getByRole('button', { name: 'この内容を送信' });
    const req = requests.queue()[0]!;
    fireEvent.click(approve);
    requests.answer(req, { action: 'submit', text: '二回目', choices: [] });
    flush();
    expect(send).toHaveBeenCalledExactlyOnceWith({
      type: 'external_model_prompt_response', data: {
        request_id: 'r', session_id: 's', approved: true, contract_version: 2, review_nonce: 'n',
        binding_digest: 'digest', final_payload: review.candidate_payload,
      },
    });
    expect(screen.queryByText('この内容を送信')).toBeNull();
  }, { scenario: 'outbound-review' });
  expectNoDiagnostics(artifact);
});

test('不正な候補を原文で代替しない。別会話や失効要求にも応答しない', () => {
  const { receive, send } = setup();
  receive('external_model_prompt_request', { ...review, session_id: 'someone-else' });
  receive('external_model_prompt_request', { ...review, request_id: 'old', expires_at: '2001-01-01T00:00:00Z' });
  expect(send).not.toHaveBeenCalled();
  receive('external_model_prompt_request', { ...review, candidate_payload: '' });
  expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    data: expect.objectContaining({ approved: false, final_payload: '' }),
  }));
  expect(screen.getByRole('alert')).toHaveTextContent('許可できません');
  expect(screen.queryByRole('textbox')).toBeNull();
});

test('接続を失った要求と古い質問版を破棄し、複数の未回答を分離する', () => {
  const { requests, receive, send } = setup();
  receive('external_llm_permission_request', { tool_name: 'read', scope_options: ['once'] });
  const stale = requests.queue()[0]!;
  expect(screen.queryByText(/この会話中/)).toBeNull();
  requests.reset();
  receive('external_llm_permission_request', { tool_name: 'read' });
  requests.answer(stale, { action: 'approve' });
  expect(send).not.toHaveBeenCalled();
  receive('ask_user_question_request', {
    request_id: 'q', revision: 2, question: 'どの資料を使いますか？', choices: ['A', 'B'],
    input_type: 'single', allow_free_text: false,
  });
  receive('ask_user_question_closed', { request_id: 'q', revision: 1 });
  receive('aoidots.permission_resolved', {});
  expect(requests.queue()).toHaveLength(1);
  fireEvent.click(screen.getByLabelText('B'));
  flush();
  fireEvent.click(screen.getByText('回答を送信'));
  flush();
  expect(send).toHaveBeenCalledWith({
    type: 'ask_user_question_response',
    data: { session_id: 's', request_id: 'q', action: 'answer', answer: '', selected_choices: ['B'], revision: 2 },
  });
});

test('送信拒否を完了にせず、操作の範囲を限定する', () => {
  const { receive, requests, send } = setup(vi.fn(() => false));
  receive('external_llm_permission_request', { tool_name: 'read' });
  requests.answer(requests.queue()[0]!, { action: 'session' });
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('今回だけ許可'));
  flush();
  expect(requests.queue()).toHaveLength(1);
  expect(screen.getByRole('alert')).toHaveTextContent('送信できません');
  expect(send).toHaveBeenCalledWith({
    type: 'external_llm_permission_response', data: {
      request_id: 'r', session_id: 's', approved: true, scope: 'once',
    },
  });
});

test('計画承認は版・証拠・プレビューの束縛を照合し、欠損と余計なフィールドを拒否する', () => {
  const data = { revision: 3, plan_revision: 3, plan_text: '計画', plan_digest: 'p', action_digest: 'a',
    material_action_preview_digest: 'preview', plan_binding: {
      plan_id: 'plan', revision: 3, plan_digest: 'p', action_digest: 'a',
      material_action_preview_digest: 'preview', context_selection_hash: 'ctx', evidence_hash_set_digest: 'ev',
    }, material_action_preview: {
      version: 1, action_count: 1, actions: [{ index: 0, tool: 'tool', arguments: {}, dynamic_fields: [] }],
    } };
  const approve = (input: Data) => {
    const item = interaction('plan_approval_request', input)!;
    return responseFor({ sessionId: 's', id: 'r', revision: 3, expires: null, item }, { action: 'approve' });
  };
  expect(approve(data)).toEqual({
    type: 'plan_approval_response', data: {
      session_id: 's', request_id: 'r', action: 'approve', plan_text: '計画', revision: 3,
      plan_binding: data.plan_binding, action_digest: 'a', material_action_preview_digest: 'preview',
    },
  });
  expect(approve({ ...data, revision: 1 })).toBeNull();
  expect(approve({ ...data, action_digest: 'other' })).toBeNull();
  expect(approve({ ...data, plan_binding: { ...data.plan_binding, hidden: true } })).toBeNull();
  expect(approve({ ...data, material_action_preview: {} })).toBeNull();
});

test('送信内容の確認ではIME・連打・通常改行で承認せずCtrl+Enterだけで編集済み原稿を渡す',()=>{
  const {send,receive}=setup();
  receive('external_model_prompt_request',review);
  const field=screen.getByLabelText('実際に送信する内容');
  fireEvent.input(field,{target:{value:'編集済み'}});flush();
  for (const event of [{},{ctrlKey:true,isComposing:true},{metaKey:true,repeat:true},{ctrlKey:true,keyCode:229}])
    fireEvent.keyDown(field,{key:'Enter',...event});
  expect(send).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:'Enter',ctrlKey:true});flush();
  expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    data:expect.objectContaining({approved:true,final_payload:'編集済み'}),
  }));
});
