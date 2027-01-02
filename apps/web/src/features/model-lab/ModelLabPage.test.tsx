import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { Route, ScreenProps } from '../../platform';
import ModelLabPage from './index';

const screenProps = (route: Route = { section: 'model-lab' }): ScreenProps => ({
  route,
  navigate: vi.fn(),
  registerGuard: () => () => {},
  online: true,
  capabilities: { profile: 'personal', features: {} },
  user: { id: 'u', username: 'admin', role: 'admin', auth_source: 'local', display_name: '管理者' },
});

const options = {
  models: [
    {
      id: 'model-a',
      label: 'モデルA',
      runtime: 'llama_cpp',
      resident: true,
      required_vram_gb: 12.5,
      sampling_defaults: { temperature: 0.7 },
    },
    {
      id: 'model-b',
      label: 'モデルB',
      runtime: 'basalt',
      resident: false,
      required_vram_gb: 30,
      sampling_defaults: {},
    },
  ],
  free_vram_gb: 20,
  characters: [
    {
      slug: 'aivoice_sample',
      name: 'A.I.VOICEサンプル',
      variant: '',
      recommended: true,
      shared: false,
      label: 'A.I.VOICEサンプル（aivoice_sample）',
    },
    {
      slug: 'aoi_general',
      name: '葵',
      variant: '通常版',
      recommended: true,
      shared: true,
      label: '葵（通常版・共有版・aoi_general）',
    },
    {
      slug: 'aoi',
      name: '葵',
      variant: 'U1定義',
      recommended: false,
      shared: true,
      label: '葵（U1定義・共有版・aoi）',
    },
  ],
  prompt_engines: [
    { id: 'classic', label: '通常（classic）' },
    { id: 'vellium', label: 'Vellium' },
  ],
  suites: [
    {
      id: 'local-v1',
      label: '速度・VRAM・タスク',
      version: 'local-v1',
      kind: 'benchmark',
      requires_character: false,
      allows_character: false,
      allows_system_prompt: false,
      default_turns: [],
      generation_defaults: {},
    },
    {
      id: 'character-rp',
      label: 'キャラクターRP',
      version: 'character-rp-v1',
      kind: 'conversation',
      requires_character: true,
      allows_character: true,
      allows_system_prompt: false,
      default_turns: ['{name}、今日は何してたんだ？', '最近ハマってることは？'],
      generation_defaults: { max_tokens: 600 },
    },
    {
      id: 'custom',
      label: 'カスタム',
      version: 'custom-v1',
      kind: 'conversation',
      requires_character: false,
      allows_character: true,
      allows_system_prompt: true,
      default_turns: ['自己紹介をしてください。'],
      generation_defaults: { max_tokens: 800 },
    },
  ],
};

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
  character_slug: 'aoi_general',
  character_label: '葵（通常版・共有版・aoi_general）',
  prompt_engine: 'classic',
  tokens_per_second: 42.5,
  ttft_seconds: 0.31,
  completion_seconds: 3.2,
  vram_gb: 13.1,
  load_seconds: 8.4,
  average_reply_chars: 120,
  task_seconds: null,
  task_success_rate: null,
  continue_rate: 100,
  labels: ['継続', '継続'],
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
  character: { slug: 'aoi_general', name: '葵', label: '葵（通常版・共有版・aoi_general）' },
  prompt_engine: 'classic',
  system_prompt: 'あなたは葵です。',
  generation: { max_tokens: 600 },
  turns: [
    {
      index: 1,
      user: '葵、今日は何してたんだ？',
      response: '本を読んでたよ。',
      label: '継続',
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
  options?: Record<string, unknown>;
  runs?: unknown[];
  active?: unknown;
  detailById?: Record<string, unknown>;
  onPost?: (path: string, body: unknown) => Response | undefined;
} = {}) {
  const calls: { path: string; method: string; body: unknown }[] = [];
  let active = overrides.active ?? null;
  const fetcher = vi.fn<typeof fetch>(async (input, init) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method, body });
    if (method === 'POST') {
      const custom = overrides.onPost?.(path, body);
      if (custom) return custom;
      if (path === '/api/model-lab/runs') {
        active = {
          run_id: '20261224130000-bbbbbbbb',
          status: 'running',
          stage: 'running',
          detail: 'ターン 1/2',
          started_at: '2026-12-24T13:00:00+09:00',
          suite_id: (body as { suite_id: string }).suite_id,
          suite_label: 'キャラクターRP',
          model_label: 'モデルA',
          character_label: '葵（通常版・共有版・aoi_general）',
          turn_total: 2,
          turns: [],
          error: null,
        };
        return Response.json({ run: active }, { status: 202 });
      }
      if (path === '/api/model-lab/active/cancel') return Response.json({ cancelled: true });
      if (path.endsWith('/record')) return Response.json(detail);
    }
    if (path === '/api/model-lab/options') return Response.json(overrides.options ?? options);
    if (path === '/api/model-lab/runs') return Response.json({ runs: overrides.runs ?? [summary()] });
    if (path === '/api/model-lab/active') return Response.json({ run: active });
    if (path.startsWith('/api/model-lab/runs/')) {
      const id = decodeURIComponent(path.slice('/api/model-lab/runs/'.length));
      if (overrides.detailById && id in overrides.detailById) {
        return Response.json(overrides.detailById[id]);
      }
      return Response.json(detail);
    }
    return Response.json({ detail: 'not found' }, { status: 404 });
  });
  vi.stubGlobal('fetch', fetcher);
  return calls;
}

