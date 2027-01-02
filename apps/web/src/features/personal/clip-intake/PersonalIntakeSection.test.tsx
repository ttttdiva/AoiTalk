import { captureArtifact } from '@solidjs/diagnostics';
import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../../platform';
import { ClipPanel } from '../../docs/ClipPanel';
import { safeLink, type IntakeRecord } from './api';

const actor = 'actor';
const personal: ScreenProps = {
  route: { section: 'docs' }, online: true, registerGuard: () => () => {}, navigate: () => {},
  capabilities: { profile: 'personal', features: {} } as unknown as NonNullable<ScreenProps['capabilities']>,
};
const base = '/api/personal/clip-intake';

const receipt: IntakeRecord = {
  id: 'r1', route_kind: 'finance_receipt', status: 'routed', original_filename: 'receipt.jpg', confidence: 0.93,
  model_used: 'model-a', destination_label: '2026-12-20 スーパー', destination_url: '#/personal/finance',
  original_url: base + '/records/r1/original', destination_meta: { store: 'スーパー', amount: 1280, record_id: 'x' },
};
const doubtful: IntakeRecord = {
  id: 'r2', route_kind: 'person', status: 'needs_review', source_text: '佐藤さんは青空社で働いている', confidence: 0.4,
  review_reason: '同姓の人物がいます', original_url: base + '/records/r2/original',
  destination_meta: { person_candidates: [{ id: 'p1', name: '佐藤', company: '海社' }] },
  task_candidates: [{ title: '佐藤さんに連絡する', due_hint: '来週' }],
};
const mediaReview: IntakeRecord = {
  id: 'r3', route_kind: 'docs', status: 'needs_review', original_filename: 'sample.png', original_mime: 'image/png',
  review_reason: '保存先のDocs倉庫を特定できませんでした',
  destination_url: 'javascript:alert(1)',
  destination_meta: {
    tags: ['作例'],
    has_generation_metadata: true,
  },
};
const videoReview: IntakeRecord = {
  id: 'r5', route_kind: 'docs', status: 'needs_review', original_filename: 'clip.mp4', original_mime: 'video/mp4',
  review_reason: '動画の保存先を確認してください',
};
const contractRecord: IntakeRecord = {
  id: 'r4', route_kind: 'contract', status: 'routed', original_filename: 'plan.pdf',
  destination_label: '個人台帳 > 契約・サブスク > クラウド回線',
  destination_url: '#/docs/contract1',
  destination_meta: { provider: '青空通信', price: 4980, renewal_date: '2027-01-01' },
};

type Call = { path: string; method: string; body: unknown };

function server(override: (call: Call) => Response | undefined = () => undefined) {
  const calls: Call[] = [];
  const request = vi.fn<typeof fetch>(async (input, init) => {
    const call = { path: String(input), method: init?.method ?? 'GET', body: init?.body };
    calls.push(call);
    const custom = override(call);
    if (custom) return custom;
    if (call.path === '/api/v2/session') return Response.json({ authenticated: true, user: { id: actor } });
    if (call.path.startsWith(base + '/records?')) {
      const query = new URLSearchParams(call.path.split('?')[1]);
      const records = [receipt, doubtful, mediaReview, contractRecord].filter(row =>
        (!query.get('status') || row.status === query.get('status')) &&
        (!query.get('route_kind') || row.route_kind === query.get('route_kind')));
      return Response.json({ records, counts: { needs_review: 2, routed: 2, duplicate: 0, corrected: 0, failed: 0 } });
    }
    throw new Error('unexpected request ' + call.path);
  });
  vi.stubGlobal('fetch', request);
  return calls;
}

