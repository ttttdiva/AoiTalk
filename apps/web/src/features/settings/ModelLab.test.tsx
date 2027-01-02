import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../platform';
import Benchmark from '../docs/Benchmark';
import ModelLab from './ModelLab';

const screenProps = (): ScreenProps => ({
  route: { section: 'settings', id: 'model-lab' },
  navigate: vi.fn(),
  registerGuard: () => () => {},
  online: true,
  capabilities: { profile: 'personal', features: {} },
  user: { id: 'u', username: 'admin', role: 'admin', auth_source: 'local', display_name: '管理者' },
});

const summary = (over: Record<string, unknown> = {}) => ({
  run_id: '20261224120000-aaaaaaaa',
  status: 'completed',
  started_at: '2026-12-24T12:00:00+09:00',
  finished_at: '2026-12-24T12:01:00+09:00',
  suite_id: 'character-rp',
  suite_label: 'キャラクターRP',
  suite_version: 'character-rp-v1',
  model_id: 'model-a',
  model_label: 'モデルA',
  custom_path: null as string | null,
  character_slug: 'aoi_general',
  character_label: '葵（通常版・aoi_general）',
  prompt_engine: 'classic',
  tokens_per_second: 42.5,
  ttft_seconds: 0.31,
  completion_seconds: 3.2,
  vram_gb: 13.1,
  load_seconds: 8.4,
  average_reply_chars: 120,
  task_seconds: null,
  task_success_rate: null,
  turn_count: 2,
  turn_errors: 0,
  judgement: '口調を維持',
  error: null,
  docs_node_id: 'node-1',
  docs_error: null,
  ...over,
});

const detail = {
  run_id: '20261224120000-aaaaaaaa',
  status: 'completed',
  started_at: '2026-12-24T12:00:00+09:00',
  finished_at: '2026-12-24T12:01:00+09:00',
  suite: { id: 'character-rp', label: 'キャラクターRP', version: 'character-rp-v1' },
  model: { id: 'model-a', label: 'モデルA', runtime: 'llama.cpp', model_path: null },
  character: { slug: 'aoi_general', name: '葵', label: '葵（通常版・aoi_general）' },
  prompt_engine: 'classic',
  system_prompt: 'あなたは葵です。',
  generation: { max_tokens: 600 },
  turns: [
    {
      index: 1,
      user: '葵、今日は何してたんだ？',
      response: '本を読んでたよ。',
      label: '良好',
      ttft_seconds: 0.31,
      elapsed_seconds: 3.2,
      output_tokens: 80,
      output_tokens_estimated: false,
      tokens_per_second: 42.5,
      finish_reason: 'stop',
      reasoning_chars: 0,
      error: null,
    },
  ],
  metrics: {
    tokens_per_second: 42.5,
    ttft_seconds: 0.31,
    completion_seconds: 3.2,
    vram_gb: 13.1,
    load_seconds: 8.4,
    average_reply_chars: 120,
  },
  benchmark: null,
  judgement: { summary: '口調を維持' },
  warnings: [],
  error: null,
  docs: { node_id: 'node-1' },
  docs_error: null,
};