function pickFromDropdown(triggerName: string, optionText: RegExp | string) {
  fireEvent.click(screen.getByRole('button', { name: triggerName }));
  flush();
  const list = screen.getByRole('listbox');
  const option = within(list).getByRole('option', { name: optionText });
  fireEvent.click(option);
  flush();
}

afterEach(() => vi.unstubAllGlobals());

test('初期表示は3プルダウンと実行ボタンが主役で、詳細設定は閉じており生の識別子を出さない', async () => {
  stubApi();
  render(() => <ModelLabPage {...screenProps()} />);
  const runRegion = await screen.findByRole('region', { name: '試験を実行' });

  expect(within(runRegion).getByRole('button', { name: 'モデル' })).toHaveTextContent('モデルA');
  expect(within(runRegion).getByRole('button', { name: 'モデル' })).not.toHaveTextContent('llama_cpp');
  expect(within(runRegion).getByRole('button', { name: 'ベンチ種類' })).toHaveTextContent('速度・VRAM・タスク');
  expect(within(runRegion).getByRole('button', { name: 'ベンチ種類' })).not.toHaveTextContent('local-v1');
  expect(within(runRegion).getByRole('button', { name: 'キャラクター' })).toBeDisabled();
  expect(within(runRegion).getByRole('button', { name: '試験を実行' })).toBeEnabled();

  const details = runRegion.querySelector('details')!;
  expect(details.open).toBe(false);
  expect(screen.queryByLabelText('GGUFファイルのパス')).toBeNull();
});

test('キャラクターRPを選んで推奨キャラと既定ターンで開始でき、進捗と中止が出る', async () => {
  const calls = stubApi();
  render(() => <ModelLabPage {...screenProps()} />);
  await screen.findByRole('region', { name: '試験を実行' });

  pickFromDropdown('ベンチ種類', /キャラクターRP/);
  const charTrigger = screen.getByRole('button', { name: 'キャラクター' });
  expect(charTrigger).toBeEnabled();
  // サンプル系ではなく推奨の実キャラクターが選ばれ、生スラッグは出ない
  expect(charTrigger).toHaveTextContent('葵（通常版） 推奨');
  expect(charTrigger).not.toHaveTextContent('aoi_general');

  // 詳細設定を開いてターンを編集できる
  const details = document.querySelector('details')!;
  fireEvent.click(details.querySelector('summary')!);
  details.open = true;
  fireEvent(details, new Event('toggle'));
  flush();

  const firstTurn = await screen.findByLabelText('ターン1') as HTMLTextAreaElement;
  expect(firstTurn.value).toBe('{name}、今日は何してたんだ？');
  fireEvent.input(firstTurn, { target: { value: '編集したターン' } });
  fireEvent.click(screen.getByRole('button', { name: 'ターン2を削除' }));
  fireEvent.click(screen.getByRole('button', { name: 'ターンを追加' }));
  fireEvent.input(screen.getByLabelText('ターン2'), { target: { value: '追加ターン' } });

  fireEvent.click(screen.getByRole('button', { name: '試験を実行' }));
  await waitFor(() =>
    expect(calls.some(call => call.method === 'POST' && call.path === '/api/model-lab/runs')).toBe(true),
  );
  const body = calls.find(call => call.method === 'POST' && call.path === '/api/model-lab/runs')!
    .body as Record<string, unknown>;
  expect(body).toMatchObject({
    suite_id: 'character-rp',
    model: { id: 'model-a' },
    character_slug: 'aoi_general',
    prompt_engine: 'classic',
    turns: ['編集したターン', '追加ターン'],
    required_vram_gb: 12.5,
  });

  expect(await screen.findByRole('heading', { name: /実行中: キャラクターRP/ })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '試験を中止' }));
  await waitFor(() =>
    expect(calls.some(call => call.method === 'POST' && call.path === '/api/model-lab/active/cancel')).toBe(true),
  );
});