const click = (name: string | RegExp) => { fireEvent.click(screen.getByRole('button', { name })); flush(); };
function open(props: Partial<Parameters<typeof ClipPanel>[0]> = {}) {
  render(() => <ClipPanel actor={actor} screen={personal} target={null} close={() => {}} open={() => {}} {...props} />);
  flush();
}
async function ledger() {
  fireEvent.click(await screen.findByRole('button', { name: /振り分け台帳/ }));
  flush();
  await screen.findByText('receipt.jpg');
}
const entry = (name: string) => within(screen.getByText(name).closest('li')!);

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('雑な投入は添付ごと振り分け先へ送り、受け付けた台帳を表示する', async () => {
  const calls = server(call => call.path === base + '/ingest' ? Response.json({ records: [receipt] }) : undefined);
  const { artifact } = await captureArtifact(async () => {
    open();
    await screen.findByRole('button', { name: /振り分け台帳/ });
    expect(screen.queryByRole('checkbox', { name: '高精度で取り込む' })).not.toBeInTheDocument();
    fireEvent.input(screen.getByLabelText('取り込むURLまたは文章'), { target: { value: 'メモ' } });
    fireEvent.change(screen.getByLabelText('ファイルを追加'), {
      target: { files: [new File(['image'], 'receipt.jpg', { type: 'image/jpeg' })] },
    });
    flush();
    click('取り込む');
    expect(await screen.findByText('1件を受け付けました。')).toBeInTheDocument();
    await screen.findByText('receipt.jpg');
  }, { scenario: 'clip-intake-ingest' });
  // Timing warnings depend on the machine; only reactivity and ownership findings are failures here.
  expect(artifact.diagnostics.filter(found => found.kind !== 'perf')).toEqual([]);
  const post = calls.find(call => call.method === 'POST')!;
  expect(post.path).toBe(base + '/ingest');
  const form = post.body as FormData;
  expect(form.get('source_text')).toBe('メモ');
  expect(form.get('source_label')).toBe('web_clip');
  expect((form.get('files') as File).name).toBe('receipt.jpg');
  expect(calls.some(call => call.path.startsWith('/api/docs/ingest'))).toBe(false);
});

test('投入の応答を読めない時は入力を残し、そのまま再送できる', async () => {
  let fail = true;
  server(call => {
    if (call.path !== base + '/ingest') return undefined;
    if (fail) { fail = false; return Response.json({ detail: '一時的な失敗' }, { status: 500 }); }
    return Response.json({ records: [receipt] });
  });
  open();
  await screen.findByRole('button', { name: /振り分け台帳/ });
  fireEvent.input(screen.getByLabelText('取り込むURLまたは文章'), { target: { value: '残る本文' } });
  flush();
  click('取り込む');
  expect(await screen.findByRole('alert')).toHaveTextContent('一時的な失敗');
  expect(screen.getByLabelText('取り込むURLまたは文章')).toHaveValue('残る本文');
  click('取り込む');
  expect(await screen.findByText('1件を受け付けました。')).toBeInTheDocument();
});

test('提供されていない環境では台帳を出さず、従来の保存先だけになる', async () => {
  const calls = server(call => call.path.startsWith(base) ? Response.json({ detail: 'not found' }, { status: 404 }) : undefined);
  open();
  await waitFor(() => expect(calls).toHaveLength(1));
  await waitFor(() => expect(screen.getByText('設定済みの保存先から自動判定します。')).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: /振り分け台帳/ })).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: '高精度で取り込む' })).toBeInTheDocument();
});

test('要確認箱に件数を出し、区分や人物を選んで訂正すると履歴を表示する', async () => {
  const calls = server(call => call.path === base + '/records/r2/correct' ? Response.json({ record: {
    ...doubtful, status: 'corrected', correction_history: [{ from_route: 'person', to_route: 'person', note: '海社の人' }],
  } }) : undefined);
  open();
  expect(await screen.findByRole('button', { name: /振り分け台帳.*要確認 2/ })).toBeInTheDocument();
  await ledger();
  click(/要確認箱/);
  await screen.findByText('確認してほしい理由：同姓の人物がいます');
  expect(screen.queryByText('receipt.jpg')).not.toBeInTheDocument();
  const row = entry(doubtful.source_text!);
  fireEvent.change(row.getByLabelText('人物の扱い'), { target: { value: 'p1' } });
  fireEvent.input(row.getByLabelText('メモ（次回の判定の手がかり）'), { target: { value: '海社の人' } });
  flush();
  fireEvent.click(row.getByRole('button', { name: '訂正して再振り分け' }));
  expect(await screen.findByText('訂正を記録しました。次回の判定に反映します。')).toBeInTheDocument();
  expect(screen.getByText(/人物 → 人物\s+海社の人/)).toBeInTheDocument();
  expect(screen.getByText('訂正済み')).toBeInTheDocument();
  const post = calls.find(call => call.method === 'POST')!;
  expect(JSON.parse(String(post.body))).toEqual({
    target_route: 'person', person_action: 'merge', person_id: 'p1', note: '海社の人', learn_hint: true,
  });
});