function stubApi(overrides: {
  runs?: unknown[];
  active?: unknown;
  onPost?: (path: string, body: unknown) => Response | undefined;
} = {}) {
  const calls: { path: string; method: string; body: unknown }[] = [];
  const fetcher = vi.fn<typeof fetch>(async (input, init) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method, body });
    if (method === 'POST') {
      const custom = overrides.onPost?.(path, body);
      if (custom) return custom;
      if (path.endsWith('/record')) return Response.json(detail);
    }
    if (path === '/api/model-lab/runs') return Response.json({ runs: overrides.runs ?? [summary()] });
    if (path === '/api/model-lab/active') return Response.json({ run: overrides.active ?? null });
    if (path.startsWith('/api/model-lab/runs/')) return Response.json(detail);
    return Response.json({ detail: 'not found' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetcher);
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

test('設定画面はモデルラボ本体を埋め込まず、専用ページへの入口と直近結果だけを表示する', async () => {
  stubApi();
  const props = screenProps();
  render(() => <ModelLab screen={props} />);

  expect(await screen.findByRole('region', { name: '最新の結果' })).toBeVisible();
  expect(screen.getByText(/42\.5 tok\/s/)).toBeVisible();
  expect(screen.queryByLabelText('GGUFファイルのパス')).toBeNull();
  expect(screen.queryByLabelText('システムプロンプト')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: 'モデルラボを開く' }));
  expect(props.navigate).toHaveBeenCalledWith('model-lab');

  fireEvent.click(screen.getByRole('button', { name: 'モデル比較' }));
  expect(props.navigate).toHaveBeenCalledWith('model-lab', 'compare');

  fireEvent.click(screen.getByRole('button', { name: '結果を見る' }));
  expect(props.navigate).toHaveBeenCalledWith('model-lab', 'result', '20261224120000-aaaaaaaa');
});

test('設定画面の入口からDocs記録失敗の再実行ができる', async () => {
  const calls = stubApi({ runs: [summary({ docs_node_id: null, docs_error: 'DB接続失敗' })] });
  render(() => <ModelLab screen={screenProps()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Docsへ記録し直す' }));
  await waitFor(() =>
    expect(
      calls.some(
        call => call.method === 'POST' && call.path === '/api/model-lab/runs/20261224120000-aaaaaaaa/record',
      ),
    ).toBe(true),
  );
  expect(await screen.findByText('Docsへ記録しました。')).toBeVisible();
});

test('最新結果を最初に表示し、履歴の絞り込みと詳細（全文・判定）が見られる', async () => {
  stubApi({
    runs: [
      summary(),
      summary({
        run_id: '20261223120000-cccccccc',
        model_id: 'model-b',
        model_label: 'モデルB',
        suite_id: 'local-v1',
        suite_label: '速度・VRAM・タスク',
        character_slug: null,
        character_label: null,
        judgement: null,
      }),
    ],
  });
  render(() => <Benchmark screen={screenProps()} view="result" nodeId="node-1" />);
  await screen.findByRole('region', { name: '実行の詳細' });
  expect(screen.getByText('42.5 tok/s')).toBeVisible();
  expect(screen.getByText(/口調を維持/)).toBeVisible();

  const detailRegion = screen.getByRole('region', { name: '実行の詳細' });
  expect(await within(detailRegion).findByText(/本を読んでたよ。/)).toBeVisible();
  expect(within(detailRegion).getByText('あなたは葵です。')).toBeInTheDocument();
  expect(within(detailRegion).getByText(/良好/)).toBeVisible();

  fireEvent.click(screen.getByRole('button', { name: 'モデルで絞り込み' }));
  flush();
  fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: 'モデルB' }));
  flush();
  const history = screen.getByRole('region', { name: '履歴' });
  await waitFor(() => expect(within(history).getByText('1件 / 全2件（1 / 1 ページ）')).toBeVisible());
  expect(within(history).getAllByRole('button', { name: /モデルB/ })).toHaveLength(1);
});