test('カスタムと未登録GGUF指定で詳細オプションとシステムプロンプトを送れる', async () => {
  const calls = stubApi();
  render(() => <ModelLabPage {...screenProps()} />);
  await screen.findByRole('region', { name: '試験を実行' });

  pickFromDropdown('ベンチ種類', /カスタム/);
  pickFromDropdown('モデル', /未登録GGUFを直接指定/);

  fireEvent.input(await screen.findByLabelText('GGUFファイルのパス'), {
    target: { value: 'C:\\Models\\trial.gguf' },
  });

  const details = document.querySelector('details')!;
  details.open = true;
  fireEvent(details, new Event('toggle'));
  flush();

  fireEvent.input(screen.getByLabelText('コンテキスト長'), { target: { value: '8192' } });
  fireEvent.input(screen.getByLabelText('システムプロンプト'), {
    target: { value: '簡潔に答えてください。' },
  });
  pickFromDropdown('プロンプト組み立て', /Vellium/);

  fireEvent.click(screen.getByRole('button', { name: '試験を実行' }));
  await waitFor(() =>
    expect(calls.some(call => call.method === 'POST' && call.path === '/api/model-lab/runs')).toBe(true),
  );
  const body = calls.find(call => call.method === 'POST' && call.path === '/api/model-lab/runs')!
    .body as Record<string, unknown>;
  expect(body).toMatchObject({
    suite_id: 'custom',
    model: { custom: { model_path: 'C:\\Models\\trial.gguf', context_size: 8192 } },
    system_prompt: '簡潔に答えてください。',
    prompt_engine: 'vellium',
    turns: ['自己紹介をしてください。'],
  });
}, 15000);

test('自然文依頼で差分を反映・手直し・復元でき、送信だけでは開始しない', async () => {
  const calls = stubApi({
    onPost: path =>
      path.endsWith('/suggest')
        ? Response.json({ suite_id: 'character-rp', turn_count: 1, temperature: 0.4 })
        : undefined,
  });
  render(() => <ModelLabPage {...screenProps()} />);
  fireEvent.input(await screen.findByLabelText('設定を依頼'), { target: { value: '葵で1ターン' } });
  await waitFor(() => expect(screen.getByRole('button', { name: '送信' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '送信' }));
  expect(await screen.findByText(/速度・VRAM・タスク → キャラクターRP/)).toBeVisible();
  expect(screen.getByLabelText('ターン1')).toBeVisible();
  expect(screen.queryByLabelText('ターン2')).toBeNull();
  const field = screen.getByLabelText('temperature');
  expect(field).toHaveValue(0.4);
  fireEvent.input(field, { target: { value: '0.9' } });
  await waitFor(() => expect(screen.queryByText(/→ 0.4/)).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: '元に戻す' }));
  await waitFor(() =>
    expect(screen.getByRole('button', { name: 'ベンチ種類' })).toHaveTextContent('速度・VRAM・タスク'),
  );
  expect(calls.filter(call => call.method === 'POST').map(call => call.path)).toEqual(['/api/model-lab/suggest']);
});

test('タブ切替で結果画面とモデル比較へ移動し、設定を再読み込みして戻れる', async () => {
  stubApi();
  const [route, setRoute] = createSignal<Route>({ section: 'model-lab' });
  const navigate = vi.fn((section: string, id?: string, sub?: string) =>
    setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
  );
  render(() => <ModelLabPage {...screenProps()} route={route()} navigate={navigate} />);

  fireEvent.click(await screen.findByRole('button', { name: '結果を見る' }));
  expect(await screen.findByRole('region', { name: '実行の詳細' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'この設定でもう一度試す' }));
  expect(await screen.findByText('実行時の設定を読み込みました。')).toBeVisible();
  expect(screen.getByRole('button', { name: 'ベンチ種類' })).toHaveTextContent('キャラクターRP');
});

test('非管理者やEnterprise環境では画面を拒否しモデルラボAPIを呼ばない', () => {
  const calls = stubApi();
  render(() => (
    <ModelLabPage
      {...screenProps()}
      user={{ id: 'u', username: 'member', role: 'user', auth_source: 'local', display_name: '一般' }}
    />
  ));
  expect(screen.getByRole('alert')).toHaveTextContent('この画面は利用できません。');
  expect(calls).toHaveLength(0);
});