test('画像・動画の要確認には別アプリ案内を出さず、通常の要確認として再試行と訂正ができる', async () => {
  const calls = server(call => {
    if (call.path.startsWith(base + '/records?')) {
      const query = new URLSearchParams(call.path.split('?')[1]);
      const records = [receipt, doubtful, mediaReview, videoReview, contractRecord].filter(row =>
        (!query.get('status') || row.status === query.get('status')) &&
        (!query.get('route_kind') || row.route_kind === query.get('route_kind')));
      return Response.json({ records, counts: { needs_review: 3, routed: 2, duplicate: 0, corrected: 0, failed: 0 } });
    }
    if (call.path === base + '/records/r3/correct') {
      const payload = JSON.parse(String(call.body)) as { target_route: string };
      return Response.json({
        record: {
          ...mediaReview,
          status: 'corrected',
          route_kind: payload.target_route,
          destination_label: payload.target_route === 'docs' ? 'Docs倉庫' : 'Files倉庫',
          destination_url: payload.target_route === 'docs' ? '#/docs/d3' : '#/files/f3',
        },
      });
    }
    if (call.path === base + '/records/r5/correct') {
      return Response.json({ record: { ...videoReview, status: 'corrected', route_kind: 'files' } });
    }
    if (call.path === base + '/records/r1/correct') {
      return Response.json({ record: { ...receipt, status: 'corrected', route_kind: 'purchase' } });
    }
    return undefined;
  });
  open();
  await ledger();
  const filterGroup = within(screen.getByRole('group', { name: '台帳の絞り込み' }));
  expect(filterGroup.queryByRole('button', { name: /画像|Inbox|受付箱/ })).not.toBeInTheDocument();
  expect(filterGroup.getByRole('button', { name: '契約・サブスク' })).toBeInTheDocument();
  expect(filterGroup.getByRole('button', { name: '購入品・家電' })).toBeInTheDocument();

  const image = entry('sample.png');
  expect(image.getByText('作例', { selector: 'li' })).toBeInTheDocument();
  expect(image.getByText('生成情報あり')).toBeInTheDocument();
  expect(image.queryByRole('note')).not.toBeInTheDocument();
  expect(image.queryByRole('link', { name: /取り込み口/ })).not.toBeInTheDocument();
  expect(image.queryByRole('link', { name: /振り分け先/ })).not.toBeInTheDocument();
  expect(image.queryByLabelText('画像の区分')).not.toBeInTheDocument();
  const imageSelect = image.getByLabelText('正しい振り分け先');
  expect(imageSelect).toHaveValue('docs');
  // 現在の振り分け先（Docs）のまま再試行できる
  fireEvent.click(image.getByRole('button', { name: '訂正して再振り分け' }));
  expect(await image.findByText('訂正を記録しました。次回の判定に反映します。')).toBeInTheDocument();
  expect(image.getByRole('link', { name: '振り分け先：Docs倉庫' })).toHaveAttribute('href', '#/docs/d3');

  const video = entry('clip.mp4');
  expect(video.queryByRole('note')).not.toBeInTheDocument();
  expect(video.getByText('確認してほしい理由：動画の保存先を確認してください')).toBeInTheDocument();
  const videoSelect = video.getByLabelText('正しい振り分け先');
  expect(videoSelect).toHaveValue('docs');
  fireEvent.change(videoSelect, { target: { value: 'files' } });
  flush();
  fireEvent.click(video.getByRole('button', { name: '訂正して再振り分け' }));
  expect(await video.findByText('訂正を記録しました。次回の判定に反映します。')).toBeInTheDocument();

  const contract = entry('plan.pdf');
  expect(contract.getByText('契約・サブスク', { selector: 'span' })).toBeInTheDocument();
  expect(contract.getByText('青空通信')).toBeInTheDocument();
  expect(contract.getByText('4980')).toBeInTheDocument();

  const row = entry('receipt.jpg');
  expect(row.getByText('信頼度 93%')).toBeInTheDocument();
  expect(row.getByText('使用モデル：model-a')).toBeInTheDocument();
  expect(row.getByText('1280')).toBeInTheDocument();
  expect(row.queryByText('x')).not.toBeInTheDocument();
  expect(row.getByRole('link', { name: '原本を開く' })).toHaveAttribute('href', base + '/records/r1/original');
  const routeSelect = row.getByLabelText('正しい振り分け先');
  const optionValues = Array.from(routeSelect.querySelectorAll('option')).map(option => option.value);
  expect(optionValues).toEqual(['', 'finance_receipt', 'person', 'contract', 'purchase', 'docs', 'files']);

  fireEvent.change(routeSelect, { target: { value: 'purchase' } });
  flush();
  expect(row.queryByLabelText('画像の区分')).not.toBeInTheDocument();
  fireEvent.click(row.getByRole('button', { name: '訂正して再振り分け' }));
  await row.findByText('訂正を記録しました。次回の判定に反映します。');
  const posts = calls.filter(call => call.method === 'POST').map(call => ({
    path: call.path,
    body: JSON.parse(String(call.body)),
  }));
  expect(posts).toEqual([
    { path: base + '/records/r3/correct', body: { target_route: 'docs', learn_hint: true } },
    { path: base + '/records/r5/correct', body: { target_route: 'files', learn_hint: true } },
    { path: base + '/records/r1/correct', body: { target_route: 'purchase', learn_hint: true } },
  ]);
});