test('比較は実行ごとの平均と同じ発言への3モデルの応答を表示し、長いGGUFパスを読みやすく省略する', async () => {
  const runs = ['A', 'B', 'C'].map((name, index) =>
    summary({
      run_id: index ? 'other-' + index : detail.run_id,
      model_label: index === 0 ? 'qwen2.5-3b-instruct-q4_k_m' : 'モデル' + name,
      custom_path: index === 0 ? 'E:\\AI\\cache\\hub\\qwen2.5-3b-instruct-q4_k_m.gguf' : null,
      model_id: name,
      continue_rate: 50,
      labels: ['継続', '拒否'],
    }),
  );
  const calls = stubApi({
    runs,
    onPost: path =>
      path.endsWith('/compare')
        ? Response.json(runs.map((run, index) => ({ run_id: run.run_id, response: '返答' + index })))
        : undefined,
  });
  const props = screenProps();
  render(() => <Benchmark screen={props} view="compare" />);
  const table = await screen.findByRole('table');
  expect(within(table).getAllByRole('row')).toHaveLength(4);
  expect(within(table).getByText('qwen2.5-3b-instruct-q4_k_m')).toBeVisible();
  expect(within(table).queryByText(/E:\\AI\\cache/)).toBeNull();
  expect(await screen.findByText('返答2')).toBeVisible();
  expect(calls.find(call => call.path.endsWith('/compare'))?.body).toEqual({ user: detail.turns[0]!.user });
  fireEvent.click(screen.getByRole('button', { name: 'キャラクター別' }));
  await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(2));
  fireEvent.click(screen.getByRole('button', { name: '比較する指標' }));
  flush();
  fireEvent.click(within(screen.getByRole('listbox')).getByRole('option', { name: '継続率' }));
  flush();
  expect(await within(table).findByText('50%')).toBeVisible();

  // Docs上のBenchmarkからモデルラボボタンで専用ページへ飛ぶ
  fireEvent.click(screen.getByRole('button', { name: 'モデルラボ' }));
  expect(props.navigate).toHaveBeenCalledWith('model-lab');
});

test('同名GGUFの別パス2件を区別し、別実行を保存してもinitialRunIdへ巻き戻さない', async () => {
  const runA = summary({
    run_id: 'run-a',
    model_id: 'lab-same',
    model_label: 'same',
    custom_path: 'E:\\models\\one\\same.gguf',
    tokens_per_second: 120,
  });
  const runB = summary({
    run_id: 'run-b',
    model_id: 'lab-same',
    model_label: 'same',
    custom_path: 'E:\\models\\two\\same.gguf',
    tokens_per_second: 180,
    docs_node_id: null,
    docs_error: '再記録が必要',
  });
  const calls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn<typeof fetch>(async (input, init) => {
      const path = String(input);
      calls.push((init?.method ?? 'GET') + ' ' + path);
      if (path === '/api/model-lab/runs') return Response.json({ runs: [runA, runB] });
      if (path === '/api/model-lab/runs/run-a') return Response.json({ ...detail, run_id: 'run-a', model: { id: 'lab-same', label: 'same', runtime: 'llama_cpp', model_path: runA.custom_path } });
      if (path === '/api/model-lab/runs/run-b') return Response.json({ ...detail, run_id: 'run-b', model: { id: 'lab-same', label: 'same', runtime: 'llama_cpp', model_path: runB.custom_path } });
      if (path === '/api/model-lab/runs/run-b/record') return Response.json({ ...detail, run_id: 'run-b' });
      return Response.json({}, { status: 404 });
    }),
  );

  render(() => <Benchmark screen={screenProps()} view="result" embedded initialRunId="run-a" />);
  const history = await screen.findByRole('region', { name: '履歴' });
  expect(within(history).getByText('same（one）')).toBeVisible();
  expect(within(history).getByText('same（two）')).toBeVisible();

  // run-b に切り替えて Docs 再記録しても run-a に巻き戻されない
  fireEvent.click(within(history).getByRole('button', { name: /same（two）/ }));
  await waitFor(() =>
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /same（two）/ })).toBeVisible(),
  );
  fireEvent.click(within(history).getByRole('button', { name: 'Docsへ記録し直す' }));
  await waitFor(() => expect(calls).toContain('POST /api/model-lab/runs/run-b/record'));
  expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /same（two）/ })).toBeVisible();
  // 初回の run-a フェッチが二重発火していないこと
  expect(calls.filter(c => c === 'GET /api/model-lab/runs/run-a')).toHaveLength(1);
});