test('モデル比較から個別実行を開くとルートとタブが結果画面へ同期し、再度モデル比較に戻れる', async () => {
  stubApi();
  const [route, setRoute] = createSignal<Route>({ section: 'model-lab', id: 'compare' });
  const navigate = vi.fn((section: string, id?: string, sub?: string) =>
    setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
  );
  render(() => <ModelLabPage {...screenProps()} route={route()} navigate={navigate} />);

  const scatterDot = await screen.findByRole('button', { name: 'モデルAの結果' });
  fireEvent.click(scatterDot);
  expect(navigate).toHaveBeenCalledWith('model-lab', 'result', detail.run_id);
  expect(await screen.findByRole('region', { name: '実行の詳細' })).toBeVisible();
  expect(screen.getByRole('button', { name: /実行結果/ })).toHaveAttribute('aria-pressed', 'true');

  fireEvent.click(screen.getByRole('button', { name: 'モデル比較' }));
  expect(navigate).toHaveBeenCalledWith('model-lab', 'compare', undefined);
  expect(await screen.findByRole('table')).toBeVisible();
});

test('結果・比較タブでは実行中ピルが上部に出てクリックで実行タブへ移り、実行タブでは重複表示しない', async () => {
  const runningState = {
    run_id: '20261224140000-cccccccc',
    status: 'running',
    stage: 'running',
    detail: 'ターン 3/8',
    started_at: '2026-12-24T14:00:00+09:00',
    suite_id: 'character-rp',
    suite_label: 'キャラクターRP',
    model_label: 'モデルA',
    character_label: '葵（通常版・共有版・aoi_general）',
    turn_total: 8,
    turns: [detail.turns[0], detail.turns[0], detail.turns[0]],
    error: null,
  };
  stubApi({ active: runningState });
  const [route, setRoute] = createSignal<Route>({ section: 'model-lab', id: 'result' });
  const navigate = vi.fn((section: string, id?: string, sub?: string) =>
    setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
  );
  render(() => <ModelLabPage {...screenProps()} route={route()} navigate={navigate} />);

  const runningPill = await screen.findByRole('button', { name: '実行中 ターン 3/8' });
  expect(runningPill).toBeVisible();

  fireEvent.click(runningPill);
  expect(navigate).toHaveBeenCalledWith('model-lab');
  await screen.findByRole('region', { name: '実行中の試験' });
  expect(screen.queryByRole('button', { name: '実行中 ターン 3/8' })).toBeNull();
});

test('結果タブ表示中に試験が完了すると一覧を更新し、閲覧中の詳細を保ったまま完了通知と結果を見るを出す', async () => {
  vi.useFakeTimers();
  try {
    // JSDOM で document.hidden が true になる場合があるため明示的に false にする
    Object.defineProperty(document, 'hidden', { value: false, configurable: true });
    
    const existingRun = summary({ run_id: 'run-old', model_label: '旧モデル' });
    const newRun = summary({ run_id: 'run-new', model_label: '新モデル', started_at: '2026-12-24T15:00:00+09:00' });
    let currentRuns = [existingRun];
    let currentActive: Record<string, unknown> | null = {
      run_id: 'run-new',
      status: 'running',
      stage: 'running',
      detail: 'ターン 1/2',
      started_at: '2026-12-24T15:00:00+09:00',
      suite_id: 'character-rp',
      suite_label: 'キャラクターRP',
      model_label: '新モデル',
      character_label: '葵（通常版・共有版・aoi_general）',
      turn_total: 2,
      turns: [detail.turns[0]],
      error: null,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>(async input => {
        const path = String(input);
        if (path === '/api/model-lab/options') return Response.json(options);
        if (path === '/api/model-lab/runs') return Response.json({ runs: currentRuns });
        if (path === '/api/model-lab/active') return Response.json({ run: currentActive });
        if (path === '/api/model-lab/runs/run-old') {
          return Response.json({ ...detail, run_id: 'run-old', model: { ...detail.model, label: '旧モデル' } });
        }
        if (path === '/api/model-lab/runs/run-new') {
          return Response.json({ ...detail, run_id: 'run-new', model: { ...detail.model, label: '新モデル' } });
        }
        return Response.json({}, { status: 404 });
      }),
    );

    const [route, setRoute] = createSignal<Route>({ section: 'model-lab', id: 'result' });
    const navigate = vi.fn((section: string, id?: string, sub?: string) =>
      setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
    );
    render(() => <ModelLabPage {...screenProps()} route={route()} navigate={navigate} />);

    await vi.advanceTimersByTimeAsync(0);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: '実行中 ターン 1/2' })).toBeVisible();
      expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /旧モデル/ })).toBeVisible();
    });

    // Finish the run and prepend the new run to /api/model-lab/runs
    currentRuns = [newRun, existingRun];
    currentActive = { ...currentActive, status: 'done', stage: 'finished' };
    await vi.advanceTimersByTimeAsync(3000);

    await waitFor(() => {
      expect(screen.getByText('試験結果を確認できます。')).toBeVisible();
    }, { timeout: 15000 });
    // History list refreshed with newRun at top, while detail pane stays on run-old
    const history = screen.getByRole('region', { name: '履歴' });
    const historyButtons = within(history).getAllByRole('button', { name: /モデル/ });
    expect(historyButtons[0]).toHaveTextContent('新モデル');
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /旧モデル/ })).toBeVisible();

    // Clicking 結果を見る switches to the newly completed run
    fireEvent.click(screen.getByRole('button', { name: '結果を見る' }));
    await vi.advanceTimersByTimeAsync(0);
    await waitFor(() => {
      expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /新モデル/ })).toBeVisible();
    });
  } finally {
    vi.useRealTimers();
  }
}, 20000);

