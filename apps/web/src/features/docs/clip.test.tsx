import { webcrypto } from 'node:crypto';
import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../platform';
import { issueTicket, jobFrom, pendingTicket, rememberTicket, ticketKey } from './clip';
import { ClipPanel } from './ClipPanel';
import type { Doc } from './model';

const actor = 'actor';
const draft = '一行目\n  空白を残す  \n';
const node: Doc = {
  id: 'node', docs_library_id: 'library', project_id: 'project', parent_id: null, title: '資料',
  permission: 'owner', node_type: 'node', updated_at: '2026-12-08T10:01:00Z',
};
const host: ScreenProps = {
  route: { section: 'docs' }, online: true, registerGuard: () => () => {}, navigate: () => {},
};
const button = (name: string) => screen.getByRole('button', { name });
const input = () => screen.getByLabelText('取り込むURLまたは文章');
const signed = () => Response.json({ authenticated: true, user: { id: actor } });

beforeEach(() => { vi.stubGlobal('crypto', webcrypto); });
afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('操作照合は本人・本文のハッシュ・送信先・添付・操作IDを照らし合わせる', async () => {
  const ticket = await issueTicket(draft.replaceAll('\n', '\r\n'), ['file1'], 'node', 'project');
  const normal = await issueTicket(draft, ['file1'], 'node', 'project');
  expect(ticket.digest).toEqual(normal.digest);
  expect(ticket.digest).not.toEqual((await issueTicket(draft.trim(), [], null, null)).digest);
  rememberTicket(actor, ticket);
  expect(pendingTicket('other')).toBeNull();
  expect(sessionStorage.getItem(ticketKey(actor))).not.toContain('一行目');
  const receipt = { job_id: 'job', status: 'queued', idempotency_key: ticket.key, actor_user_id: actor,
    source_sha256: ticket.digest, target_node_id: 'node', project_id: 'project', upload_ids: ['file1'] };
  expect(jobFrom(receipt, actor, ticket).id).toBe('job');
  const saved = { ...receipt, status:'succeeded', result:{open_node_id:'page',open_node_title:'会議'} };
  expect(jobFrom(saved, actor).destination).toBe('page');
  expect(jobFrom({...saved,result:{...saved.result,open_node_available:false}}, actor))
    .toMatchObject({destination:'',title:'会議'});
  for (const patch of [
    { actor_user_id: 'another' }, { source_sha256: 'fake' }, { idempotency_key: 'another' },
    { target_node_id: 'other' }, { project_id: null }, { upload_ids: ['other'] }, { status: 'succeeded' },
  ]) expect(() => jobFrom({ ...receipt, ...patch }, actor, ticket)).toThrow();
});

test('受付応答を失っても新しいPOSTを送らず、同一IDの結果と進捗を照合できる', async () => {
  const open = vi.fn();
  const post = vi.fn();
  const { artifact } = await captureArtifact(async () => {
    const request = vi.fn<typeof fetch>(async (path, init) => {
      const url = String(path);
      if (url === '/api/v2/session') return signed();
      const pending = pendingTicket(actor);
      if (url === '/api/docs/ingest/jobs' && init?.method === 'POST') {
        post(init);
        expect(new Headers(init.headers).get('Idempotency-Key')).toBe(pending?.key);
        expect(new Headers(init.headers).get('X-Project-ID')).toBe('project');
        throw new Error('connection lost');
      }
      if (url === '/api/docs/ingest/jobs/by-idempotency-key/' + pending?.key) return Response.json({
        job_id: 'job', status: 'running', idempotency_key: pending?.key, actor_user_id: actor,
        project_id: 'project', target_node_id: 'node', source_sha256: pending?.digest, upload_ids: [],
      });
      if (url === '/api/docs/ingest/jobs/job') return Response.json({
        job_id: 'job', status: 'succeeded', actor_user_id: actor,
        result: { open_node_id: 'topic', open_node_title: '保存された話題' },
      });
      throw new Error('unexpected input');
    });
    vi.stubGlobal('fetch', request);
    render(() => <ClipPanel actor={actor} screen={host} target={node} close={() => {}} open={open} />);
    flush();
    fireEvent.input(input(), { target: { value: draft } });
    flush();
    fireEvent.click(button('取り込む'));
    await screen.findByRole('alert');
    const ticket = pendingTicket(actor);
    expect(ticket?.target).toBe('node');
    expect(post).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(post.mock.calls[0]?.[0]?.body))).toMatchObject({
      source: draft, target_node_id: node.id, enable_external_research: false, quality: 'auto',
    });
    fireEvent.click(button('受付を照合'));
    await screen.findByText('処理中');
    expect(pendingTicket(actor)).toBeNull();
    fireEvent.click(button('進捗を更新'));
    fireEvent.click(await screen.findByRole('button', { name: '保存された話題' }));
    expect(open).toHaveBeenCalledWith('topic');
    expect(post).toHaveBeenCalledTimes(1);
  }, { scenario: 'clip-ingest-reconcile-no-repost' });
  expectNoDiagnostics(artifact);
});

test('別ユーザーへの切替が判明したら添付の準備も送信もしない', async () => {
  const request = vi.fn<typeof fetch>(async () => Response.json({ authenticated: true, user: { id: 'other' } }));
  vi.stubGlobal('fetch', request);
  render(() => <ClipPanel actor={actor} screen={host} target={node} close={() => {}} open={() => {}} />);
  flush();
  fireEvent.change(screen.getByLabelText('ファイルを追加'), {
    target: { files: [new File(['text'], 'review.txt')] },
  });
  flush();
  fireEvent.click(button('取り込む'));
  expect(await screen.findByRole('alert')).toHaveTextContent('ログイン状態');
  expect(request).toHaveBeenCalledTimes(1);
  expect(pendingTicket(actor)).toBeNull();
});

test('旧タブの未確認操作に対する404は権限不明として扱い、操作IDを消さない', async () => {
  const ticket = await issueTicket('原稿', [], null, null);
  rememberTicket(actor, ticket);
  const request = vi.fn<typeof fetch>(async () => Response.json({ detail: 'not found' }, { status: 404 }));
  vi.stubGlobal('fetch', request);
  render(() => <ClipPanel actor={actor} screen={host} target={null} close={() => {}} open={() => {}} />);
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: '受付を照合' }));
  await waitFor(() => expect(dialog.getByRole('alert')).toHaveTextContent('受付が見つからないか、現在は権限がありません。'));
  expect(pendingTicket(actor)).toEqual(ticket);
  expect(request).toHaveBeenCalledTimes(1);
});