test('タスク候補は押した1件だけを作成し、横断検索は原本リンク付きで表示する', async () => {
  const calls = server(call => {
    if (call.path === base + '/records/r2/create-task') return Response.json({
      task_id: 't1', record: { ...doubtful, task_candidates: [{ title: '佐藤さんに連絡する', created_task_id: 't1' }] },
    });
    if (call.path.startsWith(base + '/search?')) return Response.json({ items: [{
      kind: 'person', title: '佐藤', snippet: '青空社', original_link: base + '/records/r2/original',
      destination_url: '#/docs/node1',
    }] });
    return undefined;
  });
  const close = vi.fn();
  open({ close });
  await ledger();
  expect(calls.filter(call => call.method === 'POST')).toHaveLength(0);
  click('「佐藤さんに連絡する」をタスク候補から作成');
  expect(await screen.findByRole('link', { name: '作成済みのタスクを開く' })).toHaveAttribute('href', '#/tasks/t1');
  expect(JSON.parse(String(calls.find(call => call.method === 'POST')!.body))).toEqual({ candidate_index: 0 });

  fireEvent.input(screen.getByRole('searchbox'), { target: { value: '佐藤' } });
  flush();
  click('検索');
  const results = within(await screen.findByRole('list', { name: '検索結果' }));
  expect(results.getByText('青空社')).toBeInTheDocument();
  expect(results.getByRole('link', { name: '原本を開く' })).toHaveAttribute('href', base + '/records/r2/original');
  fireEvent.click(results.getByRole('link', { name: '振り分け先を開く' }));
  expect(close).toHaveBeenCalledTimes(1);
  expect(location.hash).toBe('#/docs/node1');
  location.hash = '';
});

test('個人利用の単一入口では旧直接保存へ迂回させず、台帳の選択欄は現在の振り分け先を表示する', async () => {
  const legacyRecord: IntakeRecord = {
    id: 'r6', route_kind: 'legacy_external', status: 'routed', original_filename: 'old.png',
  };
  server(call => call.path.startsWith(base + '/records?')
    ? Response.json({
      records: [receipt, doubtful, mediaReview, contractRecord, legacyRecord],
      counts: { needs_review: 2, routed: 3, duplicate: 0, corrected: 0, failed: 0 },
    }) : undefined);
  open({ target: { id: 'node', project_id: null, title: '資料' } as never });
  await screen.findByRole('button', { name: /振り分け台帳/ });
  expect(screen.queryByLabelText('保存先')).not.toBeInTheDocument();
  expect(screen.queryByRole('checkbox', { name: '高精度で取り込む' })).not.toBeInTheDocument();
  expect(screen.getByText(/画像や動画も、内容に合う Docs の倉庫などに入ります/)).toBeInTheDocument();
  expect(screen.getByText(/Docs の Inbox には保存しません/)).toBeInTheDocument();
  await ledger();
  expect(entry(doubtful.source_text!).getByLabelText('正しい振り分け先')).toHaveValue('person');
  expect(entry('plan.pdf').getByLabelText('正しい振り分け先')).toHaveValue('contract');
  expect(entry('sample.png').getByLabelText('正しい振り分け先')).toHaveValue('docs');
  expect(entry('old.png').getByText('未判定', { selector: 'span' })).toBeInTheDocument();
  expect(entry('old.png').getByLabelText('正しい振り分け先')).toHaveValue('');
});

test('取り込みジョブが別の保存先へ振り分けた結果は、履歴に振り分け先を示す', async () => {
  server(call => call.path === '/api/docs/ingest/jobs?limit=50' ? Response.json({ jobs: [{
    job_id: 'job', status: 'succeeded', actor_user_id: actor,
    result: { open_node_id: 'compat', open_node_title: '家計台帳に登録', intake: { records: [receipt] } },
  }] }) : undefined);
  open();
  await screen.findByRole('button', { name: /振り分け台帳/ });
  click('取り込み履歴');
  expect(await screen.findByRole('link', { name: '振り分け先：2026-12-20 スーパー' })).toBeInTheDocument();
  expect(screen.getByText('家計台帳')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '家計台帳に登録' })).not.toBeInTheDocument();
});

test('サーバーから受け取るリンクはアプリ内の経路とWebの番地だけを使う', () => {
  expect(safeLink('javascript:alert(1)')).toBeNull();
  expect(safeLink('//example.test/x')).toBeNull();
  expect(safeLink('/api/../secret')).toBeNull();
  expect(safeLink('#/docs/a')).toEqual({ href: '#/docs/a', inApp: true });
  expect(safeLink('https://example.test/x')).toEqual({ href: 'https://example.test/x', inApp: false });
});