test('結果タブ表示中に試験が失敗または中止された場合も上部通知で判別できる', async () => {
  vi.useFakeTimers();
  try {
    let currentActive: Record<string, unknown> | null = {
      run_id: 'run-fail',
      status: 'running',
      stage: 'running',
      detail: 'ターン 1/2',
      started_at: '2026-12-24T15:00:00+09:00',
      suite_id: 'character-rp',
      suite_label: 'キャラクターRP',
      model_label: 'モデルA',
      character_label: '葵（通常版・共有版・aoi_general）',
      turn_total: 2,
      turns: [],
      error: null,
    };

    vi.stubGlobal(
      'fetch',
      vi.fn<typeof fetch>(async input => {
        const path = String(input);
        if (path === '/api/model-lab/options') return Response.json(options);
        if (path === '/api/model-lab/runs') return Response.json({ runs: [summary()] });
        if (path === '/api/model-lab/active') return Response.json({ run: currentActive });
        if (path.startsWith('/api/model-lab/runs/')) return Response.json(detail);
        return Response.json({}, { status: 404 });
      }),
    );

    render(() => <ModelLabPage {...screenProps({ section: 'model-lab', id: 'result' })} />);
    await vi.advanceTimersByTimeAsync(0);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: '実行中 ターン 0/2' })).toBeVisible();
    });

    currentActive = { ...currentActive, status: 'failed', stage: 'finished', error: 'VRAM不足' };
    await vi.advanceTimersByTimeAsync(2100);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('試験が失敗しました。（VRAM不足）');
      expect(screen.getByRole('button', { name: '詳細を確認' })).toBeVisible();
    });
  } finally {
    vi.useRealTimers();
  }
});

test('前に試したモデルをプルダウンで表示・選択し、パスを主表示に出さずそのまま実行できる', async () => {
  const customModels = [
    {
      label: 'trial-unique',
      model_path: 'C:\\Models\\trial\\trial-unique.gguf',
      context_size: 8192,
      gpu_layers: 99,
      runtime_profile_id: 'llama-gpu',
      required_vram_gb: 14.2,
      last_run_id: 'run-trial',
    },
    {
      label: 'same-model',
      model_path: 'C:\\Models\\dir-a\\same-model.gguf',
      context_size: null,
      gpu_layers: null,
      runtime_profile_id: null,
      required_vram_gb: 8.0,
      last_run_id: null,
    },
    {
      label: 'same-model',
      model_path: 'C:\\Models\\dir-b\\same-model.gguf',
      context_size: null,
      gpu_layers: null,
      runtime_profile_id: null,
      required_vram_gb: null,
      last_run_id: null,
    },
  ];
  const calls = stubApi({
    options: { ...options, custom_models: customModels },
    runs: [
      summary({
        run_id: 'run-trial',
        model_id: 'lab-trial',
        model_label: 'trial-unique',
        custom_path: 'C:\\Models\\trial\\trial-unique.gguf',
        tokens_per_second: 55.5,
      }),
      summary(),
    ],
    onPost: path =>
      path.endsWith('/suggest') ? Response.json({ model_id: 'model-b', suite_id: 'character-rp' }) : undefined,
  });

  render(() => <ModelLabPage {...screenProps()} />);
  await screen.findByRole('region', { name: '試験を実行' });

  fireEvent.click(screen.getByRole('button', { name: 'モデル' }));
  flush();
  const list = screen.getByRole('listbox');
  const groups = Array.from(list.querySelectorAll('[role="presentation"]')).map(el => el.textContent);
  expect(groups).toEqual(['登録済みモデル', '前に試したモデル', '手動指定']);

  // 同名のみ親フォルダで区別し、パスは出さずVRAMと前回速度だけ補足に出す
  const trialOption = within(list).getByRole('option', { name: /trial-unique/ });
  expect(trialOption).toHaveTextContent('必要VRAM 14.2 GB');
  expect(trialOption).toHaveTextContent('前回 55.5 tok/s');
  expect(trialOption).not.toHaveTextContent('F:\\AI\\models');
  expect(within(list).getByRole('option', { name: /same-model（dir-a）/ })).toBeVisible();
  expect(within(list).getByRole('option', { name: /same-model（dir-b）/ })).toBeVisible();

  fireEvent.click(trialOption);
  flush();

  // 主表示にGGUFパスの入力欄は出ず、閉じた詳細設定の中だけにある
  expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('trial-unique');
  const details = document.querySelector('details')!;
  expect(details.open).toBe(false);
  expect(details.contains(screen.getByLabelText('GGUFファイルのパス'))).toBe(true);

  // suggest には従来通り __custom__ を送り、変更の反映と元に戻すも動く
  fireEvent.input(screen.getByLabelText('設定を依頼'), { target: { value: 'モデルBでキャラRP' } });
  await waitFor(() => expect(screen.getByRole('button', { name: '送信' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: '送信' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('モデルB'));
  const suggestBody = calls.find(call => call.path === '/api/model-lab/suggest')!.body as {
    current: { model_id: string };
  };
  expect(suggestBody.current.model_id).toBe('__custom__');
  expect(screen.getByText(/trial-unique → モデルB/)).toBeVisible();

  fireEvent.click(screen.getByRole('button', { name: '元に戻す' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('trial-unique'));

  // 詳細設定を開くと起動オプションとして確認できる
  details.open = true;
  fireEvent(details, new Event('toggle'));
  flush();
  expect(screen.getByLabelText('GGUFファイルのパス')).toHaveValue('C:\\Models\\trial\\trial-unique.gguf');
  expect(screen.getByLabelText('コンテキスト長')).toHaveValue(8192);
  expect(screen.getByLabelText('GPUレイヤー数')).toHaveValue(99);
  expect(screen.getByLabelText('ランタイムプロファイルID')).toHaveValue('llama-gpu');

  // そのまま実行すると custom 形式で送信される
  fireEvent.click(screen.getByRole('button', { name: '試験を実行' }));
  await waitFor(() =>
    expect(calls.some(call => call.method === 'POST' && call.path === '/api/model-lab/runs')).toBe(true),
  );
  const runBody = calls.find(call => call.method === 'POST' && call.path === '/api/model-lab/runs')!.body as Record<
    string,
    unknown
  >;
  expect(runBody).toMatchObject({
    model: {
      custom: {
        model_path: 'C:\\Models\\trial\\trial-unique.gguf',
        context_size: 8192,
        gpu_layers: 99,
        runtime_profile_id: 'llama-gpu',
      },
    },
    required_vram_gb: 14.2,
  });
});

test('custom_models が無い古いサーバー応答でも動作する', async () => {
  stubApi({ options });
  render(() => <ModelLabPage {...screenProps()} />);
  await screen.findByRole('region', { name: '試験を実行' });

  fireEvent.click(screen.getByRole('button', { name: 'モデル' }));
  flush();
  const list = screen.getByRole('listbox');
  const groups = Array.from(list.querySelectorAll('[role="presentation"]')).map(el => el.textContent);
  expect(groups).toEqual(['登録済みモデル', '手動指定']);
});

test('この設定でもう一度試す（restore）は登録済み・未登録（一覧あり/なし）・一覧から消えたモデルの3通りを正しく扱う', async () => {
  const triedPath = 'C:\\Models\\trial\\kept.gguf';
  const missingCustomPath = 'C:\\Models\\trial\\old-unlisted.gguf';
  const customModels = [
    {
      label: 'kept',
      model_path: triedPath,
      context_size: 4096,
      gpu_layers: 40,
      runtime_profile_id: null,
      required_vram_gb: 10.5,
      last_run_id: 'run-custom-listed',
    },
  ];
  const runs = [
    summary({ run_id: 'run-registered', model_id: 'model-b', model_label: 'モデルB' }),
    summary({ run_id: 'run-custom-listed', model_id: 'lab-kept', model_label: 'kept', custom_path: triedPath }),
    summary({
      run_id: 'run-custom-unlisted',
      model_id: 'lab-old',
      model_label: 'old-unlisted',
      custom_path: missingCustomPath,
    }),
    summary({ run_id: 'run-missing', model_id: 'removed-model', model_label: '消えたモデル' }),
  ];
  const detailById = {
    'run-registered': {
      ...detail,
      run_id: 'run-registered',
      model_choice: { id: 'model-b' },
      model: { id: 'model-b', label: 'モデルB', runtime: 'basalt', model_path: null },
    },
    'run-custom-listed': {
      ...detail,
      run_id: 'run-custom-listed',
      model_choice: { custom: { model_path: triedPath, context_size: 4096, gpu_layers: 40 } },
      required_vram_gb: 10.5,
      model: { id: 'lab-kept', label: 'kept', runtime: 'llama_cpp', model_path: triedPath },
    },
    'run-custom-unlisted': {
      ...detail,
      run_id: 'run-custom-unlisted',
      model_choice: { custom: { model_path: missingCustomPath } },
      model: { id: 'lab-old', label: 'old-unlisted', runtime: 'llama_cpp', model_path: missingCustomPath },
    },
    'run-missing': {
      ...detail,
      run_id: 'run-missing',
      model_choice: { id: 'removed-model' },
      model: { id: 'removed-model', label: '消えたモデル', runtime: 'llama_cpp', model_path: 'F:\\deleted\\old.gguf' },
    },
  };

  stubApi({ options: { ...options, custom_models: customModels }, runs, detailById });
  const [route, setRoute] = createSignal<Route>({ section: 'model-lab', id: 'result', sub: 'run-registered' });
  const navigate = vi.fn((section: string, id?: string, sub?: string) =>
    setRoute({ section, ...(id && { id }), ...(sub && { sub }) }),
  );
  render(() => <ModelLabPage {...screenProps()} route={route()} navigate={navigate} />);

  // 1) 登録済みモデル
  await waitFor(() =>
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /モデルB/ })).toBeVisible(),
  );
  fireEvent.click(screen.getByRole('button', { name: 'この設定でもう一度試す' }));
  expect(await screen.findByText('実行時の設定を読み込みました。')).toBeVisible();
  expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('モデルB');

  // 2a) 未登録モデル（一覧にある）
  setRoute({ section: 'model-lab', id: 'result', sub: 'run-custom-listed' });
  await waitFor(() =>
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /kept/ })).toBeVisible(),
  );
  fireEvent.click(screen.getByRole('button', { name: 'この設定でもう一度試す' }));
  expect(await screen.findByText('実行時の設定を読み込みました。')).toBeVisible();
  expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('kept');
  expect(screen.queryByLabelText('GGUFファイルのパス')).not.toBeVisible();

  // 2b) 未登録モデル（一覧にない -> 直接指定）
  setRoute({ section: 'model-lab', id: 'result', sub: 'run-custom-unlisted' });
  await waitFor(() =>
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /old-unlisted/ })).toBeVisible(),
  );
  fireEvent.click(screen.getByRole('button', { name: 'この設定でもう一度試す' }));
  expect(await screen.findByText('実行時の設定を読み込みました。')).toBeVisible();
  expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('未登録GGUFを直接指定');
  expect(screen.getByLabelText('GGUFファイルのパス')).toHaveValue(missingCustomPath);

  // 3) 一覧から消えたモデル（黙って既定のモデルAへ戻さず通知する）
  setRoute({ section: 'model-lab', id: 'result', sub: 'run-missing' });
  await waitFor(() =>
    expect(within(screen.getByRole('region', { name: '実行の詳細' })).getByRole('heading', { name: /消えたモデル/ })).toBeVisible(),
  );
  fireEvent.click(screen.getByRole('button', { name: 'この設定でもう一度試す' }));
  expect(
    await screen.findByText(/「消えたモデル」は現在の一覧にないためモデルを選び直してください。/),
  ).toBeVisible();
  expect(screen.getByRole('button', { name: 'モデル' })).toHaveTextContent('モデルを選択');
  expect(screen.getByRole('button', { name: 'モデル' })).not.toHaveTextContent('モデルA');
  expect(screen.getByRole('button', { name: '試験を実行' })).toBeDisabled();
});

test('直近の実行が失敗の時は失敗の印と記録を見るを出し、古い成功結果と区別する。中止には記録を見るを出さない', async () => {
  const failedActive = {
    run_id: 'run-failed-1',
    status: 'failed',
    stage: 'finished',
    detail: '',
    started_at: '2026-12-25T10:00:00+09:00',
    suite_id: 'character-rp',
    suite_label: 'キャラクターRP',
    model_label: 'モデルB',
    character_label: '葵（通常版・共有版・aoi_general）',
    turn_total: 2,
    turns: [],
    error: 'VRAM不足で起動できませんでした',
  };
  stubApi({
    active: failedActive,
    runs: [summary({ run_id: 'run-failed-1', status: 'failed', model_label: 'モデルB' }), summary()],
  });
  const props = screenProps();
  const { unmount } = render(() => <ModelLabPage {...props} />);

  const activeRegion = await screen.findByRole('region', { name: '直近の実行' });
  expect(within(activeRegion).getByText('失敗')).toBeVisible();
  expect(within(activeRegion).queryByText('終了')).toBeNull();
  expect(within(activeRegion).getByRole('alert')).toHaveTextContent('VRAM不足で起動できませんでした');

  fireEvent.click(within(activeRegion).getByRole('button', { name: '記録を見る' }));
  expect(props.navigate).toHaveBeenCalledWith('model-lab', 'result', 'run-failed-1');

  // 下のサマリーカードは「結果比較」テーブルに両モデルを並べて状態を表示する
  const summaryRegion = screen.getByRole('region', { name: '最新の結果' });
  expect(within(summaryRegion).getByRole('heading', { name: '結果比較' })).toBeVisible();
  expect(within(summaryRegion).getByRole('row', { name: /モデルB.*失敗/ })).toBeVisible();
  expect(within(summaryRegion).getByRole('row', { name: /モデルA.*完了/ })).toBeVisible();
  unmount();

  // 中止の時は「中止」と出し「記録を見る」は出さない
  stubApi({
    active: { ...failedActive, status: 'cancelled', error: null },
    runs: [summary()],
  });
  render(() => <ModelLabPage {...screenProps()} />);
  const cancelledRegion = await screen.findByRole('region', { name: '直近の実行' });
  expect(within(cancelledRegion).getByText('中止')).toBeVisible();
  expect(within(cancelledRegion).queryByText('終了')).toBeNull();
  expect(within(cancelledRegion).queryByRole('button', { name: '記録を見る' })).toBeNull();
});

test('通知文が変わるたびに data-motion="enter" 要素が新しくマウントされる', async () => {
  stubApi();
  render(() => <ModelLabPage {...screenProps()} />);
  await screen.findByRole('region', { name: '試験を実行' });

  fireEvent.click(screen.getByRole('button', { name: '試験を実行' }));
  const firstNotice = await screen.findByText('試験を開始しました。');
  const firstBar = firstNotice.closest('[role="status"]')!;
  expect(firstBar).toHaveAttribute('data-motion', 'enter');

  fireEvent.click(screen.getByRole('button', { name: '試験を中止' }));
  const secondNotice = await screen.findByText('中止を要求しました。');
  const secondBar = secondNotice.closest('[role="status"]')!;
  expect(secondBar).toHaveAttribute('data-motion', 'enter');
  expect(secondBar).not.toBe(firstBar);
});

test('実行段階の restoring と未知の値は日本語ラベルで表示され英語の生の値を出さない', async () => {
  const baseActive = {
    run_id: 'run-stage-1',
    status: 'running',
    stage: 'restoring',
    detail: '常駐設定へ戻しています',
    started_at: '2026-12-25T10:00:00+09:00',
    suite_id: 'character-rp',
    suite_label: 'キャラクターRP',
    model_label: 'モデルA',
    character_label: '葵（通常版・共有版・aoi_general）',
    turn_total: 2,
    turns: [],
    error: null,
  };
  stubApi({ active: baseActive, runs: [] });
  const { unmount } = render(() => <ModelLabPage {...screenProps()} />);

  expect(await screen.findByText('常駐モデルを戻しています')).toBeVisible();
  expect(screen.queryByText('restoring')).toBeNull();
  unmount();

  stubApi({ active: { ...baseActive, run_id: 'run-stage-2', stage: 'unknown_future_stage' }, runs: [] });
  render(() => <ModelLabPage {...screenProps()} />);

  expect(await screen.findByText('処理中')).toBeVisible();
  expect(screen.queryByText('unknown_future_stage')).toBeNull();
});
